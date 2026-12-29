#!/bin/bash
#
# Tests for upgrade.sh with fake terraform, gcloud, bq, curl, gh, git and update-workflows.sh:
# nothing here talks to Google Cloud or GitHub.
# Run: tests/upgrade.test.sh

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

mkdir -p "$T/bin" "$T/fix"

# --- fixtures -------------------------------------------------------------------------------
cat > "$T/fix/state.json" <<'EOF'
{"version": 4, "resources": [
  {"mode": "managed", "type": "google_bigquery_table", "name": "event_validator_data_table",
   "instances": [{"attributes": {"dataset_id": "event_data_dataset", "table_id": "event_data_table"}}]},
  {"mode": "managed", "type": "google_cloudfunctions2_function", "name": "function", "instances": [{}]},
  {"mode": "managed", "type": "google_storage_bucket", "name": "eventvalidatorfunction_bucket",
   "instances": [{"attributes": {"name": "fn-source-bucket"}}]},
  {"mode": "managed", "type": "google_service_account", "name": "function_sa",
   "instances": [{"attributes": {"email": "fn-sa@demo-project.iam.gserviceaccount.com"}}]}
]}
EOF
cat > "$T/fix/state-ui.json" <<'EOF'
{"version": 4, "resources": [{"mode": "managed", "type": "google_cloud_run_v2_service", "name": "ui", "instances": [{}]}]}
EOF
cat > "$T/fix/table.json" <<'EOF'
{"timePartitioning": {"type": "DAY", "field": "date_utc"}, "clustering": {"fields": ["event_name", "field"]},
 "schema": {"fields": [{"name": "event_name"}, {"name": "date_utc"}]}}
EOF
cat > "$T/fix/table-current.json" <<'EOF'
{"timePartitioning": {"type": "DAY", "field": "date_utc"}, "clustering": {"fields": ["workspace", "event_name", "field"]},
 "schema": {"fields": [{"name": "event_name"}, {"name": "date_utc"}, {"name": "workspace"}]}}
EOF
cat > "$T/fix/table-old.json" <<'EOF'
{"clustering": {"fields": ["event_name", "field"]}, "schema": {"fields": [{"name": "event_name"}]}}
EOF
plan() { # plan <name> <address:actions>...
  local name="$1"; shift
  printf '%s\n' "$@" | jq -R -s -c '{resource_changes: [split("\n")[] | select(. != "")
    | (rindex(":")) as $i | {address: .[:$i], change: {actions: (.[$i + 1:] | split(","))}}]}' > "$T/fix/plan-$name.json"
}
plan normal \
  "google_bigquery_table.event_validator_data_table:update" \
  "google_cloudfunctions2_function.function:update" \
  "archive_file.function_zip:update" \
  "google_storage_bucket_object.eventvalidatorfunction_object:create,delete" \
  "google_api_gateway_api_config.api_cfg:create,delete" \
  "google_api_gateway_gateway.api_gateway:update" \
  "google_service_account.function_sa:no-op" \
  "google_apikeys_key.gateway_key:no-op"
plan empty "google_cloudfunctions2_function.function:no-op"
plan table-replace "google_bigquery_table.event_validator_data_table:delete,create" "google_cloudfunctions2_function.function:update"
plan key-replace "google_apikeys_key.gateway_key:delete,create" "google_cloudfunctions2_function.function:update"
plan bucket-delete "google_storage_bucket.eventvalidator_schemas_bucket:delete"
plan seed-forget "google_storage_bucket_object.initial_schemas[\"add_to_cart.json\"]:forget" "google_cloudfunctions2_function.function:update"
plan seed-delete "google_storage_bucket_object.initial_schemas[\"add_to_cart.json\"]:delete"
plan fn-replace "google_cloudfunctions2_function.function:delete,create"
printf 'not json' > "$T/fix/plan-broken.json"
# Leftovers of an interrupted apply: the old gateway configuration and function archive are "deposed".
cat > "$T/fix/plan-deposed.json" <<'EOF'
{"resource_changes": [
  {"address": "google_api_gateway_api_config.api_cfg", "deposed": "a1b2c3d4", "change": {"actions": ["delete"]}},
  {"address": "google_storage_bucket_object.eventvalidatorfunction_object", "deposed": "e5f6a7b8", "change": {"actions": ["delete"]}}
]}
EOF
cat > "$T/fix/plan-deposed-table.json" <<'EOF'
{"resource_changes": [
  {"address": "google_bigquery_table.event_validator_data_table", "deposed": "a1b2c3d4", "change": {"actions": ["delete"]}}
]}
EOF
plan cfg-delete "google_api_gateway_api_config.api_cfg:delete"

