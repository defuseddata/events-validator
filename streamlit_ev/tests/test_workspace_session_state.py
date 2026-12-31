"""Session state around a workspace switch: the Builder draft and its widgets are dropped, caches are
stamped with the workspace, the repo of the Explorer is reloaded only when needed, workspace names
are validated, and reads are scoped to the workspace folder. From the workspace review rounds
(2026-12-09 to 2026-12-11)."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

import streamlit as st
from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

from helpers import github, gcp, workspace


class AttrDict(dict):
    """Stand-in for st.session_state (item and attribute access)."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)

    def __setattr__(self, key, value):
        self[key] = value

    def __delattr__(self, key):
        del self[key]


def ok(payload):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = payload
    return r


class BuilderStateOnSwitchTests(unittest.TestCase):
    def _state(self):
        return AttrDict(
            workspace="default",
            event_name="purchase", loaded_schema_name="purchase", schema={"x": 1},
            schema_version=3, event_name_conflict=False,
            adv_expanded_f1=True, array_expanded_f2=False, arr_nested_reset_epoch_f3_n1=2,
            page="builder", expanded_schema_builder=False, schema_branch="feat",
        )

    def test_switch_discards_the_edited_schema(self):
        state = self._state()
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
        self.assertEqual((state["event_name"], state["schema"], state["schema_version"]), ("", {}, 0))
        for key in ("loaded_schema_name", "event_name_conflict", "adv_expanded_f1", "array_expanded_f2",
                    "arr_nested_reset_epoch_f3_n1"):
            self.assertNotIn(key, state, key)

    def test_switch_keeps_unrelated_state(self):
        state = self._state()
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
        self.assertEqual(state["page"], "builder")
        self.assertEqual(state["schema_branch"], "feat")
        self.assertFalse(state["expanded_schema_builder"])

    def test_selecting_the_same_workspace_keeps_the_draft(self):
        state = self._state()
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("default")
        self.assertEqual(state["event_name"], "purchase")

    def test_switch_clears_builder_widget_values_and_save_messages(self):
        state = AttrDict(
            workspace="default", event_name_input="purchase", schema_version_input=4,
            upload_status=True, upload_error="x", toast_message="saved",
        )
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
        for key in ("event_name_input", "schema_version_input", "upload_error"):
            self.assertNotIn(key, state, key)
        # app.py initialises upload_status to None, so it is reset, not deleted ...
        self.assertIn("upload_status", state)
        self.assertIsNone(state["upload_status"])
        # ... and a pending message of another page is not ours to drop.
        self.assertEqual(state["toast_message"], "saved")

    def test_stored_empty_workspace_is_default_so_selecting_default_keeps_the_draft(self):
        for stored in ("", None):
            state = AttrDict(workspace=stored, event_name="purchase", schema={"x": 1})
            with patch.object(st, "session_state", state):
                workspace.set_current_workspace("default")
            self.assertEqual(state["event_name"], "purchase", repr(stored))


class WorkspaceNameTests(unittest.TestCase):
    """Workspace names: no trailing newline, and the pattern cannot be misused with `match`."""

    def test_trailing_newline_is_not_a_valid_workspace(self):
        for name in ("foo\n", "foo\r\n", "\nfoo"):
            with self.assertRaises(ValueError, msg=repr(name)):
                workspace.validate_workspace(name)

    def test_pattern_has_no_anchors_so_match_cannot_be_misused(self):
        self.assertIsNone(workspace.WORKSPACE_PATTERN.fullmatch("foo\n"))
        self.assertEqual(workspace.WORKSPACE_PATTERN.pattern.count("$"), 0)


class EmptyWorkspaceTests(unittest.TestCase):
    def test_none_means_current_but_empty_is_an_error(self):
        with patch.object(st, "session_state", {"workspace": "demo-b"}):
            self.assertEqual(workspace.folder(None), "demo-b")
            self.assertEqual(workspace.folder(), "demo-b")
            with self.assertRaises(ValueError):
                workspace.folder("")

    def test_github_list_rejects_empty_workspace(self):
        with patch.object(github, "is_configured", return_value=True), \
             patch.object(github.requests, "get") as get:
            with self.assertRaises(ValueError):
                github.list_schemas("main", workspace="")
            get.assert_not_called()

    def test_github_read_rejects_empty_workspace(self):
        with patch.object(github, "is_configured", return_value=True), \
             patch.object(github.requests, "get") as get:
            with self.assertRaises(ValueError):
                github.read_schema("a.json", "main", workspace="")
            get.assert_not_called()


