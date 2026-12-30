#!/bin/bash
#
# Upgrades an existing Events Validator installation to the version in this checkout.
#
# Without --apply it only checks and reports: it runs every check, builds the Terraform plan and
# shows what would change. Nothing in the cloud or in the schema repository is touched.
#
# With --apply, after confirmation:
#   1. backups: a BigQuery snapshot of the log table (expires after 7 days) and a private local copy
#      of the tfvars files and Terraform states in backups/<time>/. Old copies are removed only after
#      a fully successful run, and only when they are older than 7 days and not among the 3 newest,
#      so the copy taken before the first change of an upgrade survives any number of re-runs;
#   2. the saved Terraform plan is applied (log table, function, gateway; only -target, never a
#      full apply). Terraform updates the table before the function, because the function refers
#      to the table;
#   3. the table clustering is updated with `bq update` (Terraform ignores clustering changes,
#      changing them there would recreate the table);
#   4. GitHub mode: the schema repository workflows are updated through a pull request
#      (./update-workflows.sh); nothing is written to the default branch;
#   5. final check: the function is ACTIVE and the gateway answers a dry-run request on both paths
#      (it waits up to 15 minutes for a new gateway configuration to spread). The final check also
#      runs when there is nothing left to upgrade, so a re-run after a failed check checks again;
#   6. UI (only with terraform_ui state and tfvars here): access.json is created when it is missing
#      and a first admin is given (never overwritten; ./ui-setup.sh), then, after a SECOND
#      confirmation, the missing UI settings are appended to terraform_ui/terraform.tfvars and the
#      shown full terraform_ui plan is applied. Access control is never turned on here, and the UI
#      image is not built here.
#
# A failing check of the UI part (step 6) only skips the UI, with a warning.
# The script stops before any change when another check fails, and whenever the plan would delete or
# recreate the log table, the dataset, a bucket or the API key, or touch anything outside the list
# of expected resources. Running it again is safe: it only does what is still missing.
#
# Usage: ./upgrade.sh [--apply] [--yes] [--admin=<email>]
#   (no flags)   check and report, change nothing (same as --dry-run)
#   --apply      make the changes, after confirmation
#   --yes        do not ask for confirmation
#   --admin=     first admin of the UI: used when access.json is missing and for break_glass_admins
#
# Needs: gcloud, bq, terraform (1.7+), jq, curl, git; gh in GitHub mode. Tokens and API keys are read
# into variables only and never printed.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/terraform_backend"
UI_DIR="$ROOT/terraform_ui"
TFVARS="$BACKEND/terraform.tfvars"
BACKUP_ROOT="$ROOT/backups"
BACKUP_KEEP=3
SNAPSHOT_TTL=604800 # 7 days
UI_SERVICE="event-validator-ui"
FUNCTION="eventvalidatorfunction"
CLUSTERING="workspace,event_name,field"
BACKUP_MAX_AGE_DAYS=7
# A new gateway configuration can take up to 15 minutes to reach every region (install.sh says so too).
GATEWAY_WAIT="${EV_GATEWAY_WAIT:-900}"
GATEWAY_INTERVAL="${EV_GATEWAY_INTERVAL:-30}"

usage() {
  cat <<'USAGE'
Usage: ./upgrade.sh [--apply] [--yes] [--admin=<email>]
  (no flags)   check and report, change nothing (same as --dry-run)
  --apply      make the changes, after confirmation
  --yes        do not ask for confirmation
  --admin=     first admin of the UI (for a missing access.json and break_glass_admins)
USAGE
}

APPLY=0
ASSUME_YES=0
ADMIN=""
ADMIN_GIVEN=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --dry-run) APPLY=0 ;;
    --yes) ASSUME_YES=1 ;;
    --admin=*) ADMIN="${arg#--admin=}"; ADMIN_GIVEN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

die()  { echo "Error: $1" >&2; exit 1; }
warn() { echo "  warning: $1"; WARNINGS=$((WARNINGS + 1)); }
okay() { echo "  ok: $1"; }
WARNINGS=0

if [ "$ADMIN_GIVEN" -eq 1 ]; then
  ADMIN="$("$ROOT/ui-setup.sh" check-email "$ADMIN")" || exit 2
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Value of a `key = "value"` line (leading blanks allowed). awk on the quote, not sed.
tfvar() { awk -F'"' -v k="$1" '$0 ~ "^[[:space:]]*" k "[[:space:]]*=" { print $2; exit }' "$TFVARS"; }
# Whether a key is present at all (also for unquoted values such as booleans).
has_tfvar() { grep -q -E "^[[:space:]]*$1[[:space:]]*=" "$TFVARS"; }
has_managed_resources() { [ -s "$1" ] && grep -q '"mode": *"managed"' "$1"; }
# A resource of this type and name in a state file.
state_has() { [ -s "$1" ] && jq -e --arg t "$2" --arg n "$3" \
  '[.resources[]? | select(.mode == "managed" and .type == $t and .name == $n)] | length > 0' "$1" >/dev/null 2>&1; }

# curl with secrets in a config read from stdin, so they never appear in the process list.
# secret_curl <header-or-empty> <url> [curl options...]
secret_curl() {
  local header="$1" url="$2"; shift 2
  { [ -n "$header" ] && printf 'header = "%s"\n' "$header"; printf 'url = "%s"\n' "$url"; } \
    | curl -sS --max-time 30 -K - "$@"
}

echo "Events Validator upgrade ($( [ "$APPLY" -eq 1 ] && echo "apply" || echo "dry run: nothing is changed" ))"
echo

# ---------------------------------------------------------------------------------------------
# 1. Checks. Every one runs before any change; an error ends the script with nothing changed.
# ---------------------------------------------------------------------------------------------
echo "Checks"

for tool in gcloud bq terraform jq curl git; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required but not installed."
done

# (3) The tfvars file says which installation this is.
[ -f "$TFVARS" ] || die "$TFVARS not found. Run upgrade.sh from the directory the installation was made from."
PROJECT="$(tfvar project_id)"
REGION="$(tfvar region)"
[ -n "$PROJECT" ] && [ -n "$REGION" ] || die "project_id / region are not set in $TFVARS."
okay "installation settings: $TFVARS (project $PROJECT, region $REGION)"

# (2) Terraform 1.7+ (removed blocks).
TF_VERSION="$(terraform version -json 2>/dev/null | jq -r '.terraform_version // empty' 2>/dev/null || true)"
TF_MAJOR="${TF_VERSION%%.*}"; TF_REST="${TF_VERSION#*.}"; TF_MINOR="${TF_REST%%.*}"
case "$TF_MAJOR$TF_MINOR" in ''|*[!0-9]*) die "Cannot determine the Terraform version: 1.7 or newer is required." ;; esac
if [ "$TF_MAJOR" -lt 1 ] || { [ "$TF_MAJOR" -eq 1 ] && [ "$TF_MINOR" -lt 7 ]; }; then
  die "Terraform $TF_VERSION is too old: 1.7 or newer is required."
