#!/bin/bash
#
# Tests for update-workflows.sh with a fake `gh`: nothing here talks to GitHub.
# Run: tests/update-workflows.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/update-workflows.sh"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

mkdir -p "$T/bin" "$T/templates" "$T/remote"
cat > "$T/tfvars" <<'EOF'
github_token       = "FAKE-TOKEN-123"
schema_repo_owner  = "o"
schema_repo_name   = "r"
EOF

# A fake gh: serves files from $STUB_REMOTE, logs every call to $STUB_LOG. Failures are switched on
# with STUB_* variables (see the cases below).
cat > "$T/bin/gh" <<'EOF'
#!/bin/bash
echo "CALL $* | token=${GH_TOKEN:-none}" | sed 's/token=.\{1,\}/token=set/;s/token=none/token=none/' >> "$STUB_LOG"
echo "TOKENVALUE ${GH_TOKEN:-}" >> "$STUB_LOG.token"
shift
method=GET; path=""; input=0
while [ $# -gt 0 ]; do
  case "$1" in
    -X) method="$2"; shift 2 ;;
    --input) input=1; shift 2 ;;
    *) path="$1"; shift ;;
  esac
done
if [ "$input" -eq 1 ]; then echo "BODY $method $path $(cat)" >> "$STUB_LOG"; fi
base="${STUB_BASE:-main}"
case "$method $path" in
  "GET repos/o/r") echo "{\"default_branch\":\"$base\"}" ;;
  "GET repos/o/r/contents/.github/workflows/"*)
    if [ -n "${STUB_READ_ERROR:-}" ]; then echo "gh: Internal Server Error (HTTP 500)" >&2; exit 1; fi
    file="${path#repos/o/r/contents/.github/workflows/}"; file="${file%%\?*}"
    if [ -f "$STUB_REMOTE/$file" ]; then
      printf '{"sha":"sha-%s","content":"%s"}' "$file" "$(base64 < "$STUB_REMOTE/$file" | awk '{printf "%s\\n", $0}')"
    else
      echo "gh: Not Found (HTTP 404)" >&2; exit 1
    fi ;;
  "GET repos/o/r/git/ref/heads/$base") echo '{"object":{"sha":"base-sha"}}' ;;
  "GET repos/o/r/git/ref/heads/chore/update-workflows-"*)
    if [ -n "${STUB_PROBE_ERROR:-}" ]; then echo "gh: Forbidden (HTTP 403)" >&2; exit 1; fi
    if [ -n "${STUB_BRANCH_EXISTS:-}" ]; then echo '{"object":{"sha":"x"}}'; else echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi ;;
  "POST repos/o/r/git/refs") echo '{}' ;;
  "PUT repos/o/r/contents/"*)
    n=$(( $(cat "$STUB_LOG.puts" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_LOG.puts"
    if [ "$n" = "${STUB_PUT_FAIL_AT:-0}" ]; then echo "gh: Forbidden (HTTP 403)" >&2; exit 1; fi
    echo '{}' ;;
  "DELETE repos/o/r/git/refs/heads/chore/update-workflows-"*) echo '' ;;
  "POST repos/o/r/pulls")
    if [ -n "${STUB_PR_NULL:-}" ]; then echo '{}'; else echo '{"html_url":"https://example.test/pr/1"}'; fi ;;
  *) echo "stub: unexpected $method $path" >&2; exit 1 ;;
esac
EOF
chmod +x "$T/bin/gh"

reset() {
  rm -f "$T/templates/"* "$T/remote/"* "$T/log" "$T/log.puts" "$T/log.token"
  printf 'sync: new\n' > "$T/templates/sync-to-gcs.yml"
  printf 'migrate: new\n' > "$T/templates/migrate-default.yml"
  unset STUB_BRANCH_EXISTS STUB_READ_ERROR STUB_PROBE_ERROR STUB_PUT_FAIL_AT STUB_PR_NULL STUB_BASE
}