# --- fakes ----------------------------------------------------------------------------------
# Every fake logs its arguments to $STUB_LOG ("<tool> <args>"); secrets must never show up there.
cat > "$T/bin/terraform" <<'EOF'
#!/bin/bash
echo "terraform $*" >> "$STUB_LOG"
args=("$@"); [ "${1#-chdir=}" != "$1" ] && args=("${@:2}")
case "${args[0]}" in
  version) echo "{\"terraform_version\":\"${STUB_TF_VERSION:-1.13.4}\"}" ;;
  init) [ -z "${STUB_INIT_FAIL:-}" ] || { echo "init broke" >&2; exit 1; } ;;
  plan)
    for a in "${args[@]}"; do case "$a" in -out=*) touch "${a#-out=}" ;; esac; done
    [ -z "${STUB_PLAN_FAIL:-}" ] || { echo "plan broke" >&2; exit 1; }
    exit "${STUB_PLAN_RC:-2}" ;;
  show) cat "$STUB_FIX/plan-${STUB_PLAN:-normal}.json" ;;
  apply) [ -z "${STUB_APPLY_FAIL:-}" ] || { echo "apply broke" >&2; exit 1; } ;;
  output)
    case "${args[2]}" in
      api_gateway_url) echo "gw.example.test" ;;
      api_key) echo "FAKE-API-KEY-999" ;;
    esac ;;
  *) echo "fake terraform: unexpected ${args[*]}" >&2; exit 1 ;;
esac
EOF
cat > "$T/bin/gcloud" <<'EOF'
#!/bin/bash
echo "gcloud $*" >> "$STUB_LOG"
case "$*" in
  "auth print-access-token") [ -z "${STUB_CLI_EXPIRED:-}" ] && echo "CLI-TOKEN-111" || { echo "Reauthentication failed" >&2; exit 1; } ;;
  "auth application-default print-access-token")
    if [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ]; then
      echo "KEYFILE $GOOGLE_APPLICATION_CREDENTIALS" >> "$STUB_LOG.keyfile"
      [ -f "$GOOGLE_APPLICATION_CREDENTIALS" ] && echo "SA-TOKEN-333" || exit 1
    else
      [ -z "${STUB_ADC_MISSING:-}" ] && echo "ADC-TOKEN-222" || exit 1
    fi ;;
  "projects describe "*) echo "${STUB_PROJECT_SEEN:-demo-project}" ;;
  "functions describe "*)
    [ -z "${STUB_FN_MISSING:-}" ] || exit 1
    n=$(( $(cat "$STUB_LOG.fn" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_LOG.fn"
    if [ "$n" -ge 2 ] && [ -n "${STUB_FN_AFTER:-}" ]; then echo "$STUB_FN_AFTER"; else echo "ACTIVE"; fi ;;
  *) echo "fake gcloud: unexpected $*" >&2; exit 1 ;;
esac
EOF
cat > "$T/bin/bq" <<'EOF'
#!/bin/bash
echo "bq $*" >> "$STUB_LOG"
case "$2" in
  show) [ -z "${STUB_BQ_FAIL:-}" ] || { echo "Access Denied" >&2; exit 1; }; cat "$STUB_FIX/${STUB_TABLE:-table}.json" ;;
  cp) [ -z "${STUB_SNAP_FAIL:-}" ] || { echo "snapshot broke" >&2; exit 1; } ;;
  update) ;;
  *) echo "fake bq: unexpected $*" >&2; exit 1 ;;
esac
EOF
# curl: the URL and headers arrive in a config on stdin (-K -); only the options are logged.
cat > "$T/bin/curl" <<'EOF'
#!/bin/bash
echo "curl $*" >> "$STUB_LOG"
cfg="$(cat)"; echo "$cfg" >> "$STUB_LOG.curlcfg"
url="$(printf '%s\n' "$cfg" | sed -n 's/^url = "\(.*\)"$/\1/p')"
out=""; fmt=""; data=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) fmt="$2"; shift 2 ;;
    --data-binary) data="${2#@}"; shift 2 ;;
    -X|-H|-K|--max-time) shift 2 ;;
    *) shift ;;
  esac
