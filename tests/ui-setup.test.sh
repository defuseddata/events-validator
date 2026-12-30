#!/bin/bash
#
# Tests for ui-setup.sh (access.json is created once, never overwritten) with fake gh and gcloud:
# nothing here talks to Google Cloud or GitHub.
# Run: tests/ui-setup.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/ui-setup.sh"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

mkdir -p "$T/bin"
# $STUB_FILE stands for access.json in the repository or bucket: it exists when the file does.
cat > "$T/bin/gh" <<'STUB'
#!/bin/bash
echo "gh $*" >> "$STUB_LOG"
case "$*" in
  "api repos/o/r") echo "{\"default_branch\":\"${STUB_DEFAULT:-main}\"}" ;;
  "api repos/o/r/contents/access.json?ref="*)
    [ -z "${STUB_READ_FAIL:-}" ] || { echo "gh: Server Error (HTTP 500)" >&2; exit 1; }
    [ -f "$STUB_FILE" ] && [ -z "${STUB_RACE:-}" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    printf '{"content":"%s"}' "$(base64 < "$STUB_FILE" | tr -d '\n')" ;;
  "api repos/o/r/git/ref/heads/"*)
    [ -z "${STUB_NO_BRANCH:-}" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }; echo '{}' ;;
  "api -X PUT repos/o/r/contents/access.json --input -")
    cat > "$STUB_LOG.put"
    # Like GitHub: without a "sha" an existing file is refused.
    [ ! -f "$STUB_FILE" ] || { echo "gh: \"sha\" wasn't supplied (HTTP 422)" >&2; exit 1; }
    jq -r .content "$STUB_LOG.put" | base64 -d > "$STUB_FILE"; echo '{}' ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
STUB
cat > "$T/bin/gcloud" <<'STUB'
#!/bin/bash
echo "gcloud $*" >> "$STUB_LOG"
case "$*" in
  "storage ls "*)
    [ -z "${STUB_READ_FAIL:-}" ] || { echo "ERROR: 403 does not have storage.objects.list access" >&2; exit 1; }
    [ -f "$STUB_FILE" ] && [ -z "${STUB_RACE:-}" ] || { echo "ERROR: One or more URLs matched no objects." >&2; exit 1; } ;;
  "storage cat "*) cat "$STUB_FILE" ;;
  "storage cp --if-generation-match=0 "*)
    [ ! -f "$STUB_FILE" ] || { echo "ERROR: HTTPError 412: At least one of the pre-conditions you specified did not hold." >&2; exit 1; }
    cp "$4" "$STUB_FILE" ;;
  "storage cp "*) echo "fake gcloud: an upload that may overwrite: $*" >&2; cp "$3" "$STUB_FILE" ;;
  "services api-keys list --project=demo-project --filter=displayName=gateway-key-ab12 --format=value(uid)")
    printf '%b' "${STUB_UIDS:-aaaa-1111\n}" ;;
  *) echo "fake gcloud: unexpected $*" >&2; exit 1 ;;
esac
STUB
chmod +x "$T/bin/"*

reset() { rm -f "$T/log" "$T/log.put" "$T/file"; : > "$T/log"; unset STUB_DEFAULT STUB_READ_FAIL STUB_RACE STUB_NO_BRANCH STUB_UIDS EV_ACCESS_BRANCH; }
run() {
  OUT="$(env PATH="$T/bin:$PATH" STUB_LOG="$T/log" STUB_FILE="$T/file" "$SCRIPT" "$@" 2>&1)"
  RC=$?
}
admins() { jq -c .admins "$T/file"; }
EXISTING='{"version":1,"admins":["first@example.com"],"workspaces":{"demo-a":{"members":["m@example.com"]}}}'

echo "email validation"
for good in admin@example.com first.last+tag@mail.example.com "o'neil@example.com"; do
  reset; run check-email "$good"
  check "accepted: $good" '[ $RC -eq 0 ] && [ "$OUT" = "$good" ]'
done
reset; run check-email Admin@Example.COM
check "lower-cased" '[ "$OUT" = "admin@example.com" ]'
for badmail in "" admin admin@ @example.com admin@localhost "a b@example.com" user:admin@example.com "*@example.com" \
    a@b@example.com admin@example..com "admin@exämple.com" 'a"b@example.com' 'a${x}@example.com' $'a@example.com\nb@example.com' \
    "a@example.com,b@example.com"; do
  reset; run check-email "$badmail"
  check "rejected: $badmail" '[ $RC -eq 2 ]'
