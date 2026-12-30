#!/bin/bash
#
# Tests for seed-samples.sh. `gh` and `gcloud` are stubs; git and jq are real: the gh stub runs the
# very --jq filter the script passes over a fixture tree, and the push goes to a local bare
# repository. Nothing here talks to GitHub or GCP.
# Run: tests/seed-samples.test.sh

set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL: $1"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

# Two sample schemas and a repo.json stand in for the shipped ones.
SAMPLES="$T/samples"
mkdir -p "$SAMPLES/schemas"
echo '{"a":1}' > "$SAMPLES/schemas/purchase.json"
echo '{"b":2}' > "$SAMPLES/schemas/login.json"
echo '{"params":{}}' > "$SAMPLES/repo.json"

# Fixture trees as the GitHub trees API returns them.
tree() { # <path>...
  local first=1 p
  printf '{"tree":['
  for p in "$@"; do
    [ $first -eq 1 ] || printf ','
    first=0
    printf '{"type":"blob","path":"%s"}' "$p"
  done
  printf ']}'
}

mkdir -p "$T/stubs"
# gh: `api` runs the --jq filter on the tree in $STUB_TREE; `repo clone <repo> <dir>` clones $STUB_REMOTE.
cat > "$T/stubs/gh" <<'STUB'
#!/bin/bash
echo "gh $*" >> "$STUB_CALLS"
case "$1" in
  api)
    case "$2" in
      */git/trees/*) ;;
      *) echo "${STUB_DEFAULT_BRANCH:-main}"; exit 0 ;;   # repos/<owner>/<name> --jq .default_branch
    esac
    case "${STUB_API:-ok}" in   # the tree listing: a repository without commits, or no access
      empty) echo "gh: Git Repository is empty. (HTTP 409)" >&2; exit 1 ;;
      error) echo "gh: Resource not accessible by personal access token (HTTP 403)" >&2; exit 1 ;;
    esac
    filter=""; prev=""
    for a in "$@"; do [ "$prev" = "--jq" ] && filter="$a"; prev="$a"; done
    jq -r "$filter" < "$STUB_TREE" ;;
  repo) [ "$2" = clone ] && git -c init.defaultBranch="${STUB_LOCAL_DEFAULT:-main}" clone -q "$STUB_REMOTE" "$4" 2>/dev/null ;;
esac
STUB
# gcloud: `storage ls` answers per $STUB_LS (found | none | error); `storage cp` records the call.
cat > "$T/stubs/gcloud" <<'STUB'
#!/bin/bash
echo "gcloud $*" >> "$STUB_CALLS"
case "$1 $2" in
  "storage ls")
    case "${STUB_LS:-none}" in
      found) echo "gs://my-bucket/x.json" ;;
      access) printf '%s\n' gs://my-bucket/_access/access.json gs://my-bucket/_access/history/20261229-101500.json ;;
      long)  printf '%s\n' gs://my-bucket/_access/access.json
             awk 'BEGIN { for (i = 1; i <= 20000; i++) printf "gs://my-bucket/team-a/event_%05d.json\n", i }' ;;
      long_access) awk 'BEGIN { for (i = 1; i <= 20000; i++) printf "gs://my-bucket/_access/history/%05d.json\n", i }' ;;
      mixed) printf '%s\n' gs://my-bucket/_access/access.json gs://my-bucket/team-a/x.json ;;
      none)  echo "ERROR: (gcloud.storage.ls) One or more URLs matched no objects." >&2; exit 1 ;;
      *)     echo "ERROR: (gcloud.storage.ls) HTTPError 403: forbidden" >&2; exit 1 ;;
    esac ;;
  "storage cp") if [ "${STUB_CP_FAIL:-0}" = 1 ]; then echo "boom" >&2; exit 1; fi ;;
esac
STUB
chmod +x "$T/stubs/gh" "$T/stubs/gcloud"

# fresh: a new bare remote on main (HEAD answers to $1, default main), an empty tree and call log.
fresh() {
  CASE="$(mktemp -d "$T/case.XXXXXX")"
  git init -q --bare -b "${1:-main}" "$CASE/remote.git"
  : > "$CASE/calls"
  tree > "$CASE/tree.json"
}
# run <args...>: output in $OUT, exit code in $RC. Environment is given by the caller (STUB_*).
run() {
  OUT="$(cd "$CASE" && STUB_CALLS="$CASE/calls" STUB_REMOTE="$CASE/remote.git" STUB_TREE="$CASE/tree.json" \
         EV_SAMPLES_DIR="$SAMPLES" HOME="$CASE/home" GIT_CONFIG_NOSYSTEM=1 \
         PATH="$T/stubs:$PATH" bash "$ROOT/seed-samples.sh" "$@" 2>&1)"
  RC=$?
}
remote_files() { git --git-dir="$CASE/remote.git" ls-tree -r --name-only main 2>/dev/null; }
pushed() { [ "$(remote_files | sort | tr '\n' ' ')" = "schemas/login.json schemas/purchase.json schemas/repo.json " ]; }
nothing_pushed() { [ -z "$(remote_files)" ]; }

echo "repo: an empty tree gets the samples (and a machine without a git identity still commits)"
fresh; mkdir "$CASE/home"; run repo owner/name
check "exits 0" '[ $RC -eq 0 ]'
check "pushes the schemas and repo.json under schemas/ to main" 'pushed'

echo "repo: the tree filter decides what counts as 'already has schemas'"
fresh; tree schemas/purchase.json README.md > "$CASE/tree.json"; run repo owner/name
check "a default-workspace schema: exits 3, nothing pushed" '[ $RC -eq 3 ] && echo "$OUT" | grep -q "already holds 1 schema file" && nothing_pushed'
fresh; tree schemas/team-a/purchase.json > "$CASE/tree.json"; run repo owner/name
check "only a workspace folder (default empty): exits 3, nothing pushed" '[ $RC -eq 3 ] && nothing_pushed'
fresh; tree schemas/repo.json > "$CASE/tree.json"; run repo owner/name
check "a lone repo.json is not overwritten: exits 3, nothing pushed" '[ $RC -eq 3 ] && nothing_pushed'
fresh; tree schemas/team-a/repo.json > "$CASE/tree.json"; run repo owner/name
check "a lone workspace repo.json: exits 3" '[ $RC -eq 3 ]'
fresh; tree schemas/team-a/deep/x.json > "$CASE/tree.json"; run repo owner/name
check "a file in a deeper folder is content too: exits 3, nothing pushed" '[ $RC -eq 3 ] && nothing_pushed'
fresh; tree README.md .github/workflows/sync-to-gcs.yml schemas/notes.txt .gitkeep docs/x.json > "$CASE/tree.json"; run repo owner/name
check "non-JSON files and JSON outside schemas/ do not count: samples are pushed" '[ $RC -eq 0 ] && pushed'

echo "repo: a truncated file list is not read as 'no schemas'"
fresh; echo '{"truncated":true,"tree":[]}' > "$CASE/tree.json"; run repo owner/name
check "fails with 1 and pushes nothing" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "too large" && nothing_pushed'

echo "repo: a repository without any commit (HTTP 409) has no schemas"
fresh; STUB_API=empty run repo owner/name
check "gets the samples" '[ $RC -eq 0 ] && pushed'

echo "repo: any other API error is NOT read as an empty repository"
fresh; STUB_API=error run repo owner/name
check "fails with 1, clones and pushes nothing" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot read" && ! grep -q "repo clone" "$CASE/calls" && nothing_pushed'

echo "repo: the samples go to main only"
fresh master; STUB_DEFAULT_BRANCH=master run repo owner/name
check "GitHub's default branch other than main: fails with 1, nothing pushed" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "not .main." && [ -z "$(git --git-dir="$CASE/remote.git" ls-tree -r --name-only master 2>/dev/null)" ] && ! grep -q "repo clone" "$CASE/calls"'
fresh; STUB_API=empty STUB_LOCAL_DEFAULT=master run repo owner/name
check "an empty repo cloned on a machine whose git defaults to master still gets main" '[ $RC -eq 0 ] && pushed && [ -z "$(git --git-dir="$CASE/remote.git" ls-tree -r --name-only master 2>/dev/null)" ]'

echo "bucket: an empty bucket gets the samples, without overwriting"
fresh; STUB_LS=none run bucket my-bucket
check "exits 0" '[ $RC -eq 0 ]'
check "uploads schemas and repo.json with --no-clobber" 'grep -q "storage cp --no-clobber .*schemas/.*json gs://my-bucket/" "$CASE/calls" && grep -q "storage cp --no-clobber .*/repo.json gs://my-bucket/repo.json" "$CASE/calls"'

