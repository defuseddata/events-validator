"""
Environment state: where a save from the UI ends up.

- green: production view (default branch, direct saves blocked) or a branch identical to it.
- amber: draft, a branch whose schema files differ from the default branch.
- red:   saves go live (GCS mode, or direct saves to the default branch are allowed).

`classify` is pure; `get_environment` gathers the inputs.
"""

import os
import time
from typing import Any, Dict, Optional

import requests

from helpers import github

GREEN, AMBER, RED = "green", "amber", "red"


def classify(
    github_mode: bool,
    branch: str,
    default_branch: str,
    direct_saves_allowed: bool,
    differs: Optional[bool] = None,
) -> Dict[str, Any]:
    """`differs`: do the branch's schema files differ from the default branch (None = unknown)."""
    if not github_mode:
        return {"state": RED, "reason": "gcs-direct", "label": "Saves go live",
                "detail": "Saving writes straight to the validator's bucket."}
    if branch == default_branch:
        if direct_saves_allowed:
            return {"state": RED, "reason": "default-direct", "label": "Saves go live",
                    "detail": f"Saving commits straight to {default_branch}, which the sync publishes."}
        return {"state": GREEN, "reason": "production", "label": "Production",
                "detail": f"Read-only view of {default_branch}; create a branch to make changes."}
    if differs is None:
        return {"state": AMBER, "reason": "draft-unknown", "label": "Draft",
                "detail": f"Branch {branch}; could not compare it with {default_branch}."}
    if differs:
        return {"state": AMBER, "reason": "draft", "label": "Draft",
                "detail": f"Branch {branch} has schema changes that are not in {default_branch}."}
    return {"state": GREEN, "reason": "branch-identical", "label": "No changes",
            "detail": f"Branch {branch} has no schema changes against {default_branch}."}


_cache = {}
CACHE_SECONDS = 30
COMPARE_PAGES = 3  # 100 files per page; the compare API lists at most 300 files


def clear_cache():
    """Forget the branch comparisons, e.g. after a write: the chip must not keep saying
    'No changes' for up to CACHE_SECONDS after a schema was saved on the branch."""
    _cache.clear()


def _in_workspace(filename: str, root: str, is_default: bool) -> bool:
    """Is `filename` a schema file of the workspace whose folder is `root`?
    The default workspace owns only the files directly in the root, not the sub-folders."""
    # Only .json files are published by the sync (this also rules out the empty
    # previous_filename of a non-renamed file when the schema path is the repo root).
    if not filename.endswith(".json"):
        return False
    prefix = f"{root}/" if root else ""
    if not filename.startswith(prefix):
        return False
    return not (is_default and "/" in filename[len(prefix):])


def branch_differs_from_default(branch: str, default_branch: str, workspace: Optional[str] = None) -> Optional[bool]:
    """True if the schema files of `workspace` (default: the current one) differ between the
    branches; None if unknown (request failed, or the file list is cut off without a match)."""
    from helpers.workspace import get_current_workspace, DEFAULT_WORKSPACE
    workspace = workspace or get_current_workspace()
    root = github._repo_path(workspace=workspace)
    is_default = workspace == DEFAULT_WORKSPACE
    url = (f"{github.GITHUB_API_BASE}/repos/{github.SCHEMA_REPO_OWNER}/{github.SCHEMA_REPO_NAME}"
           f"/compare/{default_branch}...{branch}")
    try:
        for page in range(1, COMPARE_PAGES + 1):
            r = requests.get(url, headers=github._get_headers(),
                             params={"per_page": 100, "page": page}, timeout=10)
            if r.status_code != 200:
                return None
            files = r.json().get("files", [])
            if any(_in_workspace(f.get("filename", ""), root, is_default) or
                   _in_workspace(f.get("previous_filename", ""), root, is_default) for f in files):
                return True
            if len(files) < 100:
                return False
    except (requests.exceptions.RequestException, ValueError):
        return None
    return None  # 300 files and no match: the rest of the list is not visible


def get_environment(branch: Optional[str] = None) -> Dict[str, Any]:
    from helpers import storage
    from helpers.workspace import get_current_workspace
    if not storage.is_github_mode():
        return classify(False, "main", "main", True)
    branch = branch or storage.get_current_branch()
    default = github.DEFAULT_BRANCH
    allowed = os.getenv("ALLOW_SAVE_TO_DEFAULT_BRANCH", "").strip().lower() in ("1", "true", "yes")
    differs = None
    if branch != default:
        workspace = get_current_workspace()
        key = (branch, workspace)
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            differs = hit[1]
        else:
            differs = branch_differs_from_default(branch, default, workspace)
            _cache[key] = (time.monotonic(), differs)
    return classify(True, branch, default, allowed, differs)
