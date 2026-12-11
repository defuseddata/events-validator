"""
Environment state: where a save from the UI ends up.

- green: production view (default branch, direct saves blocked) or a branch identical to it.
- amber: draft, a branch whose schema files differ from the default branch.
- red:   saves go live (GCS mode, or direct saves to the default branch are allowed).

`classify` is pure; `get_environment` gathers the inputs.
"""

import os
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


def branch_differs_from_default(branch: str, default_branch: str) -> Optional[bool]:
    """True if files under the schemas path differ between the branches; None if unknown."""
    root = (github.SCHEMA_REPO_PATH or "").strip("/")
    url = (f"{github.GITHUB_API_BASE}/repos/{github.SCHEMA_REPO_OWNER}/{github.SCHEMA_REPO_NAME}"
           f"/compare/{default_branch}...{branch}")
    try:
        r = requests.get(url, headers=github._get_headers(), params={"per_page": 100}, timeout=10)
        if r.status_code != 200:
            return None
        files = r.json().get("files", [])
    except (requests.exceptions.RequestException, ValueError):
        return None
    prefix = f"{root}/" if root else ""
    return any(f.get("filename", "").startswith(prefix) or
               f.get("previous_filename", "").startswith(prefix) for f in files)


def get_environment(branch: Optional[str] = None) -> Dict[str, Any]:
    from helpers import storage
    if not storage.is_github_mode():
        return classify(False, "main", "main", True)
    branch = branch or storage.get_current_branch()
    default = github.DEFAULT_BRANCH
    allowed = os.getenv("ALLOW_SAVE_TO_DEFAULT_BRANCH", "").strip().lower() in ("1", "true", "yes")
    differs = None if branch == default else branch_differs_from_default(branch, default)
    return classify(True, branch, default, allowed, differs)
