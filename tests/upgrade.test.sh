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
  {"mode": "managed", "type": "google_apikeys_key", "name": "gateway_key", "instances": [{"attributes": {"display_name": "gateway-key-0a1b2c3d"}}]},
  {"mode": "managed", "type": "google_storage_bucket", "name": "eventvalidatorfunction_bucket",
   "instances": [{"attributes": {"name": "fn-source-bucket"}}]},
  {"mode": "managed", "type": "google_storage_bucket", "name": "eventvalidator_schemas_bucket",
   "instances": [{"attributes": {"name": "demo-bucket"}}]},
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
  "google_storage_bucket.eventvalidator_schemas_bucket:update" \
  "google_service_account.function_sa:no-op" \
  "google_apikeys_key.gateway_key:no-op"
plan empty "google_cloudfunctions2_function.function:no-op"
plan table-replace "google_bigquery_table.event_validator_data_table:delete,create" "google_cloudfunctions2_function.function:update"
plan key-replace "google_apikeys_key.gateway_key:delete,create" "google_cloudfunctions2_function.function:update"
plan bucket-delete "google_storage_bucket.eventvalidator_schemas_bucket:delete"
plan bucket-replace "google_storage_bucket.eventvalidator_schemas_bucket:delete,create"
plan versioning "google_storage_bucket.eventvalidator_schemas_bucket:update"
plan seed-forget "google_storage_bucket_object.initial_schemas[\"add_to_cart.json\"]:forget" "google_cloudfunctions2_function.function:update"
plan seed-delete "google_storage_bucket_object.initial_schemas[\"add_to_cart.json\"]:delete"
plan fn-replace "google_cloudfunctions2_function.function:delete,create"
printf 'not json' > "$T/fix/plan-broken.json"
cat > "$T/fix/plan-versioning-detail.json" <<'EOF'
{"resource_changes": [{"address": "google_storage_bucket.eventvalidator_schemas_bucket", "change": {"actions": ["update"],
  "before": {"name": "demo-bucket", "versioning": [], "lifecycle_rule": [], "updated": "2026-12-01"},
  "after": {"name": "demo-bucket", "versioning": [{"enabled": true}], "lifecycle_rule": [{"action": [{"type": "Delete"}]}], "updated": null},
  "after_unknown": {"updated": true}}}]}
EOF
cat > "$T/fix/plan-bucket-labels.json" <<'EOF'
{"resource_changes": [{"address": "google_storage_bucket.eventvalidator_schemas_bucket", "change": {"actions": ["update"],
  "before": {"name": "demo-bucket", "versioning": [], "labels": {"team": "a"}, "cors": []},
  "after": {"name": "demo-bucket", "versioning": [{"enabled": true}], "labels": {}, "cors": []}}}]}
EOF
# Leftovers of an interrupted apply: the old gateway configuration and function archive are "deposed".
# prior_state: the current copies (cfg-new, cf-new.zip) and the gateway.
PRIOR='"prior_state": {"values": {"root_module": {"resources": [
  {"address": "google_api_gateway_gateway.api_gateway", "values": {"id": "projects/demo-project/locations/europe-west1/gateways/demo-gw"}},
  {"address": "google_api_gateway_api_config.api_cfg", "values": {"api_config_id": "cfg-new"}},
  {"address": "google_api_gateway_api_config.api_cfg", "deposed_key": "a1b2c3d4", "values": {"api_config_id": "cfg-old"}},
  {"address": "google_storage_bucket_object.eventvalidatorfunction_object", "values": {"name": "cf-new.zip"}}]}}}'
cat > "$T/fix/plan-deposed.json" <<EOF
{$PRIOR, "resource_changes": [
  {"address": "google_api_gateway_api_config.api_cfg", "deposed": "a1b2c3d4", "change": {"actions": ["delete"], "before": {"api_config_id": "cfg-old"}}},
  {"address": "google_storage_bucket_object.eventvalidatorfunction_object", "deposed": "e5f6a7b8", "change": {"actions": ["delete"], "before": {"name": "cf-old.zip"}}}
]}
EOF
# An old archive with the current file name, and a deposed copy of another resource: both block.
cat > "$T/fix/plan-deposed-samename.json" <<EOF
{$PRIOR, "resource_changes": [
  {"address": "google_storage_bucket_object.eventvalidatorfunction_object", "deposed": "e5f6a7b8", "change": {"actions": ["delete"], "before": {"name": "cf-new.zip"}}}
]}
EOF
cat > "$T/fix/plan-deposed-function.json" <<EOF
{$PRIOR, "resource_changes": [
  {"address": "google_api_gateway_api_config.api_cfg", "deposed": "a1b2c3d4", "change": {"actions": ["delete"], "before": {"api_config_id": "cfg-old"}}},
  {"address": "google_cloudfunctions2_function.function", "deposed": "99aa88bb", "change": {"actions": ["delete"]}}
]}
EOF
cat > "$T/fix/plan-deposed-table.json" <<'EOF'
{"resource_changes": [
  {"address": "google_bigquery_table.event_validator_data_table", "deposed": "a1b2c3d4", "change": {"actions": ["delete"]}}
]}
EOF
plan cfg-delete "google_api_gateway_api_config.api_cfg:delete"
# The plan for the old copies when it also wants to change something else.
cat > "$T/fix/plan-deposed-other.json" <<'EOF'
{"resource_changes": [
  {"address": "google_api_gateway_api_config.api_cfg", "deposed": "a1b2c3d4", "change": {"actions": ["delete"]}},
  {"address": "google_api_gateway_api_config.api_cfg", "change": {"actions": ["create", "delete"]}}
]}
EOF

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
    for a in "${args[@]}"; do case "$a" in -out=*) touch "${a#-out=}" ;; -var-file=*) cp "${a#-var-file=}" "$STUB_LOG.varfile" ;; esac; done
    [ -z "${STUB_PLAN_FAIL:-}" ] || { echo "plan broke" >&2; exit 1; }
    case "$1" in *terraform_ui) [ -z "${STUB_UI_PLAN_FAIL:-}" ] || { echo "ui plan broke" >&2; exit 1; } ;; esac
    exit "${STUB_PLAN_RC:-2}" ;;
  show) case "${args[2]}" in
      */ui.tfplan) env | grep '^TF_VAR_' | sort > "$STUB_LOG.tfvar"; cat "$STUB_FIX/plan-${STUB_UI_PLAN:-ui}.json" ;;
      # The plan for the old copies: STUB_CLEANUP_PLAN before the changes, STUB_CLEANUP_AFTER after them.
      */cleanup.tfplan) if [ -e "$STUB_LOG.cleanup-seen" ]; then cat "$STUB_FIX/plan-${STUB_CLEANUP_AFTER:-${STUB_CLEANUP_PLAN:-empty}}.json"
                        else touch "$STUB_LOG.cleanup-seen"; cat "$STUB_FIX/plan-${STUB_CLEANUP_PLAN:-empty}.json"; fi ;;
      *) cat "$STUB_FIX/plan-${STUB_PLAN:-normal}.json" ;;
    esac ;;
  apply) case "$*" in
      *ui.tfplan) [ -z "${STUB_UI_APPLY_FAIL:-}" ] || { echo "ui apply broke" >&2; exit 1; } ;;
      *cleanup.tfplan) [ -z "${STUB_CLEANUP_APPLY_FAIL:-}" ] || { echo "cleanup apply broke" >&2; exit 1; } ;;
      *) [ -z "${STUB_APPLY_FAIL:-}" ] || { echo "apply broke" >&2; exit 1; } ;;
    esac ;;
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
  "services api-keys list "*) [ -n "${STUB_NO_KEY_UID:-}" ] || echo "11111111-2222-3333-4444-555555555555" ;;
  "storage ls "*)
    [ -z "${STUB_GCS_DENIED:-}" ] || { echo "ERROR: 403 denied" >&2; exit 1; }
    [ -n "${STUB_ACCESS:-}" ] || { echo "ERROR: (gcloud.storage.ls) One or more URLs matched no objects." >&2; exit 1; } ;;
  "storage cat "*) printf '%s' "$STUB_ACCESS" ;;
  "storage cp "*) cp "$4" "$STUB_LOG.uploaded" ;;
  "services list --enabled "*)
    [ -z "${STUB_SERVICES_FAIL:-}" ] || { echo "ERROR: 403 denied" >&2; exit 1; }
    [ -n "${STUB_NO_CLOUDBUILD:-}" ] || echo "cloudbuild.googleapis.com" ;;
  "builds submit "*) [ -z "${STUB_BUILD_FAIL:-}" ] || { echo "ERROR: build step 2 broke" >&2; exit 1; }; echo "built" ;;
  "projects describe "*) echo "${STUB_PROJECT_SEEN:-demo-project}" ;;
  "api-gateway gateways describe "*)
    [ -z "${STUB_GW_DESCRIBE_FAIL:-}" ] || { echo "ERROR: 403" >&2; exit 1; }
    printf 'projects/123/locations/global/apis/demo-api/configs/%s\t%s\n' "${STUB_GW_LIVE:-cfg-new}" "${STUB_GW_UPDATED:-2020-01-01T00:00:00.123456Z}" ;;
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
  https://secretmanager.googleapis.com/*)
    # STUB_SECRET_ONLY=<id>: only that secret grants anything.
    if [ -n "${STUB_SECRET_ONLY:-}" ] && [[ "$url" != *"/secrets/$STUB_SECRET_ONLY:"* ]]; then body='{}'
    else body="$(jq -c --arg deny "${STUB_SECRET_DENY:-}" '{permissions: [.permissions[] | select(. != $deny)]}' "$data")"; fi ;;
  https://artifactregistry.googleapis.com/*/tags/*)
    code="${STUB_IMAGE_CODE:-404}"; body='{}' ;;
  https://artifactregistry.googleapis.com/*)
    code="${STUB_REPO_CODE:-200}"; body='{}' ;;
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
case "$*" in
  "api repos/team-a/event-schemas/contents/access.json?ref=main")
    [ -z "${STUB_UI_TOKEN_EXPIRED:-}" ] || { echo "gh: Bad credentials (HTTP 401)" >&2; exit 1; }
    [ -n "${STUB_ACCESS:-}" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    printf '{"content":"%s"}' "$(printf '%s' "$STUB_ACCESS" | base64 | tr -d '\n')"; exit 0 ;;
  "api repos/team-a/event-schemas/git/ref/heads/main") echo '{}'; exit 0 ;;
  "api -X PUT repos/team-a/event-schemas/contents/access.json --input -")
    cat > "$STUB_LOG.put"
    [ -z "${STUB_PUT_FAIL:-}" ] || { echo "gh: protected branch (HTTP 409)" >&2; exit 1; }
    echo '{}'; exit 0 ;;
