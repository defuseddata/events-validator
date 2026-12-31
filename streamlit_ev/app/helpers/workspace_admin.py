"""
Create, rename and delete workspaces. There is no UI here; the Workspaces page calls these functions.

GitHub mode: nothing is written to the default branch. Each operation is ONE commit on a new
branch `workspace/<action>/<id>/<UTC timestamp>` plus a pull request. A person approves it by
merging, and then the sync workflow publishes it (including the cleanup of a deleted workspace in
the bucket).
- The branch name is unique per request. Merged or closed request branches stay unless the repository
  deletes head branches automatically, and a fixed name would block every later request of the same kind.
- Only one workspace request can wait at a time. Each one rewrites `workspaces.json`, so two waiting
  requests would conflict on merge, and fixing that JSON by hand in GitHub can break the list for everyone.
- create: `schemas/<id>/repo.json` = {} (git keeps no empty folders, so this file is what makes the
  folder exist), optionally a copy of every default schema, and an entry in `workspaces.json`.
- rename: only the `name` in `workspaces.json`. The id never changes, because it is the endpoint path.
- delete: every file under `schemas/<id>/` and its `workspaces.json` entry.
The commit is built with the Git Data API, so a copy reuses the existing blobs and nothing is
downloaded or uploaded again.

GCS mode (no repository): changes apply to the bucket immediately.
- create: `<id>/repo.json` = {}, optionally copies of the default schemas (bucket root).
- delete: every object under `<id>/`. The app has no undo; the bucket is versioned, so the files can be
  restored by hand for 30 days (`schema_version_retention_days`).
- rename: not available. A workspace's name is its folder (decision 2026-12-28, v1).

A delete also removes the workspace's entry in `access.json` (GitHub: in the same commit), so a new
workspace with that id does not open to the old members. Changes of the access list itself are
requested by `access_admin`; they count as waiting requests here too.

`default` can never be created, renamed or deleted. Every function returns a dict:
{"ok": bool, "message": str, "url": PR link or None, "applied": True when the change is already live}.
"""

import base64
import json
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

from datetime import datetime, timezone

from helpers import access_store, audit, authz
from helpers.access_model import AccessListError, parse_access
from helpers.workspace import (DEFAULT_WORKSPACE, MAX_LABEL_LENGTH, WORKSPACE_PATTERN, join_path,
                               workspace_entries)

