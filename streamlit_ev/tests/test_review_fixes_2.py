"""Second round of review fixes: saves into a deleted workspace, the access cache after a change."""

import base64
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

from helpers import access_admin, access_store, gcp, storage, workspace_admin

ACCESS = json.dumps({"version": 1, "admins": ["alice@example.com"],
                     "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()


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
