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
# A save into a workspace that was deleted while this session had it open would create it again.
WORKSPACE_DELETED_MESSAGE = "This workspace was deleted. Nothing was saved."
WORKSPACE_CHECK_FAILED_MESSAGE = (
    "Could not check that the workspace still exists. Nothing was saved. Try again in a moment.")
# Same rule as the sync workflow and the validator.
# No ^/$ anchors on purpose: always use `fullmatch` (`$` would accept a trailing newline).
WORKSPACE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_SESSION_KEY = "workspace"
MAX_LABEL_LENGTH = 80


class WorkspaceListError(Exception):
    """The list of workspaces could not be read. It must never pass for "only default"."""


def validate_workspace(workspace: str) -> str:
    """Return the workspace name if valid, raise ValueError otherwise.

    `default` is a valid name here; it just never becomes a folder.
    """
    if workspace == DEFAULT_WORKSPACE:
        return workspace
    # fullmatch, not match + `$`: `$` also matches before a trailing newline ("foo\n").
    if not isinstance(workspace, str) or not WORKSPACE_PATTERN.fullmatch(workspace):
        raise ValueError(f"Invalid workspace name: {workspace!r}")
    return workspace


def get_current_workspace() -> str:
    """The workspace selected in this session (`default` when none was chosen)."""
    return st.session_state.get(_SESSION_KEY) or DEFAULT_WORKSPACE


def new_explorer_cache(**extra) -> dict:
    """An empty Explorer cache; `extra` adds keys such as branch/workspace."""
    return {"schemas": {}, "health": {}, "last_sync": None, **extra}


def reset_session_caches() -> None:
    """Drop the Explorer cache and the loaded parameter repo (both are per branch/workspace)."""
    if "explorer_cache" in st.session_state:
        # Stamped with the current workspace: the Explorer reloads `repo` when this differs.
        st.session_state["explorer_cache"] = new_explorer_cache(workspace=get_current_workspace())
    if "repo" in st.session_state:
        del st.session_state["repo"]


# Builder state that belongs to the schema being edited. It must not survive a workspace
# switch: with the same event name still loaded, the overwrite guard would treat a save into
# the new workspace as editing an existing schema and skip its "already exists" check.
_BUILDER_STATE_KEYS = (
    "schema", "event_name", "loaded_schema_name", "schema_version", "event_name_conflict",
    # Widgets that stay rendered while the workspace is switched from the Builder page itself:
    # their old value would be written back into the cleared keys above.
    "event_name_input", "schema_version_input",
    "builder_draft_baseline",
    # Leftover result of the previous workspace's save (`upload_status` is initialised to None
    # by app.py, so it is reset rather than deleted).
    "upload_error",
)
_RESET_TO_NONE_KEYS = ("upload_status",)
_BUILDER_STATE_PREFIXES = ("adv_expanded_", "array_expanded_", "arr_nested_reset_epoch_",
                           "event_name_input_", "schema_version_input_")
# Renewed by every reset: a widget keeps its id, and the browser its value, while only its session
# key is deleted, so the old event name or version came back with the next click (into another
# workspace's draft). A new key is a new widget.
_BUILDER_WIDGET_EPOCH = "builder_widget_epoch"


def builder_widget_key(name: str) -> str:
    """The key of the Builder's event name or version input (`name`) in the current draft."""
    epoch = st.session_state.get(_BUILDER_WIDGET_EPOCH, 0)
    return f"{name}_{epoch}" if epoch else name


def builder_defaults() -> dict:
    """The keys the pages read without a fallback, with the values of an empty draft."""
    return {"event_name": "", "schema": {}, "schema_version": 0}


