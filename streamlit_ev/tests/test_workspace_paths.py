import os
import sys
import unittest
from unittest.mock import MagicMock, patch

import streamlit as st

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import github, gcp, workspace


def ok(payload):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = payload
    return r


class AttrDict(dict):
    """Stand-in for st.session_state, which supports both item and attribute access."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)

    def __setattr__(self, key, value):
        self[key] = value

    def __delattr__(self, key):
        del self[key]


def blob(name):
    b = MagicMock()
    b.name = name
    return b


class WorkspaceNameTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ("default", "demo-b", "app_1", "a", "0x"):
            self.assertEqual(workspace.validate_workspace(name), name)

    def test_invalid_names(self):
        for name in ("", "Demo", "-a", "a/b", "../x", "a b", "x" * 64, "a.b"):
            with self.assertRaises(ValueError, msg=name):
                workspace.validate_workspace(name)

    def test_default_is_not_a_folder(self):
        self.assertEqual(workspace.folder("default"), "")
        self.assertEqual(workspace.join_path("schemas", "a.json", "default"), "schemas/a.json")
        self.assertEqual(workspace.join_path("schemas", "a.json", "demo-b"), "schemas/demo-b/a.json")
        self.assertEqual(workspace.join_path("", "a.json", "demo-b"), "demo-b/a.json")


class SessionContextTests(unittest.TestCase):
    def test_default_when_unset(self):
        with patch.object(st, "session_state", {}):
            self.assertEqual(workspace.get_current_workspace(), "default")

    def test_switch_clears_workspace_bound_state(self):
        state = {"explorer_cache": {"schemas": {"x": 1}}, "repo": {"p": 1}}
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
            self.assertEqual(state["workspace"], "demo-b")
            self.assertEqual(
                state["explorer_cache"],
                {"schemas": {}, "health": {}, "last_sync": None, "workspace": "demo-b"},
            )
            self.assertNotIn("repo", state)

    def test_same_workspace_keeps_state(self):
        state = {"workspace": "demo-b", "repo": {"p": 1}}
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
            self.assertIn("repo", state)

    def test_invalid_workspace_rejected(self):
        with patch.object(st, "session_state", {}):
            with self.assertRaises(ValueError):
                workspace.set_current_workspace("../x")


class GithubPathTests(unittest.TestCase):
    def setUp(self):
        github._schema_list_cache.clear()
        self.addCleanup(github._schema_list_cache.clear)
        p = patch.object(github, "is_configured", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(github, "_get_headers", return_value={})
        p.start()
        self.addCleanup(p.stop)
        # The deleted-workspace check has its own tests (test_workspace_deleted).
        p = patch.object(github, "deleted_workspace_refusal", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def _url(self, mock_get):
        return mock_get.call_args.args[0]

    def test_default_paths_are_unchanged(self):
        with patch.object(st, "session_state", {}):
            self.assertEqual(github._repo_path(), "schemas")
            self.assertEqual(github._repo_path("a.json"), "schemas/a.json")
            self.assertEqual(github._repo_path("repo.json"), "schemas/repo.json")

    def test_workspace_paths(self):
        with patch.object(st, "session_state", {"workspace": "demo-b"}):
            self.assertEqual(github._repo_path(), "schemas/demo-b")
            self.assertEqual(github._repo_path("a.json"), "schemas/demo-b/a.json")
            self.assertEqual(github._repo_path("repo.json"), "schemas/demo-b/repo.json")

    def test_list_uses_workspace_folder(self):
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(github.requests, "get", return_value=ok([])) as get:
            github.list_schemas("main")
            self.assertTrue(self._url(get).endswith("/contents/schemas/demo-b"))

    def test_read_uses_workspace_folder(self):
        content = {"content": "e30="}  # "{}"
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(github.requests, "get", return_value=ok(content)) as get:
            github.read_schema("purchase", "main")
            self.assertTrue(self._url(get).endswith("/contents/schemas/demo-b/purchase.json"))

    def test_parallel_read_resolves_workspace_in_caller_thread(self):
        content = {"content": "e30="}
        # A dict has no script-run context, but threads must not need it anyway.
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(github.requests, "get", return_value=ok(content)) as get:
            github.read_schemas_parallel(["a.json", "b.json"], "main")
            urls = sorted(c.args[0] for c in get.call_args_list)
            self.assertTrue(all("/schemas/demo-b/" in u for u in urls))

    def test_cache_is_not_shared_between_workspaces(self):
        listing = [{"name": "a.json", "type": "file"}]
        with patch.object(github.requests, "get", return_value=ok(listing)) as get:
            with patch.object(st, "session_state", {"workspace": "demo-b"}):
                github.list_schemas("main", max_age=60)
            with patch.object(st, "session_state", {}):
                github.list_schemas("main", max_age=60)  # default must not reuse demo-b's listing
            self.assertEqual(get.call_count, 2)
            with patch.object(st, "session_state", {"workspace": "demo-b"}):
                github.list_schemas("main", max_age=60)  # same workspace and branch: cached
            self.assertEqual(get.call_count, 2)

    def test_write_uses_workspace_folder(self):
        put = ok({})
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(github, "GITHUB_TOKEN", "t"), \
             patch.object(github, "get_file_sha", return_value=None) as sha, \
             patch.object(github.requests, "put", return_value=put) as req_put:
            github.write_schema("purchase", {}, "feat")
            sha.assert_called_with("schemas/demo-b/purchase.json", "feat")
            self.assertTrue(req_put.call_args.args[0].endswith("/contents/schemas/demo-b/purchase.json"))

    def test_write_repo_json_uses_workspace_folder(self):
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(github, "GITHUB_TOKEN", "t"), \
             patch.object(github, "get_file_sha", return_value=None) as sha, \
             patch.object(github.requests, "put", return_value=ok({})):
            github.write_repo_json({}, "feat")
            sha.assert_called_with("schemas/demo-b/repo.json", "feat")


class GcsPathTests(unittest.TestCase):
    def _bucket(self, names):
        bucket = MagicMock()

        def list_blobs(prefix=None, delimiter=None):
            found = [n for n in names if prefix is None or n.startswith(prefix)]
            if delimiter:  # like GCS: only objects directly under the prefix
                found = [n for n in found if delimiter not in n[len(prefix or ""):]]
            return [blob(n) for n in found]

        bucket.list_blobs.side_effect = list_blobs
        return bucket

    NAMES = ["a.json", "repo.json", "demo-b/b.json", "demo-b/repo.json", "demo-b/sub/x.json", "readme.txt"]

    def test_default_lists_only_root_objects(self):
        with patch.object(st, "session_state", {}), \
             patch.object(gcp, "get_bucket", return_value=self._bucket(self.NAMES)):
            self.assertEqual(sorted(gcp.listAllSchemas()), ["a.json", "repo.json"])

    def test_workspace_lists_its_folder_without_prefix(self):
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(gcp, "get_bucket", return_value=self._bucket(self.NAMES)):
            self.assertEqual(sorted(gcp.listAllSchemas()), ["b.json", "repo.json"])

    def test_workspace_listing_does_not_page_through_nested_objects(self):
        bucket = MagicMock()
        bucket.list_blobs.return_value = []
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(gcp, "get_bucket", return_value=bucket):
            gcp.listAllSchemas()
        bucket.list_blobs.assert_called_once_with(prefix="demo-b/", delimiter="/")

    def test_blob_names(self):
        with patch.object(st, "session_state", {}):
            self.assertEqual(gcp._blob_name("a.json"), "a.json")
        with patch.object(st, "session_state", {"workspace": "demo-b"}):
            self.assertEqual(gcp._blob_name("a.json"), "demo-b/a.json")
            self.assertEqual(gcp._blob_name("a.json", folder=""), "a.json")

    def test_upload_and_read_use_workspace_blob(self):
        bucket = MagicMock()
        bucket.blob.return_value.download_as_string.return_value = b"{}"
        with patch.object(st, "session_state", AttrDict(workspace="demo-b")), \
             patch.object(gcp, "get_bucket", return_value=bucket), \
             patch.object(gcp, "listWorkspaceFolders", return_value=["demo-b"]):
            gcp.uploadJson({}, "a.json", silent=True)
            bucket.blob.assert_called_with("demo-b/a.json")
            gcp.readSchemaToJson("a.json")
            bucket.blob.assert_called_with("demo-b/a.json")

    def test_parallel_read_resolves_folder_in_caller_thread(self):
        bucket = MagicMock()
        bucket.blob.return_value.download_as_string.return_value = b"{}"
        with patch.object(st, "session_state", {"workspace": "demo-b"}), \
             patch.object(gcp, "get_bucket", return_value=bucket):
            gcp.read_schemas_parallel(["a.json", "b.json"])
        names = sorted(c.args[0] for c in bucket.blob.call_args_list)
        self.assertEqual(names, ["demo-b/a.json", "demo-b/b.json"])


if __name__ == "__main__":
    unittest.main()
