"""
Rules for event names, which are also schema file names (`<event_name>.json`).

The validator applies the same rule before it reads a schema (isSafeEventName in
validator_src/helpers/requestHelpers.js): a name it would refuse gives a schema that can
never be used. On top of that some names are reserved because their file is not a schema.
"""

import os
import re
from typing import Optional

MAX_EVENT_NAME_LENGTH = 200
# Invisible characters with codes 0-31 (tab, line breaks, NUL, ...), typically pasted along with
# a name from a spreadsheet or a document.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")


def reserved_event_names() -> set:
    """Names whose file is not a schema: the parameter registry (`repo.json` unless renamed)."""
    repo_file = os.getenv("REPO_JSON_FILE") or "repo.json"
    stem = repo_file[:-5] if repo_file.endswith(".json") else repo_file
    return {"repo", stem}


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
    return None


def unwritable_schema_file(schema_name) -> Optional[str]:
    """Last line of defence for every schema write (`purchase.json` or `purchase`).

    Narrower than event_name_problem on purpose: it refuses only what overwrites a file that is not
    a schema (reserved names) or escapes the workspace folder ('/', '\\'). Existing schemas with
    other odd names (an old "purchase .json") can still be updated, e.g. by Sync.
    """
    if not isinstance(schema_name, str) or not schema_name:
        return "Invalid schema name."
    name = schema_name[:-5] if schema_name.endswith(".json") else schema_name
    if "/" in name or "\\" in name:
        return f"Refused to save '{schema_name}': a schema name cannot contain `/` or `\\`."
    if name in reserved_event_names():
        return f"Refused to save '{schema_name}': that file is the parameter registry, not a schema."
    return None
