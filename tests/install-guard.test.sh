#!/bin/bash
#
# Tests for the existing-installation guard at the top of install.sh. Each case runs a copy of the
# installer in an empty temp directory with no input, so it stops at its first question: nothing
# is installed and no cloud command runs.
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

# fresh: a new directory with a copy of the installer; $D is its path.
fresh() {
  D="$(mktemp -d "$T/case.XXXXXX")"
  mkdir -p "$D/terraform_backend" "$D/terraform_ui"
  cp "$ROOT/install.sh" "$D/install.sh"
}
# run <stdin-file|-> <args...>: output in $OUT, exit code in $RC
run() {
  local input="$1"; shift
  [ "$input" = "-" ] && input=/dev/null
  OUT="$(cd "$D" && TERM=xterm bash ./install.sh "$@" < "$input" 2>&1)"
  RC=$?
}
BANNER="Setup Wizard"
REFUSED="already contains an installation"

echo "clean directory: the guard lets the installer start"
fresh; run -
check "no refusal" '! echo "$OUT" | grep -q "$REFUSED"'
check "the wizard starts" 'echo "$OUT" | grep -q "$BANNER"'

echo "existing installation is refused, nothing is touched"
fresh; printf 'github_token = "SECRET-1"\n' > "$D/terraform_backend/terraform.tfvars"; run -
check "refuses with exit 1" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "$REFUSED"'
check "names what it found" 'echo "$OUT" | grep -q "terraform_backend/terraform.tfvars"'
check "points to the upgrade route and the escape hatch" 'echo "$OUT" | grep -q "update-workflows.sh" && echo "$OUT" | grep -q -- "--reinstall"'
check "does not start the wizard" '! echo "$OUT" | grep -q "$BANNER"'
check "the tfvars file is unchanged" '[ "$(cat "$D/terraform_backend/terraform.tfvars")" = "github_token = \"SECRET-1\"" ]'
check "the secret is not printed" '! echo "$OUT" | grep -q "SECRET-1"'
check "no backup was made" '! ls "$D"/terraform_backend/terraform.bak-* >/dev/null 2>&1'

fresh; printf 'project_id = "p"\n' > "$D/terraform_ui/terraform.tfvars"; run -
check "a UI tfvars alone also counts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform_ui/terraform.tfvars"'

fresh; printf '{"version":4,"resources":[{"type":"google_storage_bucket","name":"x"}]}\n' > "$D/terraform_backend/terraform.tfstate"; run -
check "a Terraform state with resources counts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "terraform.tfstate"'

fresh; printf '{"version":4,"resources":[]}\n' > "$D/terraform_backend/terraform.tfstate"; run -
check "an empty state does not count" '! echo "$OUT" | grep -q "$REFUSED"'

echo "--reinstall: asks for confirmation, then backs up"
fresh; printf 'github_token = "SECRET-2"\n' > "$D/terraform_backend/terraform.tfvars"; printf 'project_id = "p"\n' > "$D/terraform_ui/terraform.tfvars"
run - --reinstall
check "without the confirmation word it aborts" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Aborted"'
check "no backup and no wizard" '! ls "$D"/terraform_backend/terraform.bak-* >/dev/null 2>&1 && ! echo "$OUT" | grep -q "$BANNER"'
check "says what would be lost" 'echo "$OUT" | grep -q "OVER the live ones"'

echo wrong > "$D/answer"; run "$D/answer" --reinstall
check "a wrong word aborts too" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Aborted"'

echo reinstall > "$D/answer"; run "$D/answer" --reinstall
check "the confirmation word continues to the wizard" 'echo "$OUT" | grep -q "$BANNER"'
BK="$(ls "$D"/terraform_backend/terraform.bak-*.tfvars 2>/dev/null | head -1)"
UBK="$(ls "$D"/terraform_ui/terraform.bak-*.tfvars 2>/dev/null | head -1)"
check "both files are backed up with the same content" '[ -n "$BK" ] && [ -n "$UBK" ] && [ "$(cat "$BK")" = "github_token = \"SECRET-2\"" ] && [ "$(cat "$UBK")" = "project_id = \"p\"" ]'
check "backups are private (600)" '[ "$(stat -f %Lp "$BK" 2>/dev/null || stat -c %a "$BK")" = "600" ]'
check "the backup name matches the *.tfvars ignore rule" 'case "$BK" in *.tfvars) true ;; *) false ;; esac'
check "the originals are untouched before the wizard writes anything" '[ "$(cat "$D/terraform_backend/terraform.tfvars")" = "github_token = \"SECRET-2\"" ]'
check "the secret is not printed" '! echo "$OUT" | grep -q "SECRET-2"'

echo "options"
fresh; run - --nonsense
check "unknown option fails with 2" '[ $RC -eq 2 ]'
fresh; run - --help
check "help exits 0 and shows the usage" '[ $RC -eq 0 ] && echo "$OUT" | grep -q "Usage: ./install.sh"'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
