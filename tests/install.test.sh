#!/bin/bash
#
# Full runs of install.sh with fake gcloud, terraform, gh, curl and git (jq is the real one):
# the first admin, access.json and the UI settings. Nothing here talks to Google Cloud or GitHub.
# Run: tests/install.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

mkdir -p "$T/bin"
cat > "$T/bin/gcloud" <<'STUB'
#!/bin/bash
echo "gcloud $*" >> "$STUB_LOG"
case "$*" in
  "config get-value account") echo "${STUB_ACCOUNT:-owner@example.com}" ;;
  "config get-value project") echo demo-project ;;
  "projects list "*) echo demo-project ;;
  "services list "*) echo compute.googleapis.com ;;
  *"print-access-token") echo FAKE-TOKEN ;;
  "storage ls "*) [ -f "$STUB_DIR/bucket-access" ] || { echo "ERROR: One or more URLs matched no objects." >&2; exit 1; } ;;
  "storage cat "*) cat "$STUB_DIR/bucket-access" ;;
  "storage cp --if-generation-match=0 "*) cp "$4" "$STUB_DIR/bucket-access" ;;
  "services api-keys list "*) echo "aaaa-1111" ;;
  # STUB_IMAGES: the image tags that exist (unset: every one does).
  "artifacts docker images describe "*)
    [ -z "${STUB_IMAGES+x}" ] || case " $STUB_IMAGES " in *" ${5##*:} "*) ;; *) exit 1 ;; esac ;;
esac
exit 0
STUB
cat > "$T/bin/terraform" <<'STUB'
#!/bin/bash
echo "terraform $(basename "$PWD") $*" >> "$STUB_LOG"
case "$1" in
  version) echo '{"terraform_version":"1.13.4"}' ;;
  apply)
    if [ "$(basename "$PWD")" = terraform_backend ]; then
      printf '{"resources":[{"mode":"managed","type":"google_apikeys_key","name":"gateway_key","instances":[{"attributes":{"display_name":"gateway-key-ab12"}}]}]}' > terraform.tfstate
    fi ;;
  output)
    [ -z "${STUB_NO_OUTPUTS:-}" ] || exit 1
    case "$3" in
      schemas_bucket) echo demo-bucket ;;
      api_gateway_url) echo gw.example.test ;;
      api_key) echo FAKE-API-KEY-999 ;;
    esac ;;
esac
exit 0
STUB
cat > "$T/bin/gh" <<'STUB'
#!/bin/bash
echo "gh $*" >> "$STUB_LOG"
case "$*" in
  "api user -q .login") echo demo-owner ;;
  "api repos/demo-owner/event-schemas/contents/access.json?ref=main")
    [ -f "$STUB_DIR/repo-access" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    printf '{"content":"%s"}' "$(base64 < "$STUB_DIR/repo-access" | tr -d '\n')" ;;
  "api repos/demo-owner/event-schemas/git/ref/heads/main") echo '{}' ;;
  "api -X PUT repos/demo-owner/event-schemas/contents/access.json --input -")
    echo "PUT-TOKEN ${GH_TOKEN:-}" >> "$STUB_LOG.token"
    jq -r .content | base64 -d > "$STUB_DIR/repo-access" ;;
esac
exit 0
STUB
printf '#!/bin/bash\ncase "$*" in *tokeninfo*) echo "{}" ;; *) echo "{\\"error\\":{\\"message\\":\\"skip\\"}}" ;; esac\n' > "$T/bin/curl"
cat > "$T/bin/git" <<'STUB'
#!/bin/bash
case "$*" in
  "status --porcelain") [ -n "${STUB_DIRTY:-}" ] && echo " M install.sh" ;;
  "rev-parse --short HEAD") echo abc1234 ;;
esac
exit 0
STUB
chmod +x "$T/bin/"*

fresh() {
  D="$(mktemp -d "$T/case.XXXXXX")"
  mkdir -p "$D/terraform_backend" "$D/terraform_ui" "$D/stub"
  cp "$ROOT/install.sh" "$ROOT/ui-setup.sh" "$D/"
  printf '#!/bin/bash\necho "seed-samples $*" >> "$STUB_LOG"\nexit 3\n' > "$D/seed-samples.sh"
  chmod +x "$D/seed-samples.sh"
  : > "$D/calls"
  unset STUB_ACCOUNT STUB_NO_OUTPUTS STUB_DIRTY STUB_IMAGES
}
# run <args...>: the answers are the file $D/answers, one per line.
run() {
  OUT="$(cd "$D" && env -u GH_TOKEN -u GITHUB_TOKEN STUB_LOG="$D/calls" STUB_DIR="$D/stub" PATH="$T/bin:$PATH" TERM=xterm \
    bash ./install.sh "$@" < "$D/answers" 2>&1)"
  RC=$?
}
answer() { printf '%s\n' "$@" >> "$D/answers"; }
# The answers in the order of the questions; arguments are the parts that differ between cases.
start_gcs()    { : > "$D/answers"; answer n demo-project y "" "" "" ""; }
start_gitops() { : > "$D/answers"; answer y demo-project y "" ghp_FAKETOKEN123 "" "" "" "" "" "" ""; }
ui_part() { # <authorized users> [build the image? default n]
  answer y "" "" "" y demo.apps.googleusercontent.com y GOCSPX-fake "$1" "${2:-n}" y
}
ui() { cat "$D/terraform_ui/terraform.tfvars"; }

