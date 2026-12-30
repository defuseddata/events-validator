"""
Workspaces page (page key "admin"): the workspaces of this installation.

Content and layout follow the accepted mockup (v4.3). Native Streamlit only.
Requests are built by `helpers/workspace_admin` and, for the access lists, `helpers/access_admin`;
this module only shows them and asks.
In dialogs the safe button comes first: Streamlit focuses the first button, so Enter presses it.
"""

import os
import re
from datetime import date
from urllib.parse import quote

import streamlit as st

from helpers import (access_admin, access_store, authz, gate, identity as identity_module, storage,
                     workspace_admin, workspace_stats)
from helpers.access_model import AccessList, unknown_workspaces
from helpers.context_bar import (
    invalidate_workspace_list,
    md_text,
    open_workspace,
    read_workspaces,
    render_pending_switch,
    sync_url,
    visible_workspaces,
)
from helpers.health import ERROR, UNKNOWN, WARN, endpoint_config, run_all
from helpers.workspace import (
    DEFAULT_WORKSPACE as DEFAULT,
    MAX_LABEL_LENGTH,
    WORKSPACE_PATTERN,
    get_current_workspace,
    set_current_workspace,
)
from helpers.workspace_stats import UNKNOWN

_SELECTED = "admin_selected"
# {"kind": "create"|"rename"|"delete"|"add"|"remove", "ws": id (None: the admins), "epoch": n, "entry": str}
_DIALOG = "admin_dialog"
_EPOCH = "admin_dialog_epoch"
_FLASH = "admin_flash"

COLS = [2.7, 1.5, 2.8, 1.45, 1.6, 1.55, 1.45]
NO_ENDPOINT = "Endpoint address not configured."
BLOCKED_WHY = ("New workspace, Rename, Delete and access changes are unavailable until this request is "
               "approved or closed.")
ACCESS_WAITING_WHY = "Unavailable while a request is waiting for approval."
DOMAIN_HINT = ("Domain entries work only for accounts managed by your company's Google Workspace; "
               "add people by email otherwise.")
FIRST_ADMIN_WHY = "Add the first admin before adding people: see **Admins**, below the workspace list."
ID_RULE = ("Lowercase letters, digits, `-` and `_`, starting with a letter or digit (at most 63). "
           "It becomes part of the endpoint URL and cannot be changed later. "
           "`default`, `workspace` and `access` are reserved.")


# --------------------------------------------------------------------------- small helpers

def _github() -> bool:
    return storage.is_github_mode()


def _base_url():
    host = endpoint_config()["host"]
    return f"https://{host}" if host else None


def _path(ws: str) -> str:
    return "/eventsValidator" + ("" if ws == DEFAULT else f"/{ws}")


def endpoint(ws: str):
    """Full endpoint of a workspace, None when the gateway host is not configured."""
    base = _base_url()
    return base + _path(ws) if base else None


def _credentials_url() -> str:
    """The validator's API key in the GCP console, the credentials list when its uid is not set."""
    project = os.getenv("GCP_PROJECT")
    uid = (os.getenv("VALIDATOR_API_KEY_UID") or "").strip()
    url = "https://console.cloud.google.com/apis/credentials" + (f"/key/{quote(uid, safe='')}" if uid else "")
    return url + (f"?project={project}" if project else "")


def ordered_ids(names: dict, current: str) -> list:
    """default first, the current workspace second, the rest alphabetically by name."""
    rest = sorted((i for i in names if i not in (DEFAULT, current)), key=lambda i: (names[i].lower(), i))
    return [DEFAULT] + ([current] if current in names and current != DEFAULT else []) + rest


def relative(day, today=None) -> str:
    if day is None:
        return "–"
    if day == UNKNOWN:
        return UNKNOWN
    n = ((today or date.today()) - day).days
    if n <= 0:
        return "today"
    if n == 1:
        return "yesterday"
    if n < 14:
        return f"{n} days ago"
    if n < 60:
        return f"{n // 7} weeks ago"
    return f"{n // 30} months ago"


def _count(n) -> str:
    return f"{n} schema{'' if n == 1 else 's'}"


def suggest_id(raw: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower())
    s = re.sub(r"-{2,}", "-", re.sub(r"^[-_]+", "", s))[:63].rstrip("-_")
    return s if s not in (DEFAULT, *workspace_admin.RESERVED_IDS) and WORKSPACE_PATTERN.fullmatch(s) else ""


def _access_ids() -> set:
    """Ids that have an entry in the access list (empty when there is no usable list)."""
    access = access_store.load().access
    return set(access.workspaces) if access else set()