fi
okay "Terraform $TF_VERSION"

# (1) Both Google sessions work: the gcloud CLI (bq, gcloud) and the credentials Terraform uses. A
# listed account is not enough: its tokens may have expired. Terraform uses credentials_file from
# the tfvars when it is set (the README's service-account setup), otherwise Application Default
# Credentials; the token for the checks below comes from the same source.
CLI_TOKEN="$(gcloud auth print-access-token 2>/dev/null || true)"
[ -n "$CLI_TOKEN" ] || die "The gcloud session is not valid or has expired. Run: gcloud auth login"
CRED_FILE="$(tfvar credentials_file)"
if [ -n "$CRED_FILE" ]; then
  # Terraform runs in terraform_backend/, so a relative path is relative to that directory.
  # Terraform's file() expands a leading ~/ too.
  case "$CRED_FILE" in /*) CRED_PATH="$CRED_FILE" ;; "~/"*) CRED_PATH="$HOME/${CRED_FILE#\~/}" ;; *) CRED_PATH="$BACKEND/$CRED_FILE" ;; esac
  [ -f "$CRED_PATH" ] || die "credentials_file in $TFVARS is $CRED_FILE, but there is no such file (relative paths start in terraform_backend/)."
  TF_TOKEN="$(GOOGLE_APPLICATION_CREDENTIALS="$CRED_PATH" gcloud auth application-default print-access-token 2>/dev/null || true)"
  [ -n "$TF_TOKEN" ] || die "Cannot get a token from the key file $CRED_FILE (credentials_file, used by Terraform)."
  TF_IDENTITY="Terraform (key file $CRED_FILE)"
else
  TF_TOKEN="$(gcloud auth application-default print-access-token 2>/dev/null || true)"
  [ -n "$TF_TOKEN" ] || die "Application Default Credentials (used by Terraform) are missing or expired. Run: gcloud auth application-default login"
  TF_IDENTITY="Terraform (Application Default Credentials)"
fi
FOUND_PROJECT="$(gcloud projects describe "$PROJECT" --format='value(projectId)' 2>/dev/null || true)"
[ "$FOUND_PROJECT" = "$PROJECT" ] || die "Project $PROJECT (from $TFVARS) cannot be read with the current gcloud account."
okay "Google Cloud sessions work; project $PROJECT is reachable"

# (4) Local changes in the checkout would be deployed with the upgrade. (8) The code should be a
# release, not a working branch.
if git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if [ -n "$(git -C "$ROOT" status --porcelain 2>/dev/null)" ]; then
    warn "the checkout has uncommitted changes; they would be deployed too (git status)."
  else
    okay "no uncommitted changes in the checkout"
  fi
  TAG="$(git -C "$ROOT" describe --exact-match --tags HEAD 2>/dev/null || true)"
  BRANCH="$(git -C "$ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  if [ -n "$TAG" ]; then
    okay "code version: tag $TAG"
  elif [ "$BRANCH" = "main" ]; then
    okay "code version: branch main ($(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null))"
  else
    warn "the code is neither a release tag nor main (branch ${BRANCH:-unknown}). Upgrade from a release: git checkout <tag>"
  fi
else
  warn "this directory is not a git checkout: the code version and local changes cannot be checked."
fi

# (7) Installation age. Supported: installations made with the split Terraform layout (2026-01-11
# and later) whose log table is partitioned on date_utc. Anything older would make Terraform
# recreate the table, which deletes it.
STATE="$BACKEND/terraform.tfstate"
state_has "$STATE" google_bigquery_table event_validator_data_table \
  || die "No Terraform state with the log table in $BACKEND. Run upgrade.sh from the directory the installation was made from (the state is kept there)."
state_has "$STATE" google_cloudfunctions2_function function \
  || die "The Terraform state in $BACKEND has no validator function: this installation is older than upgrade.sh supports. See UPGRADING.md (manual upgrade)."
DATASET="$(jq -r '[.resources[]? | select(.type == "google_bigquery_table" and .name == "event_validator_data_table") | .instances[0].attributes.dataset_id][0] // empty' "$STATE")"
TABLE="$(jq -r '[.resources[]? | select(.type == "google_bigquery_table" and .name == "event_validator_data_table") | .instances[0].attributes.table_id][0] // empty' "$STATE")"
[ -n "$DATASET" ] && [ -n "$TABLE" ] || die "Cannot read the log table name from the Terraform state."
TABLE_REF="$PROJECT:$DATASET.$TABLE"
TABLE_JSON="$(bq --project_id="$PROJECT" show --format=json "$TABLE_REF" 2>"$TMP/err" || true)"
[ -n "$TABLE_JSON" ] || die "Cannot read the log table $TABLE_REF: $(head -c 200 "$TMP/err")"
PARTITION="$(printf '%s' "$TABLE_JSON" | jq -r '.timePartitioning.field // empty')"
if [ "$PARTITION" != "date_utc" ]; then
  echo "Error: the log table $TABLE_REF is not partitioned on date_utc." >&2
  echo "This installation is older than upgrade.sh supports: Terraform would recreate the table, which" >&2
  echo "deletes the validation history. Nothing was changed. See UPGRADING.md (manual upgrade of an old table)." >&2
  exit 1
fi
CURRENT_CLUSTERING="$(printf '%s' "$TABLE_JSON" | jq -r '(.clustering.fields // []) | join(",")')"
HAS_WS_COLUMN="$(printf '%s' "$TABLE_JSON" | jq -r '[.schema.fields[]?.name] | index("workspace") != null')"
FUNCTION_STATE="$(gcloud functions describe "$FUNCTION" --region="$REGION" --project="$PROJECT" --format='value(state)' 2>/dev/null || true)"
[ -n "$FUNCTION_STATE" ] || die "The function $FUNCTION cannot be read in $REGION."
okay "installation is supported: log table $TABLE_REF partitioned on date_utc, function $FUNCTION ($FUNCTION_STATE)"

# (6) Is there a UI? From facts only: the terraform_ui state, then the Cloud Run service in every
# region of the project (the global endpoint lists all regions). If neither can be checked, stop.
UI_FOUND=0
if has_managed_resources "$UI_DIR/terraform.tfstate"; then
  UI_FOUND=1
  okay "UI: found (Terraform state in terraform_ui/)"
else
  if ! secret_curl "Authorization: Bearer $CLI_TOKEN" \
      "https://run.googleapis.com/apis/serving.knative.dev/v1/namespaces/$PROJECT/services" \
      -o "$TMP/run.json" -w '%{http_code}' > "$TMP/run.code" 2>"$TMP/err" \
      || [ "$(cat "$TMP/run.code")" != "200" ]; then
    die "Cannot check whether a UI exists (Cloud Run services of $PROJECT, HTTP $(cat "$TMP/run.code" 2>/dev/null)). Check that the account may list Cloud Run services."
  fi
  if jq -e --arg n "$UI_SERVICE" '[.items[]? | select(.metadata.name == $n)] | length > 0' "$TMP/run.json" >/dev/null; then
    UI_FOUND=1
    warn "UI: the Cloud Run service $UI_SERVICE exists, but there is no Terraform state in terraform_ui/. The UI cannot be upgraded from this directory."
  else
    okay "UI: none (backend-only installation)"
  fi
fi

# (5) GitHub mode: the token works, sees the repository, and does not expire soon.
GITHUB_MODE=0
WORKFLOWS_STATE="not used (GCS mode)"
WORKFLOWS_PR=""
if [ -n "$(tfvar schema_repo_name)" ]; then
  GITHUB_MODE=1
  command -v gh >/dev/null 2>&1 || die "gh is required in GitHub mode but not installed."
  if [ -z "${GH_TOKEN:-}" ]; then
    if [ -n "${GITHUB_TOKEN:-}" ]; then GH_TOKEN="$GITHUB_TOKEN"; else GH_TOKEN="$(tfvar github_token)"; fi
    export GH_TOKEN
  fi
  if ! "$ROOT/update-workflows.sh" > "$TMP/workflows.txt" 2>&1; then
    echo "Error: the schema repository cannot be read with the GitHub token:" >&2
    sed -E 's/(gh[pousr]_|github_pat_)[A-Za-z0-9_]+/***/g' "$TMP/workflows.txt" | head -5 >&2 || true
    exit 1
  fi
  if grep -q "Nothing to update" "$TMP/workflows.txt"; then WORKFLOWS_STATE="up to date"; else WORKFLOWS_STATE="needs update"; fi
  # A pull request from an earlier run may still wait for its merge: then it is reported, not opened
  # again (the default branch differs until someone merges it).
  if [ "$WORKFLOWS_STATE" = "needs update" ]; then
    REPO="$(tfvar schema_repo_owner)/$(tfvar schema_repo_name)"
    OPEN_PRS="$(gh api "repos/$REPO/pulls?state=open&per_page=100" 2>"$TMP/err")" \
      || die "Cannot list the open pull requests of $REPO: $(head -c 200 "$TMP/err")"
    WORKFLOWS_PR="$(printf '%s' "$OPEN_PRS" | jq -r '[.[]? | select(.head.ref | startswith("chore/update-workflows-"))][0].html_url // empty' 2>/dev/null || true)"
    [ -n "$WORKFLOWS_PR" ] && WORKFLOWS_STATE="update waiting for its merge: $WORKFLOWS_PR"
  fi
  okay "GitHub: $(head -1 "$TMP/workflows.txt"); workflows $WORKFLOWS_STATE"
  EXPIRY="$(gh api -i user 2>/dev/null | tr -d '\r' | awk -F': ' 'tolower($1) == "github-authentication-token-expiration" { print $2; exit }' || true)"
  if [ -n "$EXPIRY" ]; then
    EXPIRY_DAY="${EXPIRY%% *}"
    EXP_S="$(date -u -d "$EXPIRY_DAY" +%s 2>/dev/null || date -u -j -f "%Y-%m-%d" "$EXPIRY_DAY" +%s 2>/dev/null || true)"
    if [ -n "$EXP_S" ]; then
      DAYS=$(( (EXP_S - $(date -u +%s)) / 86400 ))
      if [ "$DAYS" -lt 0 ]; then die "The GitHub token expired on $EXPIRY_DAY. Renew it first (README: GitHub token)."; fi
      if [ "$DAYS" -lt 30 ]; then warn "the GitHub token expires on $EXPIRY_DAY ($DAYS days). Renew it soon."; else okay "GitHub token valid until $EXPIRY_DAY"; fi
    fi
  fi
