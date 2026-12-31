#!/bin/bash
#
# Brings the GitHub workflows and the README in the schema repository (GitOps installs) up to the
# versions that ship with this checkout. A README without the shipped title was replaced by the
# repository's owners and is left alone. Changes reach the repository through a pull request: the
# script never pushes to the default branch.
#
# Why: Terraform installs the sync workflow once. Later versions (for example the one that also
# syncs schemas/<workspace>/ folders) are not applied to an existing repository, because upgrades
# deploy the function with `-target` and never touch the repository files.
#
# Usage: ./update-workflows.sh [--apply] [--yes]
#   (no flags)       report what differs and change nothing
#   --apply          create a branch and open a pull request with the files that differ
#   --yes            do not ask for confirmation before --apply
#
# Needs: gh, jq. The repository comes from terraform_backend/terraform.tfvars; the token is
# taken from GH_TOKEN / GITHUB_TOKEN or from github_token in that file and is never printed.
# If writing fails after the branch was created, the script removes that branch again.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_DIR="${EV_TEMPLATE_DIR:-$ROOT/terraform_backend/templates}"
TFVARS="${EV_TFVARS:-$ROOT/terraform_backend/terraform.tfvars}"
WORKFLOW_DIR=".github/workflows"
README="README.md"

usage() {
  cat <<'USAGE'
Usage: ./update-workflows.sh [--apply] [--yes]
  (no flags)       report what differs and change nothing
  --apply          create a branch and open a pull request with the files that differ
  --yes            do not ask for confirmation before --apply
USAGE
}

APPLY=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --yes) ASSUME_YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

die() { echo "Error: $1" >&2; exit 1; }

for tool in gh jq base64 cmp; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required but not installed."
done
[ -f "$TFVARS" ] || die "$TFVARS not found: run this from a configured checkout."

# Value of a `key = "value"` line (leading blanks allowed). awk on the quote, not sed: no regex
# classes that differ by platform.
tfvar() { awk -F'"' -v k="$1" '$0 ~ "^[[:space:]]*" k "[[:space:]]*=" { print $2; exit }' "$TFVARS"; }

OWNER="$(tfvar schema_repo_owner)"
NAME="$(tfvar schema_repo_name)"
[ -n "$OWNER" ] && [ -n "$NAME" ] || die "schema_repo_owner / schema_repo_name are not set in $TFVARS (GitOps is not enabled, or the values are not quoted strings)."
REPO="$OWNER/$NAME"

if [ -z "${GH_TOKEN:-}" ]; then
  if [ -n "${GITHUB_TOKEN:-}" ]; then GH_TOKEN="$GITHUB_TOKEN"; else GH_TOKEN="$(tfvar github_token)"; fi
  [ -n "$GH_TOKEN" ] || die "No GitHub token: set GH_TOKEN or github_token in $TFVARS."
  export GH_TOKEN
fi

FILES="sync-to-gcs.yml $README"
# Where each file lives in the schema repository and which template it comes from (as in
# terraform_backend/github_sync.tf).
repo_path() { if [ "$1" = "$README" ]; then echo "$README"; else echo "$WORKFLOW_DIR/$1"; fi; }
template()  { if [ "$1" = "$README" ]; then echo "$TEMPLATE_DIR/repo_readme.md"; else echo "$TEMPLATE_DIR/$1"; fi; }
for f in $FILES; do
  [ -f "$(template "$f")" ] || die "Template $(template "$f") not found."
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# gh writes errors to stderr; keep them to tell "not found" from a real failure.
gh_get() { gh api "$1" 2>"$TMP/err"; }
is_404() { grep -q "(HTTP 404)" "$TMP/err"; }

BASE="$(gh_get "repos/$REPO" | jq -r '.default_branch // empty')" || true
[ -n "$BASE" ] || die "Cannot read $REPO: $(head -c 200 "$TMP/err")"

# The commit the files are compared against is also the commit the branch is cut from, so the
# comparison, the blob shas and the branch all describe the same state of the repository.
BASE_SHA="$(gh_get "repos/$REPO/git/ref/heads/$BASE" | jq -r '.object.sha // empty')" || true
[ -n "$BASE_SHA" ] || die "Cannot read branch $BASE of $REPO: $(head -c 200 "$TMP/err")"

echo "Repository: $REPO (default branch: $BASE)"
echo

CHANGED=""
for f in $FILES; do
  path="$(repo_path "$f")"
  state=""
  sha=""
  if json="$(gh_get "repos/$REPO/contents/$path?ref=$BASE_SHA")"; then
    sha="$(printf '%s' "$json" | jq -r '.sha // empty')"
    content="$(printf '%s' "$json" | jq -r '.content // empty')"
    # An empty or over 1 MB README has no content here: not ours, and no reason to stop.
    [ -n "$content" ] || [ "$f" = "$README" ] || die "$path in $REPO has no readable content (a file over 1 MB cannot be fetched this way)."
    printf '%s' "$content" | base64 -d > "$TMP/remote-$f" 2>/dev/null || die "Cannot decode $path from $REPO."
    if cmp -s "$TMP/remote-$f" "$(template "$f")"; then state="up to date"; else state="differs"; fi
    # Every shipped version starts with the same title.
    if [ "$f" = "$README" ] && [ "$state" = "differs" ] \
       && [ "$(head -n 1 "$TMP/remote-$f" | tr -d '\r')" != "$(head -n 1 "$(template "$f")" | tr -d '\r')" ]; then
      state="replaced by you, left as is"
    fi
  elif is_404; then
    state="missing"
  else
    die "Cannot read $path from $REPO: $(head -c 200 "$TMP/err")"
  fi
  printf '  %-22s %s\n' "$f" "$state"
  case "$state" in differs|missing) CHANGED="$CHANGED $f" ;; esac
  echo "$sha" > "$TMP/sha-$f"

  # The first generation of the sync workflow lists only schemas/*.json: workspace folders never
  # reach the bucket, so a workspace created in the repository would look empty to the validator.
  if [ "$f" = "sync-to-gcs.yml" ] && [ "$state" = "differs" ] && grep -q -- "-maxdepth 1" "$TMP/remote-$f"; then
    echo "    note: this version syncs only schemas/*.json. Folders schemas/<workspace>/ are NOT uploaded."
  fi