def id_problem(ws_id: str, used, waiting=(), listed=()):
    """Why a new workspace cannot get this id, or None (also None while it is empty)."""
    if not ws_id:
        return None
    if ws_id == DEFAULT or ws_id in workspace_admin.RESERVED_IDS:
        return f"`{ws_id}` is reserved. Choose another id."
    if ws_id in used:
        return f"`{ws_id}` is already used by another workspace."
    if ws_id in waiting:
        return f"`{ws_id}` is already waiting for approval."
    if ws_id in listed:
        return workspace_admin.old_access_message(ws_id)
    if WORKSPACE_PATTERN.fullmatch(ws_id):
        return None
    if re.search(r"[A-Z]", ws_id):
        why = "Uppercase letters are not allowed."
    elif " " in ws_id:
        why = "Spaces are not allowed."
    elif ws_id[0] in "-_":
        why = "The id must start with a letter or digit."
    else:
        bad = " ".join(sorted({c for c in ws_id if not re.fullmatch(r"[a-z0-9_-]", c)}))
        why = f"These characters are not allowed: `{bad}`." if bad else "The id can be at most 63 characters long."
    suggestion = suggest_id(ws_id)
    if suggestion and suggestion not in used and suggestion not in listed:
        why += f" Try `{suggestion}`."
    return why


def _external(label: str, url: str) -> None:
    st.link_button(label, url, icon=":material/open_in_new:", type="tertiary")


def _status(count, deleting: bool) -> None:
    """One state per workspace. Green text for Active: the green badge is below 4.5:1."""
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if deleting:
            st.badge("Waiting for approval", icon=":material/schedule:", color="yellow")
            st.markdown("to be deleted", width="content")
        elif count == UNKNOWN:
            st.badge("Status unknown", icon=":material/help:", color="yellow")
            st.markdown("could not read the schemas", width="content")
        elif count == 0:
            st.badge("No schemas yet", icon=":material/inbox:", color="yellow")
            st.markdown("events are rejected", width="content")
        else:
            st.markdown(":green[:material/check_circle: **Active**]", width="content")
            st.markdown("events are validated", width="content")


def _permanent_badge() -> None:
    st.badge("Permanent", icon=":material/lock:", color="blue",
             help="default is permanent: it cannot be renamed or deleted.")


# --------------------------------------------------------------------------- dialogs

def _open_dialog(kind: str, ws: str = None, entry: str = None) -> None:
    # A new epoch gives new widget keys, so nothing typed or reported earlier comes back.
    st.session_state[_EPOCH] = st.session_state.get(_EPOCH, 0) + 1
    st.session_state[_DIALOG] = {"kind": kind, "ws": ws, "epoch": st.session_state[_EPOCH], "entry": entry}


def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _send(call, *args, deleted: str = None, section: str = None, **kwargs) -> None:
    """Run a change, keep its result for the page (or for one `section` of it), close the dialog."""
    with st.spinner("Sending…" if _github() else "Saving…"):
        result = {**call(*args, **kwargs), "section": section}
    st.session_state[_FLASH] = result
    _close_dialog()
    workspace_stats.clear_cache()
    invalidate_workspace_list()
    if deleted and result["ok"] and result["applied"]:
        st.session_state.pop(_SELECTED, None)
        if get_current_workspace() == deleted:
            set_current_workspace(DEFAULT)
            sync_url(DEFAULT)
    st.rerun()


def _cancel(column, key: str) -> None:
    if column.button("Cancel", width="stretch", key=key):
        _close_dialog()
        st.rerun()


@st.dialog("New workspace", width="large", on_dismiss=_close_dialog)
def _create_dialog(epoch: int, names: dict, default_count, waiting: list) -> None:
    gh = _github()
    columns = st.columns(2, gap="medium")
    name = ""
    if gh:
        name = columns[0].text_input("Name", key=f"admin_new_name_{epoch}", max_chars=MAX_LABEL_LENGTH,
                                     placeholder="e.g. Demo C · landing pages",
                                     help="Shown in the workspace list. You can change it later.")
        columns[0].markdown("For example the website or app this workspace is for.")
    id_column = columns[1] if gh else columns[0]
    # The id is never written into the field: an empty field means "use the suggestion".
    suggestion = suggest_id(name)
    typed = id_column.text_input("Workspace id", key=f"admin_new_id_{epoch}", max_chars=63,
                                 placeholder=suggestion or ("filled in from the name" if gh else "e.g. demo-c"))
    if not typed.strip() and suggestion:
        id_column.markdown(f"Leave empty to use `{suggestion}`.")
    id_column.markdown(ID_RULE)

    ws_id = typed.strip() or suggestion
    error = id_problem(ws_id, names, waiting, _access_ids())
    if error:
        st.error(error, icon=":material/error:")
    elif ws_id:
        st.markdown("**Endpoint after approval**" if gh else "**Endpoint**")
        url = endpoint(ws_id)
        if url:
            st.code(url, language=None, wrap_lines=True)
        else:
            st.markdown(NO_ENDPOINT)

    copy_label = "Copy of default" if default_count == UNKNOWN else f"Copy of default ({_count(default_count)})"
    start = st.radio("Start with", ["Empty", copy_label], key=f"admin_new_start_{epoch}", horizontal=True)
    copy = start != "Empty"
    st.markdown("A one-time copy. Later changes to default are not copied over." if copy else
                "No schemas yet. Events sent to it are rejected until you add schemas.")
    st.markdown("**What happens next:** a request is opened in GitHub. Someone with approval rights "
                "must approve it before the workspace is created." if gh else
                "**What happens next:** the workspace is created immediately and its endpoint works right away.")

    cancel, send = st.columns(2)
    _cancel(cancel, f"admin_create_cancel_{epoch}")
    if send.button("Send for approval" if gh else "Create workspace", type="primary", width="stretch",
                   disabled=bool(error) or not ws_id, key=f"admin_create_send_{epoch}"):
        _send(workspace_admin.create_workspace, ws_id, name.strip() or ws_id, copy)


