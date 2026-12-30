"""
Who may do what. Every check goes through `can`, so new roles are a change in this module only.

Configuration (environment, set by the operator):
- ACCESS_CONTROL: `off` (also when unset) or `enforced`; any other value means `enforced`.
- BREAK_GLASS_ADMINS: comma-separated addresses that are always admins.

`require*` return a message instead of raising: writes are called from `on_click` handlers and the
storage functions already return `(ok, message)`. Script thread only (they read session state).

Branch rules (a member works only on `<workspace>/...` branches) are here too.
"""

import os
from typing import Iterable, List, Optional, Tuple

from helpers import access_store, identity as identity_module
from helpers.access_model import DEFAULT_WORKSPACE, WORKSPACE_PATTERN, email_problem, normalize
from helpers.identity import Identity
from helpers.workspace import get_current_workspace

WORKSPACE_VIEW = "workspace.view"
SCHEMA_EDIT = "schema.edit"
SCHEMA_SAVE = "schema.save"
WORKSPACE_CREATE = "workspace.create"
WORKSPACE_RENAME = "workspace.rename"
WORKSPACE_DELETE = "workspace.delete"
MEMBERS_EDIT = "access.members.edit"
ADMINS_EDIT = "access.admins.edit"

MEMBER_ACTIONS = frozenset({WORKSPACE_VIEW, SCHEMA_EDIT, SCHEMA_SAVE})  # need a workspace
ADMIN_ACTIONS = frozenset({WORKSPACE_CREATE, WORKSPACE_RENAME, WORKSPACE_DELETE,
                           MEMBERS_EDIT, ADMINS_EDIT})
ACTIONS = MEMBER_ACTIONS | ADMIN_ACTIONS

# Branches of admin requests (`workspace_admin`, `access_admin`). Nobody writes to them from
# the Builder, with access control off too: the change would ride along in the admin's request.
TECHNICAL_PREFIXES = ("workspace/", "access/")

UNKNOWN_ACTOR = "unknown (access control off)"

NO_IDENTITY_MESSAGE = f"{identity_module.NOT_CONFIRMED_TITLE} {identity_module.NOT_CONFIRMED_HINT}"
LIST_CLOSED_MESSAGE = ("The access list cannot be read, so the app is closed for now. Nothing was "
                       "changed or lost. Ask your technical contact to check it.")
NOT_SET_UP_MESSAGE = "Access to this app has not been set up yet. Nothing was saved."
SAVE_REFUSED_MESSAGE = "You no longer have access to this workspace. Nothing was saved."
NO_ACCESS_MESSAGE = "You don't have access to this workspace."
ADMIN_ONLY_ACCESS_MESSAGE = "Only admins can change access."
ADMIN_ONLY_MESSAGE = "Only admins can do this."
BROKEN_LIST_EDIT_MESSAGE = ("The access list cannot be read, so it cannot be changed here. "
                            "Fix `access.json` first.")
TECHNICAL_BRANCH_MESSAGE = ("Branches starting with `workspace/` or `access/` hold admin requests. "
                            "Nothing can be saved to them here.")
DEFAULT_BRANCH_ADMIN_MESSAGE = ("Only admins can save to the default branch. Create a branch with the + "
                                "button next to the branch list, then save there.")
# `{prefix}` is the workspace's branch prefix.
NO_WORKSPACE_BRANCH_MESSAGE = ("This branch belongs to no workspace, so you cannot save here. Ask an "
                               "admin to move your changes to a `{prefix}...` branch.")


def is_enforced() -> bool:
    return os.getenv("ACCESS_CONTROL", "").strip().lower() not in ("", "off")


def break_glass_admins() -> Tuple[str, ...]:
    """The operator's admins. Unusable entries (also `*@domain`) are ignored."""
    entries = os.getenv("BREAK_GLASS_ADMINS", "").split(",")
    return tuple(sorted({normalize(e) for e in entries if e.strip() and not email_problem(e.strip())}))


def is_admin(identity: Optional[Identity]) -> bool:
    """With access control off everybody is an admin, as before access lists existed."""
    if not is_enforced():
        return True
    if identity is None:
        return False
    if identity.email in break_glass_admins():
        return True
    access = access_store.load().access  # None unless the list is usable: fail closed
    return access is not None and access.is_admin(identity.email)


def _valid_workspace(workspace) -> bool:
    return isinstance(workspace, str) and (
        workspace == DEFAULT_WORKSPACE or bool(WORKSPACE_PATTERN.fullmatch(workspace)))


def can(identity: Optional[Identity], action: str, workspace: Optional[str] = None) -> bool:
    """May `identity` do `action`? Unknown actions and a missing workspace are refused."""
    if action not in ACTIONS or (action in MEMBER_ACTIONS and not _valid_workspace(workspace)):
        return False
    if not is_enforced():
        return True
    if identity is None:
        return False
    if is_admin(identity):
        # A broken file is repaired in the repository or bucket, not overwritten from the UI.
        if action in (MEMBERS_EDIT, ADMINS_EDIT):
            return access_store.load().status != access_store.INVALID
        return True
    if action in ADMIN_ACTIONS:
        return False
    access = access_store.load().access
    return access is not None and access.is_member(workspace, identity.email, identity.hd)


