import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

from helpers import github, storage
from helpers.event_names import event_name_problem, unwritable_schema_file

from test_builder_schema_list import make_get


class TestEventNameRule(unittest.TestCase):
    def test_ordinary_names_are_fine(self):
        for name in ["purchase", "add_to_cart", "123", "Level Up", "a" * 200, "zakup-ąę"]:
            self.assertIsNone(event_name_problem(name), name)

    def test_names_the_validator_would_refuse(self):
        for name in ["", "a" * 201, "team-a/purchase", "a\\b", ".hidden", "tab\there", "line\nbreak", "nul\x00"]:
            self.assertIsNotNone(event_name_problem(name), repr(name))

    def test_spaces_at_the_ends_are_refused(self):
        for name in [" purchase", "purchase ", "purchase  "]:
            self.assertIsNotNone(event_name_problem(name), repr(name))

    def test_the_registry_name_is_reserved(self):
        self.assertIn("parameter registry", event_name_problem("repo"))
        with patch.dict(os.environ, {"REPO_JSON_FILE": "params.json"}):
            self.assertIsNotNone(event_name_problem("params"))
            self.assertIsNotNone(event_name_problem("repo"))

    def test_storage_guard_is_narrow(self):
        for name in ["repo.json", "repo", "team-a/x.json", "a\\b.json", ""]:
            self.assertIsNotNone(unwritable_schema_file(name), name)
        # Existing odd names can still be updated (e.g. by Sync).
        for name in ["purchase.json", "purchase .json", ".old.json"]:
            self.assertIsNone(unwritable_schema_file(name), name)


class TestStorageRefusesReservedNames(unittest.TestCase):
    def test_writing_many_schemas_in_github_mode_is_guarded_too(self):
        puts = MagicMock()
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(github, "SCHEMA_REPO_OWNER", "o"), patch.object(github, "SCHEMA_REPO_NAME", "r"), \
             patch.object(github, "GITHUB_TOKEN", "t"), patch.object(github, "DEFAULT_BRANCH", "main"), \
             patch.object(github, "get_file_sha", return_value=None), \
             patch.object(github.requests, "put", puts):
            count, errors = storage.write_multiple_schemas(
                {"repo.json": {"x": 1}, "team-a/x.json": {"x": 1}}, branch="feature")
        self.assertEqual(count, 0)
        self.assertEqual(len(errors), 2)
        puts.assert_not_called()

    def test_write_schema_never_reaches_github_or_gcs(self):
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(github, "write_schema") as gh_write:
            ok, msg = storage.write_schema("repo.json", {"x": 1}, branch="feature")
        self.assertFalse(ok)
        self.assertIn("parameter registry", msg)
        gh_write.assert_not_called()
        with patch.object(storage, "GITHUB_CONFIGURED", False), \
             patch("helpers.gcp.uploadJson") as upload:
            ok, _ = storage.write_schema("team-a/x.json", {"x": 1})
        self.assertFalse(ok)
        upload.assert_not_called()


def builder_script(event_name, loaded=None):
    loaded_line = f"st.session_state.setdefault('loaded_schema_name', {loaded!r})" if loaded is not None else ""
    return f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