def clear_builder_state() -> None:
    """Forget the schema being edited in the Builder (the draft is discarded)."""
    for key in list(st.session_state.keys()):
        if key in _BUILDER_STATE_KEYS or key.startswith(_BUILDER_STATE_PREFIXES):
            del st.session_state[key]
    for key in _RESET_TO_NONE_KEYS:
        if key in st.session_state:
            st.session_state[key] = None
    st.session_state[_BUILDER_WIDGET_EPOCH] = st.session_state.get(_BUILDER_WIDGET_EPOCH, 0) + 1
    # Seeded again here: this can run mid-run (deep link, gate), after app.py's defaults.
    for key, value in builder_defaults().items():
        st.session_state[key] = value


def clear_param_drafts() -> None:
    """Forget the Params Repo's unsaved parameters: saving them would write them into the
    parameter repository of whichever workspace is open by then."""
    for key in list(st.session_state.keys()):
        if key in ("bulk_params", "new_nested", "show_new_param_builder") or \
                str(key).startswith("edit_nested_"):
            del st.session_state[key]


def set_current_workspace(workspace: str) -> None:
    """Select a workspace and drop session data that belongs to the previous one.

    This discards an unsaved Builder draft. The UI must ask the user first
    (discard and switch / stay); this function does not.
    """
    validate_workspace(workspace)
    if get_current_workspace() == workspace:
        return
    st.session_state[_SESSION_KEY] = workspace
    # A waiting "Confirm Schema Updates" holds schemas of the previous workspace.
    st.session_state.pop("pending_confirmation", None)
    reset_session_caches()
    clear_builder_state()
    clear_param_drafts()


def folder(workspace: Optional[str] = None) -> str:
    """Sub-folder of a workspace relative to the schemas root: "" for default, else "<ws>".

    `None` means the current workspace. An empty or otherwise invalid name is an error,
    never a silent fallback: a write meant for one workspace must not land in another.
    """
    if workspace is None:
        workspace = get_current_workspace()
    workspace = validate_workspace(workspace)
    return "" if workspace == DEFAULT_WORKSPACE else workspace


def join_path(base: str, name: str, workspace: Optional[str] = None) -> str:
    """Build `<base>/<ws>/<name>` (default: `<base>/<name>`); an empty base is skipped."""
    parts = [p for p in (base, folder(workspace), name) if p]
    return "/".join(parts)


def workspace_entries(data) -> list:
    """The raw entry list of a parsed `workspaces.json` ([] when the file is missing, i.e. None).

    One shape rule for the reader (`parse_workspaces`) and the admin writer (`workspace_admin`):
    a file that exists but has another shape (a bare list, a misspelled key) is broken, not
    "no workspaces", so it raises WorkspaceListError.
    """
    if data is None:
        return []
    entries = data.get("workspaces") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        # Offering only default here would send edits meant for another workspace into default.
        raise WorkspaceListError(
            'workspaces.json has an unexpected shape: expected {"workspaces": [{"id": ..., "name": ...}]}'
        )
    return entries


def parse_workspaces(data) -> list:
    """Turn the content of `workspaces.json` into the list of workspaces to offer.

    Expected shape: {"workspaces": [{"id": "demo-b", "name": "Demo B"}, ...]}.
    `default` always comes first and always exists (it is the pre-workspace layout), so a
    missing file (`data` is None) means "only default". A file with another shape raises
    WorkspaceListError. Entries with an invalid or duplicate id, or an id of `default`, are
    skipped instead of breaking the whole list.
    Returns: [{"id": ..., "name": ...}, ...]
    """
    result = [{"id": DEFAULT_WORKSPACE, "name": DEFAULT_WORKSPACE}]
    entries = workspace_entries(data)
    seen = {DEFAULT_WORKSPACE}
    for entry in entries:
        ws_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(ws_id, str) or ws_id in seen or not WORKSPACE_PATTERN.fullmatch(ws_id):
            continue
        name = entry.get("name")
        label = name.strip()[:MAX_LABEL_LENGTH] if isinstance(name, str) and name.strip() else ws_id
        result.append({"id": ws_id, "name": label})
        seen.add(ws_id)
    return result
