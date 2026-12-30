"""The cache of IAP signing keys (`helpers.identity.KeyCache`): a cached key survives a failed
download with a backoff, expires after the maximum stale age, and sessions wait for one running
download instead of starting their own. From the review rounds of 2026-12-29 and 2026-12-30."""

import os
import sys
import unittest
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

from threading_support import Slow, Threaded, WAIT
from helpers import identity


class KeyCacheOutageTests(Threaded):
    def setUp(self):
        super().setUp()
        self.fetch = Slow({"k1": "pem"})
        self.keys = identity.KeyCache(self.fetch, clock=lambda: self.now)

    def get(self, kid="k1"):
        return lambda: self.keys.get(kid)

    def test_cached_key_survives_a_failed_download_with_a_backoff(self):
        self.keys.get("k1")
        self.fetch.answer = OSError("down")
        self.now += identity.KEYS_TTL_SECONDS
        for _ in range(3):
            self.assertEqual(self.keys.get("k1"), {"k1": "pem"})
        self.assertEqual(self.fetch.calls, 2)
        self.now += identity.KEYS_BACKOFF_SECONDS
        self.keys.get("k1")
        self.assertEqual(self.fetch.calls, 3)
        self.assertEqual(self.log.getvalue().count("Could not download"), 1)
        with self.assertRaises(identity.IdentityError):
            self.keys.get("k2")

    def test_cached_key_expires_after_the_maximum_stale_age(self):
        self.keys.get("k1")
        self.fetch.answer = OSError("down")
        self.now += identity.KEYS_MAX_STALE_SECONDS - 1
        self.assertEqual(self.keys.get("k1"), {"k1": "pem"})
        self.now += 2
        with self.assertRaises(identity.IdentityError):
            self.keys.get("k1")

    def test_no_keys_retries_sooner(self):
        self.fetch.answer = OSError("down")
        for _ in range(3):
            with self.assertRaises(identity.IdentityError):
                self.keys.get("k1")
        self.assertEqual(self.fetch.calls, 1)
        self.fetch.answer = {"k1": "pem"}
        self.now += identity.KEYS_EMPTY_BACKOFF_SECONDS
        self.assertEqual(self.keys.get("k1"), {"k1": "pem"})

    def test_a_slow_download_does_not_block_a_known_key(self):
        self.keys.get("k1")
        self.now += identity.KEYS_TTL_SECONDS
        leader = self.hang(self.fetch, self.get())
        self.assertEqual(self.prompt(self.get()), {"k1": "pem"})
        self.finish(self.fetch, leader)
        self.assertEqual(self.fetch.calls, 2)

    def test_without_the_key_the_others_wait_for_the_one_download(self):
        leader = self.hang(self.fetch, self.get())
        thread, result = self.background(self.get())
        thread.join(0.1)
        self.assertTrue(thread.is_alive())
        self.finish(self.fetch, leader)
        thread.join(WAIT)
        self.assertEqual((result, self.fetch.calls), ([{"k1": "pem"}], 1))


class KeyWaitTests(Threaded):
    def setUp(self):
        super().setUp()
        self.fetch = Slow({"k1": "pem"})
        self.keys = identity.KeyCache(self.fetch, clock=lambda: self.now)

    def get(self, kid="k1"):
        return lambda: self.keys.get(kid)

    def test_the_wait_outlasts_the_download(self):
        with patch.object(identity.requests, "get") as get:
            get.return_value.json.return_value = {"k1": "pem"}
            identity._fetch_keys()
        self.assertEqual(get.call_args.kwargs["timeout"], identity.KEYS_FETCH_TIMEOUT)
        self.assertGreater(identity.KEYS_WAIT_SECONDS, sum(identity.KEYS_FETCH_TIMEOUT))

    def test_a_too_old_key_waits_for_the_running_download(self):
        self.keys.get("k1")
        self.fetch.answer = OSError("down")
        self.now += identity.KEYS_MAX_STALE_SECONDS + 1
        with self.assertRaises(identity.IdentityError):  # downloads failing for over a day
            self.keys.get("k1")
        self.fetch.answer = {"k1": "pem2"}  # the network is back
        self.now += identity.KEYS_BACKOFF_SECONDS
        leader = self.hang(self.fetch, self.get())
        thread, result = self.background(self.get())
        thread.join(0.1)
        self.assertTrue(thread.is_alive(), "gave up on a download that was about to bring the key")
        self.assertEqual(self.finish(self.fetch, leader), {"k1": "pem2"})
        thread.join(WAIT)
        self.assertEqual(result, [{"k1": "pem2"}])


if __name__ == "__main__":
    unittest.main()
