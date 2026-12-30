"""
Installation health checks for the Workspaces page. There is no UI here, only data.

Each check returns one result:
    {"check": ..., "state": ok|warn|error|unknown|skipped,
     "summary": what the admin sees, "detail": more context,
     "action": what to do (empty when nothing is needed), "links": {...}}

- endpoint: a dry run through the API Gateway with the real key. Nothing is logged.
- github:   the token works, the repository is reachable, and when the token expires (GitHub mode).
- sync:     whether the latest approved change reached the validator (GitHub mode, from sync_status).
- cloud:    the UI can read the schema bucket and the BigQuery table.

The `evaluate_*` functions are pure, so they are easy to test. The `check_*` functions fetch.
`run_all` caches the results for CACHE_SECONDS.

States: "error" means the admin must act now and things are broken or about to break.
"warn" means it needs attention soon, or is in progress. "unknown" means the check could not
tell. "skipped" means the check does not apply here or is not configured.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

OK, WARN, ERROR, UNKNOWN, SKIPPED = "ok", "warn", "error", "unknown", "skipped"
_SEVERITY = {ERROR: 4, WARN: 3, UNKNOWN: 2, OK: 1, SKIPPED: 0}

CACHE_SECONDS = 60
TIMEOUT_SECONDS = 10
TOKEN_WARN_DAYS = 30
TOKEN_ERROR_DAYS = 7

# Event name sent by the endpoint check. It has no schema, so a healthy validator answers
# "schema_not_found", which proves that the gateway, the key, the function and its read access
# to the schema bucket all work. dry_run=true means nothing is written to BigQuery.
HEALTH_EVENT_NAME = "ev_health_check"

_cache: Dict[str, Any] = {"at": 0.0, "key": None, "value": None}


def _result(check: str, state: str, summary: str, detail: str = "", action: str = "",
            links: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    return {"check": check, "state": state, "summary": summary, "detail": detail,
            "action": action, "links": links or {}}


def worst(results: List[Dict[str, Any]]) -> str:
    """The most severe state among the results (ok when there are none)."""
    states = [r["state"] for r in results] or [OK]
    return max(states, key=lambda s: _SEVERITY.get(s, 0))


# --------------------------------------------------------------------------- endpoint

def endpoint_config() -> Dict[str, Optional[str]]:
    """The gateway host (not secret) and the API key (a secret, never shown or logged)."""
    host = (os.getenv("VALIDATOR_GATEWAY_HOST") or "").strip()
    host = host.removeprefix("https://").removeprefix("http://").rstrip("/")
    return {"host": host or None, "key": os.getenv("VALIDATOR_API_KEY") or None}


# Statuses only the validator itself sends (the gateway never does).
_VALIDATOR_STATUSES = ("schema_not_found", "event valid", "validation_failed", "invalid_request",
                       "config_error", "error")


def evaluate_endpoint(status_code: Optional[int], body: Any, error: Optional[str] = None) -> Dict[str, Any]:
    """Classify the answer to the dry-run request.

    status_code is None when there was no answer at all (timeout, DNS, connection refused).
    body is the parsed JSON, or None.
    """
    name = "endpoint"
    down_action = "Ask your technical contact to check the installation."
    if status_code is None:
        return _result(name, ERROR, "Your events are not being validated right now.",
                       f"The endpoint did not respond ({error or 'no answer'}).", down_action)

    is_dry_run_answer = isinstance(body, dict) and body.get("dry_run") is True
    if not is_dry_run_answer:
        # API Gateway answers a wrong key with 400 "INVALID_ARGUMENT: API key not valid" (seen on
        # the sandbox, 2026-12-28), not with 401/403, so the message has to be read too.
        message = str(body.get("message", "")) if isinstance(body, dict) else ""
        key_problem = status_code in (401, 403) or (status_code == 400 and "api key" in message.lower())
        if key_problem:
            return _result(name, ERROR, "The API key was rejected.",
                           f"The gateway answered {status_code} to the health check.",
                           "Ask the person who installed Events Validator to check the API key.")
        if isinstance(body, dict) and body.get("status") in _VALIDATOR_STATUSES:
            # A validator answered, but without the dry-run fields: it is an older version that
            # ignores ?dry_run (e.g. the UI was updated before the function). Its route works.
            return _result(name, WARN, "Events are being validated, but the validator is an older version.",
                           f"It answered the test request ({body.get('status')}) without test-mode support, "
                           "so this check cannot confirm everything.",
                           "Ask your technical contact to finish updating Events Validator.")
        if status_code == 404:
            return _result(name, ERROR, "The endpoint address was not found.",
                           "The gateway answered 404: the address or its route is wrong.", down_action)
        return _result(name, ERROR, "Your events are not being validated right now.",
                       f"The endpoint answered {status_code} without a validator response.", down_action)

    status = body.get("status")
    if status in ("schema_not_found", "event valid", "validation_failed"):
        return _result(name, OK, "Events are being validated.",
                       "The validator answered a test request and can read the schemas.")
    if status == "invalid_request" and body.get("workspace") is None:
        # The validator refused the request PATH ("Unknown path", invalid workspace), before looking
        # at the event: every real event sent the same way is refused too (e.g. a wrong gateway route).
        return _result(name, ERROR, "Your events are not being validated right now.",
                       f"The validator refused the endpoint address: {body.get('message', 'invalid request')}.",
                       down_action)
    if status == "invalid_request":
        # The path is fine (a workspace was resolved), but the payload settings (EVENT_DATA_PATH /
        # EVENT_NAME_ATTRIBUTE) differ from what the check sends. Reaching it is what matters here.
        return _result(name, OK, "Events are being validated.",
                       "The validator answered a test request. Its schema access was not checked "
                       "because the installation uses a custom event format.")
    if status == "config_error":
        return _result(name, ERROR, "The validator is not configured completely.",
                       body.get("message", ""), down_action)
    if status == "error":
        return _result(name, ERROR, "The validator cannot read the schemas.",
                       "It answered the test request with an internal error.", down_action)
    return _result(name, UNKNOWN, "The endpoint gave an unexpected answer.",
                   f"Status {status_code}, validator status '{status}'.")


def check_endpoint() -> Dict[str, Any]:
    cfg = endpoint_config()
    if not cfg["host"] or not cfg["key"]:
        return _result("endpoint", SKIPPED, "The endpoint check is not set up.",
                       "VALIDATOR_GATEWAY_HOST or VALIDATOR_API_KEY is missing in the UI configuration.")
    url = f"https://{cfg['host']}/eventsValidator"
    try:
        r = requests.post(url, params={"key": cfg["key"], "dry_run": "true"},
                          json={"data": {"event_name": HEALTH_EVENT_NAME}}, timeout=TIMEOUT_SECONDS)
    except requests.exceptions.RequestException as e:
        # Never echo the exception text: it can contain the full URL, including the key.
        return evaluate_endpoint(None, None, type(e).__name__)
    try:
        body = r.json()
    except ValueError:
        body = None
    return evaluate_endpoint(r.status_code, body)


# --------------------------------------------------------------------------- GitHub token

def parse_token_expiry(header: Optional[str]) -> Optional[datetime]:
    """Parse GitHub's `github-authentication-token-expiration` header, e.g.
    '2027-01-17 10:36:40 UTC' or '2027-01-17 10:36:40 +0100'. None means no expiry, or unreadable."""
    if not header:
        return None
    value = header.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S %z"):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def evaluate_github(status_code: Optional[int], expires_at: Optional[datetime], has_token: bool,
                    now: Optional[datetime] = None, error: Optional[str] = None,
                    rate_limited: bool = False) -> Dict[str, Any]:
    name = "github"
    renew = "Ask the person who installed Events Validator to renew the GitHub token"
    if not has_token:
        return _result(name, ERROR, "The connection to GitHub is not set up.",
                       "The UI has no GitHub token, so it cannot read or save schemas.",
                       "Ask the person who installed Events Validator to set the GitHub token.")
    if status_code is None:
        return _result(name, UNKNOWN, "GitHub could not be reached.", error or "")
    if rate_limited:
        # Too many requests for now: says nothing about the token, so no alarm.
        return _result(name, UNKNOWN, "GitHub is busy right now.",
                       "GitHub's request limit was reached; the check runs again in a few minutes.")
    if status_code == 401:
        return _result(name, ERROR, "The connection to GitHub has expired or is invalid.",
                       "GitHub rejected the token. Nobody can create workspaces or save schema changes.",
                       f"{renew}.")
    if status_code in (403, 404):
        return _result(name, ERROR, "The schema repository cannot be reached.",
                       f"GitHub answered {status_code}: the token has no access to the repository, "
                       "or the repository was renamed.",
                       "Ask the person who installed Events Validator to check the token's access.")
    if status_code != 200:
        return _result(name, UNKNOWN, "GitHub gave an unexpected answer.", f"Status {status_code}.")

    if expires_at is None:
        return _result(name, OK, "Connected to GitHub.", "The token has no expiry date.")
    now = now or datetime.now(timezone.utc)
    days = (expires_at - now).total_seconds() / 86400
    date = expires_at.strftime("%b %d, %Y")
    if days <= 0:
        return _result(name, ERROR, "The connection to GitHub has expired.",
                       f"The token expired on {date}.", f"{renew}.")
    if days < TOKEN_ERROR_DAYS:
        return _result(name, ERROR, f"The connection to GitHub expires in {max(1, int(days))} days.",
                       f"After {date} nobody can create workspaces or save schema changes.",
                       f"{renew} before {date}.")
    if days < TOKEN_WARN_DAYS:
        return _result(name, WARN, f"The connection to GitHub expires in {int(days)} days.",
                       f"After {date} nobody can create workspaces or save schema changes.",
                       f"{renew} before {date}.")
    return _result(name, OK, "Connected to GitHub.", f"The token is valid until {date}.")


def check_github() -> Dict[str, Any]:
    from helpers import github  # imported here: the module reads its settings at import time

    if not github.is_configured():
        return _result("github", SKIPPED, "GitHub is not used by this installation.")
    url = f"{github.GITHUB_API_BASE}/repos/{github.SCHEMA_REPO_OWNER}/{github.SCHEMA_REPO_NAME}"
    try:
        r = requests.get(url, headers=github._get_headers(), timeout=TIMEOUT_SECONDS)
    except requests.exceptions.RequestException as e:
        return evaluate_github(None, None, bool(github.GITHUB_TOKEN), error=type(e).__name__)
    expires = parse_token_expiry(r.headers.get("github-authentication-token-expiration"))
    # Primary limit: 403/429 with x-ratelimit-remaining 0. Secondary limit: 403/429 with retry-after.
    rate_limited = r.status_code in (403, 429) and (
        r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in {k.lower() for k in r.headers})
    return evaluate_github(r.status_code, expires, bool(github.GITHUB_TOKEN), rate_limited=rate_limited)


# --------------------------------------------------------------------------- sync

def evaluate_sync(sync: Dict[str, Any]) -> Dict[str, Any]:
    """Map a sync_status result to a health result (the wording is the admin's, not the operator's)."""
    from helpers import sync_status as s

    state, links = sync.get("state"), sync.get("links", {})
    ask = "Ask your technical contact."
    if state == s.OK:
        return _result("sync", OK, "Approved changes are live.", sync.get("detail", ""), links=links)
    if state == s.SYNCING:
        return _result("sync", WARN, "Approved changes are being published.",
                       "They should be live within a few minutes. Events are checked against the previous version until then.",
                       "No action needed. If they are still not live in 15 minutes, ask your technical contact.",
                       links)
    if state in (s.FAILED, s.NOT_STARTED, s.DISABLED, s.MISSING):
        return _result("sync", ERROR, "Approved changes are not active.",
                       sync.get("detail", "") + " Events are still checked against the previous version.",
                       ask, links)
    if state == s.HIDDEN:
        return _result("sync", SKIPPED, "Publishing status is not available.",
                       "The GitHub token cannot read Actions.")
    return _result("sync", UNKNOWN, "Publishing status could not be read.", sync.get("detail", ""))


def check_sync() -> Dict[str, Any]:
    from helpers import github, sync_status

    if not github.is_configured():
        return _result("sync", SKIPPED, "Changes go live immediately in this installation.")
    return evaluate_sync(sync_status.get_sync_status())


# --------------------------------------------------------------------------- Google Cloud

def evaluate_cloud(bucket_error: Optional[str], table_error: Optional[str],
                   bucket_configured: bool = True, table_configured: bool = True) -> Dict[str, Any]:
    """Errors are short class names or messages. None means that part works."""
    name = "cloud"
    problems = []
    if not bucket_configured:
        problems.append("the schema bucket is not configured")
    elif bucket_error:
        problems.append(f"the schema bucket cannot be read ({bucket_error})")
    if not table_configured:
        problems.append("the report table is not configured")
    elif table_error:
        problems.append(f"the report table cannot be read ({table_error})")
    if not problems:
        return _result(name, OK, "Connected to Google Cloud.", "The schema bucket and the report table can be read.")
    return _result(name, ERROR, "Schemas and reports cannot be loaded.",
                   "The app has lost access to Google Cloud: " + "; ".join(problems) + ".",
                   "Ask your technical contact.")


def check_cloud() -> Dict[str, Any]:
    from helpers import gcp  # imported here: the module reads its settings at import time

    bucket_error = table_error = None
    bucket_configured = bool(gcp.bucket_name)
    if bucket_configured:
        try:
            bucket = gcp.get_bucket()
            if bucket is None:
                bucket_error = "no client"
            else:
                next(iter(bucket.list_blobs(max_results=1)), None)
        except Exception as e:  # noqa: BLE001 - any client error means "cannot read"
            bucket_error = type(e).__name__

    dataset = os.environ.get("BQ_DATASET", "event_data_dataset")
    table = os.environ.get("BQ_TABLE", "event_data_table")
    table_configured = bool(gcp.project)
    if table_configured:
        try:
            client = gcp.get_bq_client()
            if client is None:
                table_error = "no client"
            else:
                client.get_table(f"{gcp.project}.{dataset}.{table}")  # metadata only, no query cost
        except Exception as e:  # noqa: BLE001
            table_error = type(e).__name__
    return evaluate_cloud(bucket_error, table_error, bucket_configured, table_configured)


# --------------------------------------------------------------------------- all

def run_all(force: bool = False) -> Dict[str, Any]:
    """All checks, cached for CACHE_SECONDS. Returns {"checked_at", "overall", "results"}."""
    key = (os.getenv("VALIDATOR_GATEWAY_HOST"), os.getenv("SCHEMA_REPO_OWNER"), os.getenv("SCHEMA_REPO_NAME"))
    if not force and _cache["key"] == key and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["value"]
    checks = (("endpoint", check_endpoint), ("cloud", check_cloud), ("sync", check_sync), ("github", check_github))

    def run(item):
        name, check = item
        try:
            return check()
        except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
            return _result(name, UNKNOWN, "This check could not run.", type(e).__name__)

    # In parallel: the page waits for the slowest check, not for the sum of their timeouts. The
    # checks use no Streamlit session state, so worker threads are fine.
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        results = list(pool.map(run, checks))
    # Problems first, worst first. The order of equal states is kept.
    results.sort(key=lambda r: -_SEVERITY.get(r["state"], 0))
    value = {"checked_at": datetime.now(timezone.utc), "overall": worst(results), "results": results}
    _cache.update(at=time.monotonic(), key=key, value=value)
    return value