fi

# (9) Permissions, for both identities: Terraform changes the function, table and gateway;
# the gcloud account makes the snapshot and updates the clustering. Each permission is tested on
# the resource it applies to: access to the table and the buckets is often granted on the dataset
# or the bucket (for example the project owners' default access), which a test on the project does
# not see. Creating the snapshot table cannot be tested beforehand; it is the first change, so a
# missing permission there stops the script before anything else is touched.
FN_BUCKET="$(jq -r '[.resources[]? | select(.type == "google_storage_bucket" and .name == "eventvalidatorfunction_bucket") | .instances[0].attributes.name][0] // empty' "$STATE")"
[ -n "$FN_BUCKET" ] || die "Cannot read the function source bucket from the Terraform state."
FN_SA="$(jq -r '[.resources[]? | select(.type == "google_service_account" and .name == "function_sa") | .instances[0].attributes.email][0] // empty' "$STATE")"
[ -n "$FN_SA" ] || die "Cannot read the function's service account from the Terraform state."
missing_permissions() { # <token> <project|table|bucket|sa> <permission...>; prints the ones not granted
  local token="$1" scope="$2"; shift 2
  local url p
  case "$scope" in
    project) url="https://cloudresourcemanager.googleapis.com/v1/projects/$PROJECT:testIamPermissions" ;;
    table)   url="https://bigquery.googleapis.com/bigquery/v2/projects/$PROJECT/datasets/$DATASET/tables/$TABLE:testIamPermissions" ;;
    # "Act as" the function's service account is often granted on that account only.
    sa)      url="https://iam.googleapis.com/v1/projects/$PROJECT/serviceAccounts/$FN_SA:testIamPermissions" ;;
    bucket)  url="https://storage.googleapis.com/storage/v1/b/$FN_BUCKET/iam/testPermissions?"
             for p in "$@"; do url="${url}permissions=$p&"; done ;;
  esac
  if [ "$scope" = "bucket" ]; then
    secret_curl "Authorization: Bearer $token" "${url%&}" -o "$TMP/perm.json" 2>"$TMP/err" || return 2
  else
    jq -nc '{permissions: $ARGS.positional}' --args "$@" > "$TMP/perm-body.json"
    secret_curl "Authorization: Bearer $token" "$url" \
      -X POST -H 'Content-Type: application/json' --data-binary @"$TMP/perm-body.json" \
      -o "$TMP/perm.json" 2>"$TMP/err" || return 2
  fi
  # An answer without any granted permission has no "permissions"; an error answer has "error".
  jq -e 'type == "object" and (has("error") | not) and ((.permissions // []) | type == "array")' \
    "$TMP/perm.json" >/dev/null 2>&1 || return 2
  jq -r '($ARGS.positional - (.permissions // []))[]' --args "$@" < "$TMP/perm.json"
}
# apiconfigs.delete: the old gateway configuration is deleted after the new one is live.
TF_PROJECT_PERMS="cloudfunctions.functions.update apigateway.apiconfigs.create apigateway.apiconfigs.delete apigateway.gateways.update"
# No Cloud Run permission here: these are the backend's credentials, and the UI is applied with
# its own (credentials_file in terraform_ui/terraform.tfvars), which may be another identity.
MISSING_TF=""
MISSING_CLI=""
# shellcheck disable=SC2086
for check in "TF project $TF_PROJECT_PERMS" \
             "TF table bigquery.tables.get bigquery.tables.update" \
             "TF bucket storage.objects.create storage.objects.delete" \
             "TF sa iam.serviceAccounts.actAs" \
             "CLI project bigquery.jobs.create cloudfunctions.functions.get" \
             "CLI table bigquery.tables.get bigquery.tables.update bigquery.tables.createSnapshot"; do
  set -- $check
  who="$1" scope="$2"; shift 2
  if [ "$who" = "TF" ]; then
    m="$(missing_permissions "$TF_TOKEN" "$scope" "$@")" || die "Cannot check the permissions of $TF_IDENTITY on the $scope."
    MISSING_TF="$MISSING_TF $m"
  else
    m="$(missing_permissions "$CLI_TOKEN" "$scope" "$@")" || die "Cannot check the permissions of the gcloud account on the $scope."
    MISSING_CLI="$MISSING_CLI $m"
  fi
