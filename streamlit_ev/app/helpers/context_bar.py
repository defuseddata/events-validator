"""
Context bar shown above every page but Home: workspace switcher, branch selector, status chips.

A workspace switch discards the Builder draft, so with unsaved changes the user is asked first.
`?ws=<id>` opens the app on a workspace (deep link); it follows the same path as a manual switch.
"""

import re
import time
from typing import Optional, Sequence, Tuple

import streamlit as st

from helpers import environment, storage, sync_status
from helpers.components import render_branch_selector
from helpers.workspace import (
    DEFAULT_WORKSPACE,
    get_current_workspace,
    set_current_workspace,
    validate_workspace,
)

QUERY_PARAM = "ws"
SELECT_KEY = "context_ws"
_PENDING_KEY = "context_pending_ws"      # target waiting for the "unsaved changes" answer
_DIALOG_EPOCH_KEY = "context_dialog_epoch"
_SEEN_PARAM_KEY = "context_seen_ws_param"
_LIST_OK_KEY = "context_ws_list_ok"
_LIST_CACHE_KEY = "context_ws_list_cache"
# The bar renders on every rerun (in the Builder: on every edit). Reading workspaces.json from GitHub
# each time is slow and spends API quota, so a successful read is reused for a short while.
# Failures are never cached. Code that changes the list calls `invalidate_workspace_list()`.
LIST_CACHE_SECONDS = 60
_MAX_REASON_LENGTH = 200


def workspace_list_ok() -> bool:
    """False when the last attempt to read the list of workspaces failed."""
    return st.session_state.get(_LIST_OK_KEY, True)


def invalidate_workspace_list() -> None:
    """Forget the cached list, e.g. after a workspace was created, renamed or deleted."""
    st.session_state.pop(_LIST_CACHE_KEY, None)


def resolve_query_workspace(
    param: Optional[str], workspace_ids: Sequence[str], current: str
) -> Tuple[str, Optional[str]]:
    """What to do with `?ws=<param>`: ("none" | "switch" | "invalid" | "unknown", target)."""
    if param is None or param == current:
        return "none", None
    try:
        validate_workspace(param)
    except ValueError:
        return "invalid", param
    if param not in workspace_ids:
        return "unknown", param
    return "switch", param


def _md(text: str) -> str:
    """Show user-provided text literally in Markdown (names, event names, URL values)."""
    return re.sub(r"([\\`*_\[\]<>:$~#|])", r"\\\1", " ".join(str(text).split()))


def _draft_dirty() -> bool:
    from helpers.draft import is_builder_draft_dirty
    return is_builder_draft_dirty()


def _sync_url(workspace: str) -> None:
    """Make `?ws=` match the workspace (absent for default) without treating it as a new deep link."""
    if workspace == DEFAULT_WORKSPACE:
        st.query_params.pop(QUERY_PARAM, None)
        st.session_state[_SEEN_PARAM_KEY] = None
    else:
        st.query_params[QUERY_PARAM] = workspace
        st.session_state[_SEEN_PARAM_KEY] = workspace


def _switch(target: str) -> None:
    st.session_state.pop(_PENDING_KEY, None)
    set_current_workspace(target)
    _sync_url(target)


def _request_switch(target: str) -> None:
    """Switch now, or remember the target until the user answers the dialog."""
    if target == get_current_workspace():
        _sync_url(target)
    elif _draft_dirty():
        st.session_state[_PENDING_KEY] = target
        # New widget keys for every opening of the dialog.
        st.session_state[_DIALOG_EPOCH_KEY] = st.session_state.get(_DIALOG_EPOCH_KEY, 0) + 1
    else:
        _switch(target)


def _keep_current() -> None:
    st.session_state.pop(_PENDING_KEY, None)
    _sync_url(get_current_workspace())


def _on_select() -> None:
    target = st.session_state[SELECT_KEY]
    # The selectbox shows the current workspace until the switch really happens.
    st.session_state[SELECT_KEY] = get_current_workspace()
    _request_switch(target)
    st.session_state[SELECT_KEY] = get_current_workspace()


# Dismissing (X, Esc, click outside) is the same as "Keep editing".
@st.dialog("Unsaved changes in the Builder", on_dismiss=_keep_current)
def _draft_dialog(target: str, names: dict) -> None:
    current_name = _md(names.get(get_current_workspace(), get_current_workspace()))
    target_name = _md(names.get(target, target))
    event = st.session_state.get("event_name")
    event = f"**{_md(event)}**" if event else "a new schema"
    st.markdown(f"You are editing {event} in **{current_name}** and the changes are not saved. "
                f"Opening **{target_name}** discards them.")

    epoch = st.session_state.get(_DIALOG_EPOCH_KEY, 0)
    keep, discard = st.columns(2)
    # The safe button first: Streamlit focuses the first button of a dialog, so Enter presses it.
    if keep.button(f"Keep editing in {current_name}", type="primary", width="stretch",
                   key=f"context_keep_{epoch}"):
        _keep_current()
        st.rerun()
    if discard.button(f"Discard changes and open {target_name}", width="stretch",
                      key=f"context_discard_{epoch}"):
        _switch(target)
        st.rerun()