done
[ -n "$data" ] && echo "BODY $url $(cat "$data")" >> "$STUB_LOG.curlcfg"
body=""; code=200
case "$url" in
  https://run.googleapis.com/*)
    if [ -n "${STUB_RUN_FAIL:-}" ]; then code=403; body='{"error":{"code":403}}'
    elif [ -n "${STUB_RUN_UI:-}" ]; then body='{"items":[{"metadata":{"name":"event-validator-ui"}}]}'
    else body='{"items":[{"metadata":{"name":"something-else"}}]}'; fi ;;
  https://cloudresourcemanager.googleapis.com/*|https://bigquery.googleapis.com/*|https://iam.googleapis.com/*)
    if [ -n "${STUB_PERM_ERROR:-}" ]; then body='{"error":{"code":403,"message":"denied"}}'
    else body="$(jq -c --arg deny "${STUB_DENY:-}" '{permissions: [.permissions[] | select(. != $deny)]}' "$data")"; fi ;;
  https://storage.googleapis.com/*)
    asked="$(printf '%s' "${url#*\?}" | tr '&' '\n' | sed -n 's/^permissions=//p')"
    body="$(printf '%s\n' "$asked" | jq -R -s -c --arg deny "${STUB_DENY:-}" '{kind: "storage#testIamPermissionsResponse", permissions: [split("\n")[] | select(. != "" and . != $deny)]}')" ;;
  https://gw.example.test/*)
    path="${url#https://gw.example.test/}"; path="${path%%\?*}"
    case "$path" in
      eventsValidator) ws=default ;;
      eventsValidator/*) ws="${STUB_GW_WS:-${path#eventsValidator/}}" ;;
    esac
    n=$(( $(cat "$STUB_LOG.gw" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_LOG.gw"
    if [ "$n" -le "${STUB_GW_FAIL_TIMES:-0}" ]; then body='{"code":404,"message":"The current request is not defined by this API."}'
    elif [ -n "${STUB_GW_OLD:-}" ]; then body='{"status":"schema_not_found"}'; else body="{\"status\":\"schema_not_found\",\"dry_run\":true,\"workspace\":\"$ws\",\"wouldLog\":0}"; fi ;;
  *) echo "fake curl: unexpected $url" >&2; exit 7 ;;
esac
if [ -n "$out" ]; then printf '%s' "$body" > "$out"; else printf '%s' "$body"; fi
[ -n "$fmt" ] && printf '%s' "$code"
exit 0
EOF
cat > "$T/bin/gh" <<'EOF'
#!/bin/bash
echo "gh $*" >> "$STUB_LOG"
echo "GHTOKEN ${GH_TOKEN:-}" >> "$STUB_LOG.token"
if [ "$*" = "api repos/team-a/event-schemas/pulls?state=open&per_page=100" ]; then
  [ -z "${STUB_PULLS_FAIL:-}" ] || { echo "gh: Forbidden (HTTP 403)" >&2; exit 1; }
  if [ -n "${STUB_OPEN_PR:-}" ]; then
    printf '[{"head":{"ref":"feature/x"},"html_url":"https://example.test/pr/3"},{"head":{"ref":"chore/update-workflows-20261229-101500"},"html_url":"%s"}]' "$STUB_OPEN_PR"
  else
    echo '[{"head":{"ref":"feature/x"},"html_url":"https://example.test/pr/3"}]'
  fi
  exit 0
fi
if [ "$*" = "api -i user" ]; then
  printf 'HTTP/2.0 200 OK\r\n'
  [ -n "${STUB_GH_EXPIRY:-}" ] && printf 'Github-Authentication-Token-Expiration: %s\r\n' "$STUB_GH_EXPIRY"
  printf '\r\n{"login":"someone"}\n'
  exit 0
fi
echo "fake gh: unexpected $*" >&2; exit 1
EOF
cat > "$T/bin/git" <<'EOF'
#!/bin/bash
echo "git $*" >> "$STUB_LOG"
[ "$1" = "-C" ] && shift 2
case "$*" in
  "rev-parse --is-inside-work-tree") [ -z "${STUB_NOT_GIT:-}" ] && echo true || exit 128 ;;
  "status --porcelain") [ -n "${STUB_DIRTY:-}" ] && echo " M validator_src/index.js"; exit 0 ;;
  "describe --exact-match --tags HEAD") [ -n "${STUB_TAG:-}" ] && echo "$STUB_TAG" || exit 128 ;;
  "rev-parse --abbrev-ref HEAD") echo "${STUB_BRANCH:-main}" ;;
  "rev-parse --short HEAD") echo "abc1234" ;;
  *) echo "fake git: unexpected $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$T/bin/"*

# A fresh copy of the installation directory for every case.
reset() {
  rm -rf "$T/root" "$T/log" "$T/log."*
  mkdir -p "$T/root/terraform_backend" "$T/root/terraform_ui"
  cp "$REPO/upgrade.sh" "$T/root/upgrade.sh"
  cat > "$T/root/terraform_backend/terraform.tfvars" <<'EOF'
project_id          = "demo-project"
location            = "europe-west1"
region              = "europe-west1"
deletion_protection = false
github_token        = "ghp_FAKEGITHUBTOKEN1234567890"
schema_repo_owner   = "team-a"
schema_repo_name    = "event-schemas"
EOF
  cp "$T/fix/state.json" "$T/root/terraform_backend/terraform.tfstate"
  cat > "$T/root/update-workflows.sh" <<'EOF'
#!/bin/bash
echo "update-workflows $*" >> "$STUB_LOG"
[ -z "${STUB_WF_FAIL:-}" ] || { echo "Error: Cannot read team-a/event-schemas: Bad credentials ghp_LEAKEDTOKEN123"; exit 1; }
echo "Repository: team-a/event-schemas (default branch: main)"
if [ "$*" = "--apply --yes" ]; then echo "Pull request: https://example.test/pr/9"; exit 0; fi
if [ -n "${STUB_WF_CURRENT:-}" ]; then echo "Nothing to update."; else echo "  sync-to-gcs.yml        differs"; echo "Would open a pull request updating: sync-to-gcs.yml"; fi
EOF
  chmod +x "$T/root/update-workflows.sh"
  unset STUB_TF_VERSION STUB_INIT_FAIL STUB_PLAN_FAIL STUB_PLAN_RC STUB_PLAN STUB_APPLY_FAIL STUB_CLI_EXPIRED \
        STUB_ADC_MISSING STUB_PROJECT_SEEN STUB_FN_MISSING STUB_FN_AFTER STUB_BQ_FAIL STUB_TABLE STUB_SNAP_FAIL \
        STUB_RUN_FAIL STUB_RUN_UI STUB_PERM_ERROR STUB_DENY STUB_GW_WS STUB_GW_OLD STUB_GH_EXPIRY STUB_NOT_GIT \
        STUB_DIRTY STUB_TAG STUB_BRANCH STUB_WF_FAIL STUB_WF_CURRENT STUB_GW_FAIL_TIMES STUB_OPEN_PR STUB_PULLS_FAIL STDIN
}

# run <args...>: output in $OUT, exit code in $RC, calls in $T/log.
run() {
  # STUB_* settings given as `STUB_X=1 run ...` reach the fakes through the environment.
  OUT="$(env -u GH_TOKEN -u GITHUB_TOKEN -u GOOGLE_APPLICATION_CREDENTIALS PATH="$T/bin:$PATH" STUB_LOG="$T/log" STUB_FIX="$T/fix" \
    EV_GATEWAY_WAIT="${EV_GATEWAY_WAIT:-3}" EV_GATEWAY_INTERVAL=1 \
    "$T/root/upgrade.sh" "$@" < "${STDIN:-/dev/null}" 2>&1)"
  RC=$?
  touch "$T/log"
}
called()   { grep -c -E "$1" "$T/log"; }
line_of()  { grep -n -E "$1" "$T/log" | head -1 | cut -d: -f1; }
tfvars()   { cat "$T/root/terraform_backend/terraform.tfvars"; }
backups()  { ls -1 "$T/root/backups" 2>/dev/null | grep -c . ; }
mode()     { stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1"; }
no_change() { [ "$(called '^terraform .* apply')" -eq 0 ] && [ "$(called '^bq .* cp ')" -eq 0 ] \
  && [ "$(called '^bq .* update ')" -eq 0 ] && [ "$(called '^update-workflows --apply')" -eq 0 ] \
  && [ ! -d "$T/root/backups" ] && ! tfvars | grep -q LOG_ACTUAL_VALUES_FLAG; }

echo "dry run (default): checks, plan, summary; changes nothing"
reset; run
check "exit 0" '[ $RC -eq 0 ]'
check "says it is a dry run" 'echo "$OUT" | grep -q "Dry run: nothing was changed"'
check "lists the planned changes" 'echo "$OUT" | grep -q "update  *google_bigquery_table.event_validator_data_table"'
check "no apply, snapshot, clustering, PR, backups or tfvars change" 'no_change'
check "plan uses exactly the three targets" '[ "$(grep "^terraform .* plan" "$T/log" | grep -o -- "-target=[^ ]*" | sort | tr "\n" " ")" = "-target=google_api_gateway_gateway.api_gateway -target=google_bigquery_table.event_validator_data_table -target=google_cloudfunctions2_function.function " ]'
check "the plan is saved to a file" 'grep "^terraform .* plan" "$T/log" | grep -q -- "-out="'
check "--dry-run is the same" 'reset; run --dry-run; [ $RC -eq 0 ] && no_change'

echo "apply: backups first, then the saved plan, clustering, tfvars, PR, final check"
reset; mkdir -p "$T/root/terraform_ui"; cp "$T/fix/state-ui.json" "$T/root/terraform_ui/terraform.tfstate"
run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "says done" 'echo "$OUT" | grep -q "Upgrade done"'
check "snapshot with 7-day expiry and no_clobber" 'grep "^bq .* cp " "$T/log" | grep -q -- "--snapshot --no_clobber --expiration=604800 demo-project:event_data_dataset.event_data_table demo-project:event_data_dataset.event_data_table_backup_"'
check "snapshot before apply" '[ "$(line_of "^bq .* cp ")" -lt "$(line_of "^terraform .* apply")" ]'
check "apply uses the saved plan, no -target and no auto-approve needed" 'grep "^terraform .* apply" "$T/log" | grep -q "upgrade.tfplan" && ! grep "^terraform .* apply" "$T/log" | grep -q -- "-target"'
check "never a full apply without a plan file" '! grep "^terraform .* apply" "$T/log" | grep -v -q "upgrade.tfplan"'
check "clustering after apply" '[ "$(line_of "^bq .* update --clustering_fields=workspace,event_name,field demo-project:event_data_dataset.event_data_table")" -gt "$(line_of "^terraform .* apply")" ]'
check "workflow PR opened" '[ "$(called "^update-workflows --apply --yes")" -eq 1 ] && echo "$OUT" | grep -q "https://example.test/pr/9"'
check "tfvars gets the missing key" 'tfvars | grep -q "^LOG_ACTUAL_VALUES_FLAG = true"'
check "existing tfvars entries are unchanged" 'tfvars | grep -q "^deletion_protection = false"'
check "local backup with tfvars and states of both modules" '[ "$(ls "$T/root/backups/"*/ | sort | tr "\n" " ")" = "terraform_backend-terraform.tfstate terraform_backend-terraform.tfvars terraform_ui-terraform.tfstate " ]'
check "backup files are 600, directories 700" 'for f in "$T/root/backups/"*/*; do [ "$(mode "$f")" = 600 ] || exit 1; done; [ "$(mode "$T/root/backups")" = 700 ] && [ "$(mode "$(ls -d "$T/root/backups/"*/)")" = 700 ]'
check "the backup holds the tfvars before the change" '! grep -q LOG_ACTUAL_VALUES_FLAG "$T/root/backups/"*/terraform_backend-terraform.tfvars'
check "final check on both gateway paths" 'echo "$OUT" | grep -q "answer on /eventsValidator (workspace default)" && echo "$OUT" | grep -q "answer on /eventsValidator/upgrade-check (workspace upgrade-check)"'
check "UI found and left for a separate step" 'echo "$OUT" | grep -q "UI: found" && echo "$OUT" | grep -q "UI: update it separately"'

