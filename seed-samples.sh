#!/bin/bash
#
# Loads the sample GA4 schemas (and their repo.json) into a NEW installation, once. It never
# overwrites anything: it does nothing when the target already holds any schema, in the default
# workspace or in any other workspace. The first install calls it; --reinstall calls it too and
# finds the schemas it must not touch.
#
# Usage: ./seed-samples.sh repo <owner>/<name>    GitOps: push the samples to the repository's main branch
#        ./seed-samples.sh bucket <bucket-name>   GCS-only: copy the samples into the bucket (no overwrite)
#
# Exit code: 0 the samples were loaded, 3 nothing to do (schemas already exist), 1 error.
# Needs gh and git (repo), or gcloud (bucket). Nothing secret is printed.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SAMPLES="${EV_SAMPLES_DIR:-$ROOT/terraform_backend/src/GA4 Recommended}"

die() { echo "Error: $1" >&2; exit 1; }
usage() { sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

[ $# -eq 2 ] || usage
MODE="$1"
TARGET="$2"
[ -d "$SAMPLES/schemas" ] && [ -f "$SAMPLES/repo.json" ] || die "Sample schemas not found in $SAMPLES."
SAMPLE_COUNT="$(find "$SAMPLES/schemas" -maxdepth 1 -name '*.json' -type f | wc -l | tr -d ' ')"
[ "$SAMPLE_COUNT" -gt 0 ] || die "No sample schemas in $SAMPLES/schemas."

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

case "$MODE" in
  repo)
    command -v gh >/dev/null 2>&1 || die "gh is required."
    command -v git >/dev/null 2>&1 || die "git is required."
    # Any JSON file anywhere under schemas/ counts: schemas/x.json (default workspace),
    # schemas/<workspace>/x.json, the repo.json parameter registries (which the samples must not
    # replace either) and files in deeper folders (not synced, but still somebody's content). A repository without any commit has
    # no tree and GitHub answers 409 "Git Repository is empty": that alone means "no schemas". Any
    # other failure (permissions, network) is an error: guessing "empty" could push the samples
    # over schemas this script could not see.
    if COUNT="$(gh api "repos/$TARGET/git/trees/HEAD?recursive=1" \
      --jq 'if .truncated then "truncated" else [.tree[] | select(.type=="blob") | .path | select(test("^schemas/.+[.]json$"))] | length end' 2>"$TMP/err")"; then
      # A very large repository comes back with a truncated tree that may hide schemas: do not guess.
      [ "$COUNT" != "truncated" ] || die "The file list of $TARGET is too large to check for existing schemas. Nothing was pushed; load the samples by hand if the repository really has none."
      case "$COUNT" in ''|*[!0-9]*) die "Unexpected answer while counting schemas in $TARGET." ;; esac
    elif grep -q -i -E "HTTP 409|repository is empty" "$TMP/err"; then
      COUNT=0
    else
      die "Cannot read $TARGET: $(head -c 200 "$TMP/err")"
    fi
    if [ "$COUNT" -gt 0 ]; then
      echo "The repository $TARGET already holds $COUNT schema file(s): the sample schemas are not added."
      exit 3
    fi
    # The sync workflow and the validator read the main branch: never put the samples elsewhere.
    # GitHub says which branch is the default; the local clone cannot (in an empty repository its
    # HEAD is named by this machine's init.defaultBranch, e.g. "master").
    DEFAULT_BRANCH="$(gh api "repos/$TARGET" --jq '.default_branch' 2>"$TMP/err")" \
      || die "Cannot read $TARGET: $(head -c 200 "$TMP/err")"
    [ "$DEFAULT_BRANCH" = "main" ] || die "The default branch of $TARGET is '${DEFAULT_BRANCH:-unknown}', not 'main'. Nothing was pushed."
    gh repo clone "$TARGET" "$TMP/repo" >/dev/null 2>&1 || die "Cannot clone $TARGET."
    if git -C "$TMP/repo" rev-parse --verify --quiet HEAD >/dev/null; then
      BRANCH="$(git -C "$TMP/repo" symbolic-ref --short HEAD 2>/dev/null || true)"
      [ "$BRANCH" = "main" ] || die "The clone of $TARGET is on '${BRANCH:-unknown}', not 'main'. Nothing was pushed."
    else
      git -C "$TMP/repo" symbolic-ref HEAD refs/heads/main   # empty repository: first commit goes to main
    fi
    mkdir -p "$TMP/repo/schemas"
    cp "$SAMPLES"/schemas/*.json "$TMP/repo/schemas/"
    cp "$SAMPLES/repo.json" "$TMP/repo/schemas/repo.json"
    (
      cd "$TMP/repo"
      git add schemas
      # A machine without a configured git identity must not fail here.
      GIT_ID=()
      [ -n "$(git config user.name || true)" ] || GIT_ID+=(-c user.name="Events Validator installer")
      [ -n "$(git config user.email || true)" ] || GIT_ID+=(-c user.email="installer@users.noreply.github.com")
      git ${GIT_ID[@]+"${GIT_ID[@]}"} commit -m "Add the sample GA4 schemas" >/dev/null
      git push origin HEAD:main >/dev/null 2>"$TMP/err" || { echo "Error: cannot push to $TARGET: $(head -c 200 "$TMP/err")" >&2; exit 1; }
    )
    echo "Added $SAMPLE_COUNT sample schemas and repo.json to $TARGET (schemas/)."
    ;;
  bucket)
    command -v gcloud >/dev/null 2>&1 || die "gcloud is required."
    # Any .json object, in the bucket root (default workspace) or under a workspace prefix. `_access/`
    # (the UI's access list and its history, created by install.sh) holds no schemas.
    if gcloud storage ls "gs://$TARGET/**.json" >"$TMP/ls" 2>"$TMP/err"; then
      # True when any line is outside `_access/`. No pipe: with a long listing `grep -q` would stop
      # early, the producer would die of SIGPIPE and pipefail would turn "found" into "not found".
      if grep -q -v -F "gs://$TARGET/_access/" "$TMP/ls"; then
        echo "The bucket $TARGET already holds schemas: the sample schemas are not added."
        exit 3
      fi
    else
      # `ls` fails both when nothing matches and for real errors: only the first means "empty".
      grep -q "matched no objects" "$TMP/err" || die "Cannot list gs://$TARGET: $(head -c 200 "$TMP/err")"
    fi
    # --no-clobber: never overwrite an object that already exists (a concurrent upload, say).
    gcloud storage cp --no-clobber "$SAMPLES"/schemas/*.json "gs://$TARGET/" >/dev/null 2>"$TMP/err" || die "Upload failed: $(head -c 200 "$TMP/err"). A retry would see the files already uploaded and do nothing, so first remove the partly uploaded .json files from gs://$TARGET, then run ./seed-samples.sh bucket $TARGET again."
    gcloud storage cp --no-clobber "$SAMPLES/repo.json" "gs://$TARGET/repo.json" >/dev/null 2>"$TMP/err" || die "Upload of repo.json failed: $(head -c 200 "$TMP/err")."
    echo "Copied $SAMPLE_COUNT sample schemas and repo.json to gs://$TARGET/."
    ;;
  *) usage ;;
esac
