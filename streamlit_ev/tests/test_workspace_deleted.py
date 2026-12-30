"""Nothing is saved into a workspace that was deleted while a session had it open: GCS mode (the
folders are the list of workspaces) and GitHub mode (the production workspaces.json).
From the review rounds of 2026-12-29 and 2026-12-30."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

from helpers import gcp, github, storage, workspace


class Base(unittest.TestCase):
    def patch(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock


class DeletedWorkspaceTests(Base):
    """GCS mode: the folders are the list of workspaces, so a late save must not bring one back."""

    def setUp(self):
        env = patch.dict(os.environ, {"ACCESS_CONTROL": "off"})
        env.start()
        self.addCleanup(env.stop)
        self.bucket = MagicMock()
        self.blob = self.bucket.blob.return_value
        self.folders = self.patch(gcp, "listWorkspaceFolders", return_value=["demo-b"])
        self.patch(gcp, "get_bucket", return_value=self.bucket)
        self.patch(gcp, "workspace_folder", return_value="demo-a")
        self.patch(storage, "GITHUB_CONFIGURED", False)
        self.error = self.patch(gcp.st, "error")
        self.success = self.patch(gcp.st, "success")

    def assert_nothing_written(self):
        self.blob.upload_from_string.assert_not_called()
        self.success.assert_not_called()

    def test_schema_save_is_refused(self):
        self.assertEqual(storage.write_schema("purchase.json", {}),
                         (False, "This workspace was deleted. Nothing was saved."))
        self.assertEqual(storage.write_multiple_schemas({"a.json": {}})[0], 0)
        self.assert_nothing_written()

    def test_repo_save_is_refused(self):
        self.assertEqual(storage.write_repo({}), (False, "This workspace was deleted. Nothing was saved."))
        self.assertFalse(gcp.writeRepoToJson({}))
        self.error.assert_called_with("This workspace was deleted. Nothing was saved.")
        self.assert_nothing_written()

    def test_failed_listing_refuses(self):
        self.folders.side_effect = RuntimeError("down")
        ok, message = storage.write_schema("purchase.json", {})
        self.assertFalse(ok)
        self.assertIn("Nothing was saved", message)
        self.assert_nothing_written()

    def test_existing_and_default_workspaces_are_written(self):
        self.folders.return_value = ["demo-a"]
        self.assertTrue(storage.write_schema("purchase.json", {})[0])
        self.folders.side_effect = RuntimeError("default needs no listing")
        self.patch(gcp, "workspace_folder", return_value="")
        self.assertTrue(storage.write_schema("purchase.json", {})[0])
        self.assertEqual(self.blob.upload_from_string.call_count, 2)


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