echo "secrets never reach the output or any command line"
for secret in CLI-TOKEN-111 ADC-TOKEN-222 FAKE-API-KEY-999 ghp_FAKEGITHUBTOKEN1234567890; do
  check "$secret not printed" '! echo "$OUT" | grep -q "$secret"'
  check "$secret not in any argument" '! grep -q "$secret" "$T/log"'
done
check "the API key travels in the curl config" 'grep -q "key=FAKE-API-KEY-999" "$T/log.curlcfg"'
check "the GitHub token reaches gh through the environment" 'grep -q "GHTOKEN ghp_FAKEGITHUBTOKEN1234567890" "$T/log.token"'

echo "the plan guard stops before any change"
for case in table-replace key-replace bucket-delete seed-delete fn-replace; do
  reset; STUB_PLAN=$case run --apply --yes
  check "$case: fails" '[ $RC -eq 1 ]'
  check "$case: names the change" 'echo "$OUT" | grep -q "NOT ALLOWED"'
  check "$case: nothing changed" 'no_change'
done
reset; STUB_PLAN=seed-forget run
check "forgetting the old sample-schema resources is allowed" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "NOT ALLOWED"'
reset; STUB_PLAN=broken run --apply --yes
check "an unreadable plan stops with a message" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot read the saved plan" && no_change'
reset; STUB_PLAN_FAIL=1 run --apply --yes
check "a failing plan stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform plan failed" && no_change'
reset; STUB_INIT_FAIL=1 run --apply --yes
check "a failing init stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform init failed" && no_change'

