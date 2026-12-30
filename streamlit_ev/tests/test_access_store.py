import base64
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import access_store as store, gcp, github, storage
from helpers.access_model import AccessListError

GOOD = json.dumps({"version": 1, "admins": ["alice@example.com"],
                   "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.answer = (GOOD, "r1")
        self.calls = 0
        self.store = store.AccessStore(self.read, clock=lambda: self.now)
        out = redirect_stdout(StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def read(self):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def after(self, seconds):
        self.now += seconds
        return self.store.load()

    def test_fresh_for_a_minute(self):
        self.assertEqual(self.store.load().status, store.OK)
        self.after(59)
        self.assertEqual(self.calls, 1)
        self.after(2)
        self.assertEqual(self.calls, 2)

    def test_grace_five_minutes_then_closed(self):
        self.store.load()
        self.answer = store.ReadError("boom")
        state = self.after(61)
        self.assertEqual((state.status, state.access.admins), (store.STALE, ("alice@example.com",)))
        self.assertEqual(self.after(238).status, store.STALE)      # 299 s after the last good read
        self.assertEqual(self.after(2).status, store.UNAVAILABLE)  # 301 s, between two retries
        self.assertIsNone(self.after(20).access)
        self.answer = (GOOD, "r2")
        self.assertEqual(self.after(11).status, store.OK)

    def test_no_earlier_version(self):
        self.answer = OSError("down")
        self.assertEqual(self.store.load().status, store.UNAVAILABLE)

    def test_missing_and_invalid_close_at_once_and_drop_the_old_version(self):
        for answer, status in ((None, store.MISSING), ((b"{", "r"), store.INVALID),
                               (AccessListError("folder"), store.INVALID)):
            self.answer = (GOOD, "r1")
            self.store.invalidate()
            self.store.load()
            self.answer = answer
            state = self.after(61)
            self.assertEqual((state.status, state.access), (status, None))
            self.answer = store.ReadError("boom")
            self.assertEqual(self.after(61).status, store.UNAVAILABLE)

    def test_invalidate_rereads_and_keeps_no_fallback(self):
        self.store.load()
        self.answer = store.ReadError("boom")
        self.store.invalidate()
        self.assertEqual(self.store.load().status, store.UNAVAILABLE)


class GitHubReadTests(unittest.TestCase):
    def setUp(self):
        self.response = MagicMock(status_code=200)
        self.response.json.return_value = {"content": base64.b64encode(GOOD).decode(), "sha": "abc"}
        for target, name, kwargs in ((storage, "is_github_mode", {"return_value": True}),
                                     (github, "_branch_is_accessible", {"return_value": True}),
                                     (github, "get_current_branch", {"return_value": "demo-a/x"}),
                                     (requests, "get", {"return_value": self.response})):
            p = patch.object(target, name, **kwargs)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def test_reads_the_default_branch_only(self):
        self.assertEqual(store.read_file(), (GOOD, "abc"))
        self.assertEqual(self.get.call_args.kwargs["params"], {"ref": github.DEFAULT_BRANCH})
        self.assertTrue(self.get.call_args.args[0].endswith("/contents/access.json"))

    def test_missing_only_when_the_branch_is_readable(self):
        self.response.status_code = 404
        self.response.raise_for_status.side_effect = requests.exceptions.HTTPError("404")
        self.assertIsNone(store.read_file())
        self._branch_is_accessible.return_value = False
        with self.assertRaises(store.ReadError):
            store.read_file()

    def test_a_folder_is_invalid_and_a_network_error_is_not(self):
        self.response.json.return_value = []
        with self.assertRaises(AccessListError):
            store.read_file()
        self.get.side_effect = requests.exceptions.ConnectionError("down")
        with self.assertRaises(store.ReadError):
            store.read_file()


class GcsReadTests(unittest.TestCase):
    def setUp(self):
        self.bucket = MagicMock()
        for target, name, value in ((storage, "is_github_mode", False), (gcp, "get_bucket", self.bucket)):
            p = patch.object(target, name, return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def test_read(self):
        blob = self.bucket.get_blob.return_value
        blob.size, blob.generation = len(GOOD), 7
        blob.download_as_bytes.return_value = GOOD
        self.assertEqual(store.read_file(), (GOOD, "7"))
        self.assertEqual(self.bucket.get_blob.call_args.args[0], "_access/access.json")

    def test_missing_too_big_and_no_client(self):
        self.bucket.get_blob.return_value.size = 10 ** 7
        with self.assertRaises(AccessListError):
            store.read_file()
        self.bucket.get_blob.return_value = None
        self.assertIsNone(store.read_file())
        self.get_bucket.return_value = None
        with self.assertRaises(store.ReadError):
            store.read_file()


if __name__ == "__main__":
    unittest.main()
