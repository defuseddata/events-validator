#!/bin/bash
#
# Helpers for the UI part of install.sh and upgrade.sh.
#
# access.json (the UI's access lists) is created ONCE, with the first admin, and only when there is
# no such file. An existing file is never changed, whatever it holds.
#
# Usage:
#   ./ui-setup.sh check-email <email>                     prints the address in lower case
#   ./ui-setup.sh access-status repo <owner>/<name>       access.json in the root of the schema repository
#   ./ui-setup.sh access-status bucket <bucket>           _access/access.json in the schema bucket
#   ./ui-setup.sh access-create repo|bucket <target> <admin-email>
#   ./ui-setup.sh key-uid <project> <backend-tfstate>     uid of the gateway API key (not the key)
#
# Exit codes: access-status 0 usable, 3 no file, 4 the file is there but not usable, 1 cannot tell.
# access-create 0 created, 3 a file is already there (left as it is), 1 error.
# check-email 2 not a usable address.
#
# repo mode needs gh and jq, and GH_TOKEN (or a gh login); the branch is EV_ACCESS_BRANCH, else the
# repository's default branch. bucket mode needs gcloud and jq. Nothing secret is printed.

set -euo pipefail

ACCESS_FILE="access.json"
ACCESS_BLOB="_access/access.json"
EMAIL_RE="^[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)+\$"

die() { echo "Error: $1" >&2; exit 1; }
usage() { sed -n '7,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

# The same rules as the UI's (helpers/access_model.py), a little stricter: ASCII only, so that the
# address can be written into JSON and tfvars as it is.
check_email() {
  local LC_ALL=C address
  address="$(printf '%s' "$1" | tr 'A-Z' 'a-z')"
  if [ "${#address}" -gt 254 ] || ! [[ "$address" =~ $EMAIL_RE ]]; then
    echo "Not a usable email address: one complete ASCII address such as admin@example.com (no user: prefix, group or *@domain)." >&2
    return 2
  fi
  printf '%s\n' "$address"
}

TMP=""
new_tmp() { TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT; }

# A first, coarse check of an existing file. The UI validates it completely.
usable() {
  jq -e '.version == 1 and (.admins | type == "array" and length > 0 and all(.[]; type == "string" and test("^[^@ ]+@[^@ ]+[.][^@ ]+$")))
         and (.workspaces | type == "object")' "$1" >/dev/null 2>&1
}

resolve_branch() { # <owner/name>; sets BRANCH
  BRANCH="${EV_ACCESS_BRANCH:-}"
  if [ -z "$BRANCH" ]; then
    BRANCH="$(gh api "repos/$1" 2>"$TMP/err" | jq -r '.default_branch // empty' 2>/dev/null || true)"
    [ -n "$BRANCH" ] || die "Cannot read $1: $(head -c 200 "$TMP/err")"
  fi
}

# 0: $TMP/current holds the file; 3: no file. Anything that cannot be told is an error.
fetch_repo() {
  local content
  resolve_branch "$1"
  if gh api "repos/$1/contents/$ACCESS_FILE?ref=$BRANCH" > "$TMP/answer" 2>"$TMP/err"; then
    content="$(jq -r '.content // empty' "$TMP/answer" 2>/dev/null || true)"
    printf '%s' "$content" | base64 -d > "$TMP/current" 2>/dev/null || : > "$TMP/current"
    return 0
  fi
  grep -q "(HTTP 404)" "$TMP/err" || die "Cannot read $ACCESS_FILE in $1: $(head -c 200 "$TMP/err")"
  # GitHub also answers 404 for a repository or branch the token cannot see.
  gh api "repos/$1/git/ref/heads/$BRANCH" >/dev/null 2>"$TMP/err" \
    || die "Cannot read branch $BRANCH of $1: $(head -c 200 "$TMP/err")"
  return 3
}

fetch_bucket() {
  if gcloud storage ls "gs://$1/$ACCESS_BLOB" >/dev/null 2>"$TMP/err"; then
    gcloud storage cat "gs://$1/$ACCESS_BLOB" > "$TMP/current" 2>"$TMP/err" \
      || die "Cannot read gs://$1/$ACCESS_BLOB: $(head -c 200 "$TMP/err")"
    return 0
  fi
  # `ls` fails both when nothing matches and for real errors: only the first means "no file".
  grep -q "matched no objects" "$TMP/err" || die "Cannot list gs://$1: $(head -c 200 "$TMP/err")"
  return 3
}

fetch() { # <repo|bucket> <target>
  case "$1" in
    repo) command -v gh >/dev/null 2>&1 || die "gh is required."; fetch_repo "$2" ;;
    bucket) command -v gcloud >/dev/null 2>&1 || die "gcloud is required."; fetch_bucket "$2" ;;
    *) usage ;;
  esac
}