echo "checks that stop before the plan"
reset; STUB_CLI_EXPIRED=1 run
check "expired gcloud session" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "gcloud auth login" && [ "$(called "^terraform .* plan")" -eq 0 ]'
reset; STUB_ADC_MISSING=1 run
check "missing application default credentials" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "application-default login"'
reset; STUB_PROJECT_SEEN=other run
check "project not reachable" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "cannot be read"'
reset; STUB_TF_VERSION=1.6.6 run
check "Terraform older than 1.7" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "too old"'
reset; rm "$T/root/terraform_backend/terraform.tfvars"; run
check "no tfvars" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "not found"'
reset; rm "$T/root/terraform_backend/terraform.tfstate"; run
check "no Terraform state" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "No Terraform state" && [ "$(called "^terraform .* plan")" -eq 0 ]'
reset; STUB_TABLE=table-old run --apply --yes
check "table without partitioning: too old, explains, no plan" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "not partitioned on date_utc" && [ "$(called "^terraform .* plan")" -eq 0 ] && no_change'
reset; STUB_BQ_FAIL=1 run
check "table cannot be read" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot read the log table"'
reset; STUB_FN_MISSING=1 run
check "function cannot be read" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "cannot be read in europe-west1"'
reset; STUB_DENY=bigquery.tables.createSnapshot run
check "missing permission is named, no plan" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "gcloud account: bigquery.tables.createSnapshot" && [ "$(called "^terraform .* plan")" -eq 0 ]'
reset; STUB_DENY=cloudfunctions.functions.update run
check "missing Terraform permission is named" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Terraform (Application Default Credentials): cloudfunctions.functions.update"'
reset; STUB_DENY=storage.objects.create run
check "missing bucket permission is named" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Terraform (Application Default Credentials): storage.objects.create"'
reset; run
check "table permissions are tested on the table, not the project" 'grep -q "url = \"https://bigquery.googleapis.com/bigquery/v2/projects/demo-project/datasets/event_data_dataset/tables/event_data_table:testIamPermissions\"" "$T/log.curlcfg"'
check "bucket permissions are tested on the function source bucket" 'grep -q "url = \"https://storage.googleapis.com/storage/v1/b/fn-source-bucket/iam/testPermissions?permissions=storage.objects.create&permissions=storage.objects.delete\"" "$T/log.curlcfg"'
check "the project test is made" 'grep -q "^BODY https://cloudresourcemanager.googleapis.com/v1/projects/demo-project:testIamPermissions .*cloudfunctions.functions.update" "$T/log.curlcfg"'
check "no BigQuery table or Storage permission is tested on the project" '! grep "^BODY https://cloudresourcemanager" "$T/log.curlcfg" | grep -q -E "bigquery.tables|storage.objects"'
reset; STUB_PERM_ERROR=1 run
check "permission check that fails is not read as 'no permissions missing'" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot check the permissions"'

