"""
GitHub API helper for schema repository operations.

This module provides functions to interact with a separate GitHub repository
that stores event validation schemas. It supports:
- Reading schemas from any branch
- Listing available branches
- Creating/updating files via commits
- Creating pull requests for schema changes
"""

import os
import json
import base64
import time
import requests
import streamlit as st
from typing import Optional, Dict, List, Any, Tuple
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

from helpers import audit, authz
from helpers.workspace import (join_path, get_current_workspace, reset_session_caches, WorkspaceListError,
                               DEFAULT_WORKSPACE, WORKSPACE_CHECK_FAILED_MESSAGE, WORKSPACE_DELETED_MESSAGE)

load_dotenv()

# Configuration from environment
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
SCHEMA_REPO_OWNER = os.getenv("SCHEMA_REPO_OWNER")
SCHEMA_REPO_NAME = os.getenv("SCHEMA_REPO_NAME")
SCHEMA_REPO_PATH = os.getenv("SCHEMA_REPO_PATH", "schemas")  # Path within repo where schemas live
DEFAULT_BRANCH = os.getenv("SCHEMA_REPO_DEFAULT_BRANCH", "main")

# GitHub API base URL
GITHUB_API_BASE = "https://api.github.com"

# Cache for GitHub client
_github_headers = None