esac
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
  cp "$REPO/upgrade.sh" "$REPO/ui-setup.sh" "$T/root/"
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
        STUB_DIRTY STUB_TAG STUB_BRANCH STUB_WF_FAIL STUB_WF_CURRENT STUB_GW_FAIL_TIMES STUB_OPEN_PR STUB_PULLS_FAIL STDIN \
        STUB_UI_PLAN STUB_UI_APPLY_FAIL STUB_NO_KEY_UID STUB_GCS_DENIED STUB_ACCESS STUB_PUT_FAIL \
        STUB_UI_PLAN_FAIL STUB_UI_TOKEN_EXPIRED STUB_SERVICES_FAIL STUB_NO_CLOUDBUILD STUB_BUILD_FAIL STUB_IMAGE_CODE STUB_REPO_CODE \
        STUB_CLEANUP_PLAN STUB_CLEANUP_AFTER STUB_CLEANUP_APPLY_FAIL STUB_GW_LIVE STUB_GW_DESCRIBE_FAIL STUB_GW_UPDATED
}

# run <args...>: output in $OUT, exit code in $RC, calls in $T/log.
run() {
  # STUB_* settings given as `STUB_X=1 run ...` reach the fakes through the environment.
  OUT="$(env -u GH_TOKEN -u GITHUB_TOKEN -u GOOGLE_APPLICATION_CREDENTIALS PATH="${RUN_PATH:-$T/bin:$PATH}" STUB_LOG="$T/log" STUB_FIX="$T/fix" \
    EV_GATEWAY_WAIT="${EV_GATEWAY_WAIT:-3}" EV_GATEWAY_INTERVAL=1 \
    "$T/root/upgrade.sh" "$@" < "${STDIN:-/dev/null}" 2>&1)"
  RC=$?
  touch "$T/log"
}
called()   { grep -c -E "$1" "$T/log"; }
line_of()  { grep -n -E "$1" "$T/log" | head -1 | cut -d: -f1; }
last_line_of() { grep -n -E "$1" "$T/log" | tail -1 | cut -d: -f1; }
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
check "plan uses exactly the four targets" '[ "$(grep "^terraform .* plan .*upgrade.tfplan" "$T/log" | grep -o -- "-target=[^ ]*" | sort | tr "\n" " ")" = "-target=google_api_gateway_gateway.api_gateway -target=google_bigquery_table.event_validator_data_table -target=google_cloudfunctions2_function.function -target=google_storage_bucket.eventvalidator_schemas_bucket " ]'
check "the plan for the old copies names exactly their two targets" '[ "$(grep "^terraform .* plan .*cleanup.tfplan" "$T/log" | head -1 | grep -o -- "-target=[^ ]*" | sort | tr "\n" " ")" = "-target=google_api_gateway_api_config.api_cfg -target=google_storage_bucket_object.eventvalidatorfunction_object " ]'
check "a dry run says the replaced copies are deleted after the final check" 'echo "$OUT" | grep -q "old copies: *the old gateway configuration and function archive are deleted after the final check$"'
check "the plan is saved to a file" 'grep "^terraform .* plan" "$T/log" | grep -q -- "-out="'
check "--dry-run is the same" 'reset; run --dry-run; [ $RC -eq 0 ] && no_change'

echo "apply: backups first, then the saved plan, clustering, tfvars, PR, final check"
reset; mkdir -p "$T/root/terraform_ui"; cp "$T/fix/state-ui.json" "$T/root/terraform_ui/terraform.tfstate"
run --apply --yes --skip-ui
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
check "UI found, skipped on request and reported at the end" 'echo "$OUT" | grep -q "UI: found, skipped" && echo "$OUT" | grep -q "The UI was not upgraded (--skip-ui)"'
check "no Cloud Run permission asked of the backend's credentials (the UI has its own)" '! grep -q "run.services.update" "$T/log.curlcfg"'

echo "secrets never reach the output or any command line"
for secret in CLI-TOKEN-111 ADC-TOKEN-222 FAKE-API-KEY-999 ghp_FAKEGITHUBTOKEN1234567890; do
  check "$secret not printed" '! echo "$OUT" | grep -q "$secret"'
  check "$secret not in any argument" '! grep -q "$secret" "$T/log"'
done
check "the API key travels in the curl config" 'grep -q "key=FAKE-API-KEY-999" "$T/log.curlcfg"'
check "the GitHub token reaches gh through the environment" 'grep -q "GHTOKEN ghp_FAKEGITHUBTOKEN1234567890" "$T/log.token"'

