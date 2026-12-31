"""
Read-only facts for the Workspaces page: schema count and last change per workspace, bucket folder
problems and the waiting requests. No UI here.

Everything is cached for a short while, failures included: the page renders on every click, and
retrying a rate-limited GitHub call (403/429) each time would only make it worse.
A value that could not be read is UNKNOWN, never zero.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

import requests

from helpers import storage
from helpers.access_store import ACCESS_FILE
from helpers.workspace import DEFAULT_WORKSPACE, WORKSPACE_PATTERN, folder

UNKNOWN = "unknown"
STATS_SECONDS = 60
PENDING_SECONDS = 30
# How many recent commits of `schemas/` are opened to find one that touched `default` itself.
_DEFAULT_COMMITS = 10

_cache: Dict[Any, tuple] = {}
_commit_files: Dict[str, List[str]] = {}  # a commit never changes, so no expiry


def clear_cache() -> None:
    _cache.clear()


def _cached(key, seconds: float, fetch: Callable[[], Any]) -> Any:
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < seconds:
        return hit[1]
    value = fetch()
    _cache[key] = (time.monotonic(), value)
    return value


def _repo_file() -> str:
    return os.getenv("REPO_JSON_FILE") or "repo.json"


def _day(stamp: str) -> date:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()


# --------------------------------------------------------------------------- GitHub

def _github_get(resource: str, **params) -> Any:
    from helpers import github as gh
    url = f"{gh.GITHUB_API_BASE}/repos/{gh.SCHEMA_REPO_OWNER}/{gh.SCHEMA_REPO_NAME}/{resource}"
    r = requests.get(url, headers=gh._get_headers(), params=params, timeout=10)
    r.raise_for_status()
    return r.json()


def _files_of(sha: str) -> List[str]:
    if sha not in _commit_files:
        files = _github_get(f"commits/{sha}").get("files", [])
        _commit_files[sha] = [n for f in files for n in (f.get("filename"), f.get("previous_filename")) if n]
    return _commit_files[sha]


def _github_last_change(ws: str) -> Any:
    """Date of the newest commit on the production branch that touched the workspace, None if none."""
    from helpers import github as gh
    base = gh.SCHEMA_REPO_PATH or ""
    path = "/".join(p for p in (base, folder(ws)) if p)
    params = {"sha": gh.DEFAULT_BRANCH, "per_page": _DEFAULT_COMMITS if ws == DEFAULT_WORKSPACE else 1}
    if path:
        params["path"] = path
    commits = _github_get("commits", **params)
    if ws != DEFAULT_WORKSPACE:
        return _day(commits[0]["commit"]["committer"]["date"]) if commits else None
    # `schemas/` also holds the other workspaces' folders, and the API cannot exclude them.
    for commit in commits:
        if any(os.path.dirname(name) == base and name not in (gh.WORKSPACES_FILE, ACCESS_FILE)
               for name in _files_of(commit["sha"])):
            return _day(commit["commit"]["committer"]["date"])
    return UNKNOWN if commits else None


def _github_stats(ws: str) -> Dict[str, Any]:
    from helpers import github as gh
    out = {"schemas": UNKNOWN, "last": UNKNOWN}
    try:
        names = gh.list_schemas(gh.DEFAULT_BRANCH, max_age=STATS_SECONDS, workspace=ws)
        out["schemas"] = len([n for n in names if n not in (_repo_file(), gh.WORKSPACES_FILE)])
    except Exception as e:  # noqa: BLE001 - shown as unknown
        print(f"Could not count the schemas of {ws}: {e}")
    try:
        out["last"] = _github_last_change(ws)
    except Exception as e:  # noqa: BLE001
        print(f"Could not read the last change of {ws}: {e}")
    return out


# --------------------------------------------------------------------------- GCS

def _gcs_stats(bucket, ws: str) -> Dict[str, Any]:
    try:
        prefix = f"{folder(ws)}/" if folder(ws) else ""
        blobs = [b for b in bucket.list_blobs(prefix=prefix or None, delimiter="/")
                 if b.name.endswith(".json") and "/" not in b.name[len(prefix):]]
        schemas = [b for b in blobs if b.name[len(prefix):] != _repo_file()]
        stamps = [b.updated for b in blobs if b.updated]
        return {"schemas": len(schemas), "last": max(stamps).date() if stamps else None}
    except Exception as e:  # noqa: BLE001
        print(f"Could not list the files of {ws}: {e}")
        return {"schemas": UNKNOWN, "last": UNKNOWN}


# --------------------------------------------------------------------------- public

def workspace_stats(ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """{id: {"schemas": int | UNKNOWN, "last": date | None | UNKNOWN}} for the live state."""
    github_mode = storage.is_github_mode()
    bucket = None
    if not github_mode:
        from helpers import gcp
        bucket = gcp.get_bucket()  # in the main thread: it may report an error on the page
        if bucket is None:
            return {ws: {"schemas": UNKNOWN, "last": UNKNOWN} for ws in ids}

    def one(ws):
        return _cached(("stats", github_mode, ws), STATS_SECONDS,
                       lambda: _github_stats(ws) if github_mode else _gcs_stats(bucket, ws))

    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(ids, pool.map(one, ids)))


def bucket_folders() -> Optional[List[str]]:
    """Top-level folders of the schema bucket, None when they cannot be listed."""
    def fetch():
        try:
            from helpers import gcp
            return gcp.listWorkspaceFolders()
        except Exception as e:  # noqa: BLE001
            print(f"Could not list the bucket folders: {e}")
            return None
    return _cached("folders", STATS_SECONDS, fetch)


ACCESS_FOLDER = "_access"  # the access list in the bucket, not a workspace


def folder_problems(ids: Sequence[str]) -> Optional[Dict[str, List[str]]]:
    """What the workspace list and the bucket disagree on, None when the bucket cannot be read.

    GitHub mode: folders without an entry ("unlisted") and entries without a folder ("missing").
    GCS mode (the folders are the list): folders that are not a usable workspace id ("invalid").
    """
    folders = bucket_folders()
    if folders is None:
        return None
    folders = [f for f in folders if f != ACCESS_FOLDER]
    if not storage.is_github_mode():
        return {"invalid": [f for f in folders
                            if f == DEFAULT_WORKSPACE or not WORKSPACE_PATTERN.fullmatch(f)]}
    listed = [i for i in ids if i != DEFAULT_WORKSPACE]
    return {"unlisted": [f for f in folders if f not in listed],
            "missing": [i for i in listed if i not in folders]}


def pending() -> Optional[List[Dict[str, Any]]]:
    """Waiting workspace requests ([] in GCS mode), None when GitHub cannot be asked."""
    if not storage.is_github_mode():
        return []

    def fetch():
        try:
            from helpers import workspace_admin
            return workspace_admin.pending_requests()
        except Exception as e:  # noqa: BLE001
            print(f"Could not check for waiting requests: {e}")
            return None
    return _cached("pending", PENDING_SECONDS, fetch)
