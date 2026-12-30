"""
Access lists (`access.json`): parsing, validation, normalisation and matching. No I/O here.

Shape:
    {"version": 1,
     "admins": ["alice@example.com"],
     "workspaces": {"demo-a": {"members": ["bob@example.com", "*@agency.example.com"]}}}

One bad entry makes the whole file invalid: the app fails closed instead of guessing.
"""

import json
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from helpers.workspace import DEFAULT_WORKSPACE, WORKSPACE_PATTERN

VERSION = 1
MAX_BYTES = 200_000
MAX_EMAIL_LENGTH = 254
# A `*@` entry for one of these would open a workspace to anybody.
PUBLIC_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
_DOMAIN_PREFIX = "*@"
_GROUP_PREFIX = "group:"


class AccessListError(Exception):
    """`access.json` cannot be used. It must never pass for an empty or open list."""


def normalize(value: str) -> str:
    """The form in which addresses and entries are compared (dots and `+tag` are kept)."""
    return value.strip().lower()


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def email_problem(value: Any) -> Optional[str]:
    """Why `value` is not a complete email address, or None when it is one."""
    bad = f"{_shown(value.strip() if isinstance(value, str) else value)} is not a complete email address."
    if not isinstance(value, str):
        return bad
    address = value.strip()
    # ASCII only, checked before lower(): some other letters lower-case into ASCII ones.
    if not address.isascii() or len(address) > MAX_EMAIL_LENGTH or address.count("@") != 1:
        return bad
    if any(c.isspace() or c in ",:/*" or unicodedata.category(c).startswith("C") for c in address):
        return bad
    local, domain = address.split("@")
    labels = domain.split(".")
    if not local or len(labels) < 2 or not all(labels):
        return bad
    return None


def entry_problem(value: Any, admin: bool = False) -> Optional[str]:
    """Why `value` cannot be an entry of `members` (or of `admins`), or None when it can."""
    if not isinstance(value, str) or not value.isascii():
        return email_problem(value)
    entry = normalize(value)
    if entry.startswith(_GROUP_PREFIX):
        return "Groups are not supported yet. Add people one by one."
    if entry.startswith(_DOMAIN_PREFIX):
        if admin:
            return f"An admin must be a person, not a whole domain: {_shown(entry)}."
        domain = entry[len(_DOMAIN_PREFIX):]
        if email_problem("x@" + domain):
            return f"{_shown(entry)} is not a complete domain."
        if domain in PUBLIC_DOMAINS:
            return "A whole public email domain cannot be added. Add people one by one."
        return None
    return email_problem(value)


def entry_matches(entry: str, email: str, hd: Optional[str]) -> bool:
    """Does a normalised list entry cover this verified identity?

    `*@domain` needs both the address in exactly that domain (no subdomains) and the `hd`
    claim of the verified token equal to it: an account that merely uses an address of the
    domain, without being managed by it, does not match. Exact entries need no `hd`.
    """
    if entry.startswith(_DOMAIN_PREFIX):
        domain = entry[len(_DOMAIN_PREFIX):]
        if domain in PUBLIC_DOMAINS:
            return False
        return email.count("@") == 1 and email.endswith("@" + domain) and hd == domain
    return entry == email


@dataclass(frozen=True)
class AccessList:
    """A validated list. Entries are normalised, sorted and without duplicates."""

    admins: Tuple[str, ...] = ()
    workspaces: Dict[str, Tuple[str, ...]] = field(default_factory=dict)

    def members(self, workspace: str) -> Tuple[str, ...]:
        return self.workspaces.get(workspace, ())

    def is_admin(self, email: str) -> bool:
        return normalize(email) in self.admins

    def is_member(self, workspace: str, email: str, hd: Optional[str] = None) -> bool:
        """Listed in the workspace itself (admins are not implied here, see `authz.can`)."""
        email = normalize(email)
        hd = normalize(hd) if hd else None
        return any(entry_matches(e, email, hd) for e in self.members(workspace))


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AccessListError(f"The key {_shown(key)} appears twice.")
        result[key] = value
    return result


def _check_keys(data: Any, expected: Iterable[str], where: str) -> None:
    if not isinstance(data, dict):
        raise AccessListError(f"{where} must be an object.")
    expected = set(expected)
    unknown = sorted(set(data) - expected)
    if unknown:
        raise AccessListError(f"{where} has an unknown key {_shown(unknown[0])}.")
    missing = sorted(expected - set(data))
    if missing:
        raise AccessListError(f"{where} has no {_shown(missing[0])}.")


def _entries(value: Any, where: str, admin: bool = False) -> Tuple[str, ...]:
    if not isinstance(value, list):
        raise AccessListError(f"{where} must be a list.")
    for item in value:
        problem = entry_problem(item, admin=admin)
        if problem:
            raise AccessListError(f"{where}: {problem}")
    return tuple(sorted({normalize(item) for item in value}))


def parse_access(text: Union[str, bytes]) -> AccessList:
    """Parse and validate the content of `access.json`; raise AccessListError if unusable."""
    try:
        raw = text.encode("utf-8") if isinstance(text, str) else text
        if len(raw) > MAX_BYTES:
            raise AccessListError(f"The file is larger than {MAX_BYTES // 1000} kB.")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError, AttributeError, TypeError) as e:
        where = f" (line {e.lineno})" if isinstance(e, json.JSONDecodeError) else ""
        raise AccessListError(f"The file is not valid JSON{where}.") from e

    # The version first: a newer file may well have keys this code does not know.
    if not isinstance(data, dict):
        raise AccessListError("The file must be an object.")
    version = data.get("version")
    if type(version) is not int or version != VERSION:  # `True == 1`, hence the type check
        raise AccessListError(f"`version` must be {VERSION}.")
    _check_keys(data, ("version", "admins", "workspaces"), "The file")

    admins = _entries(data["admins"], "`admins`", admin=True)
    if not admins:
        raise AccessListError("`admins` must not be empty.")

    if not isinstance(data["workspaces"], dict):
        raise AccessListError("`workspaces` must be an object.")
    workspaces = {}
    for ws_id, value in data["workspaces"].items():
        if ws_id != DEFAULT_WORKSPACE and not WORKSPACE_PATTERN.fullmatch(ws_id):
            raise AccessListError(f"{_shown(ws_id)} is not a valid workspace id.")
        where = f"Workspace `{ws_id}`"
        _check_keys(value, ("members",), where)
        workspaces[ws_id] = _entries(value["members"], where)
    return AccessList(admins=admins, workspaces=workspaces)


def to_json(access: AccessList) -> str:
    """The file content for `access`: sorted and stable, so pull request diffs stay small.

    Validates what it writes: raises AccessListError rather than produce a file that
    would close the app.
    """
    data = {
        "version": VERSION,
        "admins": sorted({normalize(a) for a in access.admins}),
        "workspaces": {
            ws: {"members": sorted({normalize(m) for m in access.workspaces[ws]})}
            for ws in sorted(access.workspaces)
        },
    }
    text = json.dumps(data, indent=2) + "\n"
    parse_access(text)
    return text


def unknown_workspaces(access: AccessList, known_ids: Iterable[str]) -> List[str]:
    """Entries for workspaces that do not exist: a warning, not an error."""
    known = set(known_ids) | {DEFAULT_WORKSPACE}
    return sorted(ws for ws in access.workspaces if ws not in known)