echo "the plan guard stops before any change"
for case in table-replace key-replace bucket-delete bucket-replace seed-delete fn-replace; do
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

echo "schema bucket versioning"
reset; STUB_PLAN=versioning run
check "dry run shows the versioning line, 30 days" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "schema bucket:      versioning on, old versions of files are kept 30 days" && no_change'
reset; printf 'schema_version_retention_days = 90\n' >> "$T/root/terraform_backend/terraform.tfvars"; STUB_PLAN=versioning run
check "the retention from tfvars is shown" 'echo "$OUT" | grep -q "are kept 90 days"'
reset; STUB_PLAN=versioning run --apply --yes
check "the in-place update is allowed and applied" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "NOT ALLOWED" && echo "$OUT" | grep -q "Terraform: 1 change(s) applied" && [ "$(called "terraform_backend apply")" -eq 1 ]'
reset; STUB_PLAN=versioning-detail run --apply --yes
check "only versioning and its rule differ (computed values aside): allowed" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "NOT ALLOWED"'
reset; STUB_PLAN=bucket-labels run --apply --yes
check "another bucket difference is named and stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "NOT ALLOWED (also changes: labels)" && echo "$OUT" | grep -q "Nothing was changed" && [ "$(called "terraform_backend apply")" -eq 0 ]'
reset; STUB_PLAN=empty STUB_PLAN_RC=0 run
check "no bucket update, no versioning line" '! echo "$OUT" | grep -q "schema bucket:"'
reset; STUB_DENY=storage.buckets.update run --apply --yes
check "no permission to update the bucket: stops with nothing changed, before the plan" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Application Default Credentials): storage.buckets.update" && [ "$(called "^terraform .* plan")" -eq 0 ] && no_change'
reset; run
check "that permission is tested on the schema bucket" 'grep -q "url = \"https://storage.googleapis.com/storage/v1/b/demo-bucket/iam/testPermissions?permissions=storage.buckets.update\"" "$T/log.curlcfg"'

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
check "service without state: stops before anything, with the way out" '[ $RC -eq 1 ] && no_change && echo "$OUT" | grep -q -F "The UI service event-validator-ui exists, but this directory has no terraform_ui/terraform.tfstate, so the UI cannot be upgraded from here. Run ./upgrade.sh from the directory the UI was installed from (the one with terraform_ui/terraform.tfstate), or copy that state file into terraform_ui/ here. To upgrade only the backend now, run again with --skip-ui." && echo "$OUT" | grep -q "Nothing was changed"'
check "and before the plan" '[ "$(called "^terraform .* plan")" -eq 0 ]'
reset; STUB_RUN_UI=1 run --apply --yes --skip-ui
check "service without state, --skip-ui: the backend is upgraded" '[ $RC -eq 0 ] && [ "$(called "terraform_backend apply")" -eq 1 ] && [ "$(called "run.googleapis|terraform_ui")" -eq 0 ] && ! grep -q "run.googleapis" "$T/log.curlcfg"'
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

SYNC_CMD='gh workflow run "Sync Schemas to GCS" -R team-a/event-schemas -f force_sync=true'
echo "after the workflow pull request: a full sync is asked for, never started"
reset; run --apply --yes
check "new pull request: the exact command" '[ $RC -eq 0 ] && echo "$OUT" | grep -q -F "$SYNC_CMD"'
check "not run by the script" '! grep -q "^gh workflow" "$T/log"'
reset; STUB_OPEN_PR=https://example.test/pr/7 run --apply --yes
check "waiting pull request with other changes: reminder and command" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Merge the workflow pull request.*pr/7" && echo "$OUT" | grep -q -F "$SYNC_CMD"'
reset; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
STUB_OPEN_PR=https://example.test/pr/7 STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current run --apply --yes
check "waiting pull request only: command too" 'echo "$OUT" | grep -q -F "$SYNC_CMD"'
reset; STUB_WF_CURRENT=1 run --apply --yes
check "workflows current: no command" '! echo "$OUT" | grep -q force_sync'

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
reset; mkdir -p "$T/home/keys"; printf '{"type":"service_account"}\n' > "$T/home/keys/sa-key.json"
printf 'credentials_file    = "~/keys/sa-key.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
HOME="$T/home" STUB_ADC_MISSING=1 run
check "a key file under ~/ is found in the home directory, as Terraform finds it" '[ $RC -eq 0 ] && grep -q "KEYFILE $T/home/keys/sa-key.json" "$T/log.keyfile"'
reset; printf 'credentials_file    = "missing.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
run
check "key file that does not exist: stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "credentials_file in .* is missing.json, but there is no such file"'
reset; printf '# credentials_file = "sa-key.json"\n' >> "$T/root/terraform_backend/terraform.tfvars"
run
check "a commented-out credentials_file is ignored (ADC)" '[ $RC -eq 0 ] && [ ! -s "$T/log.keyfile" ]'

echo "review 4: leftovers of an interrupted apply do not block the re-run"
reset; STUB_PLAN=deposed run
check "deleting the deposed gateway configuration and archive is allowed" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "NOT ALLOWED" && echo "$OUT" | grep -q "left over from an earlier run"'

