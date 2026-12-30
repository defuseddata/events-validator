"""
Change `access.json`: who is an admin and who belongs to a workspace. No UI here.

GitHub mode: like `workspace_admin`, one commit on a new branch `access/<UTC stamp>` plus a pull
request; nothing is written to the default branch. Workspace and access requests share the "one
request at a time" rule, because both can change the same files.

GCS mode: `_access/access.json` is written at once, only if nobody changed it since it was read
(`if_generation_match`). The previous version is kept in `_access/history/` and every attempted
write is one audit line.

Both modes work on a fresh read, never on the cached list. Every public function returns the dict
of `workspace_admin`: {"ok", "message", "url", "applied"}.
"""

import base64
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from helpers import access_store, audit, authz, identity as identity_module, workspace_admin
from helpers.access_model import (DEFAULT_WORKSPACE, AccessList, AccessListError, entry_problem,
                                  normalize, parse_access, to_json)
from helpers.context_bar import md_text
from helpers.workspace import WORKSPACE_PATTERN, workspace_entries
from helpers.workspace_admin import _done

HISTORY_PREFIX = "_access/history/"

SENT_MESSAGE = "Request sent. The change applies once it is approved in GitHub."
SIGN_IN_NOTE = "They also need sign-in access to the app: ask whoever installed Events Validator."
AFTER_ADD_MEMBERS = f"They can open this workspace once the change is live. {SIGN_IN_NOTE}"
AFTER_ADD_ADMINS = f"They can open every workspace once the change is live. {SIGN_IN_NOTE}"
CONFLICT_MESSAGE = ("Someone else changed the access list at the same moment. Nothing was saved. "
                    "Check the list, then try again.")
NEED_ADMIN_MESSAGE = "Add the first admin before adding people to a workspace."
LAST_ADMIN_MESSAGE = "At least one admin must stay on the list."
SELF_MESSAGE = "You cannot remove yourself."
EMPTY_MESSAGE = "Enter at least one email address."


class _Refused(Exception):
    """The change cannot be made; the message is for the person who asked."""


# --------------------------------------------------------------------------- validation

def code(value: str) -> str:
    """`value` as inline code. A backtick would end the code span, so none is kept."""
    return "`" + " ".join(str(value).split()).replace("`", "'") + "`"


def _problem_text(raw: str, problem: str) -> str:
    """The message of `access_model` with the address as inline code instead of its repr."""
    for shown in (raw, normalize(raw)):
        if repr(shown) in problem:
            return problem.replace(repr(shown), code(shown))
    return md_text(problem) if "'" in problem or '"' in problem else problem


def parse_entries(text: str, existing: Sequence[str], admin: bool) -> Tuple[List[str], List[str]]:
    """(new entries, problems) of what was typed: one address per line, commas accepted too."""
    new, problems, seen = [], [], set()
    for raw in re.split(r"[\n,;]+", text or ""):
        raw = raw.strip()
        if not raw or raw.lower() in seen:
            continue
        seen.add(raw.lower())
        problem = entry_problem(raw, admin=admin)
        if problem:
            if admin and raw.startswith("*@"):
                problem = f"An admin must be one person, not a whole domain: {code(raw)}."
            problems.append(_problem_text(raw, problem))
        elif normalize(raw) in existing:
            problems.append(f"{code(normalize(raw))} is already on the list.")
        else:
            new.append(normalize(raw))
    if not new and not problems:
        problems.append(EMPTY_MESSAGE)
    return new, list(dict.fromkeys(problems))


# --------------------------------------------------------------------------- the change itself

def _me() -> Optional[str]:
    found = identity_module.current_identity()
    return found.email if found else None


