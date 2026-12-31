"""
Who is using the app: verified from the JWT that IAP signs and adds to the request.

The only trusted source is `x-goog-iap-jwt-assertion`. `x-goog-authenticated-user-email`
and every other header are not signed and are never read.

`st.context.headers` belongs to the request that opened the WebSocket, and the token lives for
about ten minutes. So a token is verified once; later reruns with the very same token keep the
identity (kept in session state under the token's hash) without checking `exp` again. A new
token (reconnect) is verified in full.

Local development: `LOCAL_DEV_USER` gives an identity only when neither `K_SERVICE` (set on
Cloud Run) nor `IAP_AUDIENCE` is set.

The token never reaches logs, messages or exceptions: the JWT library quotes it in some of its
errors, so those are replaced by our own text.
"""

import hashlib
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

import requests
import streamlit as st
from google.auth import jwt

from helpers.access_model import email_problem, normalize

IAP_HEADER = "x-goog-iap-jwt-assertion"
IAP_ISSUER = "https://cloud.google.com/iap"
IAP_KEYS_URL = "https://www.gstatic.com/iap/verify/public_key"
CLOCK_SKEW_SECONDS = 30
KEYS_TTL_SECONDS = 3600
# Cached keys stay usable while downloads fail, but not forever: Google may have withdrawn one.
KEYS_MAX_STALE_SECONDS = 24 * 3600
KEYS_REFRESH_MIN_SECONDS = 60
KEYS_BACKOFF_SECONDS = 60     # no new download this long after a failed one, while keys are cached
KEYS_EMPTY_BACKOFF_SECONDS = 5  # shorter with no keys at all: then nobody can get in
KEYS_FETCH_TIMEOUT = (3, 5)   # seconds to connect, seconds per read
# For a download another session is doing: longer than a slow but working download (a connect
# plus a read timeout), so nobody gives up on keys that are about to arrive. The timeouts do not cap
# the total time (DNS, several addresses, a trickling answer), so a waiter can still give up first;
# it then sees the unconfirmed screen and a reload gets in.
KEYS_WAIT_SECONDS = 12

SOURCE_IAP = "iap"
SOURCE_LOCAL_DEV = "local-dev"

_SESSION_TOKEN = "_identity_token"      # (sha256 of the token, Identity)
_SESSION_EMAIL = "_identity_email"      # the last confirmed address of this session
_SESSION_LOGGED = "_identity_logged"

NOT_CONFIRMED_TITLE = "We could not confirm who you are."
NOT_CONFIRMED_HINT = "Reload the page. If this keeps happening, ask whoever installed Events Validator."
NOT_INSTALLED_HINT = ("The installation is incomplete: `IAP_AUDIENCE` is not set. "
                      "Ask whoever installed Events Validator.")


@dataclass(frozen=True)
class Identity:
    email: str          # normalised, from the JWT
    sub: str
    hd: Optional[str]   # the Google Workspace / Cloud Identity domain that manages the account
    source: str         # "iap" | "local-dev"


class IdentityError(Exception):
    """The identity could not be confirmed. The message is safe to log and to show."""


def _fetch_keys() -> Dict[str, str]:
    """IAP's public keys: {kid: PEM}."""
    response = requests.get(IAP_KEYS_URL, timeout=KEYS_FETCH_TIMEOUT)
    response.raise_for_status()
    return response.json()


class KeyCache:
    """IAP's public keys, shared by all sessions of the process."""

    def __init__(self, fetch: Callable[[], Dict[str, str]] = _fetch_keys,
                 clock: Callable[[], float] = time.monotonic):
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: Dict[str, str] = {}
        self._fetched_at: Optional[float] = None
        self._forced_at: Optional[float] = None
        self._failed_at: Optional[float] = None  # set until a download works again
        self._flight: Optional[threading.Event] = None  # set while somebody is downloading

    def get(self, kid: str) -> Dict[str, str]:
        """{kid: PEM} for `kid`; IdentityError when the key cannot be had.

        A cached key stays usable when a download fails, for at most KEYS_MAX_STALE_SECONDS.
        """
        leader = False
        with self._lock:
            now = self._clock()
            fresh = self._is_fresh(now)
            have_key = kid in self._keys and self._is_usable(now)
            backoff = KEYS_BACKOFF_SECONDS if self._keys else KEYS_EMPTY_BACKOFF_SECONDS
            wanted = ((not fresh or kid not in self._keys)
                      and (self._failed_at is None or now - self._failed_at >= backoff))
            flight = self._flight
            if wanted and flight is None:
                # An unknown key id may mean that the keys rotated. Anybody can send one, so the
                # extra download is limited to one a minute.
                if fresh:
                    wanted = self._forced_at is None or now - self._forced_at >= KEYS_REFRESH_MIN_SECONDS
                    if wanted:
                        self._forced_at = now
                if wanted:
                    flight = self._flight = threading.Event()
                    leader = True
        if leader:
            self._download(flight)
        elif flight is not None and not have_key:  # missing or too old: the download may bring it
            flight.wait(KEYS_WAIT_SECONDS)
        with self._lock:
            now = self._clock()
            if kid in self._keys and self._is_usable(now):
                return {kid: self._keys[kid]}
            if not self._is_fresh(now):
                raise IdentityError("The IAP public keys could not be downloaded.")
            raise IdentityError("The token is signed with an unknown key.")

    def _is_usable(self, now: float) -> bool:
        return self._fetched_at is not None and now - self._fetched_at < KEYS_MAX_STALE_SECONDS

    def _is_fresh(self, now: float) -> bool:
        return self._fetched_at is not None and now - self._fetched_at < KEYS_TTL_SECONDS

    def _download(self, flight: threading.Event) -> None:
        try:
            keys = self._fetch()
            if not isinstance(keys, dict) or not keys:
                raise ValueError("no keys in the answer")
            with self._lock:
                self._keys, self._fetched_at, self._failed_at = dict(keys), self._clock(), None
        except Exception as e:  # noqa: BLE001
            with self._lock:
                if self._failed_at is None:  # once per outage
                    cached = "; going on with the cached ones" if self._keys else ""
                    print(f"Could not download the IAP public keys: {type(e).__name__}{cached}")
                self._failed_at = self._clock()
        finally:
            with self._lock:
                self._flight = None
            flight.set()