@st.dialog("Rename workspace", on_dismiss=_close_dialog)
def _rename_dialog(epoch: int, ws: str, current_name: str) -> None:
    new = st.text_input("Name", value=current_name, max_chars=MAX_LABEL_LENGTH, key=f"admin_ren_name_{epoch}")
    st.markdown(f"Only the name changes. The id `{ws}` and the endpoint stay the same. "
                "The new name is sent for approval in GitHub.")
    cancel, send = st.columns(2)
    _cancel(cancel, f"admin_ren_cancel_{epoch}")
    if send.button("Send for approval", type="primary", width="stretch", key=f"admin_ren_send_{epoch}",
                   disabled=not new.strip() or new.strip() == current_name):
        _send(workspace_admin.rename_workspace, ws, new.strip())


@st.dialog("Delete workspace", width="large", on_dismiss=_close_dialog)
def _delete_dialog(epoch: int, ws: str, name: str, count) -> None:
    gh = _github()
    facts = "" if count == UNKNOWN else f" · {_count(count)}"
    st.markdown(f"**{md_text(name)}**" + (f" (`{ws}`)" if name != ws else "") + facts)
    its = "its schemas" if count == UNKNOWN else f"its {_count(count)}"
    if gh:
        st.markdown("This opens a deletion request in GitHub. Nothing is deleted until someone approves it. "
                    f"After that, the workspace and {its} are removed, and events sent to its endpoint "
                    "are rejected and will not appear in the Validation Report.")
    else:
        st.markdown(f"The workspace and {its} are deleted **immediately**, and you cannot undo this in the app. "
                    "Your technical contact can restore the files in Cloud Storage for a limited time (30 days "
                    "by default). Events sent to its endpoint are rejected from then on, and they do not appear "
                    "in the Validation Report.")
    if ws == get_current_workspace() and not gh:
        st.markdown(f"You are working in `{ws}`. You will be moved to `default`, "
                    "and unsaved changes in the Builder are lost.")
    typed = st.text_input(f"Type `{ws}` to confirm", key=f"admin_del_typed_{epoch}")
    label = f"Send deletion request for {ws}" if gh else f"Delete {ws}"
    confirmed = typed.strip() == ws
    cancel, send = st.columns(2)
    _cancel(cancel, f"admin_del_cancel_{epoch}")
    # No red on a disabled button: it would look like it can be pressed.
    if send.button(f":red[{label}]" if confirmed else label, icon=":material/delete:", width="stretch",
                   disabled=not confirmed, key=f"admin_del_send_{epoch}"):
        _send(workspace_admin.delete_workspace, ws, typed.strip(), deleted=ws)


def _change_access(ws, **change) -> None:
    if ws is None:
        _send(access_admin.change_admins, section="admins", **change)
    else:
        _send(access_admin.change_members, ws, section="access", **change)


def _add_body(epoch: int, ws, name: str) -> None:
    gh = _github()
    admins = ws is None
    if admins:
        st.markdown("Admins can open and change **every** workspace, and decide who else can.")
    else:
        st.markdown(f"They will be able to open, edit and save schemas in **{md_text(name)}**.")
    text = st.text_area("Email addresses, one per line", key=f"admin_add_text_{epoch}",
                        placeholder="name@example.com" if admins else "name@example.com\n*@example.com")
    if not admins:
        st.markdown(f"`*@example.com` means everyone with an account at example.com. {DOMAIN_HINT}")
    st.markdown(access_admin.SIGN_IN_NOTE)
    st.markdown("**What happens next:** " + (
        "a request is opened in GitHub. The change applies once someone approves it." if gh
        else "the change is saved and applies within a minute."))
    problems_box = st.container()
    cancel, send = st.columns(2)
    _cancel(cancel, f"admin_add_cancel_{epoch}")
    label = "Send for approval" if gh else "Add admin" if admins else "Add people"
    if send.button(label, type="primary", width="stretch", key=f"admin_add_send_{epoch}"):
        access = access_store.load().access or AccessList()
        existing = set(access.admins) if admins else access.members(ws)
        new, problems = access_admin.parse_entries(text, existing, admin=admins)
        if problems:
            for problem in problems:
                problems_box.error(problem, icon=":material/error:")
        else:
            _change_access(ws, added=new)


@st.dialog("Add people", width="large", on_dismiss=_close_dialog)
def _add_people_dialog(epoch: int, ws: str, name: str) -> None:
    _add_body(epoch, ws, name)


@st.dialog("Add admin", width="large", on_dismiss=_close_dialog)
def _add_admin_dialog(epoch: int) -> None:
    _add_body(epoch, None, "")


