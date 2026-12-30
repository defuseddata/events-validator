"""The access-list cache (`helpers.access_store`): one read at a time while other sessions get the
cached state, the stale fallback during an outage, and what an access change does to that fallback.
From the review rounds of 2026-12-29 and 2026-12-30."""

import json
import os
import sys
import unittest
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

from threading_support import Slow, Threaded, WAIT
from helpers import access_admin, access_store, storage, workspace_admin
from helpers import access_store as store


GOOD = json.dumps({"version": 1, "admins": ["alice@example.com"],
                   "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()


NEWER = json.dumps({"version": 1, "admins": ["carol@example.com"], "workspaces": {}}).encode()


ACCESS = json.dumps({"version": 1, "admins": ["alice@example.com"],
                     "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()


class Base(unittest.TestCase):
    def patch(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock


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


class CacheAfterChangeTests(Base):
    def setUp(self):
        self.now = 0.0
        self.down = False

        def read():
            if self.down:
                raise access_store.ReadError("down")
            return ACCESS, "1"

        store = access_store.AccessStore(read, clock=lambda: self.now)
        self.patch(access_store, "_store", store)
        self.assertEqual(access_store.load().status, access_store.OK)

    def outage_status(self):
        self.down, self.now = True, access_store.CACHE_SECONDS + 1
        return access_store.load().status

    def test_pull_request_keeps_the_grace_fallback(self):
        self.patch(storage, "is_github_mode", return_value=True)
        self.patch(access_admin, "_github_change", return_value={"ok": True, "applied": False})
        self.assertTrue(access_admin._change("demo-a", [], ["bob@example.com"])["ok"])
        self.assertEqual(self.outage_status(), access_store.STALE)

    def gcs(self):
        self.patch(storage, "is_github_mode", return_value=False)
        self.patch(access_store, "read_file", side_effect=lambda: (ACCESS, "1"))
        return self.patch(access_admin, "write_gcs")

    def test_applied_change_drops_the_fallback(self):
        write = self.gcs()
        self.assertTrue(access_admin._change("demo-a", [], ["bob@example.com"])["ok"])
        write.assert_called_once()
        self.assertEqual(self.outage_status(), access_store.UNAVAILABLE)

    def test_write_of_unknown_outcome_drops_the_fallback(self):
        self.gcs().side_effect = RuntimeError("timeout")
        self.assertFalse(access_admin._change("demo-a", [], ["bob@example.com"])["ok"])
        self.assertEqual(self.outage_status(), access_store.UNAVAILABLE)

    def test_failure_before_the_write_keeps_the_fallback(self):
        write = self.gcs()
        self.patch(access_store, "read_file", side_effect=access_store.ReadError("down"))
        self.patch(workspace_admin, "_error", return_value={"ok": False})
        self.assertFalse(access_admin._change("demo-a", [], ["bob@example.com"])["ok"])
        write.assert_not_called()
        self.assertEqual(self.outage_status(), access_store.STALE)


if __name__ == "__main__":
    unittest.main()
