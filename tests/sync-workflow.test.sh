#!/bin/bash
#
# Tests for the "Sync changed files to GCS" step and the access.json / workspaces.json checks of
# terraform_backend/templates/sync-to-gcs.yml. The step's script is taken from the template itself (so the tests follow the real text), the
# GitHub expressions are replaced with test values, and `gsutil` is a stub that keeps the bucket
# in a local directory. Nothing here talks to GitHub or GCP. Needs ruby (YAML parsing).
# Run: tests/sync-workflow.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMPLATE="$ROOT/terraform_backend/templates/sync-to-gcs.yml"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

command -v ruby >/dev/null || { echo "ruby is required"; exit 1; }

# The step's script, with the expressions the runner would fill in.
ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  step = wf["jobs"]["sync-to-gcs"]["steps"].find { |s| s["name"] == "Sync changed files to GCS" }
  abort "step not found" unless step
  print step["run"]
' "$TEMPLATE" > "$T/step.raw" || exit 1
sed -e 's/\${{ env\.GCS_BUCKET }}/test-bucket/g' -e 's/\${{ env\.SCHEMA_PATH }}/schemas/g' \
    -e 's/\${{ github\.sha }}/run-sha/g' "$T/step.raw" > "$T/step.sh"
if grep -q '\${{' "$T/step.sh"; then echo "unreplaced expression in the step:"; grep -n '\${{' "$T/step.sh"; exit 1; fi

# gsutil stub: the bucket gs://test-bucket is the directory $BUCKET_DIR.
mkdir -p "$T/stubs"
cat > "$T/stubs/gsutil" <<'STUB'
#!/bin/bash
echo "gsutil $*" >> "$STUB_CALLS"
prefix="gs://test-bucket/"
nomatch() { echo "CommandException: One or more URLs matched no objects." >&2; exit 1; }
case "$1" in
  cp) mkdir -p "$(dirname "$BUCKET_DIR/${3#$prefix}")"; cp "$2" "$BUCKET_DIR/${3#$prefix}" ;;
  rm) f="$BUCKET_DIR/${2#$prefix}"; [ -f "$f" ] || { echo "No URLs matched" >&2; exit 1; }; rm "$f" ;;
  ls)
    [ "${STUB_LS_FAIL:-0}" = 1 ] && { echo "AccessDeniedException: 403" >&2; exit 1; }
    pat="${2#$prefix}"
    case "$pat" in
      *'/**') dir="$BUCKET_DIR/${pat%/\*\*}"; [ -d "$dir" ] || nomatch
              out=$(cd "$BUCKET_DIR" && find "${pat%/\*\*}" -type f | sort | sed "s#^#$prefix#") ;;
      '**.json') out=$(cd "$BUCKET_DIR" && find . -name '*.json' -type f | sed 's#^\./##' | sort | sed "s#^#$prefix#") ;;
      *) out=$(cd "$BUCKET_DIR" && for f in $pat; do [ -f "$f" ] && echo "$prefix$f"; done) ;;
    esac
    [ -n "$out" ] || nomatch
    printf '%s\n' "$out" ;;
esac
STUB
# git stub: only `git ls-remote origin refs/heads/main`, answering $STUB_MAIN_SHA (the run's own
# commit, "run-sha", unless a test says otherwise).
cat > "$T/stubs/git" <<'STUB'
#!/bin/bash
[ "$1 $2 $3" = "ls-remote origin refs/heads/main" ] || exit 1
printf '%s\trefs/heads/main\n' "${STUB_MAIN_SHA:-run-sha}"
STUB
chmod +x "$T/stubs/gsutil" "$T/stubs/git"

# fresh: an empty checkout ($REPO) and bucket ($BUCKET).
fresh() {
  CASE="$(mktemp -d "$T/case.XXXXXX")"
  REPO="$CASE/repo"; BUCKET="$CASE/bucket"
  mkdir -p "$REPO/schemas" "$BUCKET"
  : > "$CASE/calls"
}
put()  { mkdir -p "$(dirname "$REPO/$1")"; echo '{}' > "$REPO/$1"; }     # file in the checkout
obj()  { mkdir -p "$(dirname "$BUCKET/$1")"; echo '{}' > "$BUCKET/$1"; } # object in the bucket
has()  { [ -f "$BUCKET/$1" ]; }
# run <force true|false> <changed files, one per line>
run() {
  OUT="$(cd "$REPO" && CHANGED_FILES="$2" FORCE_SYNC="$1" STUB_CALLS="$CASE/calls" BUCKET_DIR="$BUCKET" \
         RUNNER_TEMP="$CASE" PATH="$T/stubs:$PATH" bash -eo pipefail "$T/step.sh" 2>&1)"
  RC=$?
}

