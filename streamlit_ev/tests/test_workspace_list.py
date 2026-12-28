import base64
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import github, gcp, storage, workspace

DEFAULT_ONLY = [{"id": "default", "name": "default"}]


def resp(status, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    if status >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(f"{status}")
    return r


def file_resp(obj_or_text):
    text = obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text)
    return resp(200, {"content": base64.b64encode(text.encode()).decode()})


class ParseWorkspacesTests(unittest.TestCase):
    def test_missing_file_means_only_default(self):
        self.assertEqual(workspace.parse_workspaces(None), DEFAULT_ONLY)

    def test_default_first_then_listed_in_order_with_labels(self):
        data = {"workspaces": [{"id": "demo-b", "name": "Demo B"}, {"id": "demo-a"}]}
        self.assertEqual(workspace.parse_workspaces(data), DEFAULT_ONLY + [
            {"id": "demo-b", "name": "Demo B"},
            {"id": "demo-a", "name": "demo-a"},  # label falls back to the id
        ])

    def test_bad_entries_are_skipped_not_fatal(self):
        data = {"workspaces": [
            {"id": "ok-one"},
            {"id": "Bad Name"}, {"id": "../x"}, {"id": "foo\n"}, {"id": ""}, {"id": 5}, {},
            "demo-b", None,
            {"id": "default"},          # default is implicit
            {"id": "ok-one"},           # duplicate
            {"id": "ok-two", "name": "  "},
        ]}
        self.assertEqual(
            [w["id"] for w in workspace.parse_workspaces(data)], ["default", "ok-one", "ok-two"]
        )
        self.assertEqual(workspace.parse_workspaces(data)[-1]["name"], "ok-two")

    def test_long_labels_are_cut(self):
        data = {"workspaces": [{"id": "demo-b", "name": "x" * 500}]}
        self.assertEqual(len(workspace.parse_workspaces(data)[1]["name"]), workspace.MAX_LABEL_LENGTH)

    def test_a_file_with_the_wrong_shape_is_an_error_not_only_default(self):
        for data in ([], [{"id": "demo-a"}], "x", {"workspaces": "x"}, {"other": 1}, {"workspaces": None}):
            with self.assertRaises(workspace.WorkspaceListError, msg=repr(data)):
                workspace.parse_workspaces(data)

    def test_an_empty_list_in_the_right_shape_is_only_default(self):
        self.assertEqual(workspace.parse_workspaces({"workspaces": []}), DEFAULT_ONLY)