echo "old copies (deposed gateway configuration and function archives): deleted only after the final check"
up_to_date() { printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"; }
reset; STUB_PLAN=normal STUB_CLEANUP_AFTER=deposed run --apply --yes --skip-ui
check "upgrade that replaces them: deleted with the second saved plan" '[ $RC -eq 0 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 1 ] && echo "$OUT" | grep -q "ok: deleted 2 old copy/copies: google_api_gateway_api_config.api_cfg x1, google_storage_bucket_object.eventvalidatorfunction_object x1"'
check "deleted after the main apply and after the gateway check" '[ "$(line_of "^terraform .* apply .*cleanup.tfplan")" -gt "$(line_of "^terraform .* apply .*upgrade.tfplan")" ] && [ "$(line_of "^terraform .* apply .*cleanup.tfplan")" -gt "$(last_line_of "^curl ")" ]'
check "the cleanup plan is made again after the changes" '[ "$(called "^terraform .* plan .*cleanup.tfplan")" -eq 2 ]'
reset; STUB_PLAN=normal STUB_CLEANUP_AFTER=deposed STUB_GW_OLD=1 run --apply --yes --skip-ui
check "final check fails: the old copies stay" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 0 ]'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed run
check "only leftovers, dry run: listed, nothing changed" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Old copies left over from an earlier run" && echo "$OUT" | grep -q "(2 left over now)" && echo "$OUT" | grep -q "Dry run: nothing was changed" && no_change'
reset; up_to_date
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_CLEANUP_PLAN=deposed run --apply --yes --skip-ui
check "only leftovers, apply: not 'nothing to upgrade', no main apply, no snapshot, only their deletion" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "Nothing to upgrade" && [ "$(called "^terraform .* apply")" -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 1 ] && [ "$(called "^bq .* (cp|update) ")" -eq 0 ] && echo "$OUT" | grep -q "Upgrade done"'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STDIN=/dev/null run --apply --skip-ui
check "only leftovers: asks first (no answer = nothing deleted)" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply")" -eq 0 ]'
reset; up_to_date
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_CLEANUP_PLAN=deposed-other run --apply --yes --skip-ui
check "left over, but their plan changes something else: named, 'nothing to upgrade', no backup, nothing applied" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "warning: the old copies are not deleted: their plan also has google_api_gateway_api_config.api_cfg (create,delete)" && echo "$OUT" | grep -q "Nothing to upgrade" && [ ! -d "$T/root/backups" ] && [ "$(called "^terraform .* apply")" -eq 0 ] && echo "$OUT" | tail -1 | grep -q "^Not done: old copies are left"'
reset; STUB_PLAN=normal STUB_CLEANUP_AFTER=deposed-other run --apply --yes --skip-ui
check "after the changes their plan changes something else: not applied, exit 1, said at the end" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 0 ] && echo "$OUT" | grep -q "were not deleted: the plan also changes google_api_gateway_api_config.api_cfg (create,delete)" && echo "$OUT" | tail -3 | grep -q "look at that plan by hand, a re-run does not delete them"'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STUB_CLEANUP_APPLY_FAIL=1 run --apply --yes --skip-ui
check "deleting them fails: everything else done, exit 1, said at the end" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "were not deleted (see above). Run upgrade.sh again." && echo "$OUT" | grep -q "Upgrade done" && echo "$OUT" | tail -3 | grep -q "Everything else is done; run ./upgrade.sh --apply again"'
reset; up_to_date
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_CLEANUP_PLAN=deposed run --skip-ui
check "only leftovers, dry run: the final check runs (a re-run after a failed check checks again)" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "gateway and validator answer on /eventsValidator " && echo "$OUT" | grep -q "Dry run: nothing was changed" && [ "$(called "^terraform .* apply")" -eq 0 ] && [ "$(called "^bq .* (cp|update) ")" -eq 0 ] && [ ! -d "$T/root/backups" ]'
reset; up_to_date
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_CLEANUP_PLAN=deposed STUB_GW_OLD=1 run --skip-ui
check "only leftovers, dry run, the gateway fails: says so, exit 1" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Only old copies are left to delete, but the installation fails the final check"'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed run --apply --yes --skip-ui
check "asks which configuration the gateway serves, for the right gateway" 'grep -q "^gcloud api-gateway gateways describe demo-gw --project=demo-project --location=europe-west1 --format=value(apiConfig,updateTime)" "$T/log" && ! echo "$OUT" | grep -q "waiting .* before deleting"'
check "the list names the old configuration and archive" 'echo "$OUT" | grep -q "google_api_gateway_api_config.api_cfg (deposed a1b2c3d4: cfg-old)" && echo "$OUT" | grep -q "eventvalidatorfunction_object (deposed e5f6a7b8: cf-old.zip)"'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STUB_GW_UPDATED="$(date -u +%Y-%m-%dT%H:%M:%S.5Z)" run --apply --yes --skip-ui
check "the gateway changed just now: waits the rollout time, then deletes" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "waiting 1 minute(s) before deleting the old gateway configuration" && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 1 ]'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STUB_GW_UPDATED=garbage run --apply --yes --skip-ui
check "unknown time of the gateway change: waits the full time" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "waiting 1 minute(s) before deleting" && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 1 ]'
reset; STUB_DENY=apigateway.gateways.get run
check "the gcloud account needs apigateway.gateways.get, asked up front" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "gcloud account: apigateway.gateways.get"'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STUB_GW_LIVE=cfg-old run --apply --yes --skip-ui
check "the gateway still serves the old configuration: not deleted, exit 1" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 0 ] && echo "$OUT" | grep -q "the gateway serves cfg-old, not the current configuration cfg-new. Run upgrade.sh again in a few minutes."'
reset; STUB_PLAN=empty STUB_CLEANUP_PLAN=deposed STUB_GW_DESCRIBE_FAIL=1 run --apply --yes --skip-ui
check "cannot read the gateway: not deleted, exit 1" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 0 ] && echo "$OUT" | grep -q "cannot read which configuration the gateway serves"'
reset; up_to_date
STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_CLEANUP_PLAN=deposed-samename run --apply --yes --skip-ui
check "an old archive with the current file name is never deleted" '[ $RC -eq 0 ] && [ "$(called "^terraform .* apply")" -eq 0 ] && echo "$OUT" | grep -q "eventvalidatorfunction_object (deposed e5f6a7b8, same file name as the current archive)" && echo "$OUT" | grep -q "Nothing to upgrade"'
reset; STUB_PLAN=normal STUB_CLEANUP_AFTER=deposed-function run --apply --yes --skip-ui
check "a deposed copy of another resource blocks the deletion" '[ $RC -eq 1 ] && [ "$(called "^terraform .* apply .*cleanup.tfplan")" -eq 0 ] && echo "$OUT" | grep -q "the plan also changes google_cloudfunctions2_function.function (deposed 99aa88bb, delete)"'
reset; STUB_PLAN=empty run --apply --yes --skip-ui
check "nothing replaced, nothing left over: no cleanup section, no extra apply" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "Old copies" && [ "$(called "^terraform .* apply")" -eq 0 ]'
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

# --- step 8: the UI ------------------------------------------------------------------------------
plan ui "google_cloud_run_v2_service.streamlit_ui:update" "google_secret_manager_secret.validator_api_key[0]:create" \
  "google_secret_manager_secret_version.validator_api_key[0]:create,delete" "local_file.streamlit_env:delete,create" \
  "google_artifact_registry_repository.streamlit_repo:no-op"
plan ui-iam "google_secret_manager_secret_iam_member.streamlit_validator_api_key_accessor[0]:create"
# A token rotation on an existing secret, with the plan details Terraform gives (type, before);
# the API key secret is in the plan too, unchanged.
cat > "$T/fix/plan-ui-rotate.json" <<'EOF'
{"resource_changes": [{"address": "google_secret_manager_secret_version.github_token", "type": "google_secret_manager_secret_version",
  "change": {"actions": ["create", "delete"], "before": {"secret": "projects/123/secrets/ev-github-token"}}},
 {"address": "google_secret_manager_secret.validator_api_key[0]", "type": "google_secret_manager_secret",
  "change": {"actions": ["no-op"], "before": {"secret_id": "ev-api-key"}}}]}
EOF
plan ui-none "google_cloud_run_v2_service.streamlit_ui:no-op"
plan ui-delete "google_cloud_run_v2_service.streamlit_ui:delete,create"
plan ui-secret-delete "google_secret_manager_secret_version.github_token:delete"
GOOD_ACCESS='{"version":1,"admins":["boss@example.com"],"workspaces":{}}'
# An installation with a UI that can be upgraded from this directory.
reset_ui() {
  reset
  cp "$T/fix/state-ui.json" "$T/root/terraform_ui/terraform.tfstate"
  cat > "$T/root/terraform_ui/terraform.tfvars" <<'EOF'
project_id          = "demo-project"
schemas_bucket      = "demo-bucket"
authorized_users    = ["user:boss@example.com"]
streamlit_image_tag = "v2.0.0"
github_token        = "ghp_FAKEGITHUBTOKEN1234567890"
schema_repo_owner   = "team-a"
schema_repo_name    = "event-schemas"
schema_repo_branch  = "main"
EOF
}
gcs_ui() { sed -i.bak '/schema_repo_name/d' "$T/root/terraform_backend/terraform.tfvars" "$T/root/terraform_ui/terraform.tfvars"; }
uitfvars() { cat "$T/root/terraform_ui/terraform.tfvars"; }
ui_applies() { called '^terraform -chdir=.*terraform_ui apply'; }
no_ui_change() { [ "$(ui_applies)" -eq 0 ] && ! uitfvars 2>/dev/null | grep -q -E "access_control|validator_|ui-multi-tenant" && [ ! -e "$T/log.put" ] && [ ! -e "$T/log.uploaded" ]; }
yes_no() { printf '%s\n' "$@" > "$T/answer"; }
builds() { called '^gcloud builds submit'; }
# The run stopped before any change, named this reason and offered --skip-ui.
ui_stops() { [ $RC -eq 1 ] && no_change && no_ui_change && [ "$(builds)" -eq 0 ] \
  && echo "$OUT" | grep -q "the UI cannot be upgraded: .*$1" && echo "$OUT" | grep -q "Nothing was changed.*--skip-ui"; }