@st.dialog("Remove access", on_dismiss=_close_dialog)
def _remove_dialog(epoch: int, ws, name: str, entry: str) -> None:
    gh = _github()
    if ws is None and entry in authz.break_glass_admins():
        st.markdown(f"{access_admin.code(entry)} is taken off the admin list, but stays an admin: the "
                    "address is also an emergency admin in the installation settings. To remove it there, "
                    "ask whoever installed Events Validator.")
    elif ws is None:
        st.markdown(f"{access_admin.code(entry)} will no longer be an admin.")
    else:
        st.markdown(f"{access_admin.code(entry)} will no longer be on the list of **{md_text(name)}**.")
        if entry.startswith("*@"):
            st.markdown("Everyone who gets in only through this domain loses access.")
        st.markdown("Admins can still open every workspace.")
    st.markdown("A request is opened in GitHub. Access stays until it is approved." if gh
                else "Takes effect within a minute. Sign-in access to the app is not changed.")
    keep, remove = st.columns(2)
    if keep.button("Keep access", type="primary", width="stretch", key=f"admin_rm_keep_{epoch}"):
        _close_dialog()
        st.rerun()
    if remove.button("Send removal request" if gh else "Remove access", icon=":material/person_remove:",
                     width="stretch", key=f"admin_rm_send_{epoch}"):
        _change_access(ws, removed=[entry])


def _render_dialog(names: dict, stats: dict, requests: list) -> None:
    dialog = st.session_state.get(_DIALOG)
    if not dialog:
        return
    kind, ws, epoch = dialog["kind"], dialog["ws"], dialog["epoch"]
    if kind in ("add", "remove") and ws is not None and ws not in names:
        _close_dialog()
    elif kind == "add":
        if ws is None:
            _add_admin_dialog(epoch)
        else:
            _add_people_dialog(epoch, ws, names[ws])
    elif kind == "remove":
        _remove_dialog(epoch, ws, names.get(ws, ""), dialog["entry"])
    elif kind == "create":
        _create_dialog(epoch, names, stats[DEFAULT]["schemas"],
                       [r["id"] for r in requests if r["action"] == "create"])
    elif ws not in names:
        _close_dialog()
    elif kind == "rename":
        _rename_dialog(epoch, ws, names[ws])
    else:
        _delete_dialog(epoch, ws, names[ws], stats[ws]["schemas"])


# --------------------------------------------------------------------------- health

_HEALTH_LINKS = (("workflow", "View the details in GitHub"), ("run", "View the run in GitHub"),
                 ("pr", "View the pull request in GitHub"), ("commit", "View the commit in GitHub"))


def _health_line(result: dict) -> str:
    badge = ":red-badge[Urgent]" if result["state"] == ERROR else ":yellow-badge[Check]"
    text = f"{badge} **{md_text(result['summary'])}** {md_text(result.get('detail') or '')}".rstrip()
    links = result.get("links") or {}
    for key, label in _HEALTH_LINKS:
        if links.get(key, "").startswith("https://"):
            text += f" [{label}]({links[key]})"
            break
    return text


def _render_health_result(health: dict) -> None:
    issues = [r for r in health["results"] if r["state"] in (ERROR, WARN, UNKNOWN)]
    when = health["checked_at"].astimezone().strftime("%H:%M")
    if not issues:
        st.markdown(":material/check_circle: **All systems working** · last checked " + when)
        return
    title = "Needs your attention" if len(issues) == 1 else f"{len(issues)} things need your attention"
    parts = [f"**{title}**"] + [_health_line(r) for r in issues]
    # One "What to do" per distinct action, not per line.
    for action in dict.fromkeys(r["action"] for r in issues if r.get("action")):
        parts.append(f"**What to do:** {md_text(action)}")
    body = "\n\n".join(parts)
    if any(r["state"] == ERROR for r in issues):
        st.error(body, icon=":material/error:")
    else:
        st.warning(body, icon=":material/warning:")


def _render_health() -> None:
    """Installation health. Shows one line when all is well, otherwise a banner for what needs action."""
    status = st.container()
    again = st.button("Check again", type="tertiary", icon=":material/refresh:", key="admin_health_again")
    with status:
        try:
            health = run_all(force=again)
        except Exception:  # noqa: BLE001 - a broken health check must not break the page
            st.warning("The health check could not run right now. Try again in a moment.",
                       icon=":material/warning:")
            return
        _render_health_result(health)


# --------------------------------------------------------------------------- access lists

def _access_view():
    """(readable, the list, status). A missing list is readable: it is just empty."""
    state = access_store.load()
    readable = state.status not in (access_store.INVALID, access_store.UNAVAILABLE)
    return readable, state.access or AccessList(), state.status


def _people(ws: str) -> str:
    readable, access, _ = _access_view()
    if not readable:
        return "Unknown"
    n = len(access.members(ws))
    return f"{n} {'entry' if n == 1 else 'entries'}" if n else "Admins only"


def _my_email():
    found = identity_module.current_identity()
    return found.email if found else None


def _cannot_read_text() -> str:
    where = "access.json" if _github() else "_access/access.json"
    return ("The access list cannot be read, so it is not shown and cannot be changed here. "
            f"Ask your technical contact to check `{where}`.")