access_status() {
  local rc=0
  new_tmp
  fetch "$1" "$2" || rc=$?
  [ "$rc" -eq 0 ] || return "$rc"
  usable "$TMP/current" || return 4
}

access_create() { # <repo|bucket> <target> <admin-email>
  local mode="$1" target="$2" admin rc=0 where
  admin="$(check_email "$3")" || exit 2
  command -v jq >/dev/null 2>&1 || die "jq is required."
  new_tmp
  where="$ACCESS_FILE in $target"; [ "$mode" = "repo" ] || where="gs://$target/$ACCESS_BLOB"
  fetch "$mode" "$target" || rc=$?
  case "$rc" in
    0) echo "$where already exists: it is left as it is."; return 3 ;;
    3) ;;
    *) return "$rc" ;;
  esac
  jq -n --arg a "$admin" '{version: 1, admins: [$a], workspaces: {default: {members: []}}}' > "$TMP/access.json"
  if [ "$mode" = "repo" ]; then
    # No "sha" in the request: GitHub then only creates, it cannot replace a file that appeared since.
    jq -nc --arg m "$(printf 'chore(access): create access.json with the first admin\n\nChanged-by: installer')" \
          --arg c "$(base64 < "$TMP/access.json" | tr -d '\n')" --arg b "$BRANCH" \
          '{message: $m, content: $c, branch: $b}' \
      | gh api -X PUT "repos/$target/contents/$ACCESS_FILE" --input - >/dev/null 2>"$TMP/err" || {
        echo "Error: cannot create $where (branch $BRANCH): $(head -c 200 "$TMP/err")" >&2
        echo "If the branch is protected, add the file through a pull request. Content:" >&2
        cat "$TMP/access.json" >&2
        return 1
      }
  else
    # Generation 0 = "only if there is no object": atomic, never overwrites.
    gcloud storage cp --if-generation-match=0 "$TMP/access.json" "gs://$target/$ACCESS_BLOB" >/dev/null 2>"$TMP/err" || {
      if grep -q -i -E "precondition|pre-condition|conditionNotMet|412" "$TMP/err"; then
        echo "$where already exists: it is left as it is."
        return 3
      fi
      echo "Error: cannot create $where: $(head -c 200 "$TMP/err")" >&2
      return 1
    }
  fi
  echo "Created $where with the admin $admin."
}

# terraform_backend has no output for the uid: find the key by the display name Terraform gave it.
key_uid() { # <project> <state file>
  local name uid
  [ -s "$2" ] || return 1
  name="$(jq -r '[.resources[]? | select(.mode == "managed" and .type == "google_apikeys_key" and .name == "gateway_key")
                  | .instances[0].attributes.display_name][0] // empty' "$2" 2>/dev/null || true)"
  [[ "$name" =~ ^[A-Za-z0-9_-]+$ ]] || return 1
  uid="$(gcloud services api-keys list --project="$1" --filter="displayName=$name" --format='value(uid)' 2>/dev/null < /dev/null || true)"
  [[ "$uid" =~ ^[A-Za-z0-9-]+$ ]] || return 1 # none, or more than one line
  printf '%s\n' "$uid"
}

case "${1:-}" in
  check-email) [ $# -eq 2 ] || usage; check_email "$2" ;;
  access-status) [ $# -eq 3 ] || usage; access_status "$2" "$3" ;;
  access-create) [ $# -eq 4 ] || usage; access_create "$2" "$3" "$4" ;;
  key-uid) [ $# -eq 3 ] || usage; key_uid "$2" "$3" ;;
  *) usage ;;
esac