echo "step 8, dry run: the UI plan is shown, nothing is written"
reset_ui; run --admin=boss@example.com
check "exit 0" '[ $RC -eq 0 ]'
check "UI plan shown" 'echo "$OUT" | grep -q "update  *google_cloud_run_v2_service.streamlit_ui"'
check "says what would happen to access.json" 'echo "$OUT" | grep -q "access.json:        created with the admin boss@example.com"'
check "says which keys would be added" 'echo "$OUT" | grep -q "add validator_gateway_host validator_api_key validator_api_key_uid access_control break_glass_admins"'
check "dry run changes nothing" 'no_change && no_ui_change'
check "the plan gets the new variables through the environment" 'grep -q "^TF_VAR_validator_gateway_host=gw.example.test$" "$T/log.tfvar" && grep -q "^TF_VAR_access_control=off$" "$T/log.tfvar" && grep -q "^TF_VAR_break_glass_admins=\[\"boss@example.com\"\]$" "$T/log.tfvar"'
check "the API key is neither printed nor on a command line" '! echo "$OUT" | grep -q FAKE-API-KEY-999 && ! grep -q FAKE-API-KEY-999 "$T/log"'
check "the key uid is looked up by the key name in the state, read-only" 'grep -q "^gcloud services api-keys list --project=demo-project --filter=displayName=gateway-key-0a1b2c3d " "$T/log" && [ "$(called "^gcloud services api-keys (create|update|delete)")" -eq 0 ]'

echo "step 8, apply: access.json once, then the confirmed UI plan"
reset_ui; run --apply --yes --admin=Boss@Example.com
check "exit 0" '[ $RC -eq 0 ]'
check "UI plan applied from the saved file" '[ "$(ui_applies)" -eq 1 ] && grep -q "terraform_ui apply .*ui.tfplan" "$T/log"'
check "no full apply in terraform_backend" '! grep "terraform_backend apply" "$T/log" | grep -v -q upgrade.tfplan'
check "UI after the backend" '[ "$(line_of "terraform_ui apply")" -gt "$(line_of "terraform_backend apply")" ]'
check "tfvars gets the settings" 'uitfvars | grep -q "^validator_gateway_host = \"gw.example.test\"" && uitfvars | grep -q "^validator_api_key      = \"FAKE-API-KEY-999\"" && uitfvars | grep -q "^validator_api_key_uid  = \"11111111-" && uitfvars | grep -q "^access_control = \"off\"" && uitfvars | grep -q "^break_glass_admins = \[\"boss@example.com\"\]"'
check "access control is not enforced without the flag" '! uitfvars | grep -q enforced'
check "access.json created with the admin, lower case" 'jq -r .content "$T/log.put" | base64 -d | jq -e ".admins == [\"boss@example.com\"] and .version == 1" >/dev/null'
check "commit on main, marked as the installer, no sha" 'jq -e ".branch == \"main\" and (.message | contains(\"Changed-by: installer\")) and (has(\"sha\") | not)" "$T/log.put" >/dev/null'
check "the UI tfvars backup is from before the change" '! grep -q access_control "$T/root/backups/"*/terraform_ui-terraform.tfvars'
check "the tfvars tag is the new image, on one line" 'uitfvars | grep -q "^streamlit_image_tag = \"ui-multi-tenant-abc1234\"" && [ "$(uitfvars | grep -c streamlit_image_tag)" -eq 1 ]'

echo "access.json that exists is never written"
reset_ui; STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --admin=other@example.com
check "exit 0, no write" '[ $RC -eq 0 ] && [ ! -e "$T/log.put" ] && echo "$OUT" | grep -q "access.json exists"'
check "a warning that the admin is not in authorized_users" 'echo "$OUT" | grep -q "other@example.com is not listed"'
reset_ui; STUB_ACCESS='{"broken' run --apply --yes --admin=boss@example.com
check "a broken one is reported and left alone" '[ $RC -eq 0 ] && [ ! -e "$T/log.put" ] && echo "$OUT" | grep -q "not usable"'

echo "GCS mode"
reset_ui; gcs_ui; run --apply --yes --admin=boss@example.com
check "created with generation 0" '[ $RC -eq 0 ] && grep -q "^gcloud storage cp --if-generation-match=0 .* gs://demo-bucket/_access/access.json$" "$T/log" && jq -e ".admins == [\"boss@example.com\"]" "$T/log.uploaded" >/dev/null'
reset_ui; gcs_ui; STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --admin=boss@example.com
check "existing object: no upload" '[ $RC -eq 0 ] && [ "$(called "^gcloud storage cp")" -eq 0 ]'
reset_ui; gcs_ui; STUB_GCS_DENIED=1 run --apply --yes --admin=boss@example.com
check "cannot tell whether it exists: stops before any change" 'ui_stops "cannot check whether access.json exists"'

echo "confirmation of step 8"
reset_ui; yes_no y n; STDIN="$T/answer" run --apply --admin=boss@example.com
check "UI declined: backend upgraded, access.json created" '[ $RC -eq 0 ] && [ "$(called "terraform_backend apply")" -eq 1 ] && [ -e "$T/log.put" ]'
check "UI declined: no apply, tfvars unchanged" '[ "$(ui_applies)" -eq 0 ] && ! uitfvars | grep -q access_control && echo "$OUT" | grep -q "UI: not updated"'
reset_ui; yes_no y y; STDIN="$T/answer" run --apply --admin=boss@example.com
check "yes twice: applied" '[ $RC -eq 0 ] && [ "$(ui_applies)" -eq 1 ]'
reset_ui; yes_no y; STDIN="$T/answer" run --apply --admin=boss@example.com
check "no answer to the UI question means no" '[ $RC -eq 0 ] && [ "$(ui_applies)" -eq 0 ]'
reset_ui; yes_no n; STDIN="$T/answer" run --apply --admin=boss@example.com
check "first question declined: nothing at all" '[ $RC -eq 1 ] && no_change && no_ui_change'
reset_ui; yes_no boss@example.com y y; STDIN="$T/answer" run --apply
check "without --admin the first admin is asked" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "First admin email" && [ -e "$T/log.put" ] && uitfvars | grep -q "^break_glass_admins"'
reset_ui; yes_no "not-an-email" y y; STDIN="$T/answer" run --apply
check "a bad address stops before any change" '[ $RC -eq 1 ] && no_change && no_ui_change'
reset_ui; run --apply --yes
check "--yes without --admin and no access.json: stops, says how" 'ui_stops "no first admin was given (--admin=<email>)"'
reset_ui; yes_no ""; STDIN="$T/answer" run --apply
check "no answer to the admin question: stops" 'ui_stops "no first admin was given"'
reset_ui; run
check "the same in a dry run: a warning only" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "give --admin=<email>" && no_change && no_ui_change'
reset_ui; STUB_ACCESS="$GOOD_ACCESS" run --apply --yes
check "access.json exists: --yes needs no --admin, no break_glass_admins added" '[ $RC -eq 0 ] && ! uitfvars | grep -q break_glass'
for bad in "user:boss@example.com" "*@example.com" "boss@localhost" "zażółć@example.com" ""; do
  reset_ui; run --apply --yes "--admin=$bad"
  check "--admin='$bad' rejected before anything is called" '[ $RC -eq 2 ] && [ ! -s "$T/log" ]'
done

echo "UI plan guard"
for case in ui-delete ui-secret-delete; do
  reset_ui; STUB_UI_PLAN=$case run --apply --yes --admin=boss@example.com
  check "$case: blocked, nothing changed anywhere" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "NOT ALLOWED" && no_change && no_ui_change'