def _entry_row(ws, entry: str, me, can_edit: bool, last_admin: bool, also_operator: bool = False) -> None:
    who, action = st.columns([7, 2], vertical_alignment="center")
    with who:
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            if entry.startswith("*@"):
                st.markdown(f"**Everyone at {md_text(entry[2:])}**", width="content")
                st.badge("Whole domain", icon=":material/domain:", color="blue")
            else:
                st.text(entry, width="content")
            if entry == me:
                st.markdown(":blue[**· you**]", width="content")
            if also_operator:
                st.badge("Also set by the operator", icon=":material/lock:", color="violet",
                         help="Also an emergency admin in the installation settings: stays an admin "
                              "even when removed from this list.")
    if not can_edit:
        return
    if ws is None and entry == me:
        action.markdown("You cannot remove yourself.")
    elif ws is None and last_admin:
        action.markdown("The last admin cannot be removed.")
    elif action.button("Remove", icon=":material/person_remove:", width="stretch",
                       key=f"admin_rm:{ws or '_admins'}:{entry}", help=f"Remove {md_text(entry)}"):
        _open_dialog("remove", ws, entry)


def _render_access(ws: str, blocked: bool) -> None:
    """Who can open this workspace (admins of the installation only see this)."""
    with st.container(border=True):
        st.markdown("**Access**")
        _render_result("access")
        readable, access, _ = _access_view()
        if not readable:
            st.markdown(_cannot_read_text())
            return
        members = access.members(ws)
        enforced = authz.is_enforced()
        if not members:
            st.markdown("**Only admins can open this workspace.** Add people to let them in." if enforced else
                        "**Nobody is on this list yet.** Once access lists are enforced, only admins can "
                        "open this workspace until you add people.")
        else:
            can = "can" if enforced else "will be able to"
            st.markdown(f"These people {can} open, edit and save schemas here. Admins can open every workspace.")
            me = _my_email()
            for entry in members:
                _entry_row(ws, entry, me, not blocked, False)
            if any(e.startswith("*@") for e in members):
                st.markdown(DOMAIN_HINT)
        first = not access.admins
        if st.button("Add people", icon=":material/person_add:", disabled=blocked or first,
                     key="admin_add_people"):
            _open_dialog("add", ws)
        if blocked:
            st.markdown(ACCESS_WAITING_WHY)
        elif first:
            st.markdown(FIRST_ADMIN_WHY)


def _render_admins(blocked: bool) -> None:
    st.subheader("Admins", anchor=False)
    with st.container(border=True):
        st.markdown("Admins can open every workspace, create and delete workspaces, and change who has access.")
        _render_result("admins")
        readable, access, _ = _access_view()
        operator = authz.break_glass_admins()
        me = _my_email()
        if not readable:
            st.markdown(_cannot_read_text())
        else:
            if not access.admins:
                st.markdown("No admins on the list yet.")
            # Every list entry gets its own row, also an operator's address: hidden behind the
            # operator row it could be neither seen nor removed here.
            for email in access.admins:
                _entry_row(None, email, me, not blocked, len(access.admins) == 1,
                           also_operator=email in operator)
        for email in (e for e in operator if not (readable and e in access.admins)):
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.text(email, width="content")
                if email == me:
                    st.markdown(":blue[**· you**]", width="content")
                st.badge("Set by the operator", icon=":material/lock:", color="violet",
                         help="Emergency admin from the installation settings. It cannot be changed here.")
        if not readable:
            return
        if st.button("Add admin", icon=":material/person_add:", disabled=blocked, key="admin_add_admin"):
            _open_dialog("add")
        if blocked:
            st.markdown(ACCESS_WAITING_WHY)


# --------------------------------------------------------------------------- page parts

def _render_result(section: str = None) -> None:
    """The outcome of the last request, shown once, where it was made."""
    result = st.session_state.get(_FLASH)
    if not result or result.get("section") != section:
        return
    del st.session_state[_FLASH]
    if result["ok"]:
        st.success(result["message"], icon=":material/check_circle:")
    else:
        st.error(result["message"], icon=":material/error:")
    if result.get("url"):
        _external("View the request in GitHub", result["url"])


def _pending_text(request: dict, total: int) -> str:
    ws = request["id"]
    waiting = "1 request waiting for approval" if total == 1 else "Waiting for approval"
    if request["action"] == "access":
        if ws:
            what = f"access for `{ws}`"
        else:
            what = "the admins" if request.get("title") == workspace_admin.ADMINS_TITLE else "the access list"
        changes = [f"{verb} {', '.join(map(access_admin.code, request[key]))}"
                   for verb, key in (("add", "added"), ("remove", "removed")) if request.get(key)]
        detail = f" ({'; '.join(changes)})" if changes else ""
        return (f"**{waiting}: {what}**{detail}.\n\n"
                "Access stays as it is until someone approves it. To cancel, close the request in GitHub.")
    if request["action"] == "create":
        return (f"**{waiting}: new workspace `{ws}`.**\n\n"
                f"Request sent. `{ws}` appears in this list after someone approves it in GitHub. "
                "Until then its endpoint does not work. To cancel it, close the request in GitHub.")
    if request["action"] == "delete":
        return (f"**{waiting}: deletion of `{ws}`.**\n\n"
                "Nothing is deleted until someone approves it, and its endpoint keeps working until then. "
                "To cancel the deletion, close the request in GitHub.")
    return (f"**{waiting}: rename of `{ws}`.**\n\n"
            "The old name stays until someone approves it. To cancel the rename, close the request in GitHub.")