echo "UI detection from facts"
reset; run
check "no UI state, no service: backend only" 'echo "$OUT" | grep -q "UI: none"'
check "the service list uses the all-regions endpoint" 'grep -q "url = \"https://run.googleapis.com/apis/serving.knative.dev/v1/namespaces/demo-project/services\"" "$T/log.curlcfg"'
reset; STUB_RUN_UI=1 run
check "service without state: warns, cannot upgrade it from here" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "no Terraform state in terraform_ui"'
reset; STUB_RUN_FAIL=1 run
check "service list fails: stops instead of guessing" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot check whether a UI exists"'

echo "GitHub mode"
reset; STUB_GH_EXPIRY="$(date -u -v+10d '+%Y-%m-%d 10:00:00 UTC' 2>/dev/null || date -u -d '+10 days' '+%Y-%m-%d 10:00:00 UTC')" run
check "token expiring in 10 days: warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "GitHub token expires on"'
reset; STUB_GH_EXPIRY="2020-01-01 10:00:00 UTC" run
check "expired token stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "expired on 2020-01-01"'
reset; STUB_GH_EXPIRY="2099-01-01 10:00:00 UTC" run
check "token valid for long: ok" 'echo "$OUT" | grep -q "GitHub token valid until 2099-01-01"'
reset; STUB_WF_FAIL=1 run
check "repository cannot be read: stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "cannot be read with the GitHub token"'
check "a token in its message is masked" '! echo "$OUT" | grep -q "ghp_LEAKEDTOKEN123" && echo "$OUT" | grep -q "\*\*\*"'
reset; sed -i.bak '/schema_repo_name/d' "$T/root/terraform_backend/terraform.tfvars"; run --apply --yes
check "GCS mode: no gh, no workflow step" '[ $RC -eq 0 ] && [ "$(called "^(gh|update-workflows) ")" -eq 0 ] && echo "$OUT" | grep -q "not used (GCS mode)"'

echo "re-run: nothing left to do"
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 run --apply --yes
check "says nothing to upgrade" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Nothing to upgrade"'
check "no backups and no snapshot" '[ ! -d "$T/root/backups" ] && [ "$(called "^bq .* cp ")" -eq 0 ]'

echo "only the tfvars key is missing: local copy, no table snapshot"
reset; STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "no snapshot" '[ "$(called "^bq .* cp ")" -eq 0 ] && echo "$OUT" | grep -q "no table snapshot needed"'
check "local copy made, key added" '[ "$(backups)" -eq 1 ] && tfvars | grep -q "^LOG_ACTUAL_VALUES_FLAG = true"'
check "no apply" '[ "$(called "^terraform .* apply")" -eq 0 ]'
echo "only the workflows differ: PR fails, no restore command for a snapshot that does not exist"
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
cat > "$T/root/update-workflows.sh" <<'EOF'
#!/bin/bash
echo "update-workflows $*" >> "$STUB_LOG"
echo "Repository: team-a/event-schemas (default branch: main)"
[ "$*" = "--apply --yes" ] && { echo "Error: Cannot open the pull request"; exit 1; }
echo "  sync-to-gcs.yml        differs"
EOF
chmod +x "$T/root/update-workflows.sh"
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current run --apply --yes
check "fails, no snapshot, no restore command" '[ $RC -eq 1 ] && [ "$(called "^bq .* cp ")" -eq 0 ] && ! echo "$OUT" | grep -q "cp --restore"'