echo "GCS mode, new installation"
fresh; start_gcs; answer Admin@Example.com n y; ui_part "someone@example.com" y; run
check "finishes" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "DEPLOYMENT SUCCESSFUL"'
check "access.json in the bucket, with the admin only" 'jq -e ".admins == [\"admin@example.com\"]" "$D/stub/bucket-access" >/dev/null'
check "created with generation 0" 'grep -q "^gcloud storage cp --if-generation-match=0 .* gs://demo-bucket/_access/access.json$" "$D/calls"'
check "break-glass admin in the UI settings" 'ui | grep -q "^break_glass_admins = \[\"admin@example.com\"\]"'
check "access control off when refused, without the note" 'ui | grep -q "^access_control     = \"off\"" && ! echo "$OUT" | grep -q "no access yet"'
check "the image tag names the commit, in tfvars and the build" 'ui | grep -q "^streamlit_image_tag    = \"ui-multi-tenant-abc1234\"" && grep -q "^gcloud builds submit .*/event-validator-ui:ui-multi-tenant-abc1234 ./streamlit_ev$" "$D/calls" && ! grep -q ":latest" "$D/calls"'
check "the admin is added to the authorized users" 'ui | grep -q "^authorized_users       = \[\"user:someone@example.com\", \"user:admin@example.com\"\]"'
check "endpoint settings" 'ui | grep -q "^validator_gateway_host = \"gw.example.test\"" && ui | grep -q "^validator_api_key      = \"FAKE-API-KEY-999\"" && ui | grep -q "^validator_api_key_uid  = \"aaaa-1111\""'

echo "GCS mode: enforced when chosen, admin already authorized, Enter takes the gcloud account"
fresh; start_gcs; answer "" y y; ui_part "Owner@Example.com"; run
check "enforced" '[ $RC -eq 0 ] && ui | grep -q "^access_control     = \"enforced\""'
check "default admin" 'ui | grep -q "^break_glass_admins = \[\"owner@example.com\"\]"'
check "not listed twice" '[ "$(ui | grep "^authorized_users" | grep -o -i "owner@example.com" | wc -l | tr -d " ")" -eq 1 ]'

echo "new installation: access control is on by default, with a note at the end"
fresh; start_gcs; answer admin@example.com "" y; ui_part "someone@example.com"; run
check "Enter means enforced" '[ $RC -eq 0 ] && ui | grep -q "^access_control     = \"enforced\"" && echo "$OUT" | grep -q "others who sign in see"'
check "the end note" 'echo "$OUT" | sed -n "/DEPLOYMENT SUCCESSFUL/,\$p" | grep -q "no access yet.*Workspaces page"'

echo "a checkout with changes: the tag claims no commit"
fresh; STUB_DIRTY=1; export STUB_DIRTY
start_gcs; answer admin@example.com "" y; ui_part "someone@example.com" y; run
check "ui-local tag, built with the same one" '[ $RC -eq 0 ] && T_TAG="$(ui | awk -F\" "/^streamlit_image_tag/ {print \$2}")" && case "$T_TAG" in ui-local-[0-9]*) grep -q "event-validator-ui:$T_TAG " "$D/calls" ;; *) false ;; esac'
unset STUB_DIRTY

echo "a bad address is asked again; a service account is not offered"
fresh; STUB_ACCOUNT=robot@demo-project.iam.gserviceaccount.com; export STUB_ACCOUNT
start_gcs; answer "" "user:boss@example.com" "*@example.com" boss@example.com "" y; ui_part "someone@example.com"; run
check "takes the first usable one" '[ $RC -eq 0 ] && ui | grep -q "^break_glass_admins = \[\"boss@example.com\"\]"'
check "three refusals" '[ "$(echo "$OUT" | grep -c "Not a usable email address")" -eq 3 ]'
unset STUB_ACCOUNT

echo "end of input at the admin question: nothing is written"
fresh; start_gcs; answer "nope"; run
check "stops, no tfvars" '[ $RC -ne 0 ] && [ ! -e "$D/terraform_backend/terraform.tfvars" ]'

echo "an existing access.json is kept"
fresh; echo '{"version":1,"admins":["old@example.com"],"workspaces":{}}' > "$D/stub/bucket-access"
start_gcs; answer new@example.com "" y; ui_part "someone@example.com"; run
check "unchanged, no upload" '[ $RC -eq 0 ] && grep -q old@example.com "$D/stub/bucket-access" && ! grep -q "storage cp" "$D/calls"'