def require(action: str, workspace: Optional[str] = None) -> Optional[str]:
    """None when the person of this session may do `action`, otherwise why not."""
    identity = identity_module.current_identity() if is_enforced() else None
    if can(identity, action, workspace):
        return None
    if action not in ACTIONS or (action in MEMBER_ACTIONS and not _valid_workspace(workspace)):
        return "This action is not allowed."
    if identity is None:
        return NO_IDENTITY_MESSAGE
    if action in (MEMBERS_EDIT, ADMINS_EDIT):
        return BROKEN_LIST_EDIT_MESSAGE if is_admin(identity) else ADMIN_ONLY_ACCESS_MESSAGE
    if not is_admin(identity) and access_store.load().access is None:
        missing = access_store.load().status == access_store.MISSING
        return NOT_SET_UP_MESSAGE if missing else LIST_CLOSED_MESSAGE
    if action in ADMIN_ACTIONS:
        return ADMIN_ONLY_MESSAGE
    return SAVE_REFUSED_MESSAGE if action == SCHEMA_SAVE else NO_ACCESS_MESSAGE


def allowed_workspaces(identity: Optional[Identity], all_ids: Iterable[str]) -> List[str]:
    """The workspaces `identity` may see, in the order given."""
    return [ws for ws in all_ids if can(identity, WORKSPACE_VIEW, ws)]


def actor() -> str:
    """For `Changed-by:` and the audit line: the verified address, never a guess."""
    identity = identity_module.current_identity()
    if identity:
        return identity.email
    return "unknown" if is_enforced() else UNKNOWN_ACTOR


def session_is_admin() -> bool:
    """`is_admin` for the person of this session."""
    return is_admin(identity_module.current_identity() if is_enforced() else None)


# --------------------------------------------------------------------------- branches

def branch_prefix(workspace: str) -> str:
    """What a working branch of `workspace` starts with (enforced for members, else suggested)."""
    return f"{workspace}/"


def _is_technical(branch: str) -> bool:
    return branch.startswith(TECHNICAL_PREFIXES)


def is_request_branch(branch: str) -> bool:
    """A branch of an admin request (`workspace/...`, `access/...`): nothing is edited there."""
    return _is_technical(branch)


def branch_write_refusal(identity: Optional[Identity], branch: str, workspace: str) -> Optional[str]:
    """Why `identity` may not save the schemas of `workspace` to `branch`, or None.

    Says nothing about the default branch for admins: `storage` blocks direct saves there.
    """
    if _is_technical(branch):
        return TECHNICAL_BRANCH_MESSAGE
    if not can(identity, SCHEMA_SAVE, workspace):
        return SAVE_REFUSED_MESSAGE
    if not is_enforced() or is_admin(identity):
        return None
    prefix = branch_prefix(workspace)
    if branch.startswith(prefix) and len(branch) > len(prefix):
        return None
    if branch == _default_branch():
        return DEFAULT_BRANCH_ADMIN_MESSAGE
    if "/" not in branch:
        return NO_WORKSPACE_BRANCH_MESSAGE.format(prefix=prefix)
    return f"Changes to `{workspace}` can only be saved to a `{prefix}...` branch."


def require_branch(branch: str, workspace: str) -> Optional[str]:
    """`branch_write_refusal` for the person of this session."""
    identity = identity_module.current_identity() if is_enforced() else None
    if is_enforced() and identity is None and not _is_technical(branch):
        return NO_IDENTITY_MESSAGE
    return branch_write_refusal(identity, branch, workspace)


def _default_branch() -> str:
    from helpers import github  # not at import time: github imports this module
    return github.DEFAULT_BRANCH


def write_refusal(branch: Optional[str] = None) -> Optional[str]:
    """Why the person of this session may not write to the current workspace (on `branch`, for a
    repository), or None. Every function that writes schemas calls this (or `require`) first."""
    workspace = get_current_workspace()
    return require(SCHEMA_SAVE, workspace) if branch is None else require_branch(branch, workspace)


def new_branch_refusal(new_branch: str, from_branch: str) -> Optional[str]:
    """Why the person of this session may not create `new_branch` from `from_branch`, or None."""
    refusal = require_branch(new_branch, get_current_workspace())
    if refusal or not is_enforced():
        return refusal
    # A member must not copy somebody else's unmerged work into a branch of their own.
    identity = identity_module.current_identity()
    if not visible_branches(identity, [from_branch], _default_branch()):
        return "You cannot create a branch from a branch you have no access to."
    return None


def visible_branches(identity: Optional[Identity], branches: Iterable[str], default_branch: str) -> List[str]:
    """The branches to offer: a member sees the default one and `<ws>/...` of own workspaces."""
    branches = list(branches)
    if not is_enforced() or is_admin(identity):
        return branches
    result = []
    for branch in branches:
        prefix, slash, rest = branch.partition("/")
        if branch == default_branch or (
                slash and rest and not _is_technical(branch) and can(identity, WORKSPACE_VIEW, prefix)):
            result.append(branch)
    return result


# --------------------------------------------------------------------------- notices

def notices(identity: Optional[Identity]) -> List[Tuple[str, str]]:
    """Banners for the current state of access control: [("warning" | "info" | "error", text)]."""
    if not is_enforced():
        return [("warning", "**Access lists are not enforced yet.** Everyone who can sign in can open "
                            "and change everything.")]
    state = access_store.load()
    if state.status == access_store.STALE:
        return [("warning", "The access list could not be refreshed. Using the version from a few "
                            "minutes ago.")]
    if state.status == access_store.OK or not is_admin(identity):
        return []  # everybody else gets the closed screen, not a banner
    if state.status == access_store.MISSING:
        return [("warning", "The access list does not exist yet.")]
    if state.status == access_store.INVALID:
        return [("error", "**The access list cannot be read. Only admins set by the operator can get in.**"
                          f"\n\nError: {state.error}")]
    return [("error", "**The access list cannot be read. Only admins set by the operator can get in.**")]