done
MISSING_TF="$(echo $MISSING_TF)"
MISSING_CLI="$(echo $MISSING_CLI)"
if [ -n "$MISSING_TF$MISSING_CLI" ]; then
  echo "Error: missing permissions in project $PROJECT:" >&2
  [ -n "$MISSING_TF" ] && echo "  $TF_IDENTITY: $(echo $MISSING_TF)" >&2
  [ -n "$MISSING_CLI" ] && echo "  gcloud account: $(echo $MISSING_CLI)" >&2
  echo "Nothing was changed." >&2
  exit 1
fi
okay "permissions for the function, table, gateway and snapshot"
echo

# ---------------------------------------------------------------------------------------------
# 2. Terraform plan, saved to a file and checked against the list of expected changes.
# ---------------------------------------------------------------------------------------------
echo "Terraform plan (terraform_backend, -target only)"
terraform -chdir="$BACKEND" init -input=false -no-color > "$TMP/init.log" 2>&1 \
  || { tail -20 "$TMP/init.log" >&2; die "terraform init failed."; }
PLAN="$TMP/upgrade.tfplan"
set +e
terraform -chdir="$BACKEND" plan -input=false -no-color -detailed-exitcode -out="$PLAN" \
  -target=google_bigquery_table.event_validator_data_table \
  -target=google_cloudfunctions2_function.function \
  -target=google_api_gateway_gateway.api_gateway > "$TMP/plan.log" 2>&1
PLAN_RC=$?
set -e
[ "$PLAN_RC" -eq 0 ] || [ "$PLAN_RC" -eq 2 ] || { tail -30 "$TMP/plan.log" >&2; die "terraform plan failed."; }

terraform -chdir="$BACKEND" show -json "$PLAN" > "$TMP/plan.json" 2>"$TMP/err" || die "Cannot read the saved plan."
jq -r '.resource_changes[]? | select(.change.actions != ["no-op"] and .change.actions != ["read"])
       | "\(.address)\t\(.change.actions | join(","))\t\(if .deposed then "deposed" else "-" end)"' \
  "$TMP/plan.json" > "$TMP/changes.tsv" 2>"$TMP/err" \
  || die "Cannot read the saved plan (terraform show -json gave no valid JSON)."

# Every change must be on this list. Anything else (above all: deleting or recreating the table,
# dataset, buckets or API key) stops the script.
allowed() { # <address without index> <actions> <deposed or ->
  # An interrupted earlier apply can leave the old gateway configuration or the old function
  # archive in the state as "deposed": deleting that leftover is what the earlier run meant to do.
  if [ "$3" = "deposed" ]; then
    case "$1|$2" in
      google_api_gateway_api_config.api_cfg\|delete|google_storage_bucket_object.eventvalidatorfunction_object\|delete) return 0 ;;
    esac
    return 1
  fi
  case "$1|$2" in
    google_bigquery_table.event_validator_data_table\|update) return 0 ;;
    google_cloudfunctions2_function.function\|update) return 0 ;;
    google_storage_bucket_object.eventvalidatorfunction_object\|create|google_storage_bucket_object.eventvalidatorfunction_object\|delete,create|google_storage_bucket_object.eventvalidatorfunction_object\|create,delete|google_storage_bucket_object.eventvalidatorfunction_object\|update) return 0 ;;
    archive_file.function_zip\|create|archive_file.function_zip\|update|archive_file.function_zip\|delete,create|archive_file.function_zip\|create,delete) return 0 ;;
    google_api_gateway_api_config.api_cfg\|create,delete|google_api_gateway_api_config.api_cfg\|update) return 0 ;;
    google_api_gateway_gateway.api_gateway\|update) return 0 ;;
    # The old sample-schema resources: only forgetting them is allowed (the files stay).
    google_storage_bucket_object.initial_schemas\|forget|google_storage_bucket_object.ga4_repo_json\|forget) return 0 ;;
    github_repository_file.schemas\|forget|github_repository_file.repo_json\|forget) return 0 ;;
  esac
  return 1
}
BLOCKED=""
TF_CHANGES=0
while IFS="$(printf '\t')" read -r address actions deposed; do
  [ -n "$address" ] || continue
  TF_CHANGES=$((TF_CHANGES + 1))
  base="${address%%\[*}"
  note=""
  [ "$deposed" = "deposed" ] && note=" (left over from an earlier run)"
  if allowed "$base" "$actions" "$deposed"; then
    printf '  %-18s %s%s\n' "$actions" "$address" "$note"
  else
    printf '  %-18s %s%s   <- NOT ALLOWED\n' "$actions" "$address" "$note"
    BLOCKED="$BLOCKED $address"
  fi
done < "$TMP/changes.tsv"
[ "$TF_CHANGES" -gt 0 ] || echo "  no changes"
if [ -n "$BLOCKED" ]; then
  echo >&2
  echo "Error: the plan contains changes upgrade.sh does not make:$BLOCKED" >&2
  echo "Nothing was changed. Look at the plan by hand (terraform -chdir=terraform_backend plan with the same -target)" >&2
  echo "and do not apply it before you know why these resources change." >&2
  exit 1
fi
echo

# ---------------------------------------------------------------------------------------------
# UI (step 8 of the upgrade): settings, access.json and a full terraform_ui plan. Only reading here.
# ---------------------------------------------------------------------------------------------
UI_UPGRADE=0       # the UI can be updated from this directory
UI_SKIPPED=""      # why not, when there is a UI
UI_CHANGES=0
UI_KEYS=""         # settings missing in terraform_ui/terraform.tfvars
ACCESS_STATE=""    # present | missing | invalid
ACCESS_MODE=""; ACCESS_TARGET=""; ACCESS_BRANCH=""
UI_TFVARS="$UI_DIR/terraform.tfvars"
UI_PLAN="$TMP/ui.tfplan"
: > "$TMP/ui-lines"

