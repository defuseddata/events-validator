"""
Reusable UI components for the Events Validator application.
"""

import re
import streamlit as st
from typing import Optional, Callable
from helpers import authz, identity as identity_module
from helpers.workspace import get_current_workspace
from helpers.storage import (
    is_github_mode,
    list_branches,
    get_current_branch,
    set_current_branch,
    get_storage_info,
    create_branch,
    clear_cache,
)


def render_branch_selector(
    key: str = "branch_selector",
    on_change: Optional[Callable] = None,
    show_create: bool = True,
    compact: bool = False
):
    """
    Render a branch selector dropdown with optional create branch functionality.

    Args:
        key: Unique key for the widget.
        on_change: Optional callback when branch changes.
        show_create: Whether to show the create branch button.
        compact: Whether to use compact layout.
    """
    if not is_github_mode():
        # In GCS mode, just show a note
        if not compact:
            st.caption("Storage: GCS (single branch)")
        return

    from helpers.github import DEFAULT_BRANCH
    branches = list_branches()
    if authz.is_enforced():
        # A member sees the default branch and the branches of their own workspaces.
        branches = authz.visible_branches(identity_module.current_identity(), branches, DEFAULT_BRANCH)
    # Branches of admin requests are not for editing (saves there are refused); the requests
    # themselves are on the Workspaces page. Nobody is left on one.
    branches = [b for b in branches if not authz.is_request_branch(b)]
    current = get_current_branch()
    if authz.is_request_branch(current):
        set_current_branch(DEFAULT_BRANCH)
        current = DEFAULT_BRANCH

    # Ensure current branch is in the list
    if current not in branches:
        branches.insert(0, current)

    current_idx = branches.index(current) if current in branches else 0

    info = get_storage_info()

    # One compact row, identical on every page. `compact` is kept only for
    # backward compatibility. Buttons are icon-only (tooltip via `help`) so
    # they never wrap.
    widths = [5, 1, 1, 7] if show_create else [5, 1, 8]
    cols = st.columns(widths, vertical_alignment="center")
    col_sel, col_refresh = cols[0], cols[1]
    col_new = cols[2] if show_create else None
    col_badge = cols[-1]

    with col_sel:
        new_branch = st.selectbox(
            "Branch",
            branches,
            index=current_idx,
            key=key,
            label_visibility="collapsed",
            help="Select the branch to work with",
        )
    with col_refresh:
        if st.button(
            ":material/refresh:",
            key=f"{key}_refresh",
            help="Refresh from GitHub",
            use_container_width=True,
        ):
            clear_cache()
            st.rerun()
    if col_new is not None:
        with col_new:
            if st.button(
                ":material/add:",
                key=f"{key}_create_btn",
                help="Create new branch",
                use_container_width=True,
            ):
                # New widget keys for every opening of the dialog.
                epoch = st.session_state.get("branch_dialog_epoch", 0) + 1
                st.session_state["branch_dialog_epoch"] = epoch
                _show_create_branch_dialog()
    with col_badge:
        # The environment chip of the context bar says whether this is production, so no
        # separate "production" badge here.
        label = f"GitHub · {info['owner']}/{info['repo']} @ {current}".replace("]", ")")
        st.markdown(f":gray-badge[{label}]")

    # Handle branch change
    if new_branch != current:
        set_current_branch(new_branch)
        if on_change:
            on_change(new_branch)
        st.rerun()