done

echo "image tag"
reset_ui; run
check "a pinned tag: no warning" '! echo "$OUT" | grep -q "streamlit_image_tag is"'
reset_ui; sed -i.bak 's/"v2.0.0"/"latest"/' "$T/root/terraform_ui/terraform.tfvars"; run
check "latest: warning" 'echo "$OUT" | grep -q "streamlit_image_tag is \"latest\""'
reset_ui; sed -i.bak '/streamlit_image_tag/d' "$T/root/terraform_ui/terraform.tfvars"; run
check "not set means latest: warning" 'echo "$OUT" | grep -q "streamlit_image_tag is \"latest\""'

echo "existing settings and re-runs"
reset_ui; printf 'access_control = "enforced"\nbreak_glass_admins = ["boss@example.com"]\nvalidator_gateway_host = "gw.example.test"\nvalidator_api_key = "OLD-KEY"\n' >> "$T/root/terraform_ui/terraform.tfvars"
STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --admin=other@example.com
check "existing entries are not changed or duplicated" '[ $RC -eq 0 ] && [ "$(uitfvars | grep -c access_control)" -eq 1 ] && [ "$(uitfvars | grep -c break_glass)" -eq 1 ] && uitfvars | grep -q OLD-KEY'
check "a different API key is reported without printing it" 'echo "$OUT" | grep -q "differs from the backend" && ! echo "$OUT" | grep -q -E "OLD-KEY|FAKE-API-KEY"'
reset_ui; printf 'LOG_ACTUAL_VALUES_FLAG = true\n' >> "$T/root/terraform_backend/terraform.tfvars"
sed -i.bak 's/"v2.0.0"/"ui-multi-tenant-abc1234"/' "$T/root/terraform_ui/terraform.tfvars"
printf 'access_control = "off"\nvalidator_gateway_host = "gw.example.test"\nvalidator_api_key = "FAKE-API-KEY-999"\nvalidator_api_key_uid = "u"\n' >> "$T/root/terraform_ui/terraform.tfvars"
STUB_IMAGE_CODE=200 STUB_UI_PLAN=ui-none STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_ACCESS="$GOOD_ACCESS" run --apply --yes
check "all current: nothing to upgrade, no apply" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Nothing to upgrade" && [ "$(ui_applies)" -eq 0 ]'
STUB_IMAGE_CODE=200 STUB_PLAN=empty STUB_PLAN_RC=0 STUB_TABLE=table-current STUB_WF_CURRENT=1 STUB_ACCESS="$GOOD_ACCESS" run --apply --yes
check "only the UI differs: only the UI is applied" '[ $RC -eq 0 ] && [ "$(ui_applies)" -eq 1 ] && [ "$(called "terraform_backend apply")" -eq 0 ]'

echo "failures"
reset_ui; STUB_UI_APPLY_FAIL=1 run --apply --yes --admin=boss@example.com
check "UI apply fails: message and backups" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform apply failed in terraform_ui" && echo "$OUT" | grep -q "Backups:"'
reset_ui; STUB_UI_APPLY_FAIL=1 STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --enable-access-control --admin=boss@example.com
check "UI apply fails: tfvars untouched, so a later run cannot turn access control on unannounced" '[ $RC -eq 1 ] && ! uitfvars | grep -q -E "enforced|ui-multi-tenant" && uitfvars | grep -q "^streamlit_image_tag = \"v2.0.0\""'
reset_ui; STUB_PUT_FAIL=1 run --apply --yes --admin=boss@example.com
check "access.json cannot be written (protected branch): UI still done, exit 1" '[ $RC -eq 1 ] && [ "$(ui_applies)" -eq 1 ] && echo "$OUT" | grep -q "through a pull request"'
reset_ui; STUB_NO_KEY_UID=1 run --apply --yes --admin=boss@example.com
check "no key uid: warning, the rest is added" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "uid of the API key was not found" && ! uitfvars | grep -q validator_api_key_uid'
reset; cp "$T/fix/state-ui.json" "$T/root/terraform_ui/terraform.tfstate"; run --apply --yes --admin=boss@example.com
check "UI state without tfvars: stops" 'ui_stops "there is no terraform_ui/terraform.tfvars"'
reset_ui; STUB_DENY=run.services.update run
check "UI credentials without Cloud Run rights: stops" 'ui_stops "Terraform credentials (Application Default Credentials) lack run.services.update"'
reset_ui; run
check "UI credentials are checked for Cloud Run" 'grep -q "^BODY https://cloudresourcemanager.googleapis.com/v1/projects/demo-project:testIamPermissions .*run.services.update" "$T/log.curlcfg"'
reset_ui; sed -i.bak 's/^project_id          = "demo-project"/project_id          = "ui-project"/' "$T/root/terraform_ui/terraform.tfvars"; run
check "UI permissions are tested in the UI's own project" 'grep -q "^BODY https://cloudresourcemanager.googleapis.com/v1/projects/ui-project:testIamPermissions .*run.services.update" "$T/log.curlcfg" && ! grep -q "^BODY https://cloudresourcemanager.googleapis.com/v1/projects/demo-project:testIamPermissions .*run.services.update" "$T/log.curlcfg"'
reset; run --apply --yes --admin=boss@example.com
check "no UI: no access.json, no UI plan" '[ $RC -eq 0 ] && [ ! -e "$T/log.put" ] && [ "$(called "terraform_ui")" -eq 0 ]'

echo "UI credentials and Secret Manager: what the plan does there is checked"
for perm in secretmanager.secrets.create secretmanager.versions.add secretmanager.versions.destroy; do
  reset_ui; STUB_DENY=$perm run --apply --yes --admin=boss@example.com
  check "$perm missing: stops before any change" 'ui_stops "Terraform credentials (Application Default Credentials) lack $perm"'
done
reset_ui; STUB_UI_PLAN=ui-iam STUB_DENY=secretmanager.secrets.setIamPolicy run --apply --yes --admin=boss@example.com
check "setIamPolicy missing: stops before any change" 'ui_stops "lack secretmanager.secrets.setIamPolicy"'
reset_ui; STUB_UI_PLAN=ui-none STUB_DENY=secretmanager.secrets.create run --apply --yes --admin=boss@example.com
check "a plan without secrets asks for nothing there" '[ $RC -eq 0 ] && ! grep -q secretmanager "$T/log.curlcfg"'
reset_ui; STUB_UI_PLAN=ui-rotate STUB_DENY=secretmanager.versions.add run --apply --yes --admin=boss@example.com
check "granted on the secret itself (not the project): the upgrade goes on" '[ $RC -eq 0 ] && grep -q "url = \"https://secretmanager.googleapis.com/v1/projects/demo-project/secrets/ev-github-token:testIamPermissions\"" "$T/log.curlcfg"'
reset_ui; STUB_UI_PLAN=ui-rotate STUB_DENY=secretmanager.versions.add STUB_SECRET_DENY=secretmanager.versions.add run --apply --yes --admin=boss@example.com
check "missing on the project and on the secret: stops before any change" 'ui_stops "lack secretmanager.versions.add"'
reset_ui; STUB_UI_PLAN=ui-rotate STUB_DENY=secretmanager.versions.add STUB_SECRET_ONLY=ev-api-key run --apply --yes --admin=boss@example.com
check "a grant on another (unchanged) secret does not count" 'ui_stops "lack secretmanager.versions.add"'
reset_ui; STUB_DENY=secretmanager.secrets.create run --apply --yes --skip-ui
check "--skip-ui is not affected" '[ $RC -eq 0 ]'

