#!/bin/bash
#
# Tests for the existing-installation guard at the top of install.sh. Each case runs a copy of the
# installer in an empty temp directory with no input, so it stops at its first question. The tools
# the installer would call (gcloud, terraform, gh, jq) are replaced by stubs that record any call:
# a case fails if the installer reached for one of them.
# Run: tests/install-guard.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

# Stubs for the cloud tools: they only record that they were called.
mkdir -p "$T/stubs"
for tool in gcloud terraform gh jq; do
  printf '#!/bin/bash\necho "%s $*" >> "$STUB_CALLS"\nexit 1\n' "$tool" > "$T/stubs/$tool"
  chmod +x "$T/stubs/$tool"
done

# fresh: a new directory with a copy of the installer; $D is its path.
fresh() {
  D="$(mktemp -d "$T/case.XXXXXX")"
  mkdir -p "$D/terraform_backend" "$D/terraform_ui"
  cp "$ROOT/install.sh" "$D/install.sh"
  : > "$D/calls"
}
# run <stdin-file|-> <args...>: output in $OUT, exit code in $RC. Runs from inside $D.
run() {
  local input="$1"; shift
  [ "$input" = "-" ] && input=/dev/null
  OUT="$(cd "$D" && STUB_CALLS="$D/calls" PATH="$T/stubs:$PATH" TERM=xterm bash ./install.sh "$@" < "$input" 2>&1)"
  RC=$?
}
# runfrom <dir> <stdin-file|-> <args...>: the same installer, started from another directory
runfrom() {
  local dir="$1" input="$2"; shift 2
  [ "$input" = "-" ] && input=/dev/null
  OUT="$(cd "$dir" && STUB_CALLS="$D/calls" PATH="$T/stubs:$PATH" TERM=xterm bash "$D/install.sh" "$@" < "$input" 2>&1)"
  RC=$?
}
no_cloud_calls() { [ ! -s "$D/calls" ]; }
# The state file formats Terraform writes: managed resource / data source only / outputs only.
state_managed()   { printf '{\n  "version": 4,\n  "resources": [\n    {\n      "mode": "managed",\n      "type": "google_storage_bucket",\n      "name": "bucket"\n    }\n  ]\n}\n' > "$1"; }
state_seeded()    { printf '{\n  "resources": [\n    {\n      "mode": "managed",\n      "type": "google_storage_bucket_object",\n      "name": "ga4_repo_json"\n    }\n  ]\n}\n' > "$1"; }
state_data_only() { printf '{\n  "resources": [\n    {\n      "mode": "data",\n      "type": "google_project",\n      "name": "project"\n    }\n  ]\n}\n' > "$1"; }
state_outputs()   { printf '{\n  "version": 4,\n  "outputs": {\n    "x": {\n      "value": "v",\n      "type": "string"\n    }\n  },\n  "resources": []\n}\n' > "$1"; }

BANNER="Setup Wizard"
REFUSED="already contains an installation"

echo "clean directory: the guard lets the installer start"
fresh; run -
check "no refusal" '! echo "$OUT" | grep -q "$REFUSED"'
check "the wizard starts" 'echo "$OUT" | grep -q "$BANNER"'
check "no cloud tool was called" 'no_cloud_calls'

echo "existing installation is refused, nothing is touched"
fresh; printf 'github_token = "SECRET-1"\n' > "$D/terraform_backend/terraform.tfvars"; run -
check "refuses with exit 1" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "$REFUSED"'
check "names what it found" 'echo "$OUT" | grep -q "terraform_backend/terraform.tfvars"'
check "points to the upgrade route, the interrupted-install case and the escape hatch" 'echo "$OUT" | grep -q "update-workflows.sh" && echo "$OUT" | grep -q "interrupted" && echo "$OUT" | grep -q -- "--reinstall"'
check "does not start the wizard" '! echo "$OUT" | grep -q "$BANNER"'
check "the tfvars file is unchanged" '[ "$(cat "$D/terraform_backend/terraform.tfvars")" = "github_token = \"SECRET-1\"" ]'
check "the secret is not printed" '! echo "$OUT" | grep -q "SECRET-1"'
check "no backup was made" '! ls "$D"/terraform_backend/terraform.bak-* >/dev/null 2>&1'
check "no cloud tool was called" 'no_cloud_calls'

fresh; printf 'project_id = "p"\n' > "$D/terraform_ui/terraform.tfvars"; run -
check "a UI tfvars alone also counts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform_ui/terraform.tfvars"'

echo "state files: only managed resources count"
fresh; state_managed "$D/terraform_backend/terraform.tfstate"; run -
check "a backend state with resources counts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform_backend/terraform.tfstate"'
fresh; state_managed "$D/terraform_ui/terraform.tfstate"; run -
check "a UI state with resources counts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform_ui/terraform.tfstate"'
fresh; printf '{"version":4,"resources":[]}\n' > "$D/terraform_backend/terraform.tfstate"; run -
check "an empty state does not count" '! echo "$OUT" | grep -q "$REFUSED"'
fresh; state_outputs "$D/terraform_backend/terraform.tfstate"; run -
check "a state with only outputs does not count" '! echo "$OUT" | grep -q "$REFUSED"'
fresh; state_data_only "$D/terraform_backend/terraform.tfstate"; run -
check "a state with only data sources does not count" '! echo "$OUT" | grep -q "$REFUSED"'