def _get_headers() -> Dict[str, str]:
    """Get headers for GitHub API requests."""
    global _github_headers
    if _github_headers is None:
        _github_headers = {
            "Accept": "application/vnd.github.v3+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if GITHUB_TOKEN:
            _github_headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return _github_headers


def is_configured() -> bool:
    """Check if GitHub integration is properly configured."""
    return bool(SCHEMA_REPO_OWNER and SCHEMA_REPO_NAME)


def get_repo_url() -> str:
    """Get the full repository URL."""
    return f"https://github.com/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}"


MAX_BRANCH_PAGES = 10  # of 100 branches each


def list_branches() -> List[str]:
    """
    List all branches in the schema repository.

    Returns:
        List of branch names, with default branch first.
    """
    if not is_configured():
        return [DEFAULT_BRANCH]

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/branches"

    try:
        branches = []
        params = {"per_page": 100}
        for _ in range(MAX_BRANCH_PAGES):
            response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
            response.raise_for_status()
            branches += [b["name"] for b in response.json()]
            links = response.links
            url = links.get("next", {}).get("url") if isinstance(links, dict) else None
            params = None  # the next link carries its own
            if not url:
                break
        else:
            print(f"Listing branches stopped after {MAX_BRANCH_PAGES} pages")

        # Put default branch first
        if DEFAULT_BRANCH in branches:
            branches.remove(DEFAULT_BRANCH)
            branches.insert(0, DEFAULT_BRANCH)

        return branches
    except requests.exceptions.RequestException as e:
        print(f"Error listing branches: {e}")
        return [DEFAULT_BRANCH]


def _auth_hint(e: Exception) -> str:
    """Explain a GitHub 401/404 that is usually a token problem, or "" for other errors.

    GitHub answers 404 (not 401) when a private repository is requested without a
    token or with one that cannot see it, so a missing token shows up as "Not Found".
    """
    resp = getattr(e, "response", None)
    status = getattr(resp, "status_code", None)
    if status not in (401, 404):
        return ""
    if not GITHUB_TOKEN:
        return (
            "GitHub token is not set (GITHUB_TOKEN is empty), so a private repository "
            "cannot be read. Set github_token in terraform_ui/terraform.tfvars and run terraform apply."
        )
    if status == 401:
        return (
            "GitHub rejected the token (401): it is invalid or has expired. "
            "Create a new token and set github_token in terraform_ui/terraform.tfvars, "
            "then run terraform apply."
        )
    return (
        "GitHub answered 404: the repository or branch was not found, or the token cannot "
        "access this private repository. Check the repository name and the token's scopes."
    )


class GitHubListError(WorkspaceListError):
    """Raised when a list (schemas, workspaces) cannot be fetched from GitHub."""


# Short-lived cache of schema listings, keyed by (workspace, branch):
# {(workspace, branch): (fetched_at, names)}.
# Only successful listings are stored, so an error never turns into a cached "no schemas".
_schema_list_cache: Dict[Tuple[str, str], Tuple[float, List[str]]] = {}


def invalidate_schema_list_cache() -> None:
    """Drop cached schema listings (after a write or a manual refresh). Switching
    branches or workspaces needs no invalidation: the cache is keyed by both."""
    _schema_list_cache.clear()


def _repo_path(name: str = "", workspace: Optional[str] = None) -> str:
    """Repo path of `name` in a workspace: `schemas/<name>` for default,
    `schemas/<ws>/<name>` otherwise. With no name it is the workspace folder itself."""
    return join_path(SCHEMA_REPO_PATH, name, workspace)


def _branch_is_accessible(branch: str) -> bool:
    """True if the branch exists and the token can see it (distinguishes a missing
    schemas/ folder from a 404 caused by a bad token or a missing branch)."""
    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/branches/{branch}"
    try:
        return requests.get(url, headers=_get_headers(), timeout=10).status_code == 200
    except requests.exceptions.RequestException:
        return False


def list_schemas(
    branch: str = DEFAULT_BRANCH, max_age: float = 0, workspace: Optional[str] = None
) -> List[str]:
    """
    List all schema files in the repository for a given branch and workspace.

    Args:
        branch: The branch name to list schemas from.
        max_age: Serve a cached listing no older than this many seconds (0 = always fetch).
        workspace: Workspace to list (default: the current one).

    Returns:
        List of schema filenames (e.g., ["purchase.json", "add_to_cart.json"]).

    Raises:
        GitHubListError: If the GitHub API call fails. An empty list always means
            "no schemas", never "could not check" (the overwrite guard relies on it).
            A 404 on the schemas folder is an empty list only if the branch itself
            is accessible; GitHub also answers 404 for a bad token on a private repo.
    """
    if not is_configured():
        return []

    if workspace is None:
        workspace = get_current_workspace()
    cache_key = (workspace, branch)
    cached = _schema_list_cache.get(cache_key)
    if max_age and cached and time.monotonic() - cached[0] < max_age:
        return list(cached[1])

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{_repo_path(workspace=workspace)}"
    params = {"ref": branch}

    try:
        response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        if response.status_code == 404 and _branch_is_accessible(branch):
            schema_files = []
        else:
            response.raise_for_status()
            files = response.json()
            from helpers.access_store import ACCESS_FILE
            # Full paths: these are files of the repo root only (SCHEMA_REPO_PATH="").
            not_schemas = (ACCESS_FILE, WORKSPACES_FILE)
            schema_files = sorted(
                f["name"] for f in files
                if f["type"] == "file" and f["name"].endswith(".json") and f["name"] != "repo.json"
                and _repo_path(f["name"], workspace) not in not_schemas
            )
    except requests.exceptions.RequestException as e:
        print(f"Error listing schemas: {e}")
        raise GitHubListError(f"Could not list schemas on branch '{branch}': {_auth_hint(e) or e}") from e

    _schema_list_cache[cache_key] = (time.monotonic(), schema_files)
    return list(schema_files)


def read_schema(
    schema_name: str, branch: str = DEFAULT_BRANCH, workspace: Optional[str] = None
) -> Dict[str, Any]:
    """
    Read a single schema file from the repository.

    Args:
        schema_name: The schema filename (e.g., "purchase.json").
        branch: The branch to read from.
        workspace: Workspace to read from (default: the current one).

    Returns:
        The parsed JSON schema as a dictionary, or empty dict on error.
    """
    if not is_configured():
        return {}

    # Ensure .json extension
    if not schema_name.endswith(".json"):
        schema_name = f"{schema_name}.json"

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{_repo_path(schema_name, workspace)}"
    params = {"ref": branch}

    try:
        response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        response.raise_for_status()

        data = response.json()
        content = base64.b64decode(data["content"]).decode("utf-8")
        return json.loads(content)
    except requests.exceptions.RequestException as e:
        print(f"Error reading schema {schema_name}: {e}")
        return {}
    except (json.JSONDecodeError, KeyError) as e:
        print(f"Error parsing schema {schema_name}: {e}")
        return {}


def read_schemas_parallel(schema_names: List[str], branch: str = DEFAULT_BRANCH) -> Dict[str, Dict[str, Any]]:
    """
    Read multiple schemas in parallel.

    Args:
        schema_names: List of schema filenames to read.
        branch: The branch to read from.

    Returns:
        Dictionary mapping schema names to their contents.
    """
    # Resolve the workspace here: worker threads have no session state.
    workspace = get_current_workspace()

    def fetch_one(name: str) -> Tuple[str, Dict[str, Any]]:
        return (name, read_schema(name, branch, workspace))

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(fetch_one, schema_names))

    return dict(results)