echo "uploads and removals (unchanged behaviour)"
fresh; put schemas/purchase.json; put schemas/team-a/login.json; obj old.json
run false "schemas/purchase.json
schemas/team-a/login.json
schemas/old.json"
check "exit 0" '[ $RC -eq 0 ]'
check "uploads default and workspace schemas" 'has purchase.json && has team-a/login.json'
check "removes a schema deleted from the repo" '! has old.json'

echo "the root repo.json is never removed"
fresh; obj repo.json; obj purchase.json
run false "schemas/repo.json"
check "root repo.json stays" 'has repo.json'
fresh; obj repo.json
run true ""
check "root repo.json stays on a force sync too" 'has repo.json'

echo "a whole workspace removed: its repo.json goes too, after its schemas"
fresh; put schemas/purchase.json; obj team-a/login.json; obj team-a/repo.json; obj repo.json
run false "schemas/team-a/login.json
schemas/team-a/repo.json"
check "exit 0" '[ $RC -eq 0 ]'
check "schema and registry removed" '! has team-a/login.json && ! has team-a/repo.json'
check "root repo.json untouched" 'has repo.json'
check "the registry is removed after the schema" '[ "$(grep -n "rm gs://test-bucket/team-a/repo.json" "$CASE/calls" | cut -d: -f1)" -gt "$(grep -n "rm gs://test-bucket/team-a/login.json" "$CASE/calls" | cut -d: -f1)" ]'

echo "a workspace folder of many files is checked once"
fresh; for i in 1 2 3 4 5; do obj team-a/s$i.json; done; obj team-a/repo.json
run false "schemas/team-a/s1.json
schemas/team-a/s2.json
schemas/team-a/s3.json
schemas/team-a/s4.json
schemas/team-a/s5.json
schemas/team-a/repo.json"
check "all removed" '! has team-a/s1.json && ! has team-a/s5.json && ! has team-a/repo.json'
check "the bucket is listed once for the workspace" '[ "$(grep -c "ls gs://test-bucket/team-a/\*\*" "$CASE/calls")" -eq 1 ]'

echo "only the registry removed while the workspace still has schemas: it stays"
fresh; put schemas/team-a/login.json; obj team-a/login.json; obj team-a/repo.json
run false "schemas/team-a/repo.json"
check "registry kept" 'has team-a/repo.json'

echo "workspace gone from the repo but other objects still in the bucket: registry kept"
fresh; obj team-a/manual.json; obj team-a/repo.json
run false "schemas/team-a/repo.json"
check "registry kept, says why" 'has team-a/repo.json && echo "$OUT" | grep -q "other objects under team-a/"'

echo "a failed bucket listing is not read as 'nothing else there'"
fresh; obj team-a/repo.json
STUB_LS_FAIL=1 run false "schemas/team-a/repo.json"
check "exit 0, registry kept, warning shown" '[ $RC -eq 0 ] && has team-a/repo.json && echo "$OUT" | grep -q "::warning::.*cannot list team-a/"'
fresh; obj sandbox-web/repo.json
STUB_LS_FAIL=1 run true ""
check "force sync: a failed listing is a warning, nothing removed" '[ $RC -eq 0 ] && has sandbox-web/repo.json && echo "$OUT" | grep -q "::warning::Could not look for orphaned"'

echo "force sync clears registries orphaned before this rule existed"
fresh; put schemas/purchase.json; put schemas/team-b/x.json; put schemas/team-b/repo.json
obj repo.json; obj sandbox-web/repo.json; obj team-b/repo.json; obj team-c/repo.json; obj team-c/manual.json
run true "schemas/purchase.json
schemas/team-b/x.json
schemas/team-b/repo.json"
check "exit 0" '[ $RC -eq 0 ]'
check "orphan registry removed" '! has sandbox-web/repo.json'
check "registry of an existing workspace kept" 'has team-b/repo.json'
check "registry with other objects in the bucket kept" 'has team-c/repo.json'
check "root repo.json kept" 'has repo.json'

