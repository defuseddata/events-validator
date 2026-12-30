"""Review findings, fourth round: a session waiting for another session's download of the IAP keys
waits long enough for it, and also waits when its cached key is too old to use. In GitHub mode
nothing is saved into a workspace that was deleted while a session had it open."""

import os
import sys
import unittest
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

from test_review_fixes_3 import Slow, Threaded, WAIT
from helpers import github, identity, workspace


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


class GitHubDeletedWorkspaceTests(unittest.TestCase):
    LISTED = {"workspaces": [{"id": "demo-a", "name": "Demo A"}]}

    def setUp(self):
        self.session = {}
        for target, attr, value in (
            (workspace.st, "session_state", self.session),
            (github, "is_configured", lambda: True),
            (github, "GITHUB_TOKEN", "t"),
            (github.authz, "write_refusal", lambda *a, **k: None),
        ):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.read = patch.object(github, "read_workspaces_file", return_value=self.LISTED).start()
        self.addCleanup(patch.stopall)
        self.put = patch.object(github.requests, "put").start()

    def use(self, ws):
        self.session[workspace._SESSION_KEY] = ws

    def test_a_deleted_workspace_gets_nothing(self):
        self.use("demo-b")
        for write in (lambda: github.write_schema("purchase", {}, "demo-b/x"),
                      lambda: github.write_repo_json({}, "demo-b/x")):
            self.assertEqual(write(), (False, workspace.WORKSPACE_DELETED_MESSAGE))
        self.put.assert_not_called()
        self.read.assert_called_with(github.DEFAULT_BRANCH)  # the production list, not the branch

    def test_listed_and_default_workspaces_pass(self):
        self.use("demo-a")
        self.assertIsNone(github.deleted_workspace_refusal())
        self.read.reset_mock()
        self.use(workspace.DEFAULT_WORKSPACE)
        self.assertIsNone(github.deleted_workspace_refusal())
        self.read.assert_not_called()  # default always exists: no request

    def test_an_unreadable_list_refuses(self):
        self.use("demo-a")
        self.read.side_effect = github.GitHubListError("Could not read workspaces.json: 503")
        with patch("builtins.print"):
            refusal = github.deleted_workspace_refusal()
        self.assertEqual(refusal, workspace.WORKSPACE_CHECK_FAILED_MESSAGE)  # no API URL on the page
        with patch("builtins.print"):
            self.assertEqual(github.write_schema("purchase", {}, "demo-a/x")[0], False)
        self.put.assert_not_called()


if __name__ == "__main__":
    unittest.main()