def read_repo_json(branch: str = DEFAULT_BRANCH) -> Dict[str, Any]:
    """
    Read the repo.json file (parameter repository) from the schema repo.

    Args:
        branch: The branch to read from.

    Returns:
        The parsed repo.json as a dictionary, or empty dict if not found.
    """
    if not is_configured():
        return {}

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{_repo_path('repo.json')}"
    params = {"ref": branch}

    try:
        response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        if response.status_code == 404:
            return {}
        response.raise_for_status()

        data = response.json()
        content = base64.b64decode(data["content"]).decode("utf-8")
        return json.loads(content)
    except requests.exceptions.RequestException as e:
        print(f"Error reading repo.json: {e}")
        return {}
    except (json.JSONDecodeError, KeyError) as e:
        print(f"Error parsing repo.json: {e}")
        return {}


WORKSPACES_FILE = "workspaces.json"  # repo root, outside schemas/ (never synced to GCS)


def read_workspaces_file(branch: str = DEFAULT_BRANCH) -> Optional[Dict[str, Any]]:
    """
    Read `workspaces.json` from the repo root.

    Returns:
        The parsed content, or None when the file does not exist (an install without
        workspaces: only `default`).

    Raises:
        GitHubListError: If the file cannot be fetched or is not valid JSON. A broken list
            must not look like "no workspaces", so it is an error, not a fallback.
            A 404 counts as "file missing" only if the branch itself is accessible
            (GitHub also answers 404 for a bad token on a private repo).
    """
    if not is_configured():
        return None

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{WORKSPACES_FILE}"
    try:
        response = requests.get(url, headers=_get_headers(), params={"ref": branch}, timeout=10)
        if response.status_code == 404 and _branch_is_accessible(branch):
            return None
        response.raise_for_status()
        content = base64.b64decode(response.json()["content"]).decode("utf-8")
        return json.loads(content)
    except requests.exceptions.RequestException as e:
        print(f"Error reading {WORKSPACES_FILE}: {e}")
        raise GitHubListError(f"Could not read {WORKSPACES_FILE}: {_auth_hint(e) or e}") from e
    except (ValueError, KeyError, TypeError) as e:
        # ValueError covers bad JSON, bad base64 and bad UTF-8; TypeError a directory/list payload.
        print(f"Error parsing {WORKSPACES_FILE}: {e}")
        raise GitHubListError(f"{WORKSPACES_FILE} is not valid: {e}") from e


def deleted_workspace_refusal() -> Optional[str]:
    """Why nothing may be written to the current workspace because it is gone, or None.

    A workspace exists while `workspaces.json` on the default branch lists it. A session that still
    has a deleted one open would otherwise write `schemas/<ws>/` again, and once merged the sync
    would bring its endpoint back. Read uncached on purpose; a failed read refuses too. (The
    bucket's counterpart is gcp.deleted_workspace_refusal.)"""
    from helpers.workspace import parse_workspaces
    workspace = get_current_workspace()
    if workspace == DEFAULT_WORKSPACE:
        return None
    try:
        listed = {w["id"] for w in parse_workspaces(read_workspaces_file(DEFAULT_BRANCH))}
    except Exception as e:  # noqa: BLE001  (GitHubListError, WorkspaceListError or anything else)
        print(f"Could not check that workspace {workspace} still exists: {e}")  # may hold the API URL
        return WORKSPACE_CHECK_FAILED_MESSAGE
    return None if workspace in listed else WORKSPACE_DELETED_MESSAGE


def get_file_sha(file_path: str, branch: str = DEFAULT_BRANCH) -> Optional[str]:
    """
    Get the SHA of a file (required for updates).

    Args:
        file_path: Path to the file within the repo.
        branch: The branch to check.

    Returns:
        The file SHA or None if file doesn't exist.
    """
    if not is_configured():
        return None

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{file_path}"
    params = {"ref": branch}

    try:
        response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json().get("sha")
    except requests.exceptions.RequestException:
        return None