echo "a normal push does not sweep old orphans"
fresh; obj sandbox-web/repo.json; put schemas/purchase.json
run false "schemas/purchase.json"
check "old orphan untouched without force sync" 'has sandbox-web/repo.json'

echo "a workspace removed over two pushes: repo.json first, schemas later"
fresh; put schemas/team-a/login.json; obj team-a/login.json; obj team-a/repo.json
run false "schemas/team-a/repo.json"
check "push 1 keeps the registry (schemas still there)" 'has team-a/repo.json'
rm "$REPO/schemas/team-a/login.json"
run false "schemas/team-a/login.json"
check "push 2 removes the schema and the orphaned registry" '! has team-a/login.json && ! has team-a/repo.json'

echo "only the run for the newest commit on main removes a registry"
fresh; obj team-a/repo.json
STUB_MAIN_SHA=newer-sha run false "schemas/team-a/repo.json"
check "an older run keeps it and says why" '[ $RC -eq 0 ] && has team-a/repo.json && echo "$OUT" | grep -q "a newer commit is on main"'

echo "an object that only looks like repo.json is another object"
fresh; obj team-a/repo.json; obj team-a/repoXjson
run false "schemas/team-a/repo.json"
check "registry kept" 'has team-a/repo.json'

echo "a workspace already empty in the bucket is not reported as a listing error"
fresh
run false "schemas/team-a/repo.json"
check "quiet, exit 0" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "cannot list"'

echo "a folder name with a space does not turn into other workspace names"
fresh; obj a/repo.json; obj team/repo.json
run false 'schemas/team a/repo.json
schemas/team a/x.json'
check "registries of 'a' and 'team' untouched" 'has a/repo.json && has team/repo.json'

echo "odd folder names are never acted on"
fresh; obj 'Bad Name/repo.json'
run false 'schemas/Bad Name/repo.json'
check "kept" 'has "Bad Name/repo.json"'

# --- "Check workspaces.json" (validate job) and the pull_request trigger ---------------------------
ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  step = wf["jobs"]["validate"]["steps"].find { |s| s["name"] == "Check workspaces.json" }
  abort "step not found" unless step
  print step["run"]
' "$TEMPLATE" > "$T/ws-step.sh" || exit 1
# run_ws <content | -> : run the step in a checkout whose root holds that workspaces.json (- = no file)
run_ws() {
  local dir; dir="$(mktemp -d "$T/ws.XXXXXX")"
  [ "$1" = "-" ] || printf '%s' "$1" > "$dir/workspaces.json"
  OUT="$(cd "$dir" && bash -eo pipefail "$T/ws-step.sh" 2>&1)"; RC=$?
}

