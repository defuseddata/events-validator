"""
Rules for event names, which are also schema file names (`<event_name>.json`).

The validator refuses names with '/', '\\', control characters, a leading '.', more than 200
characters, and the name `repo` before it reads a schema (isSafeEventName in
validator_src/helpers/requestHelpers.js): a schema with such a name could never be used. The UI
is stricter for NEW names: it also refuses spaces at either end (the validator would accept
"purchase " but no sender means it) and the GCS registry name set by REPO_JSON_FILE.
Schemas that already exist under an odd name can still be edited and synced (see
unwritable_schema_file).
"""

import os
import re
from typing import Optional

from helpers.access_store import ACCESS_FILE
from helpers.github import WORKSPACES_FILE

MAX_EVENT_NAME_LENGTH = 200
# Invisible characters with codes 0-31 (tab, line breaks, NUL, ...), typically pasted along with
# a name from a spreadsheet or a document.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")


def _stem(file_name: str) -> str:
    """`purchase.json` -> `purchase`; a name without the extension is returned as is."""
    return file_name[:-5] if file_name.endswith(".json") else file_name


def reserved_event_names() -> set:
    """Names whose file is not a schema: the parameter registry. `repo` always (the validator
    reserves it too); in GCS mode the registry can be renamed with REPO_JSON_FILE, so that name
    is reserved as well (same fallback as helpers/gcp.py: unset or empty means repo.json)."""
    return {"repo", _stem(os.getenv("REPO_JSON_FILE") or "repo.json")}


def _is_app_file(name: str) -> bool:
    """True when `<name>.json` of the current workspace is one of the app's own settings files.
    That happens only in GitHub mode with SCHEMA_REPO_PATH="" and the `default` workspace, where
    access.json and workspaces.json sit among the schemas. Anywhere else these are ordinary event
    names (the validator accepts them), so they are not reserved."""
    from helpers import storage
    if not storage.is_github_mode():
        return False
    from helpers.github import _repo_path
    return _repo_path(f"{name}.json") in (ACCESS_FILE, WORKSPACES_FILE)


def event_name_problem(name) -> Optional[str]:
    """Why `name` cannot be used as an event name, or None when it is fine."""
    if not isinstance(name, str) or name == "":
        return "Enter an event name."
    if name != name.strip():
        return "The event name cannot start or end with a space."
    if len(name) > MAX_EVENT_NAME_LENGTH:
        return f"The event name is too long (max {MAX_EVENT_NAME_LENGTH} characters)."
    if "/" in name or "\\" in name:
        # Backticks: the message is shown as Markdown, where a bare backslash disappears.
        return "The event name cannot contain `/` or `\\`."
    if _CONTROL_CHARS.search(name):
        return "The event name contains an invisible control character (tab or line break): retype it."
    if name.startswith("."):
        return "The event name cannot start with '.'."
    if name in reserved_event_names():
        return f"'{name}' is reserved: its file is the parameter registry, not a schema."
    if _is_app_file(name):
        return f"'{name}' is reserved here: its file holds settings of this app, not a schema."
    return None


def unwritable_schema_file(schema_name) -> Optional[str]:
    """Last line of defence for every schema write (`purchase.json` or `purchase`).

    Narrower than event_name_problem on purpose: it refuses only what overwrites a file that is not
    a schema (reserved names) or escapes the workspace folder ('/', '\\'). Existing schemas with
    other odd names (an old "purchase .json") can still be updated, e.g. by Sync.
    """
    if not isinstance(schema_name, str) or not schema_name:
        return "Invalid schema name."
    name = _stem(schema_name)
    if "/" in name or "\\" in name:
        return f"Refused to save '{schema_name}': a schema name cannot contain `/` or `\\`."
    if name in reserved_event_names():
        return f"Refused to save '{schema_name}': that file is the parameter registry, not a schema."
    if _is_app_file(name):
        return f"Refused to save '{schema_name}': that file holds settings of this app, not a schema."
    return None