class RepoJsonReadTests(unittest.TestCase):
    def _bucket(self):
        blob = MagicMock()
        blob.exists.return_value = False
        bucket = MagicMock()
        bucket.blob.return_value = blob
        return bucket, blob

    def test_reading_a_missing_workspace_repo_does_not_write(self):
        bucket, blob = self._bucket()
        with patch.object(st, "session_state", AttrDict(workspace="typo-ws")), \
             patch.object(gcp, "get_bucket", return_value=bucket):
            self.assertEqual(gcp.readRepoFromJson(), {})
        blob.upload_from_string.assert_not_called()

    def test_default_still_creates_its_missing_repo_file(self):
        bucket, blob = self._bucket()
        with patch.object(st, "session_state", AttrDict()), \
             patch.object(gcp, "get_bucket", return_value=bucket), \
             patch.object(st, "info"):
            self.assertEqual(gcp.readRepoFromJson(), {})
        blob.upload_from_string.assert_called_once()


class DefaultWorkspaceListingTests(unittest.TestCase):
    """The default workspace is the bucket root: list only root objects."""

    def test_default_list_uses_a_root_only_listing(self):
        bucket = MagicMock()
        bucket.list_blobs.return_value = []
        with patch.object(st, "session_state", AttrDict()), \
             patch.object(gcp, "get_bucket", return_value=bucket):
            gcp.listAllSchemas()
        bucket.list_blobs.assert_called_once_with(delimiter="/")


class CommitHistoryTests(unittest.TestCase):
    def _params(self, state, **kwargs):
        with patch.object(st, "session_state", state), \
             patch.object(github, "is_configured", return_value=True), \
             patch.object(github, "_get_headers", return_value={}), \
             patch.object(github.requests, "get", return_value=ok([])) as get:
            github.get_commit_history(branch="main", **kwargs)
        return get.call_args.kwargs["params"]

    def test_history_is_scoped_to_the_workspace_folder(self):
        self.assertEqual(self._params({"workspace": "demo-b"})["path"], "schemas/demo-b")
        self.assertEqual(self._params({})["path"], "schemas")

    def test_explicit_file_path_wins(self):
        params = self._params({"workspace": "demo-b"}, file_path="schemas/demo-b/a.json")
        self.assertEqual(params["path"], "schemas/demo-b/a.json")

    def test_empty_schema_repo_path_does_not_send_an_empty_path_filter(self):
        with patch.object(st, "session_state", {}), \
             patch.object(github, "SCHEMA_REPO_PATH", ""), \
             patch.object(github, "is_configured", return_value=True), \
             patch.object(github, "_get_headers", return_value={}), \
             patch.object(github.requests, "get", return_value=ok([])) as get:
            github.get_commit_history(branch="main")
        self.assertNotIn("path", get.call_args.kwargs["params"])


REPO_SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
import explorer
from helpers.workspace import get_current_workspace

explorer.is_github_mode = lambda: True
explorer.get_current_branch = lambda: "main"
explorer.render_branch_selector = lambda **k: None
explorer.render_commit_history = lambda **k: None
explorer.list_schemas = lambda: []
explorer.read_schemas_parallel = lambda files: {{}}
explorer.read_repo = lambda: {{"owner": get_current_workspace()}}
explorer.render_explorer()
"""


class ExplorerRepoReloadTests(unittest.TestCase):
    def test_repo_is_reloaded_when_workspace_changes_without_the_setter(self):
        at = AppTest.from_string(REPO_SCRIPT, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual(at.session_state["repo"], {"owner": "default"})

        at.session_state["workspace"] = "demo-b"
        at.run()
        self.assertEqual(at.session_state["repo"], {"owner": "demo-b"})


COUNTING_SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
import explorer

st.session_state.setdefault("repo_reads", 0)
def read_repo():
    st.session_state.repo_reads += 1
    return {{"fresh": True}}

explorer.is_github_mode = lambda: True
explorer.get_current_branch = lambda: "main"
explorer.render_branch_selector = lambda **k: None
explorer.render_commit_history = lambda **k: None
explorer.list_schemas = lambda: []
explorer.read_schemas_parallel = lambda files: {{}}
explorer.read_repo = read_repo
explorer.render_explorer()
"""