# Their `<id>/...` branches are the technical ones, so members could never save anywhere.
RESERVED_IDS = ("workspace", "access")
BRANCH_PREFIX = "workspace/"
ACTIONS = ("create", "rename", "delete")
_ACTIONS_RE = "|".join(ACTIONS)
# Current form `workspace/<action>/<id>/<stamp>`; the first form `workspace/<action>-<id>` is still
# recognised so that a request opened by the first version is not missed.
_BRANCH_RE = re.compile(rf"{BRANCH_PREFIX}({_ACTIONS_RE})/({WORKSPACE_PATTERN.pattern})/(\d{{8}}-\d{{6}})")
_LEGACY_BRANCH_RE = re.compile(rf"{BRANCH_PREFIX}({_ACTIONS_RE})-({WORKSPACE_PATTERN.pattern})")
# Requests of `access_admin`: the branch says only that access changes, the title says for whom.
ACCESS_PREFIX = "access/"
ACCESS_TITLE = "Update access for "
ADMINS_TITLE = "Update access admins"
_ACCESS_BRANCH_RE = re.compile(rf"{ACCESS_PREFIX}\d{{8}}-\d{{6}}")
_CHANGE_LINE_RE = re.compile(r"^(Added|Removed): (.*)$", re.MULTILINE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _done(ok: bool, message: str, url: Optional[str] = None, applied: bool = False) -> Dict[str, Any]:
    return {"ok": ok, "message": message, "url": url, "applied": applied}


# --------------------------------------------------------------------------- validation

def check_id(ws_id: Any) -> Optional[str]:
    """Problem with a new workspace id, or None. Same rule as the sync workflow and the validator."""
    if not isinstance(ws_id, str) or not ws_id:
        return "Enter a workspace id."
    if ws_id == DEFAULT_WORKSPACE:
        return "`default` already exists and is reserved."
    if ws_id in RESERVED_IDS:
        return f"`{ws_id}` is reserved. Choose another id."
    if not WORKSPACE_PATTERN.fullmatch(ws_id):
        return ("The id may contain lowercase letters, digits, `-` and `_`, must start with a letter "
                "or digit and be at most 63 characters long.")
    return None


def _unknown_id(ws_id: Any) -> bool:
    """For rename and delete: an existing workspace may carry a name that is reserved now."""
    return not isinstance(ws_id, str) or not WORKSPACE_PATTERN.fullmatch(ws_id)


def clean_name(name: Any) -> Tuple[Optional[str], Optional[str]]:
    """(cleaned display name, problem). Surrounding spaces are removed, never kept."""
    if not isinstance(name, str) or not name.strip():
        return None, "Enter a name."
    name = name.strip()
    if _CONTROL.search(name):
        return None, "The name cannot contain line breaks or control characters."
    if len(name) > MAX_LABEL_LENGTH:
        return None, f"The name can be at most {MAX_LABEL_LENGTH} characters long."
    return name, None


def branch_for(action: str, ws_id: str, now: Optional[datetime] = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    return f"{BRANCH_PREFIX}{action}/{ws_id}/{stamp}"


def parse_branch(ref: str) -> Optional[Tuple[str, str]]:
    """('create'|'rename'|'delete', id) for a workspace request branch, else None."""
    m = _BRANCH_RE.fullmatch(ref or "") or _LEGACY_BRANCH_RE.fullmatch(ref or "")
    return (m.group(1), m.group(2)) if m else None


def old_access_message(ws_id: str) -> str:
    """An entry left in `access.json` (added by hand, or before deletes removed it) would open a new
    workspace with the same id to those people at once."""
    return (f"`{ws_id}` still has an entry in the access list, so the people on it could open a new "
            f"workspace with this id at once. Remove `{ws_id}` from `access.json` or choose another id.")


def _old_access_problem(ws_id: str, content: Optional[bytes]) -> Optional[str]:
    """`content` is a fresh read of `access.json`, None when there is no such file."""
    if content is None:
        return None
    try:
        access = parse_access(content)
    except AccessListError:
        return (f"`access.json` is broken, so we cannot check who would get access to `{ws_id}`. "
                "Fix the file, then try again.")
    return old_access_message(ws_id) if ws_id in access.workspaces else None


# --------------------------------------------------------------------------- GitHub helpers

def _gh():
    from helpers import github  # settings are read at import time; patched in tests
    return github


def _api(path: str) -> str:
    gh = _gh()
    return f"{gh.GITHUB_API_BASE}/repos/{gh.SCHEMA_REPO_OWNER}/{gh.SCHEMA_REPO_NAME}/{path}"


def _call(method: str, path: str, **kwargs) -> requests.Response:
    r = requests.request(method, _api(path), headers=_gh()._get_headers(), timeout=30, **kwargs)
    r.raise_for_status()
    return r


def _error(e: Exception, doing: str) -> Dict[str, Any]:
    if not isinstance(e, requests.exceptions.RequestException):
        # Our own errors (bad workspaces.json, truncated tree, no GCP client) carry a readable message.
        return _done(False, f"Could not {doing}: {e}.")
    hint = _gh()._auth_hint(e)
    detail = ""
    resp = getattr(e, "response", None)
    if resp is not None:
        try:
            body = resp.json()
        except ValueError:
            body = None
        detail = str(body.get("message", "")) if isinstance(body, dict) else ""
    # Never str(e) here: request errors can echo URLs. GitHub uses a header token, but stay strict.
    return _done(False, f"Could not {doing}: {hint or detail or type(e).__name__}.")


def _ws_folder(ws_id: str) -> str:
    return join_path(_gh().SCHEMA_REPO_PATH, "", ws_id)


def _default_folder() -> str:
    return _gh().SCHEMA_REPO_PATH or ""


def _snapshot(base: str, all_files: bool = True) -> Dict[str, Any]:
    """Head commit, its file tree and the parsed workspaces.json of `base`.

    all_files=False reads only the top level, which is enough to change workspaces.json (rename)
    and works on repositories too large for one recursive listing.
    """
    head = _call("GET", f"git/ref/heads/{base}").json()["object"]["sha"]
    commit = _call("GET", f"git/commits/{head}").json()
    params = {"recursive": "1"} if all_files else None
    tree = _call("GET", f"git/trees/{commit['tree']['sha']}", params=params).json()
    if all_files and tree.get("truncated"):
        raise RuntimeError("the repository is too large to read in one request")
    files = {e["path"]: e for e in tree.get("tree", []) if e.get("type") == "blob"}
    ws_file = None
    entry = files.get(_gh().WORKSPACES_FILE)
    if entry:
        blob = _call("GET", f"git/blobs/{entry['sha']}").json()
        ws_file = json.loads(base64.b64decode(blob["content"]).decode("utf-8"))
    return {"head": head, "tree": commit["tree"]["sha"], "files": files, "workspaces_file": ws_file}


def _json_text(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _workspaces_file_content(ws_file: Optional[Dict[str, Any]], entries: List[Dict[str, Any]]) -> str:
    out = dict(ws_file) if isinstance(ws_file, dict) else {}
    out["workspaces"] = entries
    return _json_text(out)


# The first line of a create request's description (written in `_github_create`).
_CREATE_BODY_RE = re.compile(r"Creates the workspace \*\*(.+?)\*\* \(`")


def _access_request(pr: Dict[str, Any]) -> Dict[str, Any]:
    """`id` is the workspace, None for a change of the admins (or a title somebody has edited)."""
    title = pr.get("title") or ""
    target = title[len(ACCESS_TITLE):] if title.startswith(ACCESS_TITLE) else ""
    request = {"action": "access", "id": target if WORKSPACE_PATTERN.fullmatch(target) else None,
               "title": title, "url": pr.get("html_url"), "number": pr.get("number"),
               "added": [], "removed": []}
    for kind, entries in _CHANGE_LINE_RE.findall((pr.get("body") or "").replace("\r", "")):
        request[kind.lower()] = re.findall(r"`([^`]+)`", entries)
    return request


def pending_requests() -> List[Dict[str, Any]]:
    """Open pull requests made by this module: [{action, id, title, url, number}], plus the
    display `name` for a new workspace when its description still says it. Also those of
    `access_admin` (action "access", with `added` and `removed`)."""
    gh = _gh()
    if not gh.is_configured():
        return []
    out, page = [], 1
    while True:
        batch = _call("GET", "pulls", params={"state": "open", "per_page": 100, "page": page}).json()
        for pr in batch:
            if _ACCESS_BRANCH_RE.fullmatch(pr.get("head", {}).get("ref", "")):
                out.append(_access_request(pr))
                continue
            parsed = parse_branch(pr.get("head", {}).get("ref", ""))
            if parsed:
                request = {"action": parsed[0], "id": parsed[1], "title": pr.get("title", ""),
                           "url": pr.get("html_url"), "number": pr.get("number")}
                named = _CREATE_BODY_RE.match(pr.get("body") or "") if parsed[0] == "create" else None
                if named:
                    request["name"] = named.group(1)[:MAX_LABEL_LENGTH]
                out.append(request)
        if len(batch) < 100:
            return out
        page += 1


def _open_request(action: str, ws_id: str, changes: List[Dict[str, Any]], snap: Dict[str, Any],
                  title: str, body: str, branch: Optional[str] = None) -> Dict[str, Any]:
    """One commit with `changes` on top of the base head, a new branch and a pull request."""
    gh = _gh()
    branch = branch or branch_for(action, ws_id)
    tree = _call("POST", "git/trees", json={"base_tree": snap["tree"], "tree": changes}).json()["sha"]
    commit = _call("POST", "git/commits", json={"message": audit.commit_message(title), "tree": tree, "parents": [snap["head"]]}).json()["sha"]
    try:
        _call("POST", "git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
    except requests.exceptions.HTTPError as e:
        if getattr(e.response, "status_code", None) == 422:
            # Branch names carry a timestamp, so this is a second click within the same second.
            return _done(False, "The request could not be sent. Try again in a moment.")
        raise
    body = f"{body}\n\n{audit.trailer()}"
    try:
        pr = _call("POST", "pulls", json={"title": title, "body": body, "head": branch,
                                          "base": gh.DEFAULT_BRANCH}).json()
    except Exception:
        # Do not leave a branch behind without a pull request.
        try:
            _call("DELETE", f"git/refs/heads/{branch}")
        except Exception:  # noqa: BLE001
            pass
        raise
    # "One request at a time" was checked before sending, but two admins can pass that check in the
    # same moment. Look again: if another request is also waiting, only the oldest pull request stays.
    try:
        others = [r for r in pending_requests() if r["number"] != pr.get("number")]
    except Exception:  # noqa: BLE001 - the request itself was sent fine
        others = []
    older = sorted((r for r in others if (r["number"] or 0) < (pr.get("number") or 0)), key=lambda r: r["number"])
    if older:
        _withdraw(pr.get("number"), branch)
        return _done(False, f"Another request was sent at the same moment and is waiting for approval: "
                            f"{older[0]['url']}. Yours was withdrawn; send it again once that one is approved or closed.")
    return _done(True, "Request sent for approval. The change applies once it is approved in GitHub.",
                 url=pr.get("html_url"))


def _withdraw(number: Optional[int], branch: str) -> None:
    """Close our own pull request unmerged and delete its branch (best effort)."""
    for method, path, kwargs in (("PATCH", f"pulls/{number}", {"json": {"state": "closed"}}),
                                 ("DELETE", f"git/refs/heads/{branch}", {})):
        try:
            _call(method, path, **kwargs)
        except Exception:  # noqa: BLE001
            pass


def _blocked_by_pending(ws_id: Optional[str] = None) -> Optional[str]:
    """Why a new request cannot be sent while another one waits, or None (one request at a time,
    workspace and access requests alike)."""
    pending = pending_requests()
    for req in pending:
        if ws_id and req["id"] == ws_id and req["action"] != "access":
            return f"A request for `{ws_id}` is already waiting for approval: {req['url']}"
    if not pending:
        return None
    req = pending[0]
    if req["action"] == "access":
        what = f"`{req['id']}`" if req["id"] else "the admins"
        return (f"A request to change access for {what} is waiting for approval: {req['url']}. "
                "Approve or close it first.")
    return (f"Another workspace request ({req['action']} `{req['id']}`) is waiting for approval: "
            f"{req['url']}. Approve or close it first.")


# --------------------------------------------------------------------------- GitHub operations

def _github_create(ws_id: str, name: str, copy_default: bool) -> Dict[str, Any]:
    gh = _gh()
    snap = _snapshot(gh.DEFAULT_BRANCH)
    entries = workspace_entries(snap["workspaces_file"])
    folder = _ws_folder(ws_id)
    if any(isinstance(e, dict) and e.get("id") == ws_id for e in entries) or \
            any(p.startswith(folder + "/") for p in snap["files"]):
        return _done(False, f"A workspace `{ws_id}` already exists.")
    access_file = snap["files"].get(access_store.ACCESS_FILE)
    content = None
    if access_file:
        content = base64.b64decode(_call("GET", f"git/blobs/{access_file['sha']}").json()["content"])
    problem = _old_access_problem(ws_id, content)
    if problem:
        return _done(False, problem)
    pending = _blocked_by_pending(ws_id)
    if pending:
        return _done(False, pending)

    changes: List[Dict[str, Any]] = []
    if copy_default:
        base = _default_folder()
        prefix = f"{base}/" if base else ""
        for path, entry in snap["files"].items():
            rest = path[len(prefix):] if path.startswith(prefix) else None
            # The app's own files are matched by full path: they are in the repo root only.
            if not rest or "/" in rest or not rest.endswith(".json") or \
                    path in (gh.WORKSPACES_FILE, access_store.ACCESS_FILE):
                continue
            # The copy reuses the existing blob (no download), repo.json included.
            changes.append({"path": f"{folder}/{rest}", "mode": "100644", "type": "blob", "sha": entry["sha"]})
    copied = len(changes)
    if not any(c["path"] == f"{folder}/repo.json" for c in changes):
        # The registry, and the file that makes the folder exist (git keeps no empty folders).
        changes.append({"path": f"{folder}/repo.json", "mode": "100644", "type": "blob", "content": "{}\n"})
    entries = entries + [{"id": ws_id, "name": name}]
    changes.append({"path": gh.WORKSPACES_FILE, "mode": "100644", "type": "blob",
                    "content": _workspaces_file_content(snap["workspaces_file"], entries)})
    start = f"a copy of the {copied} files of `default`" if copy_default else "no schemas"
    body = (f"Creates the workspace **{name}** (`{ws_id}`), starting with {start}.\n\n"
            f"After approval its endpoint is `/eventsValidator/{ws_id}`. Events sent there are rejected "
            f"until the workspace has schemas.\n\nRequested from the Events Validator Workspaces page.")
    return _open_request("create", ws_id, changes, snap, f"Create workspace {ws_id}", body)


def _github_rename(ws_id: str, name: str) -> Dict[str, Any]:
    gh = _gh()
    snap = _snapshot(gh.DEFAULT_BRANCH, all_files=False)
    entries = workspace_entries(snap["workspaces_file"])
    idx = next((i for i, e in enumerate(entries) if isinstance(e, dict) and e.get("id") == ws_id), None)
    if idx is None:
        return _done(False, f"There is no workspace `{ws_id}`.")
    if entries[idx].get("name") == name:
        return _done(False, "That is already the workspace's name.")
    pending = _blocked_by_pending(ws_id)
    if pending:
        return _done(False, pending)
    old = entries[idx].get("name") or ws_id
    entries = [dict(e) if isinstance(e, dict) else e for e in entries]
    entries[idx]["name"] = name
    changes = [{"path": gh.WORKSPACES_FILE, "mode": "100644", "type": "blob",
                "content": _workspaces_file_content(snap["workspaces_file"], entries)}]
    body = (f"Renames the workspace `{ws_id}` from **{old}** to **{name}**. Only the display name "
            f"changes; the id and the endpoint stay the same.\n\nRequested from the Events Validator Workspaces page.")
    return _open_request("rename", ws_id, changes, snap, f"Rename workspace {ws_id}", body)


def _github_delete(ws_id: str) -> Dict[str, Any]:
    gh = _gh()
    snap = _snapshot(gh.DEFAULT_BRANCH)
    entries = workspace_entries(snap["workspaces_file"])
    folder = _ws_folder(ws_id)
    files = sorted(p for p in snap["files"] if p.startswith(folder + "/"))
    listed = any(isinstance(e, dict) and e.get("id") == ws_id for e in entries)
    if not files and not listed:
        return _done(False, f"There is no workspace `{ws_id}`.")
    pending = _blocked_by_pending(ws_id)
    if pending:
        return _done(False, pending)
    # A tree entry with sha None removes the file.
    changes = [{"path": p, "mode": "100644", "type": "blob", "sha": None} for p in files]
    if listed:
        kept = [e for e in entries if not (isinstance(e, dict) and e.get("id") == ws_id)]
        changes.append({"path": gh.WORKSPACES_FILE, "mode": "100644", "type": "blob",
                        "content": _workspaces_file_content(snap["workspaces_file"], kept)})
    # What the validator uses: JSON files directly in the folder, the registry excluded.
    schemas = sum(1 for p in files if p.endswith(".json") and "/" not in p[len(folder) + 1:]
                  and not p.endswith("/repo.json"))
    access_note = ""
    access_file = snap["files"].get(access_store.ACCESS_FILE)
    if access_file:
        from helpers import access_admin
        content = base64.b64decode(_call("GET", f"git/blobs/{access_file['sha']}").json()["content"])
        text = access_admin.without_workspace(content, ws_id)
        if text is not None:
            changes.append({"path": access_store.ACCESS_FILE, "mode": "100644", "type": "blob", "content": text})
            access_note = f"It also removes the access list entry of `{ws_id}` in `access.json`.\n\n"
    body = (f"Deletes the workspace `{ws_id}` and its {schemas} schema{'' if schemas == 1 else 's'}.\n\n"
            f"{access_note}"
            f"After approval, events sent to `/eventsValidator/{ws_id}` are rejected and the sync removes "
            f"the workspace from the validator. Its past results stay in the Validation Report data.\n\n"
            f"**Merge no other changes to `{ws_id}` before this request:** it deletes the files that existed "
            f"when it was sent, so a schema added later would stay behind without a workspace.\n\n"
            f"Requested from the Events Validator Workspaces page.")
    return _open_request("delete", ws_id, changes, snap, f"Delete workspace {ws_id}", body)


# --------------------------------------------------------------------------- GCS operations

def _bucket():
    from helpers import gcp
    bucket = gcp.get_bucket()
    if bucket is None:
        raise RuntimeError("Google Cloud is not available")
    return bucket


def _gcs_create(ws_id: str, copy_default: bool) -> Dict[str, Any]:
    from helpers import gcp
    if ws_id in gcp.listWorkspaceFolders():
        return _done(False, f"A workspace `{ws_id}` already exists.")
    found = access_store.read_file()  # a failed read raises: nothing is created unchecked
    problem = _old_access_problem(ws_id, found[0] if found else None)
    if problem:
        return _done(False, problem)
    bucket = _bucket()
    written: List[str] = []
    copied = 0
    try:
        if copy_default:
            for blob in bucket.list_blobs(delimiter="/"):  # bucket root = default
                if blob.name.endswith(".json") and "/" not in blob.name:
                    target = f"{ws_id}/{blob.name}"
                    bucket.copy_blob(blob, bucket, target)
                    written.append(target)
                    copy = bucket.blob(target)
                    copy.metadata = audit.blob_metadata()  # a copy keeps the source's signature
                    copy.patch()
                    audit.log("schema.write", ws_id, True, object=target)
                    copied += 1
        repo_name = f"{ws_id}/{gcp.repo_file_name}"
        repo_blob = bucket.blob(repo_name)
        if not repo_blob.exists():  # already there when the copy brought default's registry
            repo_blob.metadata = audit.blob_metadata()
            repo_blob.upload_from_string("{}", content_type="application/json")
            written.append(repo_name)
            audit.log("schema.write", ws_id, True, object=repo_name)
    except Exception:
        # No half-built workspace: it would look live and block a retry ("already exists").
        for name in written:
            try:
                bucket.blob(name).delete()
            except Exception:  # noqa: BLE001
                pass
        raise
    start = f" with a copy of {copied} files of `default`" if copy_default else ""
    return _done(True, f"Workspace `{ws_id}` created{start}.", applied=True)


def _gcs_delete(ws_id: str) -> Dict[str, Any]:
    bucket = _bucket()
    from helpers import gcp
    blobs = list(bucket.list_blobs(prefix=f"{ws_id}/"))
    if not blobs:
        return _done(False, f"There is no workspace `{ws_id}`.")
    # Schemas first, the registry last: if this stops halfway, what is left still has its registry,
    # and running the delete again finishes the job (the remaining files are still listed).
    registry = f"{ws_id}/{gcp.repo_file_name}"
    # The access entry goes first: if that fails, nothing has been deleted yet, and a delete that
    # stops halfway leaves a workspace that only admins can open.
    _gcs_remove_access(ws_id)
    blobs.sort(key=lambda b: b.name == registry)
    done = 0
    try:
        for blob in blobs:
            blob.delete()
            audit.log("schema.delete", ws_id, True, object=blob.name)
            done += 1
    except Exception as e:  # noqa: BLE001
        return _done(False, f"Deleted {done} of {len(blobs)} files of `{ws_id}`, then it failed ({e}). "
                            f"Run the delete again to finish.")
    return _done(True, f"Workspace `{ws_id}` deleted ({len(blobs)} files).", applied=True)


def _gcs_remove_access(ws_id: str) -> None:
    from helpers import access_admin
    try:
        found = access_store.read_file()
    except AccessListError:
        return  # not a usable file: left alone, `create_workspace` refuses what it cannot check
    text = access_admin.without_workspace(found[0] if found else None, ws_id)
    if text is None:
        return
    try:
        access_admin.write_gcs(text, found)
    except Exception as e:
        audit.log(authz.MEMBERS_EDIT, ws_id, False)
        if access_admin.is_conflict(e):
            raise RuntimeError("someone else changed the access list at the same moment, so nothing "
                               "was deleted. Try again") from e
        raise
    finally:
        access_store.invalidate()
    audit.log(authz.MEMBERS_EDIT, ws_id, True, reason="workspace deleted")


# --------------------------------------------------------------------------- public API

def _github_mode() -> bool:
    from helpers import storage
    return storage.is_github_mode()


def create_workspace(ws_id: str, name: str, copy_default: bool = False) -> Dict[str, Any]:
    refusal = authz.require(authz.WORKSPACE_CREATE)
    if refusal:
        return _done(False, refusal)
    problem = check_id(ws_id)
    if problem:
        return _done(False, problem)
    try:
        if _github_mode():
            name, problem = clean_name(name)
            if problem:
                return _done(False, problem)
            return _github_create(ws_id, name, copy_default)
        result = _gcs_create(ws_id, copy_default)
        audit.log("workspace.create", ws_id, result["ok"])
        return result
    except Exception as e:  # noqa: BLE001 - reported to the admin, never raised into the page
        if not _github_mode():
            audit.log("workspace.create", ws_id, False)
        return _error(e, "create the workspace")


def rename_workspace(ws_id: str, name: str) -> Dict[str, Any]:
    refusal = authz.require(authz.WORKSPACE_RENAME)
    if refusal:
        return _done(False, refusal)
    if ws_id == DEFAULT_WORKSPACE:
        return _done(False, "`default` cannot be renamed.")
    if _unknown_id(ws_id):
        return _done(False, f"There is no workspace `{ws_id}`.")
    if not _github_mode():
        return _done(False, "Renaming is not available in this installation: a workspace's name is its folder.")
    name, problem = clean_name(name)
    if problem:
        return _done(False, problem)
    try:
        return _github_rename(ws_id, name)
    except Exception as e:  # noqa: BLE001
        return _error(e, "rename the workspace")


def delete_workspace(ws_id: str, confirm_id: str) -> Dict[str, Any]:
    """`confirm_id` must be the id typed again by the admin."""
    refusal = authz.require(authz.WORKSPACE_DELETE)
    if refusal:
        return _done(False, refusal)
    if ws_id == DEFAULT_WORKSPACE:
        return _done(False, "`default` cannot be deleted.")
    if _unknown_id(ws_id):
        return _done(False, f"There is no workspace `{ws_id}`.")
    if confirm_id != ws_id:
        return _done(False, f"Type `{ws_id}` to confirm.")
    try:
        if _github_mode():
            return _github_delete(ws_id)
        result = _gcs_delete(ws_id)
        audit.log("workspace.delete", ws_id, result["ok"])
        return result
    except Exception as e:  # noqa: BLE001
        if not _github_mode():
            audit.log("workspace.delete", ws_id, False)
        return _error(e, "delete the workspace")
