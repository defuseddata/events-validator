"""
Read `access.json`: in the root of the schema repository (default branch only, never the branch
picked in the UI) or, without a repository, at `_access/access.json` in the bucket.

Writing is not done here (`access_admin`, later). After a write, call `invalidate()`.

The answer is cached in the process for CACHE_SECONDS. When the file cannot be *read*, the last
good version is used for at most GRACE_SECONDS since it was last read, then nothing: the app
closes. A file that is missing or invalid is a definite answer and closes it at once.

One script run gets one answer: what `load()` returned first is what it returns until the next
rerun, so that the checks within a run cannot contradict each other.
"""

import base64
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import requests
from streamlit.runtime.scriptrunner_utils.script_run_context import get_script_run_ctx

from helpers.access_model import MAX_BYTES, AccessList, AccessListError, parse_access

ACCESS_FILE = "access.json"
ACCESS_BLOB = "_access/access.json"  # `_` cannot start a workspace id, so no workspace can claim it
CACHE_SECONDS = 60
GRACE_SECONDS = 300
RETRY_SECONDS = 10  # after a failed read, so that every rerun does not wait for a timeout
WAIT_SECONDS = 25   # for a read another session is doing, when there is nothing to show meanwhile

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


_RUN_MEMO = "_access_run_memo"  # attribute of the script run context: (run, store, state)


def _current_run() -> Tuple[object, object]:
    """(context, marker of the current run), (None, None) outside a Streamlit script run.

    Streamlit keeps one context per session and replaces this set at the start of every run,
    also of a fragment or dialog rerun, which never reaches `gate.check()`. So the marker is
    right without anybody having to announce a new run."""
    ctx = get_script_run_ctx(suppress_warning=True)
    run = getattr(ctx, "widget_ids_this_run", None)
    return (None, None) if run is None else (ctx, run)


class AccessStore:
    """One thread at a time reads the file, outside the lock: a slow GitHub must not hold up
    the sessions that already have something recent enough to go on."""

    def __init__(self, read: Callable[[], Optional[Tuple[bytes, str]]] = read_file,
                 clock: Callable[[], float] = time.monotonic):
        self._read = read
        self._clock = clock
        self._lock = threading.Lock()
        self._generation = 0
        self._flight: Optional[threading.Event] = None  # set while somebody is reading
        self.invalidate()

    def invalidate(self) -> None:
        """Forget everything (after a write). The old version is not kept as a fallback either:
        it may still list somebody who has just been removed. A read already under way may have
        seen the old file, so its answer is thrown away."""
        with self._lock:
            self._state: Optional[AccessState] = None
            self._checked_at = 0.0
            self._good: Optional[AccessState] = None
            self._good_at = 0.0
            self._generation += 1
            if self._flight is not None:
                self._flight.set()
                self._flight = None
        # The run that has just written must see the result of it.
        ctx, _ = _current_run()
        if ctx is not None:
            setattr(ctx, _RUN_MEMO, None)

    def load(self, max_age: Optional[float] = None) -> AccessState:
        """The same answer for the whole script run, unless this session calls `invalidate()`.

        `max_age`: ask for an answer no older than this (never below RETRY_SECONDS), also within
        a run that already has one."""
        ctx, run = _current_run()
        if ctx is not None and max_age is None:
            memo = getattr(ctx, _RUN_MEMO, None)
            if memo is not None and memo[0] is run and memo[1] is self:
                return memo[2]
        state = self._load(max_age)
        if ctx is not None:
            setattr(ctx, _RUN_MEMO, (run, self, state))
        return state

    def _load(self, max_age: Optional[float]) -> AccessState:
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            with self._lock:
                now = self._clock()
                state = self._state
                if state is not None:
                    failed = state.status in (STALE, UNAVAILABLE)
                    age = RETRY_SECONDS if failed else CACHE_SECONDS
                    if max_age is not None:
                        age = min(age, max(max_age, RETRY_SECONDS))
                    # The grace period can end between two retries.
                    if state.status == STALE and now - self._good_at > GRACE_SECONDS:
                        state = self._state = AccessState(UNAVAILABLE, error=state.error)
                    if now - self._checked_at < age:
                        return state
                flight, generation = self._flight, self._generation
                if flight is None:
                    flight = self._flight = threading.Event()
                    leader = True
                else:
                    leader = False
                    # Somebody is reading: go on with what there is, unless it is too old to trust.
                    if state is not None and (state.access is None or now - self._good_at <= GRACE_SECONDS):
                        return state
            if leader:
                state = self._refresh(flight, generation, now)
                if state is not None:
                    return state
            elif not flight.wait(max(0.0, deadline - time.monotonic())):
                return AccessState(UNAVAILABLE, error="The access list is taking too long to load.")
            else:
                with self._lock:
                    if generation == self._generation and self._state is not None:
                        return self._state

    def _refresh(self, flight: threading.Event, generation: int, started: float) -> Optional[AccessState]:
        """Read and store the answer; None when `invalidate()` made it obsolete meanwhile."""
        state, error, readable = None, None, True
        try:
            try:
                found = self._read()
                if found is None:
                    state = AccessState(MISSING)
                else:
                    content, revision = found
                    state = AccessState(OK, access=parse_access(content), revision=revision)
            except AccessListError as e:
                print(f"access.json is not usable: {e}")
                state = AccessState(INVALID, error=str(e))
            except Exception as e:  # noqa: BLE001  (any other failure is "could not read")
                error = str(e) if isinstance(e, ReadError) else type(e).__name__
                print(f"Could not read the access list: {error}")
                readable = False
            with self._lock:
                if generation != self._generation:
                    return None
                checked_at = started
                if readable:
                    if state.status == OK:
                        self._good, self._good_at = state, started
                    else:
                        self._good = None
                else:
                    checked_at = self._clock()  # the retry pause starts when the read gave up
                    if self._good is not None and checked_at - self._good_at <= GRACE_SECONDS:
                        state = AccessState(STALE, access=self._good.access, error=error,
                                            revision=self._good.revision)
                    else:
                        state = AccessState(UNAVAILABLE, error=error)
                self._state, self._checked_at = state, checked_at
                return state
        finally:
            with self._lock:
                if self._flight is flight:
                    self._flight = None
            flight.set()


_store = AccessStore()


def load() -> AccessState:
    """The current access list (cached)."""
    return _store.load()


def invalidate() -> None:
    _store.invalidate()


def refresh_if_due() -> AccessState:
    """Read again if the last read is at least RETRY_SECONDS old ("Try again"): unlike
    `invalidate()`, nobody can use it to force one read after another."""
    return _store.load(max_age=RETRY_SECONDS)
