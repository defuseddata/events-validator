"""
Read `access.json`: in the root of the schema repository (default branch only, never the branch
picked in the UI) or, without a repository, at `_access/access.json` in the bucket.

Writing is not done here (`access_admin`, later). After a write, call `invalidate()`.

The answer is cached in the process for CACHE_SECONDS. When the file cannot be *read*, the last
good version is used for at most GRACE_SECONDS since it was last read, then nothing: the app
closes. A file that is missing or invalid is a definite answer and closes it at once.
"""

import base64
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import requests

from helpers.access_model import MAX_BYTES, AccessList, AccessListError, parse_access

ACCESS_FILE = "access.json"
ACCESS_BLOB = "_access/access.json"  # `_` cannot start a workspace id, so no workspace can claim it
CACHE_SECONDS = 60
GRACE_SECONDS = 300
RETRY_SECONDS = 10  # after a failed read, so that every rerun does not wait for a timeout

OK = "ok"
STALE = "stale"              # could not refresh; `access` is the last good version
MISSING = "missing"          # there is no file
INVALID = "invalid"          # the file cannot be used
UNAVAILABLE = "unavailable"  # could not read and nothing recent enough to fall back on


@dataclass(frozen=True)
class AccessState:
    status: str
    access: Optional[AccessList] = None  # set only for OK and STALE
    error: Optional[str] = None          # for admins and the log
    revision: Optional[str] = None       # blob sha (GitHub) or generation (GCS), for writers


class ReadError(Exception):
    """The file could not be read; says nothing about whether it exists or is valid."""


def _read_github() -> Optional[Tuple[bytes, str]]:
    """(content, sha) of access.json on the default branch, None when there is no such file."""
    from helpers import github
    url = (f"{github.GITHUB_API_BASE}/repos/{github.SCHEMA_REPO_OWNER}/{github.SCHEMA_REPO_NAME}"
           f"/contents/{ACCESS_FILE}")
    try:
        response = requests.get(url, headers=github._get_headers(),
                                params={"ref": github.DEFAULT_BRANCH}, timeout=10)
        # GitHub answers 404 for a bad token too: "missing" only if the branch is readable.
        if response.status_code == 404 and github._branch_is_accessible(github.DEFAULT_BRANCH):
            return None
        response.raise_for_status()
        payload = response.json()
    except requests.exceptions.RequestException as e:
        raise ReadError(github._auth_hint(e) or str(e)) from e
    except ValueError as e:
        raise ReadError("GitHub did not answer with JSON.") from e
    try:
        return base64.b64decode(payload["content"], validate=False), payload["sha"]
    except (KeyError, TypeError, ValueError) as e:  # e.g. a folder of that name
        raise AccessListError(f"{ACCESS_FILE} is not a readable file.") from e


def _read_gcs() -> Optional[Tuple[bytes, str]]:
    """(content, generation) of the access blob, None when there is none."""
    from helpers import gcp
    bucket = gcp.get_bucket()
    if bucket is None:
        raise ReadError("Google Cloud is not available.")
    blob = bucket.get_blob(ACCESS_BLOB, timeout=10)
    if blob is None:
        return None
    if blob.size and blob.size > MAX_BYTES:
        raise AccessListError(f"The file is larger than {MAX_BYTES // 1000} kB.")
    return blob.download_as_bytes(timeout=10), str(blob.generation)


def read_file() -> Optional[Tuple[bytes, str]]:
    """Uncached read of the file of this installation's storage mode."""
    from helpers import storage
    return _read_github() if storage.is_github_mode() else _read_gcs()


class AccessStore:
    def __init__(self, read: Callable[[], Optional[Tuple[bytes, str]]] = read_file,
                 clock: Callable[[], float] = time.monotonic):
        self._read = read
        self._clock = clock
        self._lock = threading.Lock()
        self.invalidate()

    def invalidate(self) -> None:
        """Forget everything (after a write). The old version is not kept as a fallback either:
        it may still list somebody who has just been removed."""
        with self._lock:
            self._state: Optional[AccessState] = None
            self._checked_at = 0.0
            self._good: Optional[AccessState] = None
            self._good_at = 0.0

    def load(self) -> AccessState:
        with self._lock:
            now = self._clock()
            if self._state is not None:
                failed = self._state.status in (STALE, UNAVAILABLE)
                if now - self._checked_at < (RETRY_SECONDS if failed else CACHE_SECONDS):
                    # The grace period can end between two retries.
                    if self._state.status == STALE and now - self._good_at > GRACE_SECONDS:
                        self._state = AccessState(UNAVAILABLE, error=self._state.error)
                    return self._state
            self._state = self._refresh(now)
            self._checked_at = now
            return self._state

    def _refresh(self, now: float) -> AccessState:
        try:
            found = self._read()
            if found is None:
                self._good = None
                return AccessState(MISSING)
            content, revision = found
            state = AccessState(OK, access=parse_access(content), revision=revision)
        except AccessListError as e:
            self._good = None
            print(f"access.json is not usable: {e}")
            return AccessState(INVALID, error=str(e))
        except Exception as e:  # noqa: BLE001  (any other failure is "could not read")
            error = str(e) if isinstance(e, ReadError) else type(e).__name__
            print(f"Could not read the access list: {error}")
            if self._good is not None and now - self._good_at <= GRACE_SECONDS:
                return AccessState(STALE, access=self._good.access, error=error,
                                   revision=self._good.revision)
            return AccessState(UNAVAILABLE, error=error)
        self._good, self._good_at = state, now
        return state


_store = AccessStore()


def load() -> AccessState:
    """The current access list (cached)."""
    return _store.load()


def invalidate() -> None:
    _store.invalidate()
