import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import health, sync_status

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
SECRET_KEY = "AIzaSy-test-secret-key-0000"


def resp(status, payload=None, headers=None, json_error=False):
    r = MagicMock()
    r.status_code = status
    r.headers = headers or {}
    if json_error:
        r.json.side_effect = ValueError("not json")
    else:
        r.json.return_value = payload
    return r


def dry(status, **extra):
    return {"status": status, "dry_run": True, "workspace": "default", "wouldLog": 0, **extra}


class EndpointEvaluateTests(unittest.TestCase):
    def test_schema_not_found_means_healthy(self):
        r = health.evaluate_endpoint(404, dry("schema_not_found"))
        self.assertEqual(r["state"], health.OK)
        self.assertIn("can read the schemas", r["detail"])

    def test_valid_or_failed_validation_is_healthy_too(self):
        self.assertEqual(health.evaluate_endpoint(200, dry("event valid"))["state"], health.OK)
        self.assertEqual(health.evaluate_endpoint(400, dry("validation_failed"))["state"], health.OK)

    def test_custom_event_format_is_up_but_says_schema_access_unchecked(self):
        r = health.evaluate_endpoint(400, dry("invalid_request"))
        self.assertEqual(r["state"], health.OK)
        self.assertIn("not checked", r["detail"])

    def test_refused_path_is_an_error_not_a_custom_event_format(self):
        # e.g. a gateway route that hands the function another path: every real event gets 400 too
        r = health.evaluate_endpoint(400, {"status": "invalid_request", "message": "Unknown path",
                                           "dry_run": True, "workspace": None, "wouldLog": 0})
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("refused the endpoint address: Unknown path", r["detail"])

    def test_older_validator_without_dry_run_is_a_warning_not_a_wrong_address(self):
        r = health.evaluate_endpoint(404, {"status": "schema_not_found", "message": "Schema not found for event: x"})
        self.assertEqual(r["state"], health.WARN)
        self.assertIn("older version", r["summary"])

    def test_no_answer_is_an_error(self):
        r = health.evaluate_endpoint(None, None, "ConnectTimeout")
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("not being validated", r["summary"])
        self.assertIn("ConnectTimeout", r["detail"])
        self.assertTrue(r["action"])

    def test_gateway_rejecting_the_key(self):
        # 400 is what the real API Gateway sends for a wrong key (seen on the sandbox).
        answers = [(400, {"code": 400, "message": "INVALID_ARGUMENT: API key not valid. Please pass a valid API key."}),
                   (401, {"message": "UNAUTHENTICATED"}), (403, {"message": "PERMISSION_DENIED"})]
        for code, body in answers:
            with self.subTest(code=code):
                r = health.evaluate_endpoint(code, body)
                self.assertEqual(r["state"], health.ERROR)
                self.assertIn("API key", r["summary"])

    def test_other_gateway_400_is_not_blamed_on_the_key(self):
        r = health.evaluate_endpoint(400, {"code": 400, "message": "Bad request"})
        self.assertNotIn("API key", r["summary"])

    def test_gateway_404_without_validator_body(self):
        r = health.evaluate_endpoint(404, None)
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("not found", r["summary"])

    def test_gateway_5xx_without_validator_body(self):
        r = health.evaluate_endpoint(503, None)
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("503", r["detail"])

    def test_validator_config_and_internal_errors(self):
        self.assertEqual(health.evaluate_endpoint(400, dry("config_error", message="x"))["state"], health.ERROR)
        r = health.evaluate_endpoint(500, dry("error"))
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("cannot read the schemas", r["summary"])

    def test_unexpected_validator_status_is_unknown(self):
        self.assertEqual(health.evaluate_endpoint(200, dry("something new"))["state"], health.UNKNOWN)