done
echo

if [ -z "$CHANGED" ]; then
  echo "Nothing to update."
  exit 0
fi

if [ "$APPLY" -ne 1 ]; then
  echo "Would open a pull request updating:$CHANGED"
  echo "Run again with --apply to do it."
  exit 0
fi

BRANCH="chore/update-workflows-$(date -u +%Y%m%d-%H%M%S)"
if gh_get "repos/$REPO/git/ref/heads/$BRANCH" >/dev/null; then
  die "Branch $BRANCH already exists in $REPO: merge or delete it first."
elif ! is_404; then
  die "Cannot check whether $BRANCH exists: $(head -c 200 "$TMP/err")"
fi

if [ "$ASSUME_YES" -ne 1 ]; then
  printf 'Open a pull request in %s updating:%s ? [y/N] ' "$REPO" "$CHANGED"
  answer=""
  read -r answer || true
  case "$answer" in y|Y|yes|YES) ;; *) echo "Aborted: nothing was changed."; exit 1 ;; esac
fi

jq -nc --arg ref "refs/heads/$BRANCH" --arg sha "$BASE_SHA" '{ref: $ref, sha: $sha}' \
  | gh api -X POST "repos/$REPO/git/refs" --input - >/dev/null 2>"$TMP/err" \
  || die "Cannot create branch $BRANCH: $(head -c 200 "$TMP/err")"

# From here on a failure must not leave a half-written branch behind.
abort_branch() {
  echo "Error: $1" >&2
  if gh api -X DELETE "repos/$REPO/git/refs/heads/$BRANCH" >/dev/null 2>&1; then
    echo "The branch $BRANCH created by this run was removed again." >&2
  else
    echo "Could not remove the branch $BRANCH: delete it by hand." >&2
  fi
  exit 1
}

for f in $CHANGED; do
  sha="$(cat "$TMP/sha-$f")"
  jq -nc --arg m "chore: update $f to the version shipped with events-validator" \
        --arg c "$(base64 < "$(template "$f")" | tr -d '\n')" --arg b "$BRANCH" --arg s "$sha" \
        '{message: $m, content: $c, branch: $b} + (if $s != "" then {sha: $s} else {} end)' \
    | gh api -X PUT "repos/$REPO/contents/$(repo_path "$f")" --input - >/dev/null 2>"$TMP/err" \
    || abort_branch "Cannot update $f on $BRANCH: $(head -c 200 "$TMP/err")"
done

PR_TITLE="Update the events-validator workflows"
[ "$CHANGED" != " $README" ] || PR_TITLE="Update the events-validator schema repository README"
PR_BODY="Updates these files to the versions shipped with events-validator:$(for f in $CHANGED; do printf '\n- `%s`' "$(repo_path "$f")"; done)

No schema is touched. Review the diff, then merge."
case " $CHANGED " in
  *" $README "*) PR_BODY="$PR_BODY

**\`$README\` is overwritten as a whole.** If you edited it, your text shows as removed lines in the diff: move it to another file or drop \`$README\` from this branch before merging." ;;
esac
# The new workflow uploads only the files a push changes, and merging this changes none of the schemas.
case " $CHANGED " in
  *" sync-to-gcs.yml "*) PR_BODY="$PR_BODY

**After merging, run a full sync once.** Workspace folders already in the repository are not uploaded by the merge. Run \"Sync Schemas to GCS\" with \`force_sync\`:

    gh workflow run \"Sync Schemas to GCS\" -R $REPO -f force_sync=true" ;;
esac
PR_JSON="$(jq -nc --arg t "$PR_TITLE" --arg h "$BRANCH" --arg b "$BASE" --arg body "$PR_BODY" \
    '{title: $t, head: $h, base: $b, body: $body}' \
  | gh api -X POST "repos/$REPO/pulls" --input - 2>"$TMP/err")" \
  || die "Cannot open the pull request: $(head -c 200 "$TMP/err") (the branch $BRANCH holds the changes)"
PR_URL="$(printf '%s' "$PR_JSON" | jq -r '.html_url // empty' 2>/dev/null || true)"
# The branch is kept on purpose: the pull request may exist even though the answer was unusable.
[ -n "$PR_URL" ] || die "The pull request call returned no URL. Check $REPO for a pull request from $BRANCH (the branch was kept)."

echo "Pull request: $PR_URL"
echo "Review and merge it."