echo "confirmation"
reset; run --apply
check "no terminal: aborts, nothing changed" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Aborted" && no_change'
reset; printf 'n\n' > "$T/answer"; STDIN="$T/answer" run --apply
check "answer n: aborts" '[ $RC -eq 1 ] && no_change'
reset; printf 'y\n' > "$T/answer"; STDIN="$T/answer" run --apply
check "answer y: applies" '[ $RC -eq 0 ] && [ "$(called "^terraform .* apply")" -eq 1 ]'

echo "backup rotation keeps the 3 newest"
reset; for d in 20200101-000000 20200102-000000 20200103-000000 20200104-000000 notes; do mkdir -p "$T/root/backups/$d"; done
run --apply --yes
check "3 dated copies left, the new one among them" '[ "$(ls -1 "$T/root/backups" | grep -c -E "^[0-9]{8}-[0-9]{6}$")" -eq 3 ] && [ ! -d "$T/root/backups/20200102-000000" ] && [ -d "$T/root/backups/20200104-000000" ]'
check "other entries are left alone" '[ -d "$T/root/backups/notes" ]'

echo "failures after the backups explain how to restore"
reset; STUB_SNAP_FAIL=1 run --apply --yes
check "snapshot fails: stops before Terraform" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot create the snapshot" && [ "$(called "^terraform .* apply")" -eq 0 ]'
reset; STUB_APPLY_FAIL=1 run --apply --yes
check "apply fails: restore command with the snapshot name" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "bq --project_id=demo-project cp --restore --no_clobber demo-project:event_data_dataset.event_data_table_backup_"'
check "apply fails: no clustering, no PR" '[ "$(called "^bq .* update ")" -eq 0 ] && [ "$(called "^update-workflows --apply")" -eq 0 ]'
reset; STUB_GW_WS=default run --apply --yes
check "workspace path served as default: final check fails" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "no answer from the upgraded validator on /eventsValidator/upgrade-check"'
reset; STUB_GW_OLD=1 run --apply --yes
check "validator without dry run: final check fails" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "finished with errors"'
reset; STUB_FN_AFTER=FAILED run --apply --yes
check "function not ACTIVE after apply: final check fails" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "function state is FAILED"'

echo "checkout warnings"
reset; STUB_DIRTY=1 run
check "uncommitted changes: warning, goes on" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "uncommitted changes"'
reset; STUB_BRANCH=feat/x run
check "working branch: warning" 'echo "$OUT" | grep -q "neither a release tag nor main"'
reset; STUB_BRANCH=feat/x STUB_TAG=v2.0.0 run
check "release tag: ok" 'echo "$OUT" | grep -q "code version: tag v2.0.0" && ! echo "$OUT" | grep -q "neither a release"'
reset; STUB_NOT_GIT=1 run
check "not a git checkout: warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "not a git checkout"'

echo "review 1: a workflow pull request that waits for its merge is not opened again"
reset; STUB_OPEN_PR=https://example.test/pr/7 run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "no second pull request" '[ "$(called "^update-workflows --apply")" -eq 0 ]'
check "the waiting one is reported" 'echo "$OUT" | grep -q "update waiting for its merge: https://example.test/pr/7"'
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_OPEN_PR=https://example.test/pr/7 STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current run --apply --yes
check "only the waiting PR left: nothing to upgrade, reminder to merge" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Nothing to upgrade" && echo "$OUT" | grep -q "Still to do: merge the workflow pull request.*pr/7"'
reset; STUB_PULLS_FAIL=1 run
check "open pull requests cannot be listed: stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot list the open pull requests"'
reset; STUB_WF_CURRENT=1 run
check "workflows up to date: open pull requests are not even listed" '! grep -q "pulls?state=open" "$T/log"'

echo "review 2: re-runs never remove the copy taken before the first change"
reset; for d in 20200101-000000 20200102-000000 20200103-000000 20200104-000000; do mkdir -p "$T/root/backups/$d"; done
STUB_APPLY_FAIL=1 run --apply --yes
check "a failed run removes no copy" '[ "$(ls -1 "$T/root/backups" | grep -c -E "^[0-9]{8}-[0-9]{6}$")" -eq 5 ]'
reset; for i in 1 2 3 4; do mkdir -p "$T/root/backups/$(date -u -v-${i}d +%Y%m%d-%H%M%S 2>/dev/null || date -u -d "$i days ago" +%Y%m%d-%H%M%S)"; done
run --apply --yes
check "recent copies stay even beyond 3 (all 5 kept)" '[ $RC -eq 0 ] && [ "$(ls -1 "$T/root/backups" | grep -c -E "^[0-9]{8}-[0-9]{6}$")" -eq 5 ]'
ago() { date -u -v-"$1"d +%Y%m%d-%H%M%S 2>/dev/null || date -u -d "$1 days ago" +%Y%m%d-%H%M%S; }
D1="$(ago 1)"; D2="$(ago 2)"; D3="$(ago 3)"; D10="$(ago 10)"
reset; for d in "$D1" "$D2" "$D3" "$D10"; do mkdir -p "$T/root/backups/$d"; done
run --apply --yes
check "beyond the 3 newest, a copy older than 7 days goes, newer ones stay" '[ $RC -eq 0 ] && [ ! -d "$T/root/backups/$D10" ] && [ -d "$T/root/backups/$D3" ] && [ "$(ls -1 "$T/root/backups" | grep -c -E "^[0-9]{8}-[0-9]{6}$")" -eq 4 ]'