def _render_pending(requests) -> None:
    """The open request, with the visible reason why new requests are disabled. Not dismissible."""
    if requests is None:
        st.warning("Could not check GitHub for waiting requests. A new request is still checked "
                   "before it is sent.", icon=":material/warning:")
        return
    for request in requests:
        text, link = st.columns([7, 2], vertical_alignment="center")
        text.info(f"{_pending_text(request, len(requests))}\n\n{BLOCKED_WHY}", icon=":material/schedule:")
        if request.get("url"):
            with link:
                _external("View in GitHub", request["url"])


def _ids_text(ids: list) -> str:
    # Folder names come from the bucket, so they are escaped like any user text.
    return ", ".join(f"**{md_text(i)}**" for i in ids)


def _render_folder_warnings(names: dict) -> None:
    problems = workspace_stats.folder_problems(list(names))
    if problems is None:
        st.warning("Could not check the folders in the schema bucket.", icon=":material/warning:")
        return
    texts = []
    if problems.get("unlisted"):
        texts.append("Folders in the schema bucket that are not in the workspace list: "
                     f"{_ids_text(problems['unlisted'])}. The validator may still accept events for them. "
                     "Ask your technical contact to check them.")
    if problems.get("missing"):
        texts.append(f"Workspaces without a folder in the schema bucket: {_ids_text(problems['missing'])}. "
                     "Their events are rejected. This is expected for a few minutes after an approval. "
                     "If it lasts, ask your technical contact.")
    if problems.get("invalid"):
        texts.append(f"Folders in the schema bucket that are not workspaces: {_ids_text(problems['invalid'])}. "
                     "A workspace id uses lowercase letters, digits, `-` and `_`, starts with a letter or "
                     "digit and is at most 63 characters long. `default` is reserved.")
    for text in texts:
        st.warning(text, icon=":material/warning:")


def _render_access_warnings(all_ids: list) -> None:
    access = access_store.load().access
    unknown = unknown_workspaces(access, all_ids) if access else []
    if unknown:
        st.warning(f"The access list has entries for workspaces that do not exist: {_ids_text(unknown)}. "
                   "These ids cannot be used for a new workspace until the entries are removed from "
                   "`access.json`.", icon=":material/warning:")


def _how_to_connect(expanded: bool) -> None:
    label = ("**How to connect:** developers send events with `POST` to a workspace's endpoint "
             "and add `?key=YOUR_API_KEY`")
    with st.expander(label, expanded=expanded):
        st.markdown("Give your developers the endpoint of a workspace. They send events to it with `POST` "
                    "and add `?key=` plus the API key.")
        key, value = st.columns([1, 6], gap="small", vertical_alignment="center")
        key.markdown("**Base URL**")
        with value:
            url, rule = st.columns(2, gap="small", vertical_alignment="center")
            if _base_url():
                url.code(_base_url(), language=None, wrap_lines=True)
            else:
                url.markdown(NO_ENDPOINT)
            rule.markdown("A workspace's endpoint is the Base URL + `/eventsValidator/` + its id "
                          "(for `default`: just `/eventsValidator`). Each workspace's full endpoint, "
                          "ready to copy, is in its **Details**.")
        key, value = st.columns([1, 6], gap="small")
        key.markdown("**API key**")
        with value:
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                _external("View the API key in Google Cloud", _credentials_url())
                st.markdown("(requires access to the Google Cloud project)", width="content")
            st.markdown("No access? Ask whoever installed Events Validator.")
        key, value = st.columns([1, 6], gap="small")
        key.markdown("**Going live**")
        with value:
            if _github():
                from helpers.github import get_repo_url
                with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                    st.markdown("Changes go live after approval in GitHub ·", width="content")
                    _external("Open the repository", get_repo_url())
            else:
                st.markdown("Changes are live immediately.")


def _list_row(ws: str, name: str, stats: dict, deleting: bool, current: bool) -> None:
    cols = st.columns(COLS, gap="small", vertical_alignment="center")
    with cols[0]:
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            marker = " :blue[**· current**]" if current else ""
            st.markdown(f"**{md_text(name)}**{marker}", width="content")
            if ws == DEFAULT:
                _permanent_badge()
    cols[1].markdown(f"`{ws}`")
    with cols[2]:
        _status(stats["schemas"], deleting)
    cols[3].markdown(str(stats["schemas"]))
    cols[4].markdown(_people(ws))
    cols[5].markdown(relative(stats["last"]))
    if cols[6].button("Details", key=f"admin_details_{ws}", help=f"Details, rename, delete: {md_text(name)}"):
        st.session_state[_SELECTED] = ws
        st.rerun()


def _pending_row(request: dict) -> None:
    cols = st.columns(COLS, gap="small", vertical_alignment="center")
    cols[0].markdown(f"**{md_text(request.get('name') or request['id'])}**")
    cols[1].markdown(f"`{request['id']}`")
    with cols[2]:
        st.badge("Waiting for approval", icon=":material/schedule:", color="yellow")
    cols[3].markdown("–")
    cols[4].markdown("–")
    cols[5].markdown("not live yet")


