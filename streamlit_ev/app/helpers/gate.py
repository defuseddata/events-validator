"""
The access gate, run by `app.py` on every rerun before anything else is drawn, and the banners
about access control. With `ACCESS_CONTROL` off the gate lets everything through.

This is convenience and explanation; the protection itself is in the functions that write.
"""

import os
from typing import Optional

import streamlit as st

from helpers import access_store, authz, identity as identity_module, storage
from helpers.context_bar import read_workspaces, sync_url
from helpers.draft import is_builder_draft_dirty
from helpers.workspace import (clear_builder_state, get_current_workspace,
                               reset_session_caches, set_current_workspace)

_GRANTED = "access_granted_ws"   # the workspace the gate last let this session into
_NOTICE = "access_notice"
# Work in progress that belongs to the workspace somebody has just lost.
_LOST_KEYS = ("pending_confirmation", "bulk_params", "show_new_param_builder", "admin_selected",
              "admin_dialog", "context_pending_ws", "context_after_switch_page")

_BANNER_ICONS = {"warning": ":material/warning:", "info": ":material/info:", "error": ":material/error:"}


def check() -> None:
    """Stop the script (with an explanation) or move to an allowed workspace and branch."""
    if os.getenv("LOCAL_DEV_USER", "").strip():
        identity_module.render_dev_identity_banner(identity_module.current_identity())
    if not authz.is_enforced():
        return
    identity = identity_module.current_identity()
    if identity is None:
        identity_module.render_unconfirmed_screen()
        st.stop()
    admin = authz.is_admin(identity)
    if not admin and access_store.load().access is None:
        _closed_screen(identity)
        st.stop()
    _check_workspace(identity)
    if not admin:
        _check_branch(identity)
    notice = st.session_state.pop(_NOTICE, None)
    if notice:
        st.warning(notice, icon=":material/lock:")


def render_notices(page: str) -> None:
    """Banners about the state of access control. "Not enforced" is shown on the Workspaces page only."""
    enforced = authz.is_enforced()
    if not enforced and page != "admin":
        return
    identity = identity_module.current_identity() if enforced else None
    for level, text in authz.notices(identity):
        getattr(st, level)(text, icon=_BANNER_ICONS[level])


def _allowed(identity) -> Optional[list]:
    """The workspaces to move to, or None when the list of workspaces cannot be read. Ids from
    `access.json` are never used: they may name a deleted workspace, which a save would recreate."""
    workspaces = read_workspaces(quiet=True)
    if workspaces is None:
        return None
    return authz.allowed_workspaces(identity, [w["id"] for w in workspaces])


def _check_workspace(identity) -> None:
    current = get_current_workspace()
    if authz.can(identity, authz.WORKSPACE_VIEW, current):
        st.session_state[_GRANTED] = current
        return
    lost = st.session_state.get(_GRANTED) == current
    dirty = is_builder_draft_dirty()
    refused = st.session_state.get("upload_error") == authz.SAVE_REFUSED_MESSAGE
    allowed = _allowed(identity)
    if lost or dirty:
        for key in _LOST_KEYS:
            st.session_state.pop(key, None)
    st.session_state.pop(_GRANTED, None)

    if not allowed:
        clear_builder_state()
        reset_session_caches()
        _no_access_screen(identity, dirty, unreadable=allowed is None)
        st.stop()

    param = st.query_params.get("ws")
    set_current_workspace(allowed[0])
    if param in (None, current):  # never overwrite a link to another workspace
        sync_url(allowed[0])
    if lost or dirty:
        notice = f"**You no longer have access to `{current}`.** You are now in `{allowed[0]}`."
        if refused:
            notice += " Nothing was saved."
        if dirty:
            notice += " Unsaved changes in the Builder were discarded."
        st.session_state[_NOTICE] = notice
    # Start again: a button pressed for the old workspace must not act on the new one.
    st.rerun()


def _check_branch(identity) -> None:
    if not storage.is_github_mode():
        return
    from helpers.github import DEFAULT_BRANCH
    if not authz.visible_branches(identity, [storage.get_current_branch()], DEFAULT_BRANCH):
        storage.set_current_branch(DEFAULT_BRANCH)
        st.rerun()


# --------------------------------------------------------------------------- full-page screens

def _closed_screen(identity) -> None:
    with st.container(border=True):
        if access_store.load().status == access_store.MISSING:
            st.markdown(":red[:material/lock: **Access to this app has not been set up yet.**]")
            st.markdown(f"You are signed in as `{identity.email}`.")
            contacts = admin_contacts()  # without a list: the operator's admins only
            if contacts:
                st.markdown("Ask one of these admins to set it up:")
                for email in contacts:
                    st.text(email)
            else:
                st.markdown("Ask whoever installed Events Validator to set it up.")
        else:
            st.markdown(":red[:material/lock: **The access list cannot be read, so the app is closed for now.**]")
            st.markdown("Nothing was changed or lost. Ask your technical contact to check it.")
            st.markdown(f"You are signed in as `{identity.email}`.")
        if st.button("Try again", icon=":material/refresh:", key="access_retry"):
            access_store.refresh_if_due()
            st.rerun()


def admin_contacts() -> list:
    """Whom to ask: the admins of the list plus the operator's."""
    access = access_store.load().access
    listed = access.admins if access else ()
    return sorted(set(listed) | set(authz.break_glass_admins()))


def _no_access_screen(identity, discarded: bool, unreadable: bool = False) -> None:
    """`unreadable`: the workspace list could not be read, so there is nowhere safe to move to."""
    st.header("We can't open a workspace for you right now" if unreadable
              else "You don't have access to any workspace yet", anchor=False)
    st.markdown(f"You are signed in as `{identity.email}`.")
    if unreadable:
        st.markdown("The list of workspaces could not be read. Try again in a moment.")
    if discarded:
        st.markdown("Unsaved changes in the Builder were discarded. Nothing was saved.")
    if unreadable and st.button("Try again", icon=":material/refresh:", key="access_retry"):
        st.rerun()
    with st.container(border=True):
        st.markdown("**If this keeps happening, ask one of these admins**" if unreadable
                    else "**Ask one of these admins to add you**")
        for email in admin_contacts():
            st.text(email)