ui_tfvar() { awk -F'"' -v k="$1" '$0 ~ "^[[:space:]]*" k "[[:space:]]*=" { print $2; exit }' "$UI_TFVARS"; }
has_ui_tfvar() { grep -q -E "^[[:space:]]*$1[[:space:]]*=" "$UI_TFVARS"; }
# Remembers a missing setting: the line for the tfvars file and, for the plan, TF_VAR_<key>
# (the environment, so that the API key is never on a command line).
ui_setting() { # <key> <value> <line for the tfvars file>
  UI_KEYS="$UI_KEYS $1"
  printf '%s\n' "$3" >> "$TMP/ui-lines"
  export "TF_VAR_$1=$2"
}

if [ "$UI_FOUND" -eq 1 ]; then
  if ! has_managed_resources "$UI_DIR/terraform.tfstate"; then
    UI_SKIPPED="no Terraform state in terraform_ui/"
  elif [ ! -f "$UI_TFVARS" ]; then
    UI_SKIPPED="no terraform_ui/terraform.tfvars"
  else
    UI_UPGRADE=1
  fi
fi

# The UI part is optional: a problem in it skips the UI and the backend is still upgraded. (A UI plan
# that would delete or recreate something still stops the whole run, and so does a mistyped address.)
ui_skip() { # <reason>
  UI_UPGRADE=0
  UI_SKIPPED="$1"
  warn "the UI is skipped: $1."
  echo
}
ui_checks() {
  echo "UI"
  # terraform_ui is applied with that module's own credentials, which may be another identity than
  # the backend's: check that they work and may update the Cloud Run service.
  local cred cred_path token who missing
  cred="$(ui_tfvar credentials_file)"
  if [ -n "$cred" ]; then
    case "$cred" in /*) cred_path="$cred" ;; "~/"*) cred_path="$HOME/${cred#\~/}" ;; *) cred_path="$UI_DIR/$cred" ;; esac
    [ -f "$cred_path" ] || { ui_skip "credentials_file in terraform_ui/terraform.tfvars is $cred, but there is no such file"; return 0; }
    token="$(GOOGLE_APPLICATION_CREDENTIALS="$cred_path" gcloud auth application-default print-access-token 2>/dev/null || true)"
    who="key file $cred"
  else
    token="$(gcloud auth application-default print-access-token 2>/dev/null || true)"
    who="Application Default Credentials"
  fi
  [ -n "$token" ] || { ui_skip "no token from the UI's Terraform credentials ($who)"; return 0; }
  missing="$(missing_permissions "$token" project run.services.update)" \
    || { ui_skip "cannot check the permissions of the UI's Terraform credentials ($who)"; return 0; }
  [ -z "$(echo $missing)" ] || { ui_skip "the UI's Terraform credentials ($who) lack $(echo $missing)"; return 0; }
  # Where the UI reads access.json from: its own settings.
  if [ -n "$(ui_tfvar schema_repo_name)" ]; then
    command -v gh >/dev/null 2>&1 || { ui_skip "gh is required in GitHub mode but not installed"; return 0; }
    ACCESS_MODE=repo
    ACCESS_TARGET="$(ui_tfvar schema_repo_owner)/$(ui_tfvar schema_repo_name)"
    ACCESS_BRANCH="$(ui_tfvar schema_repo_branch)"
    ACCESS_BRANCH="${ACCESS_BRANCH:-main}"
    if [ -z "${GH_TOKEN:-}" ]; then
      if [ -n "${GITHUB_TOKEN:-}" ]; then GH_TOKEN="$GITHUB_TOKEN"; else GH_TOKEN="$(ui_tfvar github_token)"; fi
      export GH_TOKEN
    fi
  else
    ACCESS_MODE=bucket
    ACCESS_TARGET="$(ui_tfvar schemas_bucket)"
    [ -n "$ACCESS_TARGET" ] || { ui_skip "schemas_bucket is not set in terraform_ui/terraform.tfvars"; return 0; }
  fi
  rc=0
  EV_ACCESS_BRANCH="$ACCESS_BRANCH" "$ROOT/ui-setup.sh" access-status "$ACCESS_MODE" "$ACCESS_TARGET" > "$TMP/access.log" 2>&1 || rc=$?
  case "$rc" in
    0) ACCESS_STATE=present; okay "access.json exists (it is never changed by upgrade.sh)" ;;
    3) ACCESS_STATE=missing; okay "access.json does not exist yet" ;;
    4) ACCESS_STATE=invalid; warn "access.json exists but is not usable; with access control on, the UI lets only break-glass admins in. Repair it by hand." ;;
    *) head -3 "$TMP/access.log" >&2; ui_skip "cannot check whether access.json exists (GitHub token or bucket access, see above)"; return 0 ;;
  esac
  CURRENT_ACCESS_CONTROL="$(ui_tfvar access_control)"

  # The first admin: --admin, or asked when it is needed and there is somebody to ask.
  if [ "$APPLY" -eq 1 ] && [ "$ASSUME_YES" -ne 1 ] && [ -z "$ADMIN" ] && [ "$ACCESS_STATE" = "missing" ]; then
    printf 'First admin email for access.json (Enter to skip): '
    answer=""
    read -r answer || true
    echo
    if [ -n "$answer" ]; then
      ADMIN="$("$ROOT/ui-setup.sh" check-email "$answer")" || die "Nothing was changed."
    fi
  fi

  GATEWAY_HOST="$(terraform -chdir="$BACKEND" output -raw api_gateway_url 2>/dev/null || true)"
  API_KEY="$(terraform -chdir="$BACKEND" output -raw api_key 2>/dev/null || true)"
  [[ "$GATEWAY_HOST" =~ ^[A-Za-z0-9.-]+$ ]] || GATEWAY_HOST=""
  [[ "$API_KEY" =~ ^[A-Za-z0-9_-]+$ ]] || API_KEY=""
  if ! has_ui_tfvar validator_gateway_host; then
    if [ -n "$GATEWAY_HOST" ]; then ui_setting validator_gateway_host "$GATEWAY_HOST" "validator_gateway_host = \"$GATEWAY_HOST\""
    else warn "no gateway address in the backend outputs: validator_gateway_host is not set."; fi
  fi
  if ! has_ui_tfvar validator_api_key; then
    if [ -n "$API_KEY" ]; then ui_setting validator_api_key "$API_KEY" "validator_api_key      = \"$API_KEY\""
    else warn "no API key in the backend outputs: validator_api_key is not set."; fi
  elif [ -n "$API_KEY" ] && [ "$(ui_tfvar validator_api_key)" != "$API_KEY" ]; then
    warn "validator_api_key in terraform_ui/terraform.tfvars differs from the backend's key; it is left as it is."
  fi
  if ! has_ui_tfvar validator_api_key_uid; then
    KEY_UID="$("$ROOT/ui-setup.sh" key-uid "$PROJECT" "$STATE" || true)"
    if [ -n "$KEY_UID" ]; then ui_setting validator_api_key_uid "$KEY_UID" "validator_api_key_uid  = \"$KEY_UID\""
    else warn "the uid of the API key was not found (gcloud services api-keys list): validator_api_key_uid is not set."; fi
  fi
  # Never "enforced": turning access control on is the operator's own change.
  has_ui_tfvar access_control || ui_setting access_control off 'access_control = "off"'
  if ! has_ui_tfvar break_glass_admins && [ -n "$ADMIN" ]; then
    ui_setting break_glass_admins "[\"$ADMIN\"]" "break_glass_admins = [\"$ADMIN\"]"
  fi
  if [ -n "$ADMIN" ] && ! grep -q -i -F "\"user:$ADMIN\"" "$UI_TFVARS"; then
    warn "$ADMIN is not listed as user:$ADMIN in authorized_users; make sure IAP lets this person in."
  fi

  IMAGE_TAG="$(ui_tfvar streamlit_image_tag)"
  IMAGE_TAG="${IMAGE_TAG:-latest}"
  if [ "$IMAGE_TAG" = "latest" ]; then
    warn "streamlit_image_tag is \"latest\": a new revision of the UI resolves it again and runs whatever image was pushed last."
  fi

  terraform -chdir="$UI_DIR" init -input=false -no-color > "$TMP/ui-init.log" 2>&1 \
    || { tail -20 "$TMP/ui-init.log" >&2; ui_skip "terraform init failed in terraform_ui"; return 0; }
  set +e
  terraform -chdir="$UI_DIR" plan -input=false -no-color -detailed-exitcode -out="$UI_PLAN" > "$TMP/ui-plan.log" 2>&1
  PLAN_RC=$?
  set -e
  [ "$PLAN_RC" -eq 0 ] || [ "$PLAN_RC" -eq 2 ] || { tail -30 "$TMP/ui-plan.log" >&2; ui_skip "terraform plan failed in terraform_ui"; return 0; }
  terraform -chdir="$UI_DIR" show -json "$UI_PLAN" > "$TMP/ui-plan.json" 2>"$TMP/err" || { ui_skip "cannot read the saved UI plan"; return 0; }
  jq -r '.resource_changes[]? | select(.change.actions != ["no-op"] and .change.actions != ["read"])
         | "\(.address)\t\(.change.actions | join(","))"' "$TMP/ui-plan.json" > "$TMP/ui-changes.tsv" 2>"$TMP/err" \
    || { ui_skip "cannot read the saved UI plan (terraform show -json gave no valid JSON)"; return 0; }
  echo "  Terraform plan (terraform_ui, full):"
  UI_BLOCKED=""
  while IFS="$(printf '\t')" read -r address actions; do
    [ -n "$address" ] || continue
    UI_CHANGES=$((UI_CHANGES + 1))
    note=""
    # Deleting is expected only as part of replacing the local .env file or a secret version.
    case "$actions" in
      *delete*)
        case "${address%%\[*}|$actions" in
          local_file.streamlit_env\|*create*|google_secret_manager_secret_version.*\|*create*) ;;
          *) note="   <- NOT ALLOWED"; UI_BLOCKED="$UI_BLOCKED $address" ;;
        esac ;;
    esac
    printf '    %-18s %s%s\n' "$actions" "$address" "$note"
  done < "$TMP/ui-changes.tsv"
  [ "$UI_CHANGES" -gt 0 ] || echo "    no changes"
  if [ -n "$UI_BLOCKED" ]; then
    echo >&2
    echo "Error: the terraform_ui plan would delete or recreate:$UI_BLOCKED" >&2
    echo "Nothing was changed. Look at the plan by hand (terraform -chdir=terraform_ui plan) before applying it." >&2
    exit 1
  fi
  echo
}
if [ "$UI_UPGRADE" -eq 1 ]; then
  ui_checks
fi

# ---------------------------------------------------------------------------------------------
# Final check, used after the changes and also when there is nothing to change.
# ---------------------------------------------------------------------------------------------
# A dry run validates against the real schemas and writes nothing to BigQuery. Every answer of the
# upgraded validator carries "dry_run" and the workspace that served it; a path the gateway does not
# know is answered by the gateway itself, and a workspace path that loses its last segment on the
# way comes back as "default".
gateway_answers() { # <path> <expected workspace>
  local rc=0
  secret_curl "" "https://$GATEWAY_HOST/$1?key=$API_KEY&dry_run=true" -X POST \
    -H 'Content-Type: application/json' --data-binary @"$TMP/body.json" -o "$TMP/answer.json" 2>/dev/null || true
  jq -e --arg w "$2" '.dry_run == true and .workspace == $w' "$TMP/answer.json" >/dev/null 2>&1 || rc=1
  rm -f "$TMP/answer.json"
  return "$rc"
}
final_check() { # prints the results; fails when any check fails
  local errors=0 state check path expected deadline waited=0
  echo "Final check"
  state="$(gcloud functions describe "$FUNCTION" --region="$REGION" --project="$PROJECT" --format='value(state)' 2>/dev/null || true)"
  if [ "$state" = "ACTIVE" ]; then okay "function $FUNCTION is ACTIVE"; else echo "  ERROR: function state is ${state:-unknown}"; errors=1; fi
  GATEWAY_HOST="$(terraform -chdir="$BACKEND" output -raw api_gateway_url 2>/dev/null || true)"
  API_KEY="$(terraform -chdir="$BACKEND" output -raw api_key 2>/dev/null || true)"
  if [ -z "$GATEWAY_HOST" ] || [ -z "$API_KEY" ]; then
    echo "  ERROR: cannot read the gateway address or API key from the Terraform outputs"
    return 1
  fi
  printf '{"data":{"event_name":"ev_health_check"}}' > "$TMP/body.json"
  deadline=$(( $(date +%s) + GATEWAY_WAIT ))
  for check in "eventsValidator default" "eventsValidator/upgrade-check upgrade-check"; do
    path="${check%% *}"; expected="${check##* }"
    until gateway_answers "$path" "$expected"; do
      if [ "$(date +%s)" -ge "$deadline" ]; then break; fi
      if [ "$waited" -eq 0 ]; then
        echo "  waiting for the gateway: a new configuration can take up to $((GATEWAY_WAIT / 60)) minutes to reach every region..."
        waited=1
      fi
      sleep "$GATEWAY_INTERVAL"
    done
    if gateway_answers "$path" "$expected"; then
      okay "gateway and validator answer on /$path (workspace $expected)"
    else
      echo "  ERROR: no answer from the upgraded validator on /$path"; errors=1
    fi
  done
  echo
  [ "$errors" -eq 0 ]
}

# Old local copies go only after a fully successful run, and only when they are both older than
# BACKUP_MAX_AGE_DAYS and not among the BACKUP_KEEP newest: re-runs of one upgrade never remove the
# copy taken before its first change, and old tokens do not stay around for ever.
rotate_backups() {
  local cutoff old
  cutoff="$(date -u -v-"${BACKUP_MAX_AGE_DAYS}"d +%Y%m%d-%H%M%S 2>/dev/null || date -u -d "$BACKUP_MAX_AGE_DAYS days ago" +%Y%m%d-%H%M%S)"
  # shellcheck disable=SC2012
  { ls -1 "$BACKUP_ROOT" 2>/dev/null | grep -E '^[0-9]{8}-[0-9]{6}$' || true; } | sort -r | tail -n +$((BACKUP_KEEP + 1)) \
    | while read -r old; do
        if [[ "$old" < "$cutoff" ]]; then rm -rf "${BACKUP_ROOT:?}/$old"; fi
      done
}

# ---------------------------------------------------------------------------------------------
# 3. Summary and confirmation.
# ---------------------------------------------------------------------------------------------
NEED_CLUSTERING=0
[ "$CURRENT_CLUSTERING" = "$CLUSTERING" ] || NEED_CLUSTERING=1
NEED_WORKFLOWS=0
[ "$GITHUB_MODE" -eq 1 ] && [ "$WORKFLOWS_STATE" = "needs update" ] && NEED_WORKFLOWS=1
MISSING_KEYS=""
has_tfvar LOG_ACTUAL_VALUES_FLAG || MISSING_KEYS="$MISSING_KEYS LOG_ACTUAL_VALUES_FLAG"

echo "Summary"
echo "  Terraform:          $( [ "$TF_CHANGES" -gt 0 ] && echo "$TF_CHANGES change(s), listed above" || echo "up to date" )"
echo "  workspace column:   $( [ "$HAS_WS_COLUMN" = "true" ] && echo "present" || echo "added by the Terraform change" )"
echo "  table clustering:   $( [ "$NEED_CLUSTERING" -eq 1 ] && echo "${CURRENT_CLUSTERING:-none} -> $CLUSTERING (bq update)" || echo "up to date" )"
echo "  schema workflows:   $WORKFLOWS_STATE$( [ "$NEED_WORKFLOWS" -eq 1 ] && echo " (a pull request is opened; merge it)" )"
echo "  tfvars:             $( [ -n "$MISSING_KEYS" ] && echo "add$MISSING_KEYS (default value, documents the setting)" || echo "complete" )"
NEED_UI=0
NEED_ACCESS=0
if [ "$UI_UPGRADE" -eq 1 ]; then
  { [ "$UI_CHANGES" -gt 0 ] || [ -n "$UI_KEYS" ]; } && NEED_UI=1
  [ "$ACCESS_STATE" = "missing" ] && [ -n "$ADMIN" ] && NEED_ACCESS=1
  echo "  UI:                 $( [ "$NEED_UI" -eq 1 ] && echo "$UI_CHANGES change(s), listed above; confirmed separately" || echo "up to date" )"
  echo "  UI tfvars:          $( [ -n "$UI_KEYS" ] && echo "add$UI_KEYS" || echo "complete" )"
  if [ "$NEED_ACCESS" -eq 1 ]; then
    echo "  access.json:        created with the admin $ADMIN"
  elif [ "$ACCESS_STATE" = "missing" ]; then
    echo "  access.json:        missing, not created (give the first admin: --admin=<email>)"
  else
    echo "  access.json:        $ACCESS_STATE, not changed"
  fi
  echo "  access control:     ${CURRENT_ACCESS_CONTROL:-off} (upgrade.sh never turns it on)"
elif [ "$UI_FOUND" -eq 1 ]; then
  echo "  UI:                 not updated: $UI_SKIPPED (see UPGRADING.md)"
fi
[ "$WARNINGS" -gt 0 ] && echo "  warnings:           $WARNINGS (see Checks)"
echo

NEED_BACKEND=1
if [ "$TF_CHANGES" -eq 0 ] && [ "$NEED_CLUSTERING" -eq 0 ] && [ "$NEED_WORKFLOWS" -eq 0 ] && [ -z "$MISSING_KEYS" ]; then
  NEED_BACKEND=0
fi

if [ "$NEED_BACKEND" -eq 0 ] && [ "$NEED_UI" -eq 0 ] && [ "$NEED_ACCESS" -eq 0 ]; then
  echo "Nothing to upgrade."
  [ -n "$WORKFLOWS_PR" ] && echo "Still to do: merge the workflow pull request, otherwise workspace folders do not reach the bucket: $WORKFLOWS_PR"
  echo
  # The final check runs here too: a re-run after a failed final check must check again instead of
  # reporting success. Safe in a dry run: the deployed validator is the current one (no Terraform
  # change), so the dry-run requests write nothing.
  final_check || die "Nothing needed changing, but the installation fails the final check (see above). If only the gateway failed, it may still be spreading a new configuration: wait a few minutes and run upgrade.sh again."
  exit 0
fi

if [ "$APPLY" -ne 1 ]; then
  echo "Dry run: nothing was changed. Run again with --apply to make these changes."
  exit 0
fi

# A UI-only update has its own question (step 6 below); no need to ask twice.
if [ "$ASSUME_YES" -ne 1 ] && { [ "$NEED_BACKEND" -eq 1 ] || [ "$NEED_ACCESS" -eq 1 ]; }; then
  printf 'Make these changes in project %s? [y/N] ' "$PROJECT"
  answer=""
  read -r answer || true
  case "$answer" in y|Y|yes|YES) ;; *) echo "Aborted: nothing was changed."; exit 1 ;; esac
fi
echo

# ---------------------------------------------------------------------------------------------
# 4. Backups, before the first change.
# ---------------------------------------------------------------------------------------------
echo "Backups"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
BACKUP_DIR="$BACKUP_ROOT/$STAMP"
(umask 077; mkdir -p "$BACKUP_DIR")
chmod 700 "$BACKUP_ROOT" "$BACKUP_DIR"
for src in "$BACKEND/terraform.tfvars" "$BACKEND/terraform.tfstate" "$UI_DIR/terraform.tfvars" "$UI_DIR/terraform.tfstate"; do
  [ -f "$src" ] || continue
  dst="$BACKUP_DIR/$(basename "$(dirname "$src")")-$(basename "$src")"
  (umask 077; cp "$src" "$dst")
  chmod 600 "$dst"
done
okay "local copy of the tfvars files and Terraform states: backups/$STAMP/ (private)"

# The snapshot protects the log table, so it is made only when the table can be touched: by
# Terraform (the table is a target) or by the clustering update.
SNAPSHOT_REF=""
if [ "$TF_CHANGES" -gt 0 ] || [ "$NEED_CLUSTERING" -eq 1 ]; then
  SNAPSHOT_REF="$PROJECT:$DATASET.${TABLE}_backup_$(echo "$STAMP" | tr '-' '_')"
  bq --project_id="$PROJECT" cp --snapshot --no_clobber --expiration="$SNAPSHOT_TTL" "$TABLE_REF" "$SNAPSHOT_REF" > "$TMP/snap.log" 2>&1 \
    || { tail -5 "$TMP/snap.log" >&2; die "Cannot create the snapshot of the log table. Nothing in the cloud was changed (the local copy is in backups/$STAMP/)."; }
  okay "snapshot of the log table: $SNAPSHOT_REF (deleted automatically after 7 days)"
else
  okay "no table snapshot needed: neither Terraform nor the clustering changes the table"
fi
echo

restore_hint() {
  echo "Backups: backups/$STAMP/ (tfvars and Terraform states)$( [ -n "$SNAPSHOT_REF" ] && echo " and the snapshot $SNAPSHOT_REF")." >&2
  if [ -n "$SNAPSHOT_REF" ]; then
    echo "To restore the table from the snapshot into a new table:" >&2
    echo "  bq --project_id=$PROJECT cp --restore --no_clobber $SNAPSHOT_REF $PROJECT:$DATASET.${TABLE}_restored" >&2
  fi
  echo "Running upgrade.sh again continues where it stopped." >&2
}

# ---------------------------------------------------------------------------------------------
# 5. Changes.
# ---------------------------------------------------------------------------------------------
echo "Changes"
if [ "$TF_CHANGES" -gt 0 ]; then
  terraform -chdir="$BACKEND" apply -input=false -no-color "$PLAN" > "$TMP/apply.log" 2>&1 \
    || { tail -30 "$TMP/apply.log" >&2; echo >&2; restore_hint; die "terraform apply failed."; }
  okay "Terraform: $TF_CHANGES change(s) applied"
fi

if [ "$NEED_CLUSTERING" -eq 1 ]; then
  bq --project_id="$PROJECT" update --clustering_fields="$CLUSTERING" "$TABLE_REF" > "$TMP/cluster.log" 2>&1 \
    || { tail -5 "$TMP/cluster.log" >&2; restore_hint; die "Cannot update the table clustering."; }
  okay "table clustering: $CLUSTERING"
fi

if [ -n "$MISSING_KEYS" ]; then
  {
    echo ""
    echo "# Added by upgrade.sh on $STAMP (default value)."
    echo "# false = value / value_contains / regex errors log \"[hidden]\" instead of the received value"
    echo "LOG_ACTUAL_VALUES_FLAG = true"
  } >> "$TFVARS"
  okay "tfvars: added$MISSING_KEYS"
fi

PR_LINE=""
if [ "$NEED_WORKFLOWS" -eq 1 ]; then
  if "$ROOT/update-workflows.sh" --apply --yes > "$TMP/workflows-apply.txt" 2>&1; then
    PR_LINE="$(grep -E '^Pull request: ' "$TMP/workflows-apply.txt" | head -1 || true)"
    okay "schema workflows: ${PR_LINE:-pull request opened}"
  else
    sed -E 's/(gh[pousr]_|github_pat_)[A-Za-z0-9_]+/***/g' "$TMP/workflows-apply.txt" | tail -5 >&2
    restore_hint
    die "Cannot open the pull request with the workflows. The backend is already upgraded; run upgrade.sh again."
  fi
fi
echo

# ---------------------------------------------------------------------------------------------
# 6. Final check.
# ---------------------------------------------------------------------------------------------
if ! final_check; then
  restore_hint
  die "The upgrade finished with errors in the final check (see above). If only the gateway failed, it may still be spreading the new configuration: wait a few minutes and run upgrade.sh again before restoring anything."
fi
# ---------------------------------------------------------------------------------------------
# 7. access.json (created once) and the UI.
# ---------------------------------------------------------------------------------------------
ACCESS_FAILED=0
if [ "$NEED_ACCESS" -eq 1 ]; then
  echo "Access list"
  rc=0
  EV_ACCESS_BRANCH="$ACCESS_BRANCH" "$ROOT/ui-setup.sh" access-create "$ACCESS_MODE" "$ACCESS_TARGET" "$ADMIN" > "$TMP/access.log" 2>&1 || rc=$?
  sed -E 's/(gh[pousr]_|github_pat_)[A-Za-z0-9_]+/***/g; s/^/  /' "$TMP/access.log"
  case "$rc" in 0|3) ;; *) ACCESS_FAILED=1 ;; esac
  echo