def _render_list(names: dict, stats: dict, requests: list) -> None:
    current = get_current_workspace()
    ids = ordered_ids(names, current)
    deleting = {r["id"] for r in requests if r["action"] == "delete"}
    new = [r for r in requests if r["action"] == "create" and r["id"] not in names]
    shown, shown_new = ids, new

    if len(ids) > 8:
        search, pills, _ = st.columns([2.2, 3, 1.3], vertical_alignment="bottom")
        query = search.text_input("Filter by name or id", placeholder="name or id",
                                  key="admin_filter").strip().lower()
        options = ["All", "Active", "No schemas yet"] + (["Waiting for approval"] if new or deleting else [])
        show = pills.pills("Show", options, default="All", key="admin_show") or "All"

        def keep(ws):
            if query and query not in ws and query not in names[ws].lower():
                return False
            count = stats[ws]["schemas"]
            if show == "Active":
                return ws not in deleting and count != UNKNOWN and count > 0
            if show == "No schemas yet":
                return ws not in deleting and count == 0
            if show == "Waiting for approval":
                return ws in deleting
            return True

        shown = [i for i in ids if keep(i)]
        shown_new = [r for r in new if show in ("All", "Waiting for approval")
                     and (not query or query in r["id"] or query in (r.get("name") or "").lower())]
        st.markdown(f"Showing {len(shown) + len(shown_new)} of {len(ids) + len(new)}")

    with st.container(gap=None):
        with st.container(border=True):
            for col, head in zip(st.columns(COLS, gap="small"),
                                 ["Workspace", "Id", "Status", "Schemas", "People", "Last change", ""]):
                col.markdown(f"**{head}**" if head else "")
        for request in shown_new:
            with st.container(border=True, gap=None):
                _pending_row(request)
        for ws in shown:
            with st.container(border=True, gap=None):
                _list_row(ws, names[ws], stats[ws], ws in deleting, ws == current)
        if not shown and not shown_new:
            st.markdown("No workspace matches the filter.")


def _render_danger_zone(ws: str, deleting: bool, blocked: bool) -> None:
    with st.container(border=True):
        st.markdown(":red[:material/warning: **Danger zone**]")
        if ws == DEFAULT:
            st.markdown("`default` is permanent: it is the workspace every installation starts with, "
                        "so it cannot be deleted.")
            st.button("Delete workspace", icon=":material/delete:", disabled=True, width="stretch",
                      key="admin_del_default", help="default cannot be deleted.")
            return
        if deleting:
            st.markdown("Deletion waiting for approval. To cancel it, close the request in GitHub.")
            return
        if blocked:
            st.markdown("Unavailable while another request is waiting for approval.")
        elif _github():
            st.markdown("Sends a deletion request for approval. Once approved, events sent to this endpoint "
                        "are rejected.")
        else:
            st.markdown("Deletes the workspace immediately. **You cannot undo this in the app.** Your technical "
                        "contact can restore the files for a limited time (30 days by default).")
        # No red on a disabled button: it would look like it can be pressed.
        if st.button("Delete workspace" if blocked else ":red[Delete workspace]",
                     icon=":material/delete:", key=f"admin_del_{ws}",
                     width="stretch", disabled=blocked):
            _open_dialog("delete", ws)


def _render_endpoint(ws: str, schema_count=None) -> None:
    with st.container(border=True):
        st.markdown("**Endpoint**")
        url = endpoint(ws)
        if url:
            st.code(url, language=None, wrap_lines=True)
            st.markdown("Give this URL to your developers or tag manager. They send events to it with `POST` "
                        "and add the API key as `?key=…`.")
        else:
            st.markdown(f"{NO_ENDPOINT} Ask whoever installed Events Validator for the address. "
                        f"The path of this workspace is `{_path(ws)}`.")
        if schema_count == 0:
            st.markdown("No schemas yet: events sent here are rejected until you add schemas in the Builder.")
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            _external("View the API key in Google Cloud", _credentials_url())
            st.markdown("(requires access to the Google Cloud project. No access? Ask whoever installed "
                        "Events Validator.)", width="content")


def _render_detail(ws: str, name: str, stats: dict, requests: list) -> None:
    deleting = any(r["action"] == "delete" and r["id"] == ws for r in requests)
    blocked = bool(requests)

    with st.container(border=True):
        title, actions = st.columns([3, 2], vertical_alignment="top")
        with title:
            st.subheader(md_text(name), anchor=False)
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                if name != ws:
                    st.markdown(f"`{ws}`", width="content")
                if ws == get_current_workspace():
                    st.badge("You are here", icon=":material/location_on:", color="violet",
                             help="This is the workspace you are working in right now.")
                if ws == DEFAULT:
                    _permanent_badge()
        with actions:
            with st.container(horizontal=True, horizontal_alignment="right"):
                if st.button("Open in Builder", icon=":material/construction:", type="primary",
                             key="admin_open_builder",
                             help="Makes this your current workspace and opens the Builder."):
                    open_workspace(ws, "builder")
                if _github() and ws != DEFAULT:
                    if st.button("Rename", icon=":material/edit:", disabled=blocked, key="admin_rename",
                                 help="Unavailable while a request is waiting for approval." if blocked else None):
                        _open_dialog("rename", ws)

    # Endpoint first: it is what the admin comes here for.
    _render_endpoint(ws, stats["schemas"])
    _render_access(ws, blocked)

    left, right = st.columns([7, 4], gap="medium")
    with left:
        with st.container(border=True):
            _status(stats["schemas"], deleting)
            facts = st.container(horizontal=True, vertical_alignment="center", gap="medium")
            number = stats["schemas"]
            facts.markdown("Schema count **unknown**" if number == UNKNOWN else
                           f"**{number}** schema{'' if number == 1 else 's'}", width="content")
            if facts.button("Open in Explorer", icon=":material/list:", type="tertiary",
                               key="admin_open_explorer",
                               help="Makes this your current workspace and opens the Explorer."):
                open_workspace(ws, "explorer")
            last = stats["last"]
            if last in (None, UNKNOWN):
                facts.markdown(f"Last change **{relative(last)}**", width="content")
            else:
                facts.markdown(f"Last change **{last.strftime('%b')} {last.day}, {last.year}** ({relative(last)})",
                               width="content")
    with right:
        _render_danger_zone(ws, deleting, blocked)