def _apply(content: Optional[bytes], target: Optional[str], added: Sequence[str],
           removed: Sequence[str]) -> Tuple[str, List[str], List[str]]:
    """(new file text, added, removed) for `target` (a workspace id, None for the admins).

    `content` is a fresh read of the file, None when there is none yet.
    """
    if content is None:
        access = AccessList()
    else:
        try:
            access = parse_access(content)
        except AccessListError:
            raise _Refused(authz.BROKEN_LIST_EDIT_MESSAGE) from None
    me = _me()
    # The fresh list decides, not the cached one: a removed admin must not get one more change in.
    if authz.is_enforced() and me not in authz.break_glass_admins() and not (me and access.is_admin(me)):
        raise _Refused(authz.ADMIN_ONLY_ACCESS_MESSAGE)

    current = set(access.admins if target is None else access.members(target))
    problems = []
    for entry in added:
        problem = entry_problem(entry, admin=target is None)
        if problem:
            problems.append(_problem_text(entry, problem))
        elif normalize(entry) in current:
            problems.append(f"{code(normalize(entry))} is already on the list.")
    gone = sorted({normalize(e) for e in removed})
    problems += [f"{code(e)} is not on the list." for e in gone if e not in current]
    if target is None and me in gone:
        problems.append(SELF_MESSAGE)
    if problems:
        raise _Refused(" ".join(problems))
    new = sorted({normalize(e) for e in added})
    if not new and not gone:
        raise _Refused(EMPTY_MESSAGE)

    result = sorted((current | set(new)) - set(gone))
    if target is None:
        if not result:
            raise _Refused(LAST_ADMIN_MESSAGE)
        changed = AccessList(admins=tuple(result), workspaces=access.workspaces)
    else:
        if not access.admins:
            raise _Refused(NEED_ADMIN_MESSAGE)
        changed = AccessList(admins=access.admins, workspaces={**access.workspaces, target: tuple(result)})
    try:
        return to_json(changed), new, gone
    except AccessListError as e:  # e.g. the size limit
        raise _Refused(f"The access list cannot be saved: {e}") from None


def without_workspace(content: Optional[bytes], ws_id: str) -> Optional[str]:
    """The file without the entry of `ws_id`; None when there is nothing to change (also for a
    broken file: it is not rewritten, and `create_workspace` refuses ids it cannot check)."""
    if content is None:
        return None
    try:
        access = parse_access(content)
    except AccessListError:
        return None
    if ws_id not in access.workspaces:
        return None
    kept = {k: v for k, v in access.workspaces.items() if k != ws_id}
    return to_json(AccessList(admins=access.admins, workspaces=kept))


# --------------------------------------------------------------------------- GitHub mode

def _request_body(target: Optional[str], added: List[str], removed: List[str]) -> str:
    what = "Changes who is an admin." if target is None else f"Changes who can open the workspace `{target}`."
    lines = [what, ""]
    if added:
        lines.append("Added: " + ", ".join(code(e) for e in added))
    if removed:
        lines.append("Removed: " + ", ".join(code(e) for e in removed))
    lines += ["", f"Requested by {code(authz.actor())} from the Events Validator Workspaces page. "
                  "The change applies after approval."]
    return "\n".join(lines)


def _github_change(target: Optional[str], added: Sequence[str], removed: Sequence[str]) -> Dict:
    gh = workspace_admin._gh()
    snap = workspace_admin._snapshot(gh.DEFAULT_BRANCH, all_files=False)
    if target not in (None, DEFAULT_WORKSPACE) and added:
        listed = workspace_entries(snap["workspaces_file"])
        if not any(isinstance(e, dict) and e.get("id") == target for e in listed):
            raise _Refused(f"There is no workspace `{target}`.")
    entry = snap["files"].get(access_store.ACCESS_FILE)
    content = None
    if entry:
        blob = workspace_admin._call("GET", f"git/blobs/{entry['sha']}").json()
        content = base64.b64decode(blob["content"])
    text, new, gone = _apply(content, target, added, removed)
    pending = workspace_admin._blocked_by_pending()
    if pending:
        raise _Refused(pending)
    changes = [{"path": access_store.ACCESS_FILE, "mode": "100644", "type": "blob", "content": text}]
    # No addresses in the title: it shows up in lists, notifications and the commit log.
    title = workspace_admin.ADMINS_TITLE if target is None else f"{workspace_admin.ACCESS_TITLE}{target}"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    result = workspace_admin._open_request("access", target, changes, snap, title,
                                           _request_body(target, new, gone),
                                           branch=f"{workspace_admin.ACCESS_PREFIX}{stamp}")
    if result["ok"]:
        result["message"] = SENT_MESSAGE
        if new:
            result["message"] += f" {AFTER_ADD_ADMINS if target is None else AFTER_ADD_MEMBERS}"
    return result