class RepoSetByOtherPagesTests(unittest.TestCase):
    def test_repo_from_the_builder_page_is_not_refetched_in_a_workspace(self):
        # Builder / Repo pages set `repo` themselves (cleaned or fresh), without any stamp,
        # before the Explorer was ever opened in this workspace.
        at = AppTest.from_string(COUNTING_SCRIPT, default_timeout=30)
        at.session_state["workspace"] = "demo-b"
        at.session_state["repo"] = {"from_builder": True}
        at.run()
        self.assertEqual(at.session_state["repo"], {"from_builder": True})
        self.assertEqual(at.session_state["repo_reads"], 0)

    def test_unsaved_repo_edits_survive_opening_the_explorer_after_a_switch(self):
        at = AppTest.from_string(COUNTING_SCRIPT, default_timeout=30)
        at.session_state["workspace"] = "demo-b"
        at.session_state["explorer_cache"] = workspace.new_explorer_cache(
            branch="main", workspace="demo-b"
        )
        at.session_state["repo"] = {"edited_on_repo_page": True}
        at.run()
        self.assertEqual(at.session_state["repo"], {"edited_on_repo_page": True})
        self.assertEqual(at.session_state["repo_reads"], 0)


class SessionCacheHelperTests(unittest.TestCase):
    def test_new_explorer_cache_shape(self):
        self.assertEqual(
            workspace.new_explorer_cache(branch="main", workspace="x"),
            {"schemas": {}, "health": {}, "last_sync": None, "branch": "main", "workspace": "x"},
        )

    def test_reset_session_caches(self):
        state = AttrDict(explorer_cache={"schemas": {"a": 1}}, repo={"p": 1})
        with patch.object(st, "session_state", state):
            workspace.reset_session_caches()
        self.assertEqual(state["explorer_cache"], workspace.new_explorer_cache(workspace="default"))
        self.assertNotIn("repo", state)

    def test_branch_switch_uses_the_same_reset(self):
        state = AttrDict(schema_branch="main", explorer_cache={"schemas": {"a": 1}}, repo={"p": 1})
        with patch.object(st, "session_state", state):
            github.set_current_branch("feat")
        self.assertEqual(state["explorer_cache"], workspace.new_explorer_cache(workspace="default"))
        self.assertNotIn("repo", state)

    def test_cache_recreated_by_a_switch_is_stamped_with_the_new_workspace(self):
        state = AttrDict(workspace="default", explorer_cache={"schemas": {"a": 1}}, repo={"p": 1})
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
        self.assertEqual(state["explorer_cache"]["workspace"], "demo-b")


class ClearedDraftDefaultsTests(unittest.TestCase):
    def test_another_person_in_the_session_leaves_the_defaults_and_no_drafts(self):
        from helpers import identity
        state = AttrDict(_identity_email="a@example.com", schema={"x": 1}, event_name="purchase",
                         schema_version=3, bulk_params={0: {"name": "p"}})
        with patch.object(st, "session_state", state):
            identity._remember_email("b@example.com")
        self.assertEqual((state["event_name"], state["schema"], state["schema_version"]), ("", {}, 0))
        self.assertNotIn("bulk_params", state)


class ParamDraftsOnSwitchTests(unittest.TestCase):
    def test_unsaved_parameters_do_not_follow_into_another_workspace(self):
        keys = ("bulk_params", "new_nested", "show_new_param_builder", "edit_nested_items")
        state = AttrDict(workspace="default", repo_search="q", **{key: {0: {}} for key in keys})
        with patch.object(st, "session_state", state):
            workspace.set_current_workspace("demo-b")
        for key in keys:
            self.assertNotIn(key, state, key)
        self.assertEqual(state["repo_search"], "q")


if __name__ == "__main__":
    unittest.main()
