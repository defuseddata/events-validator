"""Review findings, third round: slow reads must not block other sessions, cached IAP keys survive a
failed download, "Try again" is throttled and the error handler cannot leak a traceback."""

import json
import os
import sys
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

import test_access_enforcement as enforcement
from helpers import access_store as store, authz, identity

GOOD = json.dumps({"version": 1, "admins": ["alice@example.com"],
                   "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()
NEWER = json.dumps({"version": 1, "admins": ["carol@example.com"], "workspaces": {}}).encode()
WAIT = 2  # generous: nothing here waits this long when the code is right


class Slow:
    """A fetch that can be made to hang until `release` is set."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0
        self.hang = False
        self.started, self.release = threading.Event(), threading.Event()

    def __call__(self):
        self.calls += 1
        answer = self.answer
        if self.hang:
            self.hang = False
            self.started.set()
            self.release.wait(10)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Threaded(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        out = redirect_stdout(StringIO())
        self.log = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def background(self, call):
        """Run `call` in a thread; the list gets its result (or exception)."""
        result = []

        def run():
            try:
                result.append(call())
            except Exception as e:  # noqa: BLE001
                result.append(e)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 15)
        return thread, result

    def hang(self, slow, call):
        slow.hang = True
        leader = self.background(call)
        self.addCleanup(slow.release.set)  # runs before the join
        self.assertTrue(slow.started.wait(WAIT))
        return leader

    def prompt(self, call):
        thread, result = self.background(call)
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "blocked behind the read of another session")
        return result[0]

    def finish(self, slow, leader):
        slow.release.set()
        leader[0].join(WAIT)
        return leader[1][0]


class AccessStoreSingleFlightTests(Threaded):
    def setUp(self):
        super().setUp()
        self.read = Slow((GOOD, "r1"))
        self.store = store.AccessStore(self.read, clock=lambda: self.now)

    def test_others_get_the_cached_state_while_one_reads(self):
        self.store.load()
        self.now += store.CACHE_SECONDS + 1
        self.read.answer = (NEWER, "r2")
        leader = self.hang(self.read, self.store.load)
        self.assertEqual(self.prompt(self.store.load).revision, "r1")
        self.assertEqual(self.finish(self.read, leader).revision, "r2")
        self.assertEqual(self.read.calls, 2)

    def test_stale_state_is_served_during_a_retry(self):
        self.store.load()
        self.read.answer = store.ReadError("down")
        self.now += store.CACHE_SECONDS + 1
        self.store.load()
        self.now += store.RETRY_SECONDS + 1
        leader = self.hang(self.read, self.store.load)
        self.assertEqual(self.prompt(self.store.load).status, store.STALE)
        self.finish(self.read, leader)

    def test_with_nothing_cached_the_others_wait_for_the_one_read(self):
        leader = self.hang(self.read, self.store.load)
        thread, result = self.background(self.store.load)
        thread.join(0.1)
        self.assertTrue(thread.is_alive())
        self.finish(self.read, leader)
        thread.join(WAIT)
        self.assertEqual((result[0].status, self.read.calls), (store.OK, 1))

    def test_the_wait_is_bounded(self):
        leader = self.hang(self.read, self.store.load)
        with patch.object(store, "WAIT_SECONDS", 0.05):
            self.assertEqual(self.prompt(self.store.load).status, store.UNAVAILABLE)
        self.finish(self.read, leader)

    def test_an_older_list_than_the_grace_period_is_not_served(self):
        self.store.load()
        self.now += store.GRACE_SECONDS + 1
        leader = self.hang(self.read, self.store.load)
        with patch.object(store, "WAIT_SECONDS", 0.05):
            self.assertIsNone(self.prompt(self.store.load).access)
        self.finish(self.read, leader)

    def test_a_read_overtaken_by_a_write_is_thrown_away(self):
        leader = self.hang(self.read, self.store.load)
        self.read.answer = (NEWER, "r2")
        self.store.invalidate()
        self.assertEqual(self.prompt(self.store.load).revision, "r2")
        self.assertEqual(self.finish(self.read, leader).revision, "r2")
        self.assertEqual(self.store.load().revision, "r2")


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


class TryAgainTests(enforcement.AppBase):
    def test_try_again_cannot_force_read_after_read(self):
        now, calls = [1000.0], []

        def read():
            calls.append(1)
            return None

        real = store.AccessStore(read, clock=lambda: now[0])
        self.patch(store, "load", side_effect=real.load)
        self.patch(store, "_store", real)
        at = self.app("explorer")
        self.assertEqual(len(calls), 1)
        for _ in range(3):
            at = self.run_app(at.button(key="access_retry").click())
        self.assertEqual(len(calls), 1)
        now[0] += store.RETRY_SECONDS
        self.run_app(at.button(key="access_retry").click())
        self.assertEqual(len(calls), 2)


class ErrorHandlerTests(enforcement.AppBase):
    def test_no_traceback_when_the_admin_check_fails_too(self):
        import explorer
        self.patch(explorer, "render_explorer", side_effect=RuntimeError("secret-branch"))
        self.patch(authz, "session_is_admin", side_effect=RuntimeError("secret-check"))
        at = self.app("explorer")  # `run_app` asserts that no exception reached the page
        self.assertEqual([e.value for e in at.error],
                         ["Something went wrong. Reload the page. If it keeps happening, ask whoever "
                          "installed Events Validator."])
        self.assertNotIn("secret", self.text(at))


if __name__ == "__main__":
    unittest.main()