echo "bucket: a bucket that has schemas is left alone"
fresh; STUB_LS=found run bucket my-bucket
check "exits 3 and uploads nothing" '[ $RC -eq 3 ] && ! grep -q "storage cp" "$CASE/calls"'

echo "bucket: the access list and its history are not schemas"
fresh; STUB_LS=access run bucket my-bucket
check "only _access/: the samples are copied" '[ $RC -eq 0 ] && grep -q "storage cp --no-clobber .*/repo.json gs://my-bucket/repo.json" "$CASE/calls"'
fresh; STUB_LS=mixed run bucket my-bucket
check "_access/ and a workspace schema: exits 3 and uploads nothing" '[ $RC -eq 3 ] && ! grep -q "storage cp" "$CASE/calls"'

echo "bucket: a long listing (more than a pipe holds)"
fresh; STUB_LS=long run bucket my-bucket
check "thousands of schemas: exits 3 and uploads nothing" '[ $RC -eq 3 ] && ! grep -q "storage cp" "$CASE/calls"'
fresh; STUB_LS=long_access run bucket my-bucket
check "thousands of _access/ objects only: the samples are copied" '[ $RC -eq 0 ] && grep -q "storage cp" "$CASE/calls"'

echo "bucket: a listing error is not read as an empty bucket"
fresh; STUB_LS=error run bucket my-bucket
check "fails with 1 and uploads nothing" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "Cannot list" && ! grep -q "storage cp" "$CASE/calls"'

echo "bucket: a failed upload says how to recover"
fresh; STUB_LS=none STUB_CP_FAIL=1 run bucket my-bucket
check "fails with 1 and tells to remove the partial files first" '[ $RC -eq 1 ] && echo "$OUT" | grep -q "partly uploaded"'

echo "usage"
fresh; run
check "no arguments: usage, exit 2" '[ $RC -eq 2 ]'
fresh; run nonsense x
check "unknown mode: exit 2" '[ $RC -eq 2 ]'

echo
echo "passed: $PASS, failed: $FAIL"
[ "$FAIL" -eq 0 ]