echo "the guard looks at the directory it writes to, wherever it is started from"
fresh; printf 'project_id = "p"\n' > "$D/terraform_backend/terraform.tfvars"; ELSEWHERE="$(mktemp -d "$T/elsewhere.XXXXXX")"
runfrom "$ELSEWHERE" -
check "started from another directory: still refused" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "$REFUSED"'
fresh; ELSEWHERE="$(mktemp -d "$T/elsewhere.XXXXXX")"; mkdir -p "$ELSEWHERE/terraform_backend"; printf 'x = 1\n' > "$ELSEWHERE/terraform_backend/terraform.tfvars"
runfrom "$ELSEWHERE" -
check "an installation in the caller's directory is not what the installer works on" '! echo "$OUT" | grep -q "$REFUSED"'
check "and its files are untouched" '[ "$(cat "$ELSEWHERE/terraform_backend/terraform.tfvars")" = "x = 1" ]'

echo "--reinstall: asks for confirmation, then backs up"
fresh; printf 'github_token = "SECRET-2"\n' > "$D/terraform_backend/terraform.tfvars"; printf 'project_id = "p"\n' > "$D/terraform_ui/terraform.tfvars"
state_seeded "$D/terraform_backend/terraform.tfstate"
run - --reinstall
check "without the confirmation word it aborts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Aborted"'
check "no backup and no wizard" '! ls "$D"/terraform_backend/terraform.bak-* >/dev/null 2>&1 && ! echo "$OUT" | grep -q "$BANNER"'
check "with sample data deployed it says the live schemas are overwritten and NOT backed up" 'echo "$OUT" | grep -q "OVER the live ones" && echo "$OUT" | grep -q "NOT backed up"'

echo wrong > "$D/answer"; run "$D/answer" --reinstall
check "a wrong word aborts too" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Aborted"'

echo reinstall > "$D/answer"; run "$D/answer" --reinstall
check "the confirmation word continues to the wizard" 'echo "$OUT" | grep -q "$BANNER"'
BK="$(ls "$D"/terraform_backend/terraform.bak-*.tfvars 2>/dev/null | head -1)"
UBK="$(ls "$D"/terraform_ui/terraform.bak-*.tfvars 2>/dev/null | head -1)"
SBK="$(ls "$D"/terraform_backend/terraform.bak-*.tfstate 2>/dev/null | head -1)"
check "both tfvars files are backed up with the same content" '[ -n "$BK" ] && [ -n "$UBK" ] && [ "$(cat "$BK")" = "github_token = \"SECRET-2\"" ] && [ "$(cat "$UBK")" = "project_id = \"p\"" ]'
check "the Terraform state is backed up too" '[ -n "$SBK" ] && cmp -s "$SBK" "$D/terraform_backend/terraform.tfstate"'
check "backups are private (mode 600)" '[ -n "$(find "$BK" -perm 600 2>/dev/null)" ] && [ -n "$(find "$SBK" -perm 600 2>/dev/null)" ]'
check "the backup names match the ignore rules" 'case "$BK" in *.tfvars) true ;; *) false ;; esac && case "$SBK" in *.tfstate) true ;; *) false ;; esac'
check "the originals are untouched before the wizard writes anything" '[ "$(cat "$D/terraform_backend/terraform.tfvars")" = "github_token = \"SECRET-2\"" ]'
check "the secret is not printed" '! echo "$OUT" | grep -q "SECRET-2"'
check "no cloud tool was called" 'no_cloud_calls'

echo "--reinstall of a world-readable tfvars: the backup is private from the start"
fresh; printf 'github_token = "SECRET-3"\n' > "$D/terraform_backend/terraform.tfvars"; chmod 644 "$D/terraform_backend/terraform.tfvars"
echo reinstall > "$D/answer"; run "$D/answer" --reinstall
BK="$(ls "$D"/terraform_backend/terraform.bak-*.tfvars 2>/dev/null | head -1)"
check "the backup is 600 although the source is 644" '[ -n "$BK" ] && [ -n "$(find "$BK" -perm 600)" ]'

echo "--reinstall without sample data in the state: says nothing live is overwritten"
fresh; printf 'project_id = "p"\n' > "$D/terraform_backend/terraform.tfvars"; state_managed "$D/terraform_backend/terraform.tfstate"
run - --reinstall
check "reassures instead of warning" 'echo "$OUT" | grep -q "no live schemas are overwritten" && ! echo "$OUT" | grep -q "OVER the live ones"'

echo "options"
fresh; run - --nonsense
check "unknown option fails with 2 and shows the usage" '[ $RC -eq 2 ] && echo "$OUT" | grep -q "Usage: ./install.sh"'
fresh; run - --help
check "help exits 0 and shows the usage" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Usage: ./install.sh"'
check "help is only the usage (no script code)" '! echo "$OUT" | grep -q "set -e"'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