def _apply_deep_link(ids: list) -> None:
    """Handle `?ws=` once per value, so a refused or pending link does not loop."""
    param = st.query_params.get(QUERY_PARAM)
    if param == st.session_state.get(_SEEN_PARAM_KEY):
        return
    st.session_state[_SEEN_PARAM_KEY] = param
    current = get_current_workspace()
    action, target = resolve_query_workspace(param, ids, current)
    if action == "switch":
        _request_switch(target)
    elif action in ("invalid", "unknown"):
        st.warning(f"Workspace '{_md(target[:80])}' does not exist or is not available; "
                   f"staying in {_md(current)}.")


def _read_workspaces() -> Optional[list]:
    cached = st.session_state.get(_LIST_CACHE_KEY)
    if cached and time.monotonic() - cached[0] < LIST_CACHE_SECONDS:
        st.session_state[_LIST_OK_KEY] = True
        return cached[1]
    try:
        workspaces = storage.list_workspaces()
    except Exception as e:  # WorkspaceListError, or anything else: never "only default"
        st.session_state[_LIST_OK_KEY] = False
        st.session_state.pop(_PENDING_KEY, None)
        st.session_state.pop(_LIST_CACHE_KEY, None)
        reason = " ".join(str(e).split())[:_MAX_REASON_LENGTH].rstrip(".") or type(e).__name__
        # Saving into the current workspace stays correct (its path does not depend on the list);
        # only switching is unavailable.
        st.error(f"Could not read the list of workspaces: {_md(reason)}. "
                 "You can keep working in the current workspace; switching is unavailable until "
                 "the list can be read.")
        return None
    st.session_state[_LIST_OK_KEY] = True
    st.session_state[_LIST_CACHE_KEY] = (time.monotonic(), workspaces)
    return workspaces


def _render_selectors() -> None:
    workspaces = _read_workspaces()
    if workspaces is not None:
        names = {w["id"]: w["name"] for w in workspaces}
        _apply_deep_link(list(names))

    workspace_col, branch_col = st.columns([1, 3], vertical_alignment="bottom")
    current = get_current_workspace()
    with workspace_col:
        if workspaces is None:
            st.markdown(f"Workspace: **{_md(current)}**")
        else:
            ids = list(names)
            if current not in names:
                ids.append(current)
                st.warning(f"Workspace '{_md(current)}' is no longer in the list of workspaces.")
            st.session_state[SELECT_KEY] = current
            st.selectbox(
                "Workspace",
                ids,
                key=SELECT_KEY,
                on_change=_on_select,
                format_func=lambda ws: ws if names.get(ws, ws) == ws else f"{names[ws]} ({ws})",
            )
    with branch_col:
        render_branch_selector(key="context_branch")

    pending = st.session_state.get(_PENDING_KEY)
    if workspaces is not None and pending:
        _draft_dialog(pending, names)


def _environment_chip() -> None:
    try:
        env = environment.get_environment()
        state, label, detail = env["state"], env["label"], env["detail"]
    except Exception as e:
        print(f"Could not read the environment state: {e}")
        st.badge("Environment unknown", color="yellow", icon=":material/help:")
        return
    # Badge colours with text contrast of at least 4.5:1 in both themes (measured 2026-12-29):
    # blue, yellow, red, violet. Gray (3.4:1 in the light theme) and green (4.49:1) are not used.
    color = {"green": "blue", "amber": "yellow", "red": "red"}.get(state, "yellow")
    icon = None
    if state == "green":
        icon = ":material/lock:" if label == "Production" else ":material/check:"
    st.badge(label, color=color, icon=icon, help=_md(detail))


_SYNC_BADGES = {
    sync_status.OK: ("Synced", "blue", ":material/cloud_done:"),
    sync_status.SYNCING: ("Sync running", "violet", ":material/sync:"),
    sync_status.FAILED: ("Sync failed", "red", ":material/error:"),
    sync_status.NOT_STARTED: ("Sync not started", "red", ":material/error:"),
    sync_status.DISABLED: ("Sync disabled", "red", ":material/error:"),
    sync_status.MISSING: ("Sync workflow missing", "red", ":material/error:"),
}


def _sync_chip() -> None:
    try:
        if not storage.is_github_mode():
            return
        status = sync_status.get_sync_status()
        state, detail = status["state"], status.get("detail")
    except Exception as e:
        print(f"Could not read the sync status: {e}")
        state, detail = sync_status.UNKNOWN, None
    if state == sync_status.HIDDEN:  # the token cannot read Actions
        return
    label, color, icon = _SYNC_BADGES.get(state, ("Sync status unknown", "yellow", ":material/help:"))
    st.badge(label, color=color, icon=icon, help=_md(detail) if detail else None)


def render_context_bar() -> None:
    _render_selectors()
    with st.container(horizontal=True):
        _environment_chip()
        _sync_chip()