def write_schema(
    schema_name: str,
    content: Dict[str, Any],
    branch: str = DEFAULT_BRANCH,
    commit_message: Optional[str] = None
) -> Tuple[bool, str]:
    """
    Write/update a schema file in the repository.

    Args:
        schema_name: The schema filename (e.g., "purchase.json").
        content: The schema content as a dictionary.
        branch: The branch to write to.
        commit_message: Optional commit message.

    Returns:
        Tuple of (success: bool, message: str).
    """
    refusal = authz.write_refusal(branch)
    if refusal:
        return False, refusal

    if not is_configured():
        return False, "GitHub integration not configured"

    if not GITHUB_TOKEN:
        return False, "GitHub token required for write operations"

    refusal = deleted_workspace_refusal()
    if refusal:
        return False, refusal

    # Every schema write in GitHub mode ends here (single saves and write_multiple_schemas alike):
    # never write over the parameter registry or outside the workspace folder.
    from helpers.event_names import unwritable_schema_file
    problem = unwritable_schema_file(schema_name)
    if problem:
        return False, problem

    # Ensure .json extension
    if not schema_name.endswith(".json"):
        schema_name = f"{schema_name}.json"

    file_path = _repo_path(schema_name)
    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{file_path}"

    # Get existing file SHA if updating
    sha = get_file_sha(file_path, branch)

    # Prepare content
    json_content = json.dumps(content, indent=2)
    encoded_content = base64.b64encode(json_content.encode("utf-8")).decode("utf-8")

    # Prepare request body
    body = {
        "message": audit.commit_message(commit_message or f"Update {schema_name}"),
        "content": encoded_content,
        "branch": branch,
    }

    if sha:
        body["sha"] = sha

    try:
        response = requests.put(url, headers=_get_headers(), json=body, timeout=30)
        response.raise_for_status()
        invalidate_schema_list_cache()
        return True, f"Successfully saved {schema_name}"
    except requests.exceptions.RequestException as e:
        error_msg = str(e)
        if hasattr(e, "response") and e.response is not None:
            try:
                error_msg = e.response.json().get("message", str(e))
            except:
                pass
        return False, f"Error saving {schema_name}: {_auth_hint(e) or error_msg}"


def write_repo_json(
    content: Dict[str, Any],
    branch: str = DEFAULT_BRANCH,
    commit_message: Optional[str] = None
) -> Tuple[bool, str]:
    """
    Write/update the repo.json file in the repository.

    Args:
        content: The repo.json content as a dictionary.
        branch: The branch to write to.
        commit_message: Optional commit message.

    Returns:
        Tuple of (success: bool, message: str).
    """
    refusal = authz.write_refusal(branch)
    if refusal:
        return False, refusal

    if not is_configured():
        return False, "GitHub integration not configured"

    if not GITHUB_TOKEN:
        return False, "GitHub token required for write operations"

    refusal = deleted_workspace_refusal()
    if refusal:
        return False, refusal

    file_path = _repo_path("repo.json")
    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/contents/{file_path}"

    # Get existing file SHA if updating
    sha = get_file_sha(file_path, branch)

    # Prepare content
    json_content = json.dumps(content, indent=2)
    encoded_content = base64.b64encode(json_content.encode("utf-8")).decode("utf-8")

    # Prepare request body
    body = {
        "message": audit.commit_message(commit_message or "Update repo.json"),
        "content": encoded_content,
        "branch": branch,
    }

    if sha:
        body["sha"] = sha

    try:
        response = requests.put(url, headers=_get_headers(), json=body, timeout=30)
        response.raise_for_status()
        return True, "Successfully saved repo.json"
    except requests.exceptions.RequestException as e:
        error_msg = str(e)
        if hasattr(e, "response") and e.response is not None:
            try:
                error_msg = e.response.json().get("message", str(e))
            except:
                pass
        return False, f"Error saving repo.json: {_auth_hint(e) or error_msg}"


def write_multiple_schemas(
    schemas: Dict[str, Dict[str, Any]],
    branch: str = DEFAULT_BRANCH,
    commit_message: Optional[str] = None
) -> Tuple[int, List[str]]:
    """
    Write multiple schemas in a batch (sequential commits).

    Note: For true atomic batch updates, consider using the Git Data API
    to create a single commit with multiple file changes.

    Args:
        schemas: Dict mapping schema names to their content.
        branch: The branch to write to.
        commit_message: Base commit message.

    Returns:
        Tuple of (success_count: int, errors: List[str]).
    """
    success_count = 0
    errors = []

    for schema_name, content in schemas.items():
        msg = commit_message or f"Update {schema_name}"
        success, error = write_schema(schema_name, content, branch, msg)
        if success:
            success_count += 1
        else:
            errors.append(error)

    return success_count, errors