echo "GitOps mode: access.json in the repository, before Terraform"
fresh; start_gitops; answer admin@example.com "" y; ui_part "someone@example.com"; run
check "finishes" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "DEPLOYMENT SUCCESSFUL"'
check "created in the repository" 'jq -e ".admins == [\"admin@example.com\"]" "$D/stub/repo-access" >/dev/null'
check "with the installer's token" 'grep -q "PUT-TOKEN ghp_FAKETOKEN123" "$D/calls.token"'
check "before the backend apply" '[ "$(grep -n "PUT repos" "$D/calls" | cut -d: -f1)" -lt "$(grep -n "^terraform terraform_backend apply" "$D/calls" | cut -d: -f1)" ]'
check "nothing in the bucket" '[ ! -e "$D/stub/bucket-access" ] && ! grep -q "_access" "$D/calls"'

echo "manual mode (backend skipped, no outputs): asks for the endpoint"
fresh; STUB_NO_OUTPUTS=1; export STUB_NO_OUTPUTS
start_gcs; answer admin@example.com "" n demo-bucket "" ""; answer y "" "" "" y demo.apps.googleusercontent.com y GOCSPX-fake someone@example.com "https://gw.manual.test/" MANUAL-KEY-1 n y; run
check "takes what was typed" '[ $RC -eq 0 ] && ui | grep -q "^validator_gateway_host = \"gw.manual.test\"" && ui | grep -q "^validator_api_key      = \"MANUAL-KEY-1\""'
check "no uid without a state" 'ui | grep -q "^validator_api_key_uid  = \"\""'
check "the key is not printed before the final report" '! echo "$OUT" | sed "/DEPLOYMENT SUCCESSFUL/,\$d" | grep -q MANUAL-KEY-1'
unset STUB_NO_OUTPUTS

echo "--reinstall keeps access control and the break-glass admins"
fresh; printf 'access_control = "enforced"\nbreak_glass_admins = [\n  "old@example.com",\n]\n' > "$D/terraform_ui/terraform.tfvars"
: > "$D/answers"; answer reinstall n demo-project y "" "" "" "" new@example.com y; ui_part "someone@example.com"; run --reinstall
check "enforced stays, both admins" '[ $RC -eq 0 ] && ui | grep -q "^access_control     = \"enforced\"" && ui | grep -q "^break_glass_admins = \[\"new@example.com\", \"old@example.com\"\]"'
fresh; printf 'project_id = "demo-project"\n' > "$D/terraform_ui/terraform.tfvars"
: > "$D/answers"; answer reinstall n demo-project y "" "" "" "" new@example.com y; ui_part "someone@example.com"; run --reinstall
check "an installation without the setting stays off, without a question" '[ $RC -eq 0 ] && ui | grep -q "^access_control     = \"off\""'

echo "build skipped: the image must exist"
fresh; STUB_IMAGES=""; export STUB_IMAGES
start_gcs; answer admin@example.com "" y; ui_part "someone@example.com" n; run
check "no image, no build: stops before the UI apply" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "does not exist and was not built" && ! grep -q "^terraform terraform_ui apply -auto-approve" "$D/calls"'
fresh; STUB_IMAGES="v1.9.0"; export STUB_IMAGES
printf 'streamlit_image_tag = "v1.9.0"\n' > "$D/terraform_ui/terraform.tfvars"
: > "$D/answers"; answer reinstall n demo-project y "" "" "" "" new@example.com y; ui_part "someone@example.com" n; run --reinstall
check "reinstall without a build keeps the old image" '[ $RC -eq 0 ] && ui | grep -q "^streamlit_image_tag    = \"v1.9.0\"" && [ "$(ui | grep -c streamlit_image_tag)" -eq 1 ] && echo "$OUT" | grep -q "keeping the image of the existing installation"'
unset STUB_IMAGES

echo "load balancer: access control asked again, off by default"
fresh; start_gcs; answer admin@example.com "" y
answer y "" "" y "" y demo.apps.googleusercontent.com y GOCSPX-fake "someone@example.com" n y; run
check "off after the warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "not been tested with the Classic Load Balancer" && ui | grep -q "^access_control     = \"off\""'
fresh; start_gcs; answer admin@example.com "" y
answer y "" "" y y y demo.apps.googleusercontent.com y GOCSPX-fake "someone@example.com" n y; run
check "kept on when confirmed" '[ $RC -eq 0 ] && ui | grep -q "^access_control     = \"enforced\""'
fresh; start_gcs; answer admin@example.com "" y; ui_part "someone@example.com"; run
check "direct IAP: no extra question" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "Classic Load Balancer yet"'
fresh; printf 'access_control = "enforced"\nuse_classic_load_balancer = false\n' > "$D/terraform_ui/terraform.tfvars"
: > "$D/answers"; answer reinstall n demo-project y "" "" "" "" new@example.com y
answer y "" "" y "" y demo.apps.googleusercontent.com y GOCSPX-fake "someone@example.com" n y; run --reinstall
check "reinstall switching to the load balancer is asked too" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "not been tested with the Classic Load Balancer" && ui | grep -q "^access_control     = \"off\""'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