# --------------------------------------------------------------------------- not an admin

def _render_readonly_detail(ws: str, name: str) -> None:
    with st.container(border=True):
        st.subheader(md_text(name), anchor=False)
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            if name != ws:
                st.markdown(f"`{ws}`", width="content")
            if ws == get_current_workspace():
                st.badge("You are here", icon=":material/location_on:", color="violet",
                         help="This is the workspace you are working in right now.")
    _render_endpoint(ws)
    with st.container(border=True):
        st.markdown("**Access**")
        contacts = gate.admin_contacts()
        st.info("**Only admins can change access.** " +
                ("Ask one of:" if contacts else "Ask whoever installed Events Validator."),
                icon=":material/lock:")
        for email in contacts:
            st.text(email)


def _render_readonly(names: dict) -> None:
    """A member's view: own workspaces and how to connect. No lists, health, requests or actions."""
    selected = st.session_state.get(_SELECTED)
    if selected in names:
        if st.button("All workspaces", icon=":material/arrow_back:", type="tertiary", key="admin_back"):
            st.session_state.pop(_SELECTED, None)
            st.rerun()
        _render_readonly_detail(selected, names[selected])
        return
    st.header("Workspaces", anchor=False)
    st.markdown("One workspace per website or app. Each has its own schemas and its own endpoint "
                "for your developers or tag manager.")
    st.markdown("You see the workspaces you have access to.")
    _how_to_connect(expanded=len(names) <= 1)
    spec = [4, 4, 1.6]
    with st.container(gap=None):
        with st.container(border=True):
            head = st.columns(spec)
            head[0].markdown("**Workspace**")
            head[1].markdown("**Endpoint path**")
        for ws in (i for i in ordered_ids(names, get_current_workspace()) if i in names):  # `default` may be closed
            with st.container(border=True, gap=None):
                cols = st.columns(spec, vertical_alignment="center")
                marker = " :blue[**· current**]" if ws == get_current_workspace() else ""
                cols[0].markdown(f"**{md_text(names[ws])}**{marker}")
                cols[1].markdown(f"`{_path(ws)}`")
                if cols[2].button("Details", key=f"admin_details_{ws}", help=f"Endpoint: {md_text(names[ws])}"):
                    st.session_state[_SELECTED] = ws
                    st.rerun()


# --------------------------------------------------------------------------- page

def render_admin() -> None:
    workspaces = read_workspaces()  # shows its own error when the list cannot be read
    if workspaces is None:
        st.header("Workspaces", anchor=False)
        _close_dialog()
        return
    names = {w["id"]: w["name"] for w in visible_workspaces(workspaces)}
    if not authz.session_is_admin():
        _close_dialog()
        _render_readonly(names)
        render_pending_switch(names)
        return
    with st.spinner("Loading workspaces…"):
        stats = workspace_stats.workspace_stats(list(names))
        pending = workspace_stats.pending()
    requests = pending or []

    selected = st.session_state.get(_SELECTED)
    if selected in names:
        if st.button("All workspaces", icon=":material/arrow_back:", type="tertiary", key="admin_back"):
            st.session_state.pop(_SELECTED, None)
            st.rerun()
        _render_result()
        _render_pending(pending)
        _render_detail(selected, names[selected], stats[selected], requests)
    else:
        title, new = st.columns([4, 1.2], vertical_alignment="bottom")
        with title:
            st.header("Workspaces", anchor=False)
            st.markdown("One workspace per website or app. Each has its own schemas and its own endpoint "
                        "for your developers or tag manager.")
        if new.button("New workspace", icon=":material/add:", type="primary", width="stretch", key="admin_new",
                      disabled=bool(requests),
                      help="Unavailable while a request is waiting for approval." if requests else None):
            _open_dialog("create")
        _render_health()
        _render_result()
        _render_pending(pending)
        _render_folder_warnings(names)
        _render_access_warnings([w["id"] for w in workspaces])
        _how_to_connect(expanded=len(names) <= 1)
        _render_list(names, stats, requests)
        _render_admins(bool(requests))

    _render_dialog(names, stats, requests)
    render_pending_switch(names)