def create_branch(new_branch: str, from_branch: str = DEFAULT_BRANCH) -> Tuple[bool, str]:
    """
    Create a new branch from an existing branch.

    Args:
        new_branch: Name of the new branch to create.
        from_branch: The branch to create from.

    Returns:
        Tuple of (success: bool, message: str).
    """
    refusal = authz.new_branch_refusal(new_branch, from_branch)
    if refusal:
        return False, refusal

    if not is_configured():
        return False, "GitHub integration not configured"

    if not GITHUB_TOKEN:
        return False, "GitHub token required for branch creation"

    # Get the SHA of the source branch
    ref_url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/git/refs/heads/{from_branch}"

    try:
        response = requests.get(ref_url, headers=_get_headers(), timeout=10)
        response.raise_for_status()
        sha = response.json()["object"]["sha"]
    except requests.exceptions.RequestException as e:
        return False, f"Error getting source branch: {e}"

    # Create new branch
    create_url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/git/refs"
    body = {
        "ref": f"refs/heads/{new_branch}",
        "sha": sha,
    }

    try:
        response = requests.post(create_url, headers=_get_headers(), json=body, timeout=10)
        if response.status_code == 422:
            return False, f"Branch '{new_branch}' already exists"
        response.raise_for_status()
        return True, f"Successfully created branch '{new_branch}'"
    except requests.exceptions.RequestException as e:
        return False, f"Error creating branch: {e}"


def create_pull_request(
    title: str,
    body: str,
    head_branch: str,
    base_branch: str = DEFAULT_BRANCH
) -> Tuple[bool, str, Optional[str]]:
    """
    Create a pull request.

    Args:
        title: PR title.
        body: PR description.
        head_branch: The branch with changes.
        base_branch: The branch to merge into.

    Returns:
        Tuple of (success: bool, message: str, pr_url: Optional[str]).
    """
    refusal = authz.write_refusal(head_branch)
    if refusal:
        return False, refusal, None

    if not is_configured():
        return False, "GitHub integration not configured", None

    if not GITHUB_TOKEN:
        return False, "GitHub token required for PR creation", None

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/pulls"

    pr_body = {
        "title": title,
        "body": f"{body}\n\n{audit.trailer()}" if body else audit.trailer(),
        "head": head_branch,
        "base": base_branch,
    }

    try:
        response = requests.post(url, headers=_get_headers(), json=pr_body, timeout=30)
        response.raise_for_status()
        pr_data = response.json()
        return True, "Pull request created", pr_data.get("html_url")
    except requests.exceptions.RequestException as e:
        error_msg = str(e)
        if hasattr(e, "response") and e.response is not None:
            try:
                error_msg = e.response.json().get("message", str(e))
            except:
                pass
        return False, f"Error creating PR: {_auth_hint(e) or error_msg}", None


def get_commit_history(
    file_path: Optional[str] = None,
    branch: str = DEFAULT_BRANCH,
    limit: int = 10
) -> List[Dict[str, Any]]:
    """
    Get commit history, optionally filtered by file.

    Args:
        file_path: File or folder to filter commits by. Without it the history is scoped to the
            current workspace's folder. Note: for `default` that folder is `schemas/`, which also
            contains the other workspaces' sub-folders (the API cannot exclude them).
        branch: The branch to get history for.
        limit: Maximum number of commits to return.

    Returns:
        List of commit information dictionaries.
    """
    if not is_configured():
        return []

    url = f"{GITHUB_API_BASE}/repos/{SCHEMA_REPO_OWNER}/{SCHEMA_REPO_NAME}/commits"
    params = {
        "sha": branch,
        "per_page": limit,
    }

    path = file_path or _repo_path()
    if path:
        params["path"] = path

    try:
        response = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        response.raise_for_status()

        commits = []
        for c in response.json():
            commits.append({
                "sha": c["sha"][:7],
                "message": c["commit"]["message"],
                "author": c["commit"]["author"]["name"],
                "date": c["commit"]["author"]["date"],
                "url": c["html_url"],
            })
        return commits
    except requests.exceptions.RequestException as e:
        print(f"Error getting commit history: {e}")
        return []


# Session state helpers for branch management
def get_current_branch() -> str:
    """Get the currently selected branch from session state."""
    return st.session_state.get("schema_branch", DEFAULT_BRANCH)


def set_current_branch(branch: str):
    """Set the current branch in session state and clear caches."""
    if st.session_state.get("schema_branch") != branch:
        st.session_state.schema_branch = branch
        # Clear caches when branch changes
        reset_session_caches()