class EndpointCheckTests(unittest.TestCase):
    def env(self, host="ev-gw-abc.ew.gateway.dev", key=SECRET_KEY):
        values = {}
        if host is not None:
            values["VALIDATOR_GATEWAY_HOST"] = host
        if key is not None:
            values["VALIDATOR_API_KEY"] = key
        return patch.dict(os.environ, values, clear=False)

    def setUp(self):
        for k in ("VALIDATOR_GATEWAY_HOST", "VALIDATOR_API_KEY"):
            os.environ.pop(k, None)

    def test_not_configured_is_skipped_without_a_request(self):
        with self.env(key=None), patch.object(health.requests, "post") as post:
            r = health.check_endpoint()
        self.assertEqual(r["state"], health.SKIPPED)
        post.assert_not_called()

    def test_sends_a_dry_run_with_the_key_as_a_parameter(self):
        with self.env(host="https://ev-gw-abc.ew.gateway.dev/"), \
                patch.object(health.requests, "post", return_value=resp(404, dry("schema_not_found"))) as post:
            r = health.check_endpoint()
        self.assertEqual(r["state"], health.OK)
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://ev-gw-abc.ew.gateway.dev/eventsValidator")
        self.assertEqual(kwargs["params"], {"key": SECRET_KEY, "dry_run": "true"})
        self.assertEqual(kwargs["json"], {"data": {"event_name": health.HEALTH_EVENT_NAME}})
        self.assertTrue(kwargs["timeout"])

    def test_the_key_never_appears_in_the_result_even_on_errors(self):
        leaking = requests.exceptions.ConnectionError(f"Max retries exceeded with url: /eventsValidator?key={SECRET_KEY}")
        with self.env(), patch.object(health.requests, "post", side_effect=leaking):
            r = health.check_endpoint()
        self.assertEqual(r["state"], health.ERROR)
        self.assertNotIn(SECRET_KEY, repr(r))
        self.assertIn("ConnectionError", r["detail"])

    def test_non_json_answer(self):
        with self.env(), patch.object(health.requests, "post", return_value=resp(502, json_error=True)):
            r = health.check_endpoint()
        self.assertEqual(r["state"], health.ERROR)


class TokenExpiryTests(unittest.TestCase):
    def test_parses_github_formats(self):
        self.assertEqual(health.parse_token_expiry("2027-01-17 10:36:40 UTC"),
                         datetime(2027, 1, 17, 10, 36, 40, tzinfo=timezone.utc))
        self.assertEqual(health.parse_token_expiry("2027-01-17 11:36:40 +0100"),
                         datetime(2027, 1, 17, 10, 36, 40, tzinfo=timezone.utc))

    def test_missing_or_unreadable_header_means_no_expiry(self):
        self.assertIsNone(health.parse_token_expiry(None))
        self.assertIsNone(health.parse_token_expiry("soon"))


class GithubEvaluateTests(unittest.TestCase):
    def at(self, days):
        return NOW + timedelta(days=days)

    def test_thresholds(self):
        cases = [(60, health.OK), (29.5, health.WARN), (25, health.WARN), (7.5, health.WARN),
                 (6.9, health.ERROR), (0.2, health.ERROR), (-1, health.ERROR)]
        for days, state in cases:
            with self.subTest(days=days):
                self.assertEqual(health.evaluate_github(200, self.at(days), True, now=NOW)["state"], state)

    def test_expiring_message_names_the_date_and_the_action(self):
        r = health.evaluate_github(200, self.at(25), True, now=NOW)
        self.assertIn("25 days", r["summary"])
        self.assertIn("Jan 22, 2027", r["detail"])
        self.assertIn("renew the GitHub token", r["action"])

    def test_almost_expired_never_says_zero_days(self):
        r = health.evaluate_github(200, self.at(0.2), True, now=NOW)
        self.assertIn("expires in 1 days", r["summary"])

    def test_expired(self):
        r = health.evaluate_github(200, self.at(-1), True, now=NOW)
        self.assertIn("has expired", r["summary"])

    def test_no_expiry(self):
        r = health.evaluate_github(200, None, True, now=NOW)
        self.assertEqual(r["state"], health.OK)
        self.assertIn("no expiry", r["detail"])

    def test_rate_limit_is_not_reported_as_a_token_problem(self):
        r = health.evaluate_github(403, None, True, rate_limited=True)
        self.assertEqual(r["state"], health.UNKNOWN)
        self.assertIn("busy", r["summary"])

    def test_rejected_unreachable_and_missing_token(self):
        self.assertEqual(health.evaluate_github(401, None, True)["state"], health.ERROR)
        self.assertEqual(health.evaluate_github(404, None, True)["state"], health.ERROR)
        self.assertEqual(health.evaluate_github(403, None, True)["state"], health.ERROR)
        self.assertEqual(health.evaluate_github(200, None, False)["state"], health.ERROR)
        self.assertEqual(health.evaluate_github(None, None, True, error="Timeout")["state"], health.UNKNOWN)
        self.assertEqual(health.evaluate_github(500, None, True)["state"], health.UNKNOWN)