echo "a rename request (workspaces.json only) triggers the checks on pull requests"
check "workspaces.json is a pull_request path" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit((wf[true] || wf[\"on\"])[\"pull_request\"][\"paths\"].include?(\"workspaces.json\"))' \"$TEMPLATE\""

echo "workspaces.json: a valid file passes"
run_ws '{"workspaces": [{"id": "demo-a", "name": "Demo A"}, {"id": "team_b"}], "note": "x"}'
check "exit 0" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "2 workspace(s), 0 problem(s)"'

echo "workspaces.json: no file passes (default only)"
run_ws -
check "exit 0" '[ $RC -eq 0 ]'

echo "workspaces.json: a hand-fixed merge conflict fails"
run_ws '{"workspaces": [
<<<<<<< HEAD
{"id": "demo-c", "name": "Demo C"}
=======
{"id": "demo-d", "name": "Demo D"}
>>>>>>> workspace/create/demo-d/20261228-120000
]}'
check "fails with not valid JSON" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "::error file=workspaces.json::not valid JSON"'

echo "workspaces.json: wrong shapes and bad entries fail, each reported"
run_ws '[{"id": "demo-a"}]'
check "a bare list fails" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "expected {"'
run_ws '{"workspaces": [{"id": "Demo"}, {"id": "default"}, {"id": "a"}, {"id": "a"}, "x", {"id": "b", "name": "  "}]}'
check "fails" '[ $RC -ne 0 ]'
check "uppercase id reported" 'echo "$OUT" | grep -q "entry 1: invalid workspace id \"Demo\""'
check "default reported" 'echo "$OUT" | grep -q "entry 2: invalid workspace id \"default\""'
check "duplicate reported" 'echo "$OUT" | grep -q "entry 4: workspace id a is listed twice"'
check "non-object reported" 'echo "$OUT" | grep -q "entry 5 is not an object"'
check "empty name reported" 'echo "$OUT" | grep -q "entry 6: the name must be non-empty text"'

echo "workspaces.json on main (push, manual run): problems are warnings, the sync is not held up"
for ev in push workflow_dispatch; do
  EVENT_NAME=$ev run_ws '{"workspaces": ['
  check "$ev: broken JSON is a warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=workspaces.json::not valid JSON" && ! echo "$OUT" | grep -q "::error"'
  EVENT_NAME=$ev run_ws '[]'
  check "$ev: wrong shape is a warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=workspaces.json::expected"'
  EVENT_NAME=$ev run_ws '{"workspaces": [{"id": "default"}]}'
  check "$ev: a bad entry is a warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=workspaces.json::entry 1" && ! echo "$OUT" | grep -q "::error"'
done
EVENT_NAME=pull_request run_ws '{"workspaces": [{"id": "default"}]}'
check "pull request: still fails" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "::error"'

# --- "Check workspace folder names" (validate job) ----------------------------------------------
ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  print wf["jobs"]["validate"]["steps"].find { |s| s["name"] == "Check workspace folder names" }["run"]
' "$TEMPLATE" | sed -e 's/\${{ env\.SCHEMA_PATH }}/schemas/g' > "$T/folders.sh"
# run_folders <event> <folder...>
run_folders() {
  local dir ev="$1" f; shift
  dir="$(mktemp -d "$T/folders.XXXXXX")"
  for f in "$@"; do mkdir -p "$dir/schemas/$f"; echo '{}' > "$dir/schemas/$f/x.json"; done
  OUT="$(cd "$dir" && EVENT_NAME="$ev" bash -eo pipefail "$T/folders.sh" 2>&1)"; RC=$?
}

echo "workspace folder names: strict on pull requests, warnings on main"
run_folders pull_request "Bad Name" default demo-a
check "pull request fails" '[ $RC -ne 0 ] && [ "$(echo "$OUT" | grep -c "^::error::")" -eq 2 ]'
for ev in push workflow_dispatch; do
  run_folders $ev "Bad Name" default demo-a
  check "$ev: two warnings, exit 0" '[ $RC -eq 0 ] && [ "$(echo "$OUT" | grep -c "^::warning::")" -eq 2 ] && ! echo "$OUT" | grep -q "::error"'
done
check "both checks get the event name" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit([\"Check workspace folder names\", \"Check workspaces.json\"].all? { |n| wf[\"jobs\"][\"validate\"][\"steps\"].find { |x| x[\"name\"] == n }.dig(\"env\", \"EVENT_NAME\") == \"\${{ github.event_name }}\" })' \"$TEMPLATE\""

echo "JSON syntax: a broken file in a folder that is not a workspace does not stop the sync"
ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  step = wf["jobs"]["validate"]["steps"].find { |s| s["name"] == "Validate JSON syntax" }
  abort "step not found" unless step
  print step["run"]
' "$TEMPLATE" | sed -e 's/\${{ env\.SCHEMA_PATH }}/schemas/g' > "$T/syntax.sh"
dir="$(mktemp -d "$T/syntax.XXXXXX")"; mkdir -p "$dir/schemas/Old" "$dir/schemas/demo-a"
echo '{"broken":' > "$dir/schemas/Old/x.json"; echo '{}' > "$dir/schemas/demo-a/y.json"; echo '{}' > "$dir/schemas/z.json"
OUT="$(cd "$dir" && bash -eo pipefail "$T/syntax.sh" 2>&1)"; RC=$?
check "a broken file outside the workspaces is skipped" '[ $RC -eq 0 ] && ! echo "$OUT" | grep -q "schemas/Old/x.json"'
echo '{"broken":' > "$dir/schemas/demo-a/y.json"
OUT="$(cd "$dir" && bash -eo pipefail "$T/syntax.sh" 2>&1)"; RC=$?
check "a broken file in a workspace still fails" '[ $RC -ne 0 ]'

echo "files in a badly named folder are not uploaded; the rest of the push is"
fresh; put schemas/_access/access.json; put schemas/default/a.json; put "schemas/Bad Name/b.json"; put schemas/demo-a/c.json
run false "schemas/_access/access.json
schemas/default/a.json
schemas/Bad Name/b.json
schemas/demo-a/c.json"
check "exit 0, the good file arrives" '[ $RC -eq 0 ] && has demo-a/c.json'
check "the others do not" '! has _access/access.json && ! has default/a.json && ! has "Bad Name/b.json"'
check "each is named" '[ "$(echo "$OUT" | grep -c "::warning::Not syncing")" -eq 3 ]'

echo "a file removed from a badly named folder does not delete the bucket object (the live access list)"
fresh; obj _access/access.json; obj "Bad Name/b.json"; obj demo-a/gone.json
run false "schemas/_access/access.json
schemas/Bad Name/b.json
schemas/demo-a/gone.json"
check "the access list and the other object stay" 'has _access/access.json && has "Bad Name/b.json"'
check "a real workspace file is still deleted" '[ $RC -eq 0 ] && ! has demo-a/gone.json'

# --- "Check access.json" (check-access job) --------------------------------------------------------
# The full rule set is compared with the UI's parser in streamlit_ev/tests/test_ci_access_parity.py.
ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  step = wf["jobs"]["check-access"]["steps"].find { |s| s["name"] == "Check access.json" }
  abort "step not found" unless step
  print step["run"]
' "$TEMPLATE" > "$T/access-step.sh" || exit 1
# run_access <access.json | -> [workspaces.json]
run_access() {
  local dir; dir="$(mktemp -d "$T/access.XXXXXX")"
  [ "$1" = "-" ] || printf '%s' "$1" > "$dir/access.json"
  [ -z "${2:-}" ] || printf '%s' "$2" > "$dir/workspaces.json"
  OUT="$(cd "$dir" && EVENT_NAME="${EVENT_NAME:-pull_request}" bash -eo pipefail "$T/access-step.sh" 2>&1)"; RC=$?
}

echo "an access change request (access.json only) triggers the checks on pull requests"
check "access.json is a pull_request path" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit((wf[true] || wf[\"on\"])[\"pull_request\"][\"paths\"].include?(\"access.json\"))' \"$TEMPLATE\""

echo "access.json: a valid file passes"
run_access '{"version": 1, "admins": ["admin@example.com"], "workspaces": {"default": {"members": []}, "demo-a": {"members": ["a@example.com", "*@agency.example.com"]}}}' \
           '{"workspaces": [{"id": "demo-a"}]}'
check "exit 0, no warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "2 workspace list(s), 0 problem(s)" && ! echo "$OUT" | grep -q "::warning"'

echo "access.json: no file passes"
run_access -
check "exit 0" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "access lists are not set up"'

echo "access.json: a list for an unknown workspace is a warning only"
run_access '{"version": 1, "admins": ["admin@example.com"], "workspaces": {"team-a": {"members": []}}}'
check "exit 0 with a warning" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=access.json::workspace team-a is not listed"'

echo "access.json: bad files fail"
run_access '{"version": 1,'
check "broken JSON" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "::error file=access.json::not valid JSON"'
run_access '{"version": 1, "admins": [], "workspaces": {"Demo": {"members": []}, "demo-a": {"members": ["*@gmail.com", "bob"]}, "team-a": {"member": []}}}'
check "fails" '[ $RC -ne 0 ]'
check "empty admins reported" 'echo "$OUT" | grep -q "\`admins\` must not be empty"'
check "bad id reported" 'echo "$OUT" | grep -q "is not a valid workspace id"'
check "public domain reported" 'echo "$OUT" | grep -q "workspace demo-a, entry 1: a whole public email domain"'
check "bad address reported" 'echo "$OUT" | grep -q "workspace demo-a, entry 2: .*not a complete email address"'
check "typo key reported" 'echo "$OUT" | grep -q "workspace team-a has an unknown key"'
run_access '{"version": 1, "admins": ["a@example.com"], "admins": ["b@example.com"], "workspaces": {}}'
check "duplicate key" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "appears twice"'
run_access '{"version": 1, "admins": ["a\n::warning::x"], "workspaces": {}}'
check "an entry cannot start another workflow command" '[ $RC -ne 0 ] && ! echo "$OUT" | grep -q "^::warning"'

echo "access.json on main (push): problems are warnings, the job passes"
EVENT_NAME=push run_access '{"version": 1,'
check "broken JSON is a warning on push" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=access.json::not valid JSON" && ! echo "$OUT" | grep -q "::error"'
EVENT_NAME=push run_access '{"version": 1, "admins": [], "workspaces": {"Demo": {"members": []}}}'
check "rule problems are warnings on push, with a hint" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "::warning file=access.json::.*admins" && echo "$OUT" | grep -q "fix it in a pull request" && ! echo "$OUT" | grep -q "::error"'

echo "the access check is its own job: the schema sync does not wait for it"
check "own job named Check access lists" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(wf[\"jobs\"][\"check-access\"][\"name\"] == \"Check access lists\")' \"$TEMPLATE\""
check "not in the validate job" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(wf[\"jobs\"][\"validate\"][\"steps\"].none? { |s| s[\"name\"] == \"Check access.json\" })' \"$TEMPLATE\""
check "sync does not need it" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(!Array(wf[\"jobs\"][\"sync-to-gcs\"][\"needs\"]).include?(\"check-access\"))' \"$TEMPLATE\""
check "the PR summary waits for it" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(Array(wf[\"jobs\"][\"notify-on-pr\"][\"needs\"]).include?(\"check-access\"))' \"$TEMPLATE\""
check "the event decides the level" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); s = wf[\"jobs\"][\"check-access\"][\"steps\"].find { |x| x[\"name\"] == \"Check access.json\" }; exit(s[\"env\"][\"EVENT_NAME\"] == \"\${{ github.event_name }}\")' \"$TEMPLATE\""
check "a direct commit of access.json runs the workflow" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit((wf[true] || wf[\"on\"])[\"push\"][\"paths\"].include?(\"access.json\"))' \"$TEMPLATE\""

# --- Pull requests without schema changes (workflow update, CODEOWNERS) and branch protection --------
echo "a pull request that changes only .github/ or README.md still reports the required checks"
for p in '.github/**' 'README.md'; do
  check "$p is a pull_request path, not a push path" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); on = wf[true] || wf[\"on\"]; exit(on[\"pull_request\"][\"paths\"].include?(ARGV[1]) && !on[\"push\"][\"paths\"].include?(ARGV[1]))' \"$TEMPLATE\" '$p'"
done
check "the check jobs are never skipped" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(%w[validate check-access].none? { |j| wf[\"jobs\"][j].key?(\"if\") })' \"$TEMPLATE\""
check "sync never runs on a pull request" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); exit(wf[\"jobs\"][\"sync-to-gcs\"][\"if\"].include?(\"github.event_name != \x27pull_request\x27\"))' \"$TEMPLATE\""

ruby -ryaml -e '
  wf = YAML.load_file(ARGV[0])
  print wf["jobs"]["detect-changes"]["steps"].find { |s| s["name"] == "Detect changed schema files" }["run"]
' "$TEMPLATE" | sed -e 's/\${{ github\.event_name }}/pull_request/g' -e 's/\${{ inputs\.force_sync }}//g' \
    -e 's/\${{ github\.event\.pull_request\.base\.sha }}/base-sha/g' -e 's/\${{ github\.event\.before }}//g' \
    -e 's/\${{ env\.SCHEMA_PATH }}/schemas/g' -e 's/\${{ github\.sha }}/run-sha/g' > "$T/detect.sh"
# A diff limited to the schema pathspecs is empty for such a pull request.
mkdir -p "$T/nodiff"; printf '#!/bin/bash\nexit 0\n' > "$T/nodiff/git"; chmod +x "$T/nodiff/git"
: > "$T/gh-output"
OUT="$(GITHUB_OUTPUT="$T/gh-output" PATH="$T/nodiff:$PATH" bash -eo pipefail "$T/detect.sh" 2>&1)"; RC=$?
check "no schema changes: the step passes and reports none" '[ $RC -eq 0 ] && grep -qx "has_changes=false" "$T/gh-output"'

echo "branch protection requires both check jobs, by their names"
check "required contexts equal the job names" "ruby -ryaml -e 'wf = YAML.load_file(ARGV[0]); line = File.read(ARGV[1])[/^\\s*contexts\\s*=\\s*\\[(.*)\\]/, 1]; exit(line.to_s.scan(/\"([^\"]+)\"/).flatten == %w[validate check-access].map { |j| wf[\"jobs\"][j][\"name\"] })' \"$TEMPLATE\" \"$ROOT/terraform_backend/github_sync.tf\""

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