st.session_state.setdefault("schema_branch", "test")
st.session_state.setdefault("event_name", {event_name!r})
{loaded_line}
import builder
builder.render_builder()
"""


class TestBuilderRefusesBadNames(unittest.TestCase):
    def setUp(self):
        github.invalidate_schema_list_cache()
        self.listing = []
        self.puts = MagicMock(return_value=MagicMock(status_code=201, raise_for_status=MagicMock()))
        for p in (
            patch.object(storage, "GITHUB_CONFIGURED", True),
            patch.object(github, "SCHEMA_REPO_OWNER", "o"),
            patch.object(github, "SCHEMA_REPO_NAME", "r"),
            patch.object(github, "DEFAULT_BRANCH", "main"),
            patch.object(github, "GITHUB_TOKEN", "t"),
            patch.object(github, "get_file_sha", return_value=None),
            patch.object(github.requests, "put", self.puts),
            patch.object(github.requests, "get", make_get(200, 200, [], self.listing)),
            patch.dict(os.environ, {"ALLOW_SAVE_TO_DEFAULT_BRANCH": ""}),
        ):
            p.start()
            self.addCleanup(p.stop)

    def run_builder(self, event_name, loaded=None):
        return AppTest.from_string(builder_script(event_name, loaded), default_timeout=30).run()

    def test_an_existing_schema_with_an_old_odd_name_can_still_be_edited(self):
        self.listing.append("purchase .json")
        at = self.run_builder("purchase ", loaded="purchase ")
        self.assertEqual([e.value for e in at.error], [])
        self.assertFalse(at.button(key="send_gcp_btn").disabled)
        at.button(key="send_gcp_btn").click().run()
        self.assertEqual(self.puts.call_count, 1)
        self.assertTrue(self.puts.call_args[0][0].endswith("/contents/schemas/purchase .json"))

    def test_a_loaded_schema_named_repo_is_still_refused(self):
        at = self.run_builder("repo", loaded="repo")
        self.assertTrue(at.button(key="send_gcp_btn").disabled)

    def test_a_numeric_name_from_a_loaded_schema_does_not_crash(self):
        at = self.run_builder(123, loaded=123)
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual(at.session_state.event_name, "123")

    def test_repo_is_refused_and_save_is_disabled(self):
        at = self.run_builder("repo")
        self.assertTrue(any("parameter registry" in e.value for e in at.error))
        self.assertTrue(at.button(key="send_gcp_btn").disabled)
        self.assertFalse(self.puts.called)

    def test_slash_is_refused(self):
        at = self.run_builder("team-a/purchase")
        self.assertTrue(at.button(key="send_gcp_btn").disabled)

    def test_a_typed_name_loses_its_trailing_spaces(self):
        at = self.run_builder("")
        at.text_input(key="event_name_input").set_value("  purchase  ").run()
        self.assertEqual(at.session_state.event_name, "purchase")
        self.assertEqual(at.text_input(key="event_name_input").value, "purchase")
        self.assertFalse(at.button(key="send_gcp_btn").disabled)

    def test_a_name_with_a_tab_inside_is_still_refused(self):
        at = self.run_builder("")
        at.text_input(key="event_name_input").set_value("pur\tchase").run()
        self.assertTrue(any("control character" in e.value for e in at.error))
        self.assertTrue(at.button(key="send_gcp_btn").disabled)

    def test_an_ordinary_name_can_be_saved(self):
        at = self.run_builder("purchase")
        self.assertFalse(at.button(key="send_gcp_btn").disabled)
        at.button(key="send_gcp_btn").click().run()
        self.assertEqual(self.puts.call_count, 1)
        self.assertTrue(self.puts.call_args[0][0].endswith("/contents/schemas/purchase.json"))


class TestAppFilesAreNotSchemas(unittest.TestCase):
    """With SCHEMA_REPO_PATH="" access.json and workspaces.json sit among default's schemas."""

    def test_the_names_are_reserved_only_where_they_are_the_app_files(self):
        from helpers import storage, workspace
        cases = (  # github mode, SCHEMA_REPO_PATH, workspace -> reserved?
            (True, "", "default", True),
            (True, "schemas", "default", False),
            (True, "", "demo-a", False),
            (False, "", "default", False))  # GCS: the access list lives under _access/
        for github_mode, path, ws, reserved in cases:
            with patch.object(storage, "is_github_mode", return_value=github_mode), \
                 patch.object(github, "SCHEMA_REPO_PATH", path), \
                 patch.object(workspace, "get_current_workspace", return_value=ws):
                for name in ["access", "workspaces"]:
                    got = (event_name_problem(name) is not None, unwritable_schema_file(name + ".json") is not None)
                    self.assertEqual(got, (reserved, reserved), (github_mode, path, ws, name))

    def test_the_default_listing_of_a_root_layout_leaves_them_out(self):
        names = ["access.json", "purchase.json", "repo.json", "workspaces.json"]
        response = MagicMock(status_code=200)
        response.json.return_value = [{"name": n, "type": "file"} for n in names]
        with patch.object(github, "is_configured", return_value=True), \
             patch.object(github, "_get_headers", return_value={}), \
             patch.object(github.requests, "get", return_value=response):
            for path, workspace, expected in (
                    ("", "default", ["purchase.json"]),
                    # Elsewhere a file of that name is an old schema: it stays visible.
                    ("schemas", "default", ["access.json", "purchase.json", "workspaces.json"]),
                    ("", "demo-a", ["access.json", "purchase.json", "workspaces.json"])):
                github.invalidate_schema_list_cache()
                with patch.object(github, "SCHEMA_REPO_PATH", path):
                    self.assertEqual(github.list_schemas("main", workspace=workspace), expected, (path, workspace))
        github.invalidate_schema_list_cache()


if __name__ == "__main__":
    unittest.main()