class GithubCheckTests(unittest.TestCase):
    def test_reads_the_expiry_header(self):
        from helpers import github
        with patch.object(github, "SCHEMA_REPO_OWNER", "o"), patch.object(github, "SCHEMA_REPO_NAME", "r"), \
                patch.object(github, "GITHUB_TOKEN", "t"), \
                patch.object(health.requests, "get", return_value=resp(
                    200, {}, {"github-authentication-token-expiration": "2099-01-01 00:00:00 UTC"})) as get:
            r = health.check_github()
        self.assertEqual(r["state"], health.OK)
        self.assertIn("valid until Jan 01, 2099", r["detail"])
        self.assertEqual(get.call_args[0][0], "https://api.github.com/repos/o/r")

    def test_rate_limit_headers_are_recognised(self):
        from helpers import github
        cases = [({"x-ratelimit-remaining": "0"}, health.UNKNOWN), ({"Retry-After": "60"}, health.UNKNOWN),
                 ({"x-ratelimit-remaining": "4999"}, health.ERROR)]
        for headers, state in cases:
            with self.subTest(headers=headers), patch.object(github, "SCHEMA_REPO_OWNER", "o"), \
                    patch.object(github, "SCHEMA_REPO_NAME", "r"), patch.object(github, "GITHUB_TOKEN", "t"), \
                    patch.object(health.requests, "get", return_value=resp(403, {}, headers)):
                self.assertEqual(health.check_github()["state"], state)

    def test_gcs_mode_is_skipped(self):
        from helpers import github
        with patch.object(github, "SCHEMA_REPO_OWNER", None), patch.object(health.requests, "get") as get:
            r = health.check_github()
        self.assertEqual(r["state"], health.SKIPPED)
        get.assert_not_called()


class SyncTests(unittest.TestCase):
    def test_mapping(self):
        cases = {sync_status.OK: health.OK, sync_status.SYNCING: health.WARN,
                 sync_status.FAILED: health.ERROR, sync_status.NOT_STARTED: health.ERROR,
                 sync_status.DISABLED: health.ERROR, sync_status.MISSING: health.ERROR,
                 sync_status.HIDDEN: health.SKIPPED, sync_status.UNKNOWN: health.UNKNOWN}
        for state, expected in cases.items():
            with self.subTest(state=state):
                r = health.evaluate_sync({"state": state, "detail": "d", "links": {"run": "u"}})
                self.assertEqual(r["state"], expected)

    def test_failed_keeps_the_links_and_says_the_old_version_is_used(self):
        r = health.evaluate_sync({"state": sync_status.FAILED, "detail": "Run failed.", "links": {"run": "u"}})
        self.assertEqual(r["links"], {"run": "u"})
        self.assertIn("previous version", r["detail"])

    def test_gcs_mode_is_skipped(self):
        from helpers import github
        with patch.object(github, "SCHEMA_REPO_OWNER", None), patch.object(sync_status, "get_sync_status") as g:
            r = health.check_sync()
        self.assertEqual(r["state"], health.SKIPPED)
        g.assert_not_called()


