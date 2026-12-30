"""
Who changed what (design 10.2): the `Changed-by:` trailer of commits made by the UI, and in GCS
mode the object metadata plus one audit line on stdout (Cloud Logging).

The address is always the verified one (`authz.actor()`), never something typed into the app.
"""

import json
from datetime import datetime, timezone
from typing import Dict

from helpers import authz

TRAILER = "Changed-by"


def trailer() -> str:
    return f"{TRAILER}: {authz.actor()}"


def commit_message(title: str) -> str:
    """`title` with the trailer. The title is made one line: it can carry an event name from a
    hand-written file, which must not be able to add a trailer of its own."""
    return f"{' '.join(str(title).split())}\n\n{trailer()}"


def blob_metadata() -> Dict[str, str]:
    return {"changed-by": authz.actor(),
            "changed-at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def log(action: str, workspace: str, ok: bool, **extra) -> None:
    """One JSON line per change in the bucket. `extra` adds e.g. the object name."""
    print(json.dumps({"event": "access_audit", "actor": authz.actor(), "action": action,
                      "workspace": workspace, **extra, "result": "ok" if ok else "error",
                      "mode": "gcs"}), flush=True)