# run <args...>: output in $OUT, exit code in $RC, calls in $T/log. Optional: TOKEN_ENV="GH_TOKEN=x ..."
run() {
  # shellcheck disable=SC2086
  OUT="$(env PATH="$T/bin:$PATH" STUB_LOG="$T/log" STUB_REMOTE="$T/remote" \
    EV_TEMPLATE_DIR="$T/templates" EV_TFVARS="${TFVARS_OVERRIDE:-$T/tfvars}" GH_TOKEN= GITHUB_TOKEN= \
    ${TOKEN_ENV:-} \
    STUB_BRANCH_EXISTS="${STUB_BRANCH_EXISTS:-}" STUB_READ_ERROR="${STUB_READ_ERROR:-}" \
    STUB_PROBE_ERROR="${STUB_PROBE_ERROR:-}" STUB_PUT_FAIL_AT="${STUB_PUT_FAIL_AT:-}" \
    STUB_PR_NULL="${STUB_PR_NULL:-}" STUB_BASE="${STUB_BASE:-}" \
    "$SCRIPT" "$@" < "${STDIN:-/dev/null}" 2>&1)"
  RC=$?
  touch "$T/log"
}
writes()  { grep -c -E "^BODY (POST|PUT) " "$T/log"; }
deletes() { grep -c -E "^CALL api -X DELETE " "$T/log"; }
# jq over the JSON body of the logged calls: bodies <METHOD> <path fragment> <jq filter>
bodies()  { grep -E "^BODY $1 [^ ]*$2" "$T/log" | sed -E 's/^BODY [A-Z]+ [^ ]+ //' | jq -r "$3"; }

echo "up to date: reports it and changes nothing"
reset; cp "$T/templates/sync-to-gcs.yml" "$T/remote/"
run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "says nothing to update" 'echo "$OUT" | grep -q "Nothing to update"'
check "no writes" '[ "$(writes)" -eq 0 ]'

echo "differs, no --apply: report only"
reset; printf 'sync: old\n' > "$T/remote/sync-to-gcs.yml"
run
check "exit 0" '[ $RC -eq 0 ]'
check "lists the file as differing" 'echo "$OUT" | grep -q "sync-to-gcs.yml *differs"'
check "no writes" '[ "$(writes)" -eq 0 ]'

echo "old workflow that only syncs the root: explains the consequence"
reset; printf 'find x -maxdepth 1 -name "*.json"\n' > "$T/remote/sync-to-gcs.yml"
run
check "warns about workspace folders" 'echo "$OUT" | grep -q "NOT uploaded"'

echo "missing file with --apply --yes: branch, file without sha, pull request"
reset
run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "prints the PR url" 'echo "$OUT" | grep -q "https://example.test/pr/1"'
check "creates the branch from the compared commit" '[ "$(bodies POST git/refs ".sha")" = "base-sha" ]'
NEWBRANCH="$(bodies POST git/refs '.ref' | sed 's#refs/heads/##')"
check "the branch is a chore/update-workflows-* branch" 'echo "$NEWBRANCH" | grep -q "^chore/update-workflows-"'
check "every file goes to that branch, none to the default branch" '[ "$(bodies PUT contents ".branch" | sort -u)" = "$NEWBRANCH" ]'
check "no sha for a new file" '[ "$(bodies PUT contents ".sha // \"none\"")" = "none" ]'
check "the content is the template" '[ "$(bodies PUT contents ".content")" = "$(printf "sync: new\n" | base64 | tr -d "\n")" ]'
check "one pull request, from the new branch into the default branch" '[ "$(bodies POST pulls ".head" | grep -c .)" -eq 1 ] && [ "$(bodies POST pulls ".head")" = "$NEWBRANCH" ] && [ "$(bodies POST pulls ".base")" = "main" ]'
check "nothing is deleted on success" '[ "$(deletes)" -eq 0 ]'

echo "default branch with another name"
reset; printf 'sync: old\n' > "$T/remote/sync-to-gcs.yml"; STUB_BASE=develop
run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "the PR targets that branch" '[ "$(bodies POST pulls ".base")" = "develop" ]'
check "the branch is cut from it" 'grep -q "heads/develop" "$T/log"'

echo "differs with --apply --yes: update carries the existing sha"
reset; printf 'sync: old\n' > "$T/remote/sync-to-gcs.yml"
run --apply --yes
check "exit 0" '[ $RC -eq 0 ]'
check "sha of the old file is sent" '[ "$(bodies PUT contents ".sha")" = "sha-sync-to-gcs.yml" ]'

echo "migrate workflow only with --with-migrate"
reset; cp "$T/templates/sync-to-gcs.yml" "$T/remote/"
run --apply --yes
check "ignored by default" '[ "$(writes)" -eq 0 ] && ! grep -q "migrate-default" "$T/log"'
reset; cp "$T/templates/sync-to-gcs.yml" "$T/remote/"
run --apply --yes --with-migrate
check "added when requested" 'grep -q "BODY PUT repos/o/r/contents/.github/workflows/migrate-default.yml" "$T/log"'
check "the up to date file is left alone" '! grep -q "BODY PUT .*sync-to-gcs.yml" "$T/log"'