echo "settings that install.sh left empty are filled in"
empty_ui() { reset_ui; printf 'validator_gateway_host = ""\nvalidator_api_key      = ""\nvalidator_api_key_uid  = "" # not found\n' >> "$T/root/terraform_ui/terraform.tfvars"; }
empty_ui; run --admin=boss@example.com
check "dry run: listed as changes, nothing written" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "change validator_gateway_host validator_api_key validator_api_key_uid" && uitfvars | grep -q "^validator_api_key      = \"\""'
check "no 'differs' warning for an empty key" '! echo "$OUT" | grep -q "differs from the backend"'
check "the plan gets them in a var file (the tfvars file beats the environment)" 'grep -q "terraform_ui plan .*-var-file=" "$T/log" && grep -q "^validator_api_key      = \"FAKE-API-KEY-999\"" "$T/log.varfile" && grep -q "^validator_gateway_host = \"gw.example.test\"" "$T/log.varfile"'
check "the key is neither printed nor on a command line" '! echo "$OUT" | grep -q FAKE-API-KEY-999 && ! grep -q FAKE-API-KEY-999 "$T/log"'
empty_ui; run --apply --yes --admin=boss@example.com
check "apply: the lines are replaced, not repeated" '[ $RC -eq 0 ] && uitfvars | grep -q "^validator_api_key      = \"FAKE-API-KEY-999\"" && uitfvars | grep -q "^validator_api_key_uid  = \"11111111-" && uitfvars | grep -q "^validator_gateway_host = \"gw.example.test\"" && [ "$(uitfvars | grep -c -E "^validator_")" -eq 3 ]'
empty_ui; STUB_NO_KEY_UID=1 run --apply --yes --admin=boss@example.com
check "a value that cannot be found stays empty, with a warning" '[ $RC -eq 0 ] && uitfvars | grep -q "^validator_api_key_uid  = \"\"" && echo "$OUT" | grep -q "uid of the API key was not found"'

echo "the gateway configuration holds no API key"
TPL="$REPO/terraform_backend/src/templates/gateway_config_template.yaml.tpl"
check "both security requirements have an empty list" '[ "$(grep -c -F -- "- api_key: []" "$TPL")" -eq 2 ] && ! grep -q -F "\${api_key}" "$TPL"'
check "the key is not passed to the template" '! grep -q -E "^[[:space:]]*api_key[[:space:]]*=" "$REPO/terraform_backend/gateway.tf"'

echo "a problem in the UI part stops before any change"
# Backend without GitHub, UI with a repository: the UI's own token is the one that is used.
reset_ui; sed -i.bak '/schema_repo_name/d' "$T/root/terraform_backend/terraform.tfvars"
STUB_UI_TOKEN_EXPIRED=1 run --apply --yes --admin=boss@example.com
check "expired UI token" 'ui_stops "cannot check whether access.json exists" && ! echo "$OUT" | grep -q ghp_'
# A PATH with everything the script needs except gh.
mkdir -p "$T/nogh"
for tool in bash env dirname mktemp rm awk grep sed head tail tr cat cp mkdir chmod basename date sort ls jq base64 sleep wc stat; do
  ln -sf "$(command -v $tool)" "$T/nogh/$tool"
done
for tool in terraform gcloud bq curl git; do ln -sf "$T/bin/$tool" "$T/nogh/$tool"; done
reset_ui; sed -i.bak '/schema_repo_name/d' "$T/root/terraform_backend/terraform.tfvars"
RUN_PATH="$T/nogh" run --apply --yes --admin=boss@example.com
check "missing gh" 'ui_stops "gh is required"'
reset_ui; gcs_ui; sed -i.bak '/schemas_bucket/d' "$T/root/terraform_ui/terraform.tfvars"; run --apply --yes --admin=boss@example.com
check "schemas_bucket missing" 'ui_stops "schemas_bucket is not set"'
reset_ui; printf 'credentials_file = "missing.json"\n' >> "$T/root/terraform_ui/terraform.tfvars"; run --apply --yes --admin=boss@example.com
check "UI key file missing" 'ui_stops "but there is no such file"'
reset_ui; STUB_UI_PLAN_FAIL=1 run --apply --yes --admin=boss@example.com
check "failing UI plan" 'ui_stops "terraform plan failed in terraform_ui"'
reset_ui; STUB_UI_PLAN_FAIL=1 run
check "failing UI plan stops the dry run too" 'ui_stops "terraform plan failed in terraform_ui"'
cp "$T/bin/terraform" "$T/terraform.orig"
sed -i.bak 's/^  init) \[ -z "${STUB_INIT_FAIL:-}" \]/  init) case "$1" in *terraform_ui) [ -z "${STUB_UI_INIT_FAIL:-}" ] || exit 1 ;; esac; [ -z "${STUB_INIT_FAIL:-}" ]/' "$T/bin/terraform"
reset_ui; STUB_UI_INIT_FAIL=1 run --apply --yes --admin=boss@example.com
check "failing UI init" 'ui_stops "terraform init failed in terraform_ui"'
cp "$T/terraform.orig" "$T/bin/terraform"
reset_ui; STUB_UI_PLAN=ui-delete run --apply --yes --admin=boss@example.com
check "a destructive UI plan offers --skip-ui and builds nothing" '[ $RC -eq 1 ] && echo "$OUT" | grep -q -- "--skip-ui" && [ "$(builds)" -eq 0 ]'

echo "the UI image: built once, before the first change"
BUILD_LINE='^gcloud builds submit --project=demo-project --region=europe-west1 --tag europe-west1-docker.pkg.dev/demo-project/event-validator-ui-repo/event-validator-ui:ui-multi-tenant-abc1234 .*/streamlit_ev$'
reset_ui; run --admin=boss@example.com
check "dry run: names the tag, builds nothing" '[ $RC -eq 0 ] && [ "$(builds)" -eq 0 ] && echo "$OUT" | grep -q "UI image:  *ui-multi-tenant-abc1234 (built with Cloud Build before any change)"'
check "the plan uses the new tag (-var beats the tfvars file)" 'grep "terraform_ui plan" "$T/log" | grep -q -- "-var streamlit_image_tag=ui-multi-tenant-abc1234"'
reset_ui; run --apply --yes --admin=boss@example.com
check "built with the commit tag" '[ $RC -eq 0 ] && grep -q "$BUILD_LINE" "$T/log" && [ "$(builds)" -eq 1 ]'
check "built before the snapshot, both applies" '[ "$(line_of "^gcloud builds submit")" -lt "$(line_of "^bq .* cp ")" ] && [ "$(line_of "^gcloud builds submit")" -lt "$(line_of "terraform_backend apply")" ] && [ "$(line_of "^gcloud builds submit")" -lt "$(line_of "terraform_ui apply")" ]'
reset_ui; yes_no y y; STDIN="$T/answer" run --apply --admin=boss@example.com
check "built after both confirmations" '[ $RC -eq 0 ] && [ "$(builds)" -eq 1 ] && [ "$(echo "$OUT" | grep -n "Apply the terraform_ui plan" | cut -d: -f1)" -le "$(echo "$OUT" | grep -n "with Cloud Build (this takes" | cut -d: -f1)" ]'
reset_ui; yes_no n; STDIN="$T/answer" run --apply --admin=boss@example.com
check "aborted: nothing built" '[ "$(builds)" -eq 0 ]'
reset_ui; yes_no y n; STDIN="$T/answer" run --apply --admin=boss@example.com
check "UI declined: nothing built, tag unchanged" '[ $RC -eq 0 ] && [ "$(builds)" -eq 0 ] && uitfvars | grep -q "v2.0.0"'
reset_ui; STUB_BUILD_FAIL=1 run --apply --yes --admin=boss@example.com
check "failed build: nothing changed at all" '[ $RC -eq 1 ] && no_change && no_ui_change && [ "$(called "^terraform .* apply")" -eq 0 ] && [ "$(called "^bq .* (cp|update) ")" -eq 0 ]'
check "failed build: says why and offers --skip-ui" 'echo "$OUT" | grep -q "build step 2 broke" && echo "$OUT" | grep -q "could not be built. Nothing was changed.*--skip-ui"'
reset_ui; STUB_IMAGE_CODE=200 run --apply --yes --admin=boss@example.com
check "the image exists: not built again, still set and applied" '[ $RC -eq 0 ] && [ "$(builds)" -eq 0 ] && echo "$OUT" | grep -q "already exists" && uitfvars | grep -q ui-multi-tenant-abc1234 && [ "$(ui_applies)" -eq 1 ]'
check "no Cloud Build preflight then" '! grep -q "services list --enabled" "$T/log"'
reset_ui; sed -i.bak '/streamlit_image_tag/d' "$T/root/terraform_ui/terraform.tfvars"; run --apply --yes --admin=boss@example.com
check "no tag line yet: added" '[ $RC -eq 0 ] && uitfvars | grep -q "^streamlit_image_tag = \"ui-multi-tenant-abc1234\""'

