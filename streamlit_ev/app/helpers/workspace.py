"""
Workspace context for schema storage.

A workspace is a named context inside one installation (e.g. one per website or
mobile app). Layout:
- `default` keeps today's layout: `schemas/*.json` in the repo, the bucket root in GCS.
- any other workspace lives in a sub-folder: `schemas/<ws>/*.json`, `<ws>/*.json` in GCS.

The current workspace is kept in session state. Helpers that run in worker threads
must receive the workspace explicitly (session state is not available there).
"""

import re
from typing import Optional

import streamlit as st

DEFAULT_WORKSPACE = "default"
# Same rule as the sync workflow and the validator.
WORKSPACE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_SESSION_KEY = "workspace"


def validate_workspace(workspace: str) -> str:
    """Return the workspace name if valid, raise ValueError otherwise.

    `default` is a valid name here; it just never becomes a folder.
    """
    if workspace == DEFAULT_WORKSPACE:
        return workspace
    if not isinstance(workspace, str) or not WORKSPACE_PATTERN.match(workspace):
        raise ValueError(f"Invalid workspace name: {workspace!r}")
    return workspace


def get_current_workspace() -> str:
    """The workspace selected in this session (`default` when none was chosen)."""
    return st.session_state.get(_SESSION_KEY) or DEFAULT_WORKSPACE


def set_current_workspace(workspace: str) -> None:
    """Select a workspace and drop session data that belongs to the previous one."""
    validate_workspace(workspace)
    if st.session_state.get(_SESSION_KEY, DEFAULT_WORKSPACE) == workspace:
        return
    st.session_state[_SESSION_KEY] = workspace
    if "explorer_cache" in st.session_state:
        st.session_state["explorer_cache"] = {"schemas": {}, "health": {}, "last_sync": None}
    if "repo" in st.session_state:
        del st.session_state["repo"]


def folder(workspace: Optional[str] = None) -> str:
    """Sub-folder of a workspace relative to the schemas root: "" for default, else "<ws>"."""
    workspace = validate_workspace(workspace or get_current_workspace())
    return "" if workspace == DEFAULT_WORKSPACE else workspace


def join_path(base: str, name: str, workspace: Optional[str] = None) -> str:
    """Build `<base>/<ws>/<name>` (default: `<base>/<name>`); an empty base is skipped."""
    parts = [p for p in (base, folder(workspace), name) if p]
    return "/".join(parts)