class CloudTests(unittest.TestCase):
    def test_evaluate(self):
        self.assertEqual(health.evaluate_cloud(None, None)["state"], health.OK)
        r = health.evaluate_cloud("Forbidden", None)
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("schema bucket cannot be read (Forbidden)", r["detail"])
        r = health.evaluate_cloud(None, "NotFound")
        self.assertIn("report table cannot be read (NotFound)", r["detail"])
        r = health.evaluate_cloud(None, None, bucket_configured=False)
        self.assertIn("not configured", r["detail"])

    def test_check_uses_metadata_calls_only(self):
        from helpers import gcp
        bucket, client = MagicMock(), MagicMock()
        bucket.list_blobs.return_value = iter([])
        with patch.object(gcp, "bucket_name", "b"), patch.object(gcp, "project", "p"), \
                patch.object(gcp, "get_bucket", return_value=bucket), \
                patch.object(gcp, "get_bq_client", return_value=client), \
                patch.dict(os.environ, {"BQ_DATASET": "d", "BQ_TABLE": "t"}):
            r = health.check_cloud()
        self.assertEqual(r["state"], health.OK)
        bucket.list_blobs.assert_called_once_with(max_results=1)
        client.get_table.assert_called_once_with("p.d.t")
        client.query.assert_not_called()

    def test_check_reports_client_errors(self):
        from helpers import gcp

        class Forbidden(Exception):
            pass

        bucket = MagicMock()
        bucket.list_blobs.side_effect = Forbidden("403")
        with patch.object(gcp, "bucket_name", "b"), patch.object(gcp, "project", "p"), \
                patch.object(gcp, "get_bucket", return_value=bucket), \
                patch.object(gcp, "get_bq_client", return_value=None):
            r = health.check_cloud()
        self.assertEqual(r["state"], health.ERROR)
        self.assertIn("Forbidden", r["detail"])
        self.assertIn("no client", r["detail"])


class RunAllTests(unittest.TestCase):
    def setUp(self):
        health._cache.update(at=0.0, key=None, value=None)

    def fake(self, name, state):
        return lambda: health._result(name, state, name)

    def test_orders_worst_first_and_survives_a_crashing_check(self):
        def boom():
            raise RuntimeError("bug")

        with patch.object(health, "check_endpoint", self.fake("endpoint", health.OK)), \
                patch.object(health, "check_cloud", boom), \
                patch.object(health, "check_sync", self.fake("sync", health.WARN)), \
                patch.object(health, "check_github", self.fake("github", health.ERROR)):
            out = health.run_all(force=True)
        self.assertEqual([r["check"] for r in out["results"]], ["github", "sync", "cloud", "endpoint"])
        self.assertEqual(out["overall"], health.ERROR)
        self.assertEqual(out["results"][2]["state"], health.UNKNOWN)

    def test_cached_until_forced(self):
        calls = []

        def counted():
            calls.append(1)
            return health._result("endpoint", health.OK, "x")

        with patch.object(health, "check_endpoint", counted), \
                patch.object(health, "check_cloud", self.fake("cloud", health.OK)), \
                patch.object(health, "check_sync", self.fake("sync", health.SKIPPED)), \
                patch.object(health, "check_github", self.fake("github", health.SKIPPED)):
            health.run_all()
            health.run_all()
            self.assertEqual(len(calls), 1)
            health.run_all(force=True)
            self.assertEqual(len(calls), 2)

    def test_checks_run_in_parallel(self):
        import time as _time

        def slow(name):
            def check():
                _time.sleep(0.3)
                return health._result(name, health.OK, name)
            return check

        with patch.object(health, "check_endpoint", slow("endpoint")), patch.object(health, "check_cloud", slow("cloud")), \
                patch.object(health, "check_sync", slow("sync")), patch.object(health, "check_github", slow("github")):
            started = _time.monotonic()
            out = health.run_all(force=True)
            elapsed = _time.monotonic() - started
        self.assertLess(elapsed, 0.9)  # in sequence it would take 1.2 s
        self.assertEqual(len(out["results"]), 4)

    def test_skipped_checks_do_not_make_overall_worse_than_ok(self):
        self.assertEqual(health.worst([health._result("a", health.SKIPPED, ""),
                                       health._result("b", health.OK, "")]), health.OK)
        self.assertEqual(health.worst([]), health.OK)


if __name__ == "__main__":
    unittest.main()
