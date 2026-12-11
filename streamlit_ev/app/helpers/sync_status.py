"""
Sync chip data (GitHub mode): did the last change to the schemas on the default branch reach
the validator? Three GitHub calls: latest commit touching the schemas path, runs of the sync
workflow on the default branch (matched by head_sha) and the workflow's state.

`evaluate` is pure; `get_sync_status` fetches (cached ~30 s). A token without Actions read
gives state "hidden".
"""

import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from helpers import github

WORKFLOW_FILE = "sync-to-gcs.yml"
NOT_STARTED_AFTER_SECONDS = 120
CACHE_SECONDS = 30

OK, SYNCING, FAILED, NOT_STARTED = "ok", "syncing", "failed", "not_started"
DISABLED, MISSING, HIDDEN, UNKNOWN = "disabled", "missing", "hidden", "unknown"

_cache: Dict[str, Any] = {"at": 0.0, "key": None, "value": None}


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _pr_link(message: str) -> Optional[str]:
    m = re.search(r"\(#(\d+)\)", (message or "").splitlines()[0] if message else "")
    if not m:
        return None
    return f"{github.get_repo_url()}/pull/{m.group(1)}"


def evaluate(
    commit: Optional[Dict[str, Any]],
    runs: List[Dict[str, Any]],
    workflow_state: str,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    commit: {"sha","html_url","message","date"} or None (nothing ever touched the schemas).
    runs: workflow runs (GitHub API shape), newest first.
    workflow_state: "active", "missing" or GitHub's disabled_* values.
    """
    now = now or datetime.now(timezone.utc)
    workflow_url = f"{github.get_repo_url()}/actions/workflows/{WORKFLOW_FILE}"
    links = {"workflow": workflow_url}
    if commit:
        links["commit"] = commit["html_url"]
        pr = _pr_link(commit.get("message", ""))
        if pr:
            links["pr"] = pr

    def result(state, detail):
        return {"state": state, "detail": detail, "links": links}

    if workflow_state == "missing":
        return result(MISSING, "The sync workflow is not in the repository; changes do not reach the validator.")
    if workflow_state != "active":
        return result(DISABLED, "The sync workflow is disabled; changes do not reach the validator.")
    if commit is None:
        return result(OK, "No schema changes to sync.")

    # A push run carries the push tip, which is the schema commit or a later one.
    run = next((r for r in runs if r.get("head_sha") == commit["sha"] or r.get("contains_commit")), None)
    if run is None:
        age = (now - _parse_time(commit["date"])).total_seconds()
        if age > NOT_STARTED_AFTER_SECONDS:
            return result(NOT_STARTED, "The latest change has no sync run; check that Actions are enabled.")
        return result(SYNCING, "Waiting for the sync to start.")

    links["run"] = run["html_url"]
    if run.get("status") != "completed":
        return result(SYNCING, "Sync in progress.")
    if run.get("conclusion") == "success":
        return result(OK, "The latest change is synced to the validator.")
    return result(FAILED, f"The sync run ended with '{run.get('conclusion')}'; the validator may be out of date.")


def _api(path: str, params: Optional[Dict[str, Any]] = None) -> requests.Response:
    url = f"{github.GITHUB_API_BASE}/repos/{github.SCHEMA_REPO_OWNER}/{github.SCHEMA_REPO_NAME}/{path}"
    return requests.get(url, headers=github._get_headers(), params=params, timeout=10)


def _mark_runs_containing(sha: str, runs: List[Dict[str, Any]]) -> None:
    """Flag runs whose head is the commit or a descendant of it (rebase merges and pushes of
    several commits run on the push tip, not on the schema commit)."""
    for r in runs:
        head = r.get("head_sha")
        if not head:
            continue
        try:
            c = _api(f"compare/{sha}...{head}", {"per_page": 1})
            if c.status_code == 200 and c.json().get("status") in ("ahead", "identical"):
                r["contains_commit"] = True
        except (requests.exceptions.RequestException, ValueError):
            pass


def fetch_sync_status(branch: Optional[str] = None) -> Dict[str, Any]:
    branch = branch or github.DEFAULT_BRANCH
    try:
        wf = _api(f"actions/workflows/{WORKFLOW_FILE}")
        if wf.status_code == 403:
            return {"state": HIDDEN, "detail": "Token cannot read Actions.", "links": {}}
        if wf.status_code == 404:
            workflow_state = "missing"
        elif wf.status_code == 200:
            workflow_state = wf.json().get("state", "active")
        else:
            return {"state": UNKNOWN, "detail": f"GitHub answered {wf.status_code}.", "links": {}}

        params = {"sha": branch, "per_page": 1}
        if github.SCHEMA_REPO_PATH:
            params["path"] = github.SCHEMA_REPO_PATH
        cr = _api("commits", params)
        if cr.status_code != 200:
            return {"state": UNKNOWN, "detail": f"GitHub answered {cr.status_code}.", "links": {}}
        items = cr.json()
        commit = None
        if items:
            c = items[0]
            commit = {"sha": c["sha"], "html_url": c["html_url"], "message": c["commit"]["message"],
                      "date": c["commit"]["committer"]["date"]}

        runs: List[Dict[str, Any]] = []
        if workflow_state == "active":
            rr = _api(f"actions/workflows/{WORKFLOW_FILE}/runs",
                      {"branch": branch, "event": "push", "per_page": 10})
            if rr.status_code == 403:
                return {"state": HIDDEN, "detail": "Token cannot read Actions.", "links": {}}
            if rr.status_code != 200:
                return {"state": UNKNOWN, "detail": f"GitHub answered {rr.status_code}.", "links": {}}
            runs = rr.json().get("workflow_runs", [])
            if commit and not any(r.get("head_sha") == commit["sha"] for r in runs):
                _mark_runs_containing(commit["sha"], runs[:3])
        return evaluate(commit, runs, workflow_state)
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        return {"state": UNKNOWN, "detail": f"Could not read the sync status: {e}", "links": {}}


def get_sync_status(branch: Optional[str] = None) -> Dict[str, Any]:
    key = (github.SCHEMA_REPO_OWNER, github.SCHEMA_REPO_NAME, branch or github.DEFAULT_BRANCH)
    if _cache["key"] == key and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["value"]
    value = fetch_sync_status(branch)
    _cache.update(at=time.monotonic(), key=key, value=value)
    return value