echo "existing branch: refuses and writes nothing"
reset; STUB_BRANCH_EXISTS=1
run --apply --yes
check "fails" '[ $RC -ne 0 ]'
check "explains" 'echo "$OUT" | grep -q "already exists"'
check "no writes" '[ "$(writes)" -eq 0 ]'

echo "branch check that fails for another reason is not read as 'free'"
reset; STUB_PROBE_ERROR=1
run --apply --yes
check "fails" '[ $RC -ne 0 ]'
check "explains" 'echo "$OUT" | grep -q "Cannot check whether"'
check "no writes" '[ "$(writes)" -eq 0 ]'

echo "reading a workflow fails (not a 404): stops, no writes"
reset; STUB_READ_ERROR=1
run --apply --yes
check "fails" '[ $RC -ne 0 ]'
check "says it cannot read" 'echo "$OUT" | grep -q "Cannot read .github/workflows/sync-to-gcs.yml"'
check "no writes" '[ "$(writes)" -eq 0 ]'

echo "a write fails halfway: the branch this run created is removed"
reset; printf 'sync: old\n' > "$T/remote/sync-to-gcs.yml"; printf 'migrate: old\n' > "$T/remote/migrate-default.yml"; STUB_PUT_FAIL_AT=2
run --apply --yes --with-migrate
check "fails" '[ $RC -ne 0 ]'
check "explains" 'echo "$OUT" | grep -q "Cannot update"'
check "deletes exactly the created branch" '[ "$(deletes)" -eq 1 ] && grep -q "DELETE repos/o/r/git/refs/heads/$(bodies POST git/refs ".ref" | sed "s#refs/heads/##")" "$T/log"'
check "reports the removal" 'echo "$OUT" | grep -q "was removed again"'
check "no pull request was opened" '! grep -q "BODY POST repos/o/r/pulls" "$T/log"'

echo "pull request answer without a URL: fails, the branch is kept"
reset; STUB_PR_NULL=1
run --apply --yes
check "fails" '[ $RC -ne 0 ]'
check "explains" 'echo "$OUT" | grep -q "returned no URL"'
check "the branch is kept" '[ "$(deletes)" -eq 0 ]'

echo "no confirmation (no terminal): aborts and writes nothing"
reset
run --apply
check "aborts" 'echo "$OUT" | grep -q "Aborted" && [ $RC -ne 0 ]'
check "no writes" '[ "$(writes)" -eq 0 ]'
echo "confirmation given: goes ahead"
reset; echo y > "$T/yes"; STDIN="$T/yes" run --apply; unset STDIN
check "applies after y" '[ "$(writes)" -ge 3 ]'

echo "token: precedence, fallback, never printed"
reset
run --apply --yes
check "tfvars token reaches gh through the environment" 'grep -q "TOKENVALUE FAKE-TOKEN-123" "$T/log.token"'
check "the token is not in the output" '! echo "$OUT" | grep -q "FAKE-TOKEN-123"'
check "the token is not in any gh argument" '! grep -q "FAKE-TOKEN-123" "$T/log"'
reset; TOKEN_ENV="GITHUB_TOKEN=from-github-token" run --apply --yes
check "GITHUB_TOKEN beats the tfvars token" 'grep -q "TOKENVALUE from-github-token" "$T/log.token" && ! grep -q "FAKE-TOKEN-123" "$T/log.token"'
reset; TOKEN_ENV="GH_TOKEN=from-gh-token GITHUB_TOKEN=from-github-token" run --apply --yes
check "GH_TOKEN beats both" 'grep -q "TOKENVALUE from-gh-token" "$T/log.token" && ! grep -q "from-github-token" "$T/log.token"'
unset TOKEN_ENV
printf '  github_token = "INDENTED-TOKEN"\n  schema_repo_owner = "o"\n  schema_repo_name = "r"\n' > "$T/tfvars.indented"
reset; TFVARS_OVERRIDE="$T/tfvars.indented" run
check "indented keys in tfvars are read" '[ $RC -eq 0 ] && grep -q "TOKENVALUE INDENTED-TOKEN" "$T/log.token"'

echo "bad input"
reset; run --nonsense
check "unknown option fails" '[ $RC -eq 2 ]'
reset; TFVARS_OVERRIDE="$T/none" run
check "missing tfvars fails" '[ $RC -ne 0 ]'
printf 'schema_repo_owner = ""\nschema_repo_name = ""\n' > "$T/tfvars.empty"
reset; TFVARS_OVERRIDE="$T/tfvars.empty" run
check "GitOps not configured fails clearly" '[ $RC -ne 0 ] && echo "$OUT" | grep -q "not set"'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