@st.dialog("Create New Branch")
def _show_create_branch_dialog():
    """Dialog for creating a new branch.

    A branch of a workspace starts with `<workspace>/`. A member cannot choose otherwise; admins,
    and everybody with access control off, get it as a suggestion.
    """
    current = get_current_branch()
    prefix = authz.branch_prefix(get_current_workspace())
    locked = not authz.session_is_admin()
    key = f"new_branch_name_{st.session_state.get('branch_dialog_epoch', 0)}"

    st.markdown(f"Creating a new branch from **{current}**")

    help_text = "Use lowercase letters, numbers, and hyphens. Slashes are allowed for organization."
    if locked:
        st.markdown(f"Branches of this workspace start with `{prefix}`.")
        typed = st.text_input(f"Branch name after `{prefix}`", placeholder="my-new-schema",
                              help=help_text, key=key).strip().removeprefix(prefix)
        new_name = prefix + typed if typed else ""
    else:
        typed = st.text_input(
            "Branch name",
            placeholder=f"{prefix}my-new-schema",
            help=f"{help_text} Suggested: start with `{prefix}`, so that members of the workspace "
                 "can use the branch.",
            key=key,
        )
        new_name = typed

    col1, col2 = st.columns(2)

    with col1:
        if st.button("Cancel", use_container_width=True):
            st.rerun()

    with col2:
        if st.button("Create", type="primary", use_container_width=True, disabled=not new_name):
            if new_name:
                # Validate branch name (for a member: the part after the prefix)
                if not re.match(r'^[a-zA-Z0-9][a-zA-Z0-9/_-]*$', typed):
                    st.error("Invalid branch name. Use letters, numbers, hyphens, underscores, and slashes.")
                    return

                success, message = create_branch(new_name, current)
                if success:
                    st.success(message)
                    set_current_branch(new_name)
                    clear_cache()
                    st.rerun()
                else:
                    st.error(message)


def render_storage_status(detailed: bool = False):
    """
    Render a status indicator showing the current storage configuration.

    Args:
        detailed: Whether to show detailed information.
    """
    info = get_storage_info()

    if info["mode"] == "github":
        if detailed:
            st.markdown(f"""
            **Storage Mode:** GitHub Repository

            - **Repository:** [{info['owner']}/{info['repo']}]({info['url']})
            - **Current Branch:** {get_current_branch()}
            - **Multi-branch Support:** Yes

            Changes are committed to GitHub and synced to GCS via GitHub Actions.
            """)
        else:
            col1, col2 = st.columns([1, 4])
            with col1:
                st.markdown("**GitHub**")
            with col2:
                st.caption(f"{info['owner']}/{info['repo']} @ {get_current_branch()}")
    else:
        if detailed:
            st.markdown(f"""
            **Storage Mode:** Google Cloud Storage (Direct)

            - **Bucket:** `{info['bucket']}`
            - **Multi-branch Support:** No

            Changes are saved directly to GCS. Consider configuring GitHub integration for version control.
            """)
        else:
            bucket_url = f"https://console.cloud.google.com/storage/browser/{info['bucket']}"
            st.caption(f"Storage: GCS ([{info['bucket']}]({bucket_url}))")


def render_commit_history(file_path: Optional[str] = None, limit: int = 5):
    """
    Render recent commit history for a file or the whole schema directory.

    Args:
        file_path: Optional file path to filter commits.
        limit: Maximum number of commits to show.
    """
    if not is_github_mode():
        st.info("Commit history requires GitHub mode")
        return

    from helpers.storage import get_commit_history

    commits = get_commit_history(file_path, limit=limit)

    if not commits:
        st.info("No commit history available")
        return

    st.markdown("**Recent Changes**")
    for commit in commits:
        with st.container():
            col1, col2 = st.columns([4, 1])
            with col1:
                # Truncate long messages
                msg = commit["message"].split("\n")[0]
                if len(msg) > 60:
                    msg = msg[:57] + "..."
                st.markdown(f"[`{commit['sha']}`]({commit['url']}) {msg}")
            with col2:
                st.caption(commit["date"][:10])


def render_sync_status():
    """
    Render the sync status between GitHub and GCS.

    This shows whether the current branch schemas are synced to GCS.
    """
    if not is_github_mode():
        return

    from helpers.github import DEFAULT_BRANCH

    current = get_current_branch()

    if current == DEFAULT_BRANCH:
        st.success(f"Schemas are automatically synced to GCS on push to {DEFAULT_BRANCH}")
    else:
        st.info(f"Branch '{current}' lives on GitHub only. Its schemas reach GCS (and the validator) when it is merged to {DEFAULT_BRANCH}.")