done
reset; run check-email "$(printf 'a%.0s' $(seq 1 250))@example.com"
check "too long" '[ $RC -eq 2 ]'

for mode in repo bucket; do
  target=o/r; [ "$mode" = bucket ] && target=demo-bucket
  echo "$mode mode: created once, never overwritten"
  reset; run access-status "$mode" "$target"
  check "$mode: status 3 when there is none" '[ $RC -eq 3 ]'
  run access-create "$mode" "$target" Admin@Example.com
  check "$mode: created" '[ $RC -eq 0 ] && [ "$(admins)" = "[\"admin@example.com\"]" ]'
  check "$mode: the shape the UI reads" 'jq -e ".version == 1 and .workspaces == {\"default\":{\"members\":[]}} and (keys == [\"admins\",\"version\",\"workspaces\"])" "$T/file" >/dev/null'
  run access-status "$mode" "$target"
  check "$mode: status 0 now" '[ $RC -eq 0 ]'
  : > "$T/log"; run access-create "$mode" "$target" other@example.com
  check "$mode: second run leaves it (exit 3)" '[ $RC -eq 3 ] && [ "$(admins)" = "[\"admin@example.com\"]" ] && ! grep -q -E "PUT|storage cp" "$T/log"'
  reset; echo "$EXISTING" > "$T/file"; run access-create "$mode" "$target" other@example.com
  check "$mode: an existing file is untouched" '[ $RC -eq 3 ] && [ "$(cat "$T/file")" = "$EXISTING" ]'
  reset; echo 'not json' > "$T/file"; run access-status "$mode" "$target"
  check "$mode: a broken file is status 4" '[ $RC -eq 4 ]'
  run access-create "$mode" "$target" other@example.com
  check "$mode: and still not overwritten" '[ $RC -eq 3 ] && [ "$(cat "$T/file")" = "not json" ]'
  reset; echo "$EXISTING" > "$T/file"; STUB_RACE=1 run access-create "$mode" "$target" other@example.com
  check "$mode: a file that appears after the check is not overwritten" '[ $RC -ne 0 ] && [ "$(cat "$T/file")" = "$EXISTING" ]'
  reset; STUB_READ_FAIL=1 run access-create "$mode" "$target" admin@example.com
  check "$mode: cannot tell: error, nothing written" '[ $RC -eq 1 ] && [ ! -f "$T/file" ]'
  reset; run access-create "$mode" "$target" "not-an-email"
  check "$mode: bad address: nothing called" '[ $RC -eq 2 ] && [ ! -s "$T/log" ]'
done

echo "repository details"
reset; run access-create repo o/r admin@example.com
check "no sha, commit message marks the installer" 'jq -e "(has(\"sha\") | not) and (.message | contains(\"\n\nChanged-by: installer\"))" "$T/log.put" >/dev/null'
reset; STUB_DEFAULT=trunk run access-create repo o/r admin@example.com
check "the default branch of the repository" '[ "$(jq -r .branch "$T/log.put")" = trunk ]'
reset; EV_ACCESS_BRANCH=release STUB_DEFAULT=trunk run access-create repo o/r admin@example.com
check "EV_ACCESS_BRANCH wins" '[ "$(EV_ACCESS_BRANCH= ; jq -r .branch "$T/log.put")" = release ]'
reset; STUB_NO_BRANCH=1 run access-create repo o/r admin@example.com
check "a 404 with an unreadable branch is not 'no file'" '[ $RC -eq 1 ] && [ ! -e "$T/log.put" ]'
reset; run access-create bucket demo-bucket admin@example.com
check "bucket: _access/access.json with generation 0" 'grep -q "^gcloud storage cp --if-generation-match=0 .* gs://demo-bucket/_access/access.json$" "$T/log"'

echo "key uid"
printf '{"resources":[{"mode":"managed","type":"google_apikeys_key","name":"gateway_key","instances":[{"attributes":{"display_name":"gateway-key-ab12"}}]}]}' > "$T/state"
reset; run key-uid demo-project "$T/state"
check "found by display name" '[ $RC -eq 0 ] && [ "$OUT" = aaaa-1111 ]'
reset; STUB_UIDS='a-1\nb-2\n' run key-uid demo-project "$T/state"
check "two keys: none is picked" '[ $RC -eq 1 ] && [ -z "$OUT" ]'
reset; run key-uid demo-project "$T/no-state"
check "no state: nothing, no call" '[ $RC -eq 1 ] && [ ! -s "$T/log" ]'

echo "usage"
reset; run
check "no arguments: 2" '[ $RC -eq 2 ] && echo "$OUT" | grep -q "access-create"'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