_key_cache = KeyCache()


def verify_token(token: str, audience: str, keys: Optional[KeyCache] = None) -> Identity:
    """Fully verify an IAP token; raise IdentityError. `audience` must not be empty."""
    if not audience:
        raise IdentityError("IAP_AUDIENCE is not set.")
    try:
        header = jwt.decode_header(token)
        algorithm, kid = header.get("alg"), header.get("kid")
    except Exception:  # noqa: BLE001  (no `from e`: the library's text contains the token)
        raise IdentityError("The token is malformed.") from None
    if algorithm != "ES256":
        raise IdentityError("The token is not signed with ES256.")
    if not isinstance(kid, str) or not kid:
        raise IdentityError("The token has no key id.")
    certs = (keys or _key_cache).get(kid)
    try:
        claims = jwt.decode(token, certs=certs, audience=audience,
                            clock_skew_in_seconds=CLOCK_SKEW_SECONDS)
    except Exception:  # noqa: BLE001
        raise IdentityError("The token did not pass verification (signature, audience or time).") from None

    if claims.get("iss") != IAP_ISSUER:
        raise IdentityError("The token was not issued by IAP.")
    email, sub, hd = claims.get("email"), claims.get("sub"), claims.get("hd")
    # An Identity Platform identity (`securetoken.google.com/...:user@...`) fails this check.
    if email_problem(email):
        raise IdentityError("The token has no usable email address.")
    if not isinstance(sub, str) or not sub:
        raise IdentityError("The token has no subject.")
    hd = normalize(hd) if isinstance(hd, str) and hd.strip() else None
    return Identity(email=normalize(email), sub=sub, hd=hd, source=SOURCE_IAP)


def _request_token() -> Optional[str]:
    try:
        return st.context.headers.get(IAP_HEADER) or None
    except Exception:  # noqa: BLE001  (no request, e.g. outside a script run)
        return None


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _remember_email(email: str) -> None:
    """Drop what the previous person loaded when the session now belongs to another one."""
    previous = st.session_state.get(_SESSION_EMAIL)
    if previous and previous != email:
        from helpers.workspace import clear_builder_state, clear_param_drafts, reset_session_caches
        reset_session_caches()
        clear_builder_state()
        clear_param_drafts()
    st.session_state[_SESSION_EMAIL] = email


def _resolve() -> Tuple[Optional[Identity], Optional[str]]:
    audience = _env("IAP_AUDIENCE")
    dev_user = _env("LOCAL_DEV_USER")
    on_cloud_run = bool(_env("K_SERVICE"))

    if dev_user and not on_cloud_run and not audience:
        if email_problem(dev_user):
            return None, "LOCAL_DEV_USER is not a complete email address."
        email = normalize(dev_user)
        _remember_email(email)
        return Identity(email=email, sub="local-dev", hd=None, source=SOURCE_LOCAL_DEV), None
    if dev_user and on_cloud_run:
        _log_once("LOCAL_DEV_USER is ignored on Cloud Run. Remove it.")

    if not audience:
        return None, "IAP_AUDIENCE is not set."
    token = _request_token()
    if not token:
        return None, "The request has no IAP token."
    digest = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
    cached = st.session_state.get(_SESSION_TOKEN)
    if cached and cached[0] == digest:
        return cached[1], None
    try:
        identity = verify_token(token, audience)
    except IdentityError as e:
        return None, str(e)  # failures are never cached
    _remember_email(identity.email)
    st.session_state[_SESSION_TOKEN] = (digest, identity)
    return identity, None


def _log_once(message: str) -> None:
    logged = st.session_state.get(_SESSION_LOGGED) or set()
    if message not in logged:
        print(f"identity: {message}")
        st.session_state[_SESSION_LOGGED] = logged | {message}


def current_identity() -> Optional[Identity]:
    """The verified identity of this session, or None. Script thread only (session state)."""
    identity, problem = _resolve()
    if problem:
        _log_once(problem)
    return identity


def identity_problem() -> Optional[str]:
    """Why there is no identity (for the screen and the log), or None."""
    return _resolve()[1]


def render_unconfirmed_screen() -> None:
    """The whole page when access control is enforced and nobody could be confirmed.

    The caller stops the script afterwards (`st.stop()`).
    """
    with st.container(border=True):
        st.markdown(f":red[:material/lock: **{NOT_CONFIRMED_TITLE}**]")
        # A reload does not help when the installation is incomplete, so say that instead.
        incomplete = not _env("IAP_AUDIENCE") and bool(_env("K_SERVICE"))
        st.markdown(NOT_INSTALLED_HINT if incomplete else NOT_CONFIRMED_HINT)


def render_dev_identity_banner(identity: Optional[Identity]) -> None:
    """A permanent line while a local development identity is in use."""
    if identity and identity.source == SOURCE_LOCAL_DEV:
        st.info(f"Local development identity: `{identity.email}`", icon=":material/terminal:")