fi

UI_DECLINED=0
if [ "$NEED_UI" -eq 1 ]; then
  echo "UI update"
  answer=y
  if [ "$ASSUME_YES" -ne 1 ]; then
    printf 'Apply the terraform_ui plan shown above (the UI gets a new revision)? [y/N] '
    answer=""
    read -r answer || true
  fi
  case "$answer" in
    y|Y|yes|YES)
      if [ -n "$UI_KEYS" ]; then
        { echo ""; echo "# Added by upgrade.sh on $STAMP."; cat "$TMP/ui-lines"; } >> "$UI_TFVARS"
        okay "terraform_ui/terraform.tfvars: added$UI_KEYS"
      fi
      if [ "$UI_CHANGES" -gt 0 ]; then
        terraform -chdir="$UI_DIR" apply -input=false -no-color "$UI_PLAN" > "$TMP/ui-apply.log" 2>&1 \
          || { tail -30 "$TMP/ui-apply.log" >&2; echo >&2; restore_hint; die "terraform apply failed in terraform_ui. The backend is already upgraded."; }
        okay "UI: $UI_CHANGES change(s) applied"
      fi ;;
    *) UI_DECLINED=1; echo "  skipped: the UI and terraform_ui/terraform.tfvars are unchanged" ;;
  esac
  echo
fi

rotate_backups
if [ "$ACCESS_FAILED" -eq 1 ]; then
  die "access.json could not be created (see above). Everything else is done; access control was not changed."
fi
echo "Upgrade done."
echo "Backups: backups/$STAMP/$( [ -n "$SNAPSHOT_REF" ] && echo " and snapshot $SNAPSHOT_REF (7 days)")."
[ -n "$PR_LINE" ] && echo "Merge the workflow pull request, otherwise workspace folders do not reach the bucket. $PR_LINE"
if [ "$UI_UPGRADE" -eq 1 ]; then
  [ "$UI_DECLINED" -eq 1 ] && echo "UI: not updated. Run ./upgrade.sh --apply again when you are ready."
  echo "UI image: upgrade.sh does not build it. To run the new UI code, build and push it (terraform -chdir=terraform_ui output streamlit_build_command)."
elif [ "$UI_FOUND" -eq 1 ]; then
  echo "UI: update it separately (UPGRADING.md): $UI_SKIPPED."
fi
exit 0