class ReadWorkspacesFileTests(unittest.TestCase):
    def setUp(self):
        for target, value in (("is_configured", True),):
            p = patch.object(github, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(github, "_get_headers", return_value={})
        p.start()
        self.addCleanup(p.stop)

    def test_reads_from_the_repo_root_not_from_schemas(self):
        with patch.object(github.requests, "get", return_value=file_resp({"workspaces": []})) as get:
            self.assertEqual(github.read_workspaces_file("main"), {"workspaces": []})
        self.assertTrue(get.call_args.args[0].endswith("/contents/workspaces.json"))
        self.assertEqual(get.call_args.kwargs["params"], {"ref": "main"})

    def test_missing_file_is_none(self):
        with patch.object(github.requests, "get", return_value=resp(404)), \
             patch.object(github, "_branch_is_accessible", return_value=True):
            self.assertIsNone(github.read_workspaces_file("main"))

    def test_404_with_an_inaccessible_branch_is_an_error_not_a_missing_file(self):
        with patch.object(github.requests, "get", return_value=resp(404)), \
             patch.object(github, "_branch_is_accessible", return_value=False):
            with self.assertRaises(github.GitHubListError):
                github.read_workspaces_file("main")

    def test_server_error_is_an_error(self):
        with patch.object(github.requests, "get", return_value=resp(500)):
            with self.assertRaises(github.GitHubListError):
                github.read_workspaces_file("main")

    def test_network_error_is_an_error(self):
        with patch.object(github.requests, "get", side_effect=requests.exceptions.ConnectionError("down")):
            with self.assertRaises(github.GitHubListError):
                github.read_workspaces_file("main")

    def test_payload_that_is_not_a_file_is_an_error(self):
        # `workspaces.json` being a directory makes the contents API return a list.
        for payload in ([{"name": "x"}], {"content": "!!not base64!!"}, {"no_content": 1}):
            with patch.object(github.requests, "get", return_value=resp(200, payload)):
                with self.assertRaises(github.GitHubListError, msg=repr(payload)):
                    github.read_workspaces_file("main")

    def test_invalid_json_is_an_error(self):
        with patch.object(github.requests, "get", return_value=file_resp("{not json")):
            with self.assertRaises(github.GitHubListError):
                github.read_workspaces_file("main")


class ListWorkspacesTests(unittest.TestCase):
    def test_github_mode_without_a_file_is_default_only(self):
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(github, "read_workspaces_file", return_value=None) as read:
            self.assertEqual(storage.list_workspaces(), DEFAULT_ONLY)
        read.assert_called_once_with(github.DEFAULT_BRANCH)  # always the production branch

    def test_github_mode_with_a_file(self):
        data = {"workspaces": [{"id": "demo-b", "name": "Demo B"}]}
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(github, "read_workspaces_file", return_value=data):
            self.assertEqual(
                [w["id"] for w in storage.list_workspaces()], ["default", "demo-b"]
            )

    def test_github_mode_read_failure_is_not_hidden(self):
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(github, "read_workspaces_file", side_effect=github.GitHubListError("x")):
            with self.assertRaises(github.GitHubListError):
                storage.list_workspaces()

    def test_gcs_mode_discovers_folders(self):
        with patch.object(storage, "GITHUB_CONFIGURED", False), \
             patch.object(gcp, "listWorkspaceFolders", return_value=["demo-a", "demo-b", "Not Valid", "default"]):
            self.assertEqual(
                [w["id"] for w in storage.list_workspaces()], ["default", "demo-a", "demo-b"]
            )

    def test_gcs_mode_listing_failure_is_not_hidden(self):
        with patch.object(storage, "GITHUB_CONFIGURED", False), \
             patch.object(gcp, "listWorkspaceFolders", side_effect=RuntimeError("no creds")):
            with self.assertRaises(workspace.WorkspaceListError):
                storage.list_workspaces()

    def test_github_list_error_is_a_workspace_list_error(self):
        self.assertTrue(issubclass(github.GitHubListError, workspace.WorkspaceListError))

    def test_gcs_mode_empty_bucket_is_default_only(self):
        with patch.object(storage, "GITHUB_CONFIGURED", False), \
             patch.object(gcp, "listWorkspaceFolders", return_value=[]):
            self.assertEqual(storage.list_workspaces(), DEFAULT_ONLY)


class ListWorkspaceFoldersTests(unittest.TestCase):
    def test_returns_top_level_prefixes_without_slash(self):
        listing = MagicMock()
        listing.__iter__.return_value = iter([])
        listing.prefixes = {"demo-b/", "demo-a/"}
        bucket = MagicMock()
        bucket.list_blobs.return_value = listing
        with patch.object(gcp, "get_bucket", return_value=bucket):
            self.assertEqual(gcp.listWorkspaceFolders(), ["demo-a", "demo-b"])
        bucket.list_blobs.assert_called_once_with(delimiter="/")

    def test_failure_raises_instead_of_looking_like_no_workspaces(self):
        bucket = MagicMock()
        bucket.list_blobs.side_effect = RuntimeError("boom")
        with patch.object(gcp, "get_bucket", return_value=bucket):
            with self.assertRaises(RuntimeError):
                gcp.listWorkspaceFolders()

    def test_no_bucket_raises(self):
        with patch.object(gcp, "get_bucket", return_value=None):
            with self.assertRaises(RuntimeError):
                gcp.listWorkspaceFolders()


if __name__ == "__main__":
    unittest.main()