reset_ui; STUB_IMAGE_CODE=200 STUB_ACCESS="$GOOD_ACCESS" run --apply --yes
sed -i.bak 's/abc1234/0000000/' "$T/root/terraform_ui/terraform.tfvars"; rm -f "$T/log"
STUB_UI_PLAN=ui-none STUB_ACCESS="$GOOD_ACCESS" run --apply --yes
check "nothing to change but the image is missing: built, not 'nothing to upgrade'" '[ $RC -eq 0 ] && [ "$(builds)" -eq 1 ] && ! echo "$OUT" | grep -q "Nothing to upgrade"'

echo "Cloud Build preflight"
reset_ui; STUB_DIRTY=1 run --apply --yes --admin=boss@example.com
check "dirty checkout: no build, no tag claiming a commit" 'ui_stops "uncommitted changes"'
reset_ui; STUB_NOT_GIT=1 run --apply --yes --admin=boss@example.com
check "not a git checkout" 'ui_stops "not a git checkout"'
reset_ui; STUB_NO_CLOUDBUILD=1 run --apply --yes --admin=boss@example.com
check "Cloud Build API off" 'ui_stops "Cloud Build API (cloudbuild.googleapis.com) is not enabled"'
reset_ui; STUB_SERVICES_FAIL=1 run --apply --yes --admin=boss@example.com
check "enabled APIs cannot be listed" 'ui_stops "cannot check whether the Cloud Build API is enabled"'
reset_ui; STUB_DENY=cloudbuild.builds.create run --apply --yes --admin=boss@example.com
check "no right to run builds" 'ui_stops "lacks cloudbuild.builds.create"'
check "asked with the gcloud account" 'grep -B1 "cloudresourcemanager" "$T/log.curlcfg" | grep -q "Bearer CLI-TOKEN-111"'
reset_ui; STUB_REPO_CODE=404 run --apply --yes --admin=boss@example.com
check "no Artifact Registry repository" 'ui_stops "Artifact Registry repository event-validator-ui-repo cannot be read"'
reset_ui; STUB_IMAGE_CODE=403 run --apply --yes --admin=boss@example.com
check "cannot tell whether the image exists" 'ui_stops "cannot check whether the image"'

echo "--skip-ui"
reset_ui; STUB_DIRTY=1 STUB_UI_PLAN_FAIL=1 run --apply --yes --skip-ui
check "backend only" '[ $RC -eq 0 ] && [ "$(called "terraform_backend apply")" -eq 1 ] && no_ui_change'
check "no UI calls" '[ "$(called "terraform_ui|^gcloud builds|^gcloud services list")" -eq 0 ] && ! grep -q -E "artifactregistry|run.googleapis|run.services.update" "$T/log.curlcfg"'
check "says the UI was not upgraded and how to do it later" 'echo "$OUT" | grep -q "The UI was not upgraded (--skip-ui).*upgrade it later with ./upgrade.sh --apply (without --skip-ui)"'
reset_ui; run --skip-ui
check "dry run says it too" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "UI:  *not updated (--skip-ui)" && no_change'
reset; run --apply --yes
check "no UI and no flag: silent" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "skip-ui"'

echo "--enable-access-control"
reset_ui; printf 'use_classic_load_balancer = true\n' >> "$T/root/terraform_ui/terraform.tfvars"; STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --enable-access-control --admin=boss@example.com
check "with the Classic Load Balancer: refused before any change" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "not been tested with the Classic Load Balancer" && echo "$OUT" | grep -q "Nothing was changed" && ! grep -q "^terraform .* apply" "$T/log"'
reset_ui; STUB_ACCESS="$GOOD_ACCESS" run --enable-access-control --admin=boss@example.com
check "dry run shows the change" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "access control:  *off -> enforced" && no_change && no_ui_change'
check "the plan has it" 'grep "terraform_ui plan" "$T/log" | grep -q -- "-var access_control=enforced"'
reset_ui; printf 'access_control = "off"\nbreak_glass_admins = [\n  "boss@example.com",\n]\n' >> "$T/root/terraform_ui/terraform.tfvars"
STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --enable-access-control
check "off becomes enforced, replaced in place" '[ $RC -eq 0 ] && uitfvars | grep -q "^access_control = \"enforced\"" && [ "$(uitfvars | grep -c access_control)" -eq 1 ] && [ "$(ui_applies)" -eq 1 ]'
reset_ui; run --apply --yes --enable-access-control --admin=boss@example.com
check "new access.json and settings from --admin" '[ $RC -eq 0 ] && [ -e "$T/log.put" ] && uitfvars | grep -q "^access_control = \"enforced\"" && uitfvars | grep -q "^break_glass_admins = \[\"boss@example.com\"\]"'
reset_ui; STUB_PUT_FAIL=1 run --apply --yes --enable-access-control --admin=boss@example.com
check "access.json cannot be written: not enforced" '[ $RC -eq 1 ] && [ "$(ui_applies)" -eq 0 ] && ! uitfvars | grep -q enforced && echo "$OUT" | grep -q "access control was not turned on"'
reset_ui; STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --enable-access-control
check "no break-glass admin and no --admin: stops" 'ui_stops "break_glass_admins is not set"'
reset_ui; printf 'break_glass_admins = []\n' >> "$T/root/terraform_ui/terraform.tfvars"
STUB_ACCESS="$GOOD_ACCESS" run --apply --yes --enable-access-control --admin=boss@example.com
check "empty break-glass list: stops" 'ui_stops "break_glass_admins in terraform_ui/terraform.tfvars is empty"'
reset_ui; STUB_ACCESS='{"version":1,"admins":[],"workspaces":{}}' run --apply --yes --enable-access-control --admin=boss@example.com
check "access.json without an admin: stops" 'ui_stops "access.json is not usable"'
reset_ui; run --enable-access-control
check "no access.json and no --admin: stops, dry run too" 'ui_stops "there is no access.json"'
reset; run --apply --yes --enable-access-control
check "no UI: stops" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "needs a UI.*Nothing was changed" && no_change'
reset_ui; run --apply --yes --enable-access-control --skip-ui
check "with --skip-ui: refused before anything is called" '[ $RC -eq 2 ] && echo "$OUT" | grep -q "cannot be used with --skip-ui" && [ ! -s "$T/log" ]'

echo "bad input"
reset; run --nonsense
check "unknown option fails with 2, nothing called" '[ $RC -eq 2 ] && [ ! -s "$T/log" ]'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