echo "review 3: Terraform's key file (credentials_file) is used for its checks"
reset; printf '{"type":"service_account"}\n' > "$T/root/terraform_backend/sa-key.json"
printf 'credentials_file    = "sa-key.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_ADC_MISSING=1 run
check "no Application Default Credentials needed" '[ $RC -eq 0 ]'
check "the key file is found relative to terraform_backend/" 'grep -q "KEYFILE $T/root/terraform_backend/sa-key.json" "$T/log.keyfile"'
check "Terraform permissions are tested with the key file token" 'grep -B1 "url = \"https://iam.googleapis.com/" "$T/log.curlcfg" | grep -q "Bearer SA-TOKEN-333"'
check "the gcloud account keeps its own token" 'grep -B1 "url = \"https://bigquery.googleapis.com/" "$T/log.curlcfg" | grep -q "Bearer CLI-TOKEN-111"'
check "the key file token is never printed or passed as an argument" '! echo "$OUT" | grep -q SA-TOKEN-333 && ! grep -q SA-TOKEN-333 "$T/log"'
reset; printf '{"type":"service_account"}\n' > "$T/root/terraform_backend/sa-key.json"
printf 'credentials_file    = "sa-key.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_DENY=cloudfunctions.functions.update run
check "missing permission is named for the key file" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Terraform (key file sa-key.json): cloudfunctions.functions.update"'
reset; printf 'credentials_file    = "missing.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
run
check "key file that does not exist: stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "credentials_file in .* is missing.json, but there is no such file"'
reset; printf '# credentials_file = "sa-key.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
run
check "a commented-out credentials_file is ignored (ADC)" '[ $RC -eq 0 ] && [ ! -s "$T/log.keyfile" ]'

echo "review 4: leftovers of an interrupted apply do not block the re-run"
reset; STUB_PLAN=deposed run
check "deleting the deposed gateway configuration and archive is allowed" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "NOT ALLOWED" && echo "$OUT" | grep -q "left over from an earlier run"'
reset; STUB_PLAN=deposed-table run --apply --yes
check "a deposed table is still blocked" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "NOT ALLOWED" && no_change'
reset; STUB_PLAN=cfg-delete run --apply --yes
check "deleting the live gateway configuration is still blocked" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "NOT ALLOWED" && no_change'
reset; run
check "deleting old gateway configurations is a checked permission" 'grep "^BODY https://cloudresourcemanager" "$T/log.curlcfg" | grep -q "apigateway.apiconfigs.delete"'

echo "review 5: a re-run with nothing to change still runs the final check"
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_FN_AFTER=FAILED run --apply --yes
check "function still broken: fails instead of 'nothing to upgrade' success" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "fails the final check"'
check "and changes nothing" '[ "$(called "^terraform .* apply")" -eq 0 ] && [ "$(called "^bq .* (cp|update) ")" -eq 0 ] && [ ! -d "$T/root/backups" ]'
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 run
check "healthy and nothing to change: final check passes, exit 0" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "gateway and validator answer on /eventsValidator/upgrade-check"'

echo "review 6: 'act as' is tested on the function's service account"
reset; run
check "the test goes to the service account" 'grep -q "url = \"https://iam.googleapis.com/v1/projects/demo-project/serviceAccounts/fn-sa@demo-project.iam.gserviceaccount.com:testIamPermissions\"" "$T/log.curlcfg"'
check "not to the project" '! grep "^BODY https://cloudresourcemanager" "$T/log.curlcfg" | grep -q "iam.serviceAccounts.actAs"'
reset; STUB_DENY=iam.serviceAccounts.actAs run
check "missing there: named" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Application Default Credentials): iam.serviceAccounts.actAs"'

echo "review 7: the final check waits for a new gateway configuration"
reset; STUB_GW_FAIL_TIMES=2 run --apply --yes
check "gateway answers after a while: success" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Upgrade done"'
check "says it is waiting" 'echo "$OUT" | grep -q "waiting for the gateway"'
reset; STUB_GW_FAIL_TIMES=100 EV_GATEWAY_WAIT=2 run --apply --yes
check "never answers: fails after the wait, says it may still be spreading" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "may still be spreading the new configuration"'

echo "bad input"
reset; run --nonsense
check "unknown option fails with 2, nothing called" '[ $RC -eq 2 ] && [ ! -s "$T/log" ]'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