# --------------------------------------------------------------------------- GCS mode

def write_gcs(text: str, previous: Optional[Tuple[bytes, str]]) -> None:
    """Replace the file, only if it is still the version `previous` (content, generation) that the
    change was made from. The caller has checked access. A copy of that version is kept first."""
    from helpers import gcp
    bucket = gcp.get_bucket()
    if bucket is None:
        raise RuntimeError("Google Cloud is not available")
    if previous:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        copy = bucket.blob(f"{HISTORY_PREFIX}{stamp}.json")
        copy.upload_from_string(previous[0], content_type="application/json", if_generation_match=0)
    blob = bucket.blob(access_store.ACCESS_BLOB)
    blob.metadata = audit.blob_metadata()
    blob.upload_from_string(text, content_type="application/json",
                            if_generation_match=int(previous[1]) if previous else 0)


def is_conflict(error: Exception) -> bool:
    """The object is no longer the version the change was made from (HTTP 412)."""
    return getattr(error, "code", None) == 412


def _gcs_change(target: Optional[str], added: Sequence[str], removed: Sequence[str]) -> Dict:
    if target not in (None, DEFAULT_WORKSPACE) and added:
        from helpers import gcp
        if target not in gcp.listWorkspaceFolders():
            raise _Refused(f"There is no workspace `{target}`.")
    found = access_store.read_file()
    text, new, gone = _apply(found[0] if found else None, target, added, removed)
    action = authz.ADMINS_EDIT if target is None else authz.MEMBERS_EDIT
    try:
        write_gcs(text, found)
    except Exception:
        audit.log(action, target, False, added=new, removed=gone)
        raise
    finally:
        # Only here: the live file was (or may have been) written, so neither the cache nor the
        # grace fallback may be used again. A pull request or a refusal changes nothing live, and
        # dropping the fallback then would close the app during an outage.
        access_store.invalidate()
    audit.log(action, target, True, added=new, removed=gone)
    what = "The admins are" if target is None else f"Access for `{target}` is"
    message = f"{what} saved. The change applies within a minute."
    if new:
        message += f" {AFTER_ADD_ADMINS if target is None else AFTER_ADD_MEMBERS}"
    return _done(True, message, applied=True)


# --------------------------------------------------------------------------- public API

def _change(target: Optional[str], added: Sequence[str], removed: Sequence[str]) -> Dict:
    """The caller has checked access. Never raises."""
    if target is not None and target != DEFAULT_WORKSPACE and not (
            isinstance(target, str) and WORKSPACE_PATTERN.fullmatch(target)):
        return _done(False, "There is no such workspace.")
    from helpers import storage
    try:
        if storage.is_github_mode():
            return _github_change(target, added, removed)
        return _gcs_change(target, added, removed)
    except _Refused as e:
        return _done(False, str(e))
    except Exception as e:  # noqa: BLE001 - reported to the admin, never raised into the page
        if is_conflict(e):
            return _done(False, CONFLICT_MESSAGE)
        return workspace_admin._error(e, "change the access list")


def change_members(workspace: str, added: Sequence[str] = (), removed: Sequence[str] = ()) -> Dict:
    refusal = authz.require(authz.MEMBERS_EDIT)
    if refusal:
        return _done(False, refusal)
    if workspace is None:
        return _done(False, "There is no such workspace.")
    return _change(workspace, added, removed)


def change_admins(added: Sequence[str] = (), removed: Sequence[str] = ()) -> Dict:
    refusal = authz.require(authz.ADMINS_EDIT)
    if refusal:
        return _done(False, refusal)
    return _change(None, added, removed)
