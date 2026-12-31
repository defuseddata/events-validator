import os
import sys
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

from helpers import context_bar, draft, environment, storage, sync_status
from helpers.workspace import WorkspaceListError, set_current_workspace

SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
from helpers.context_bar import render_context_bar
render_context_bar()
"""

WORKSPACES = [
    {"id": "default", "name": "default"},
    {"id": "demo-a", "name": "demo-a"},
    {"id": "demo-b", "name": "Demo B · mobile app"},
]
ENV = {"state": "green", "label": "Production", "detail": "Read-only view of main."}


class TestResolveQueryWorkspace(unittest.TestCase):
    def test_cases(self):
        ids = ["default", "demo-a", "demo-b"]
        cases = [
            (None, "default", ("none", None)),
            ("demo-a", "demo-a", ("none", None)),
            ("demo-b", "demo-a", ("switch", "demo-b")),
            ("default", "demo-a", ("switch", "default")),
            ("team-a", "default", ("unknown", "team-a")),
            ("", "default", ("invalid", "")),
            ("../x", "default", ("invalid", "../x")),
            ("Demo-A", "default", ("invalid", "Demo-A")),
            ("demo-a\n", "default", ("invalid", "demo-a\n")),
        ]
        for param, current, expected in cases:
            self.assertEqual(context_bar.resolve_query_workspace(param, ids, current), expected, repr(param))


class ContextBarTests(unittest.TestCase):
    def setUp(self):
        self.dirty = False
        self._patch(draft, "is_builder_draft_dirty", side_effect=lambda: self.dirty)
        self.list_workspaces = self._patch(storage, "list_workspaces", return_value=WORKSPACES)
        self._patch(storage, "is_github_mode", return_value=True)
        self.env = self._patch(environment, "get_environment", return_value=ENV)
        self.sync = self._patch(sync_status, "get_sync_status", return_value={"state": "ok", "detail": "Synced."})
        self.branches = self._patch(context_bar, "render_branch_selector")
        self.switch = self._patch(context_bar, "set_current_workspace", wraps=set_current_workspace)

    def _patch(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock

    def _app(self, ws=None, **state):
        at = AppTest.from_string(SCRIPT, default_timeout=30)
        if ws is not None:
            at.query_params["ws"] = ws
        for key, value in state.items():
            at.session_state[key] = value
        return self._run(at)

    def _run(self, element):
        """Run an AppTest, or the widget interaction that was just made, and return the AppTest."""
        at = element.run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def _click(self, button):
        """Click a dialog button, then run once more: the button calls st.rerun(), and AppTest
        keeps the elements of the interrupted run in its tree until the next clean run."""
        return self._run(self._run(button.click()))

    def _labels(self, at):
        return [b.label for b in at.button]

    def _current(self, at):
        return at.session_state["workspace"] if "workspace" in at.session_state else "default"

    def _param(self, at):
        return at.query_params.get("ws")

    def _text(self, at):
        return " ".join(m.value for m in at.markdown)

    def test_options_show_name_and_id(self):
        at = self._app()
        box = at.selectbox(key="context_ws")
        self.assertEqual(box.label, "Workspace")
        self.assertEqual(box.options, ["default", "demo-a", "Demo B · mobile app (demo-b)"])
        self.assertEqual(box.value, "default")
        self.branches.assert_called_with(key="context_branch")

    def test_switch_without_draft(self):
        at = self._app()
        at = self._run(at.selectbox(key="context_ws").select("demo-b"))
        self.switch.assert_called_once_with("demo-b")
        self.assertEqual(self._current(at), "demo-b")
        self.assertEqual(self._param(at), ["demo-b"])
        self.assertEqual(at.selectbox(key="context_ws").value, "demo-b")
        self.assertEqual(self._labels(at), [])

        at = self._run(at.selectbox(key="context_ws").select("default"))
        self.assertEqual(self._current(at), "default")
        self.assertIsNone(self._param(at))

    def _dirty_switch(self):
        self.dirty = True
        at = self._app(event_name="purchase")
        return self._run(at.selectbox(key="context_ws").select("demo-b"))

    def test_switch_with_draft_asks_first(self):
        at = self._dirty_switch()
        self.switch.assert_not_called()
        self.assertEqual(self._current(at), "default")
        self.assertEqual(at.selectbox(key="context_ws").value, "default")
        self.assertEqual(at.session_state["context_pending_ws"], "demo-b")
        # The safe button comes first.
        self.assertEqual(self._labels(at), [
            "Keep editing in default", "Discard changes and open Demo B · mobile app"])
        self.assertIn("**purchase**", self._text(at))

    def test_dialog_text_for_a_new_schema(self):
        self.dirty = True
        at = self._app()
        at = self._run(at.selectbox(key="context_ws").select("demo-a"))
        self.assertIn("You are editing a new schema", self._text(at))

    def test_keep_changes_nothing(self):
        at = self._dirty_switch()
        first_key = at.button[0].key
        at = self._click(at.button[0])
        self.switch.assert_not_called()
        self.assertEqual(self._current(at), "default")
        self.assertEqual(at.session_state["event_name"], "purchase")
        self.assertIsNone(self._param(at))
        self.assertEqual(self._labels(at), [])
        # The next opening has new widget keys.
        at = self._run(at.selectbox(key="context_ws").select("demo-b"))
        self.assertNotEqual(at.button[0].key, first_key)

    def test_discard_switches(self):
        at = self._dirty_switch()
        at = self._click(at.button[1])
        self.switch.assert_called_once_with("demo-b")
        self.assertEqual(self._current(at), "demo-b")
        self.assertEqual(self._param(at), ["demo-b"])
        self.assertEqual(at.selectbox(key="context_ws").value, "demo-b")
        self.assertEqual(at.session_state["event_name"], "")
        self.assertEqual(self._labels(at), [])

    def test_deep_link_switches_once(self):
        at = self._app(ws="demo-a")
        self.assertEqual(self._current(at), "demo-a")
        at = self._run(at)
        self.switch.assert_called_once_with("demo-a")

    def test_deep_link_then_export_renders(self):
        # app.py seeds the Builder keys, then the bar switches mid-run and clears the draft.
        at = AppTest.from_file(os.path.join(APP_DIR, "app.py"), default_timeout=30)
        at.session_state["page"] = "export"
        at.query_params["ws"] = "demo-a"
        at = self._run(at)
        self.assertEqual(self._current(at), "demo-a")
        self.assertEqual([e.value for e in at.error], [])

    def test_deep_link_with_draft_asks_and_keep_restores_the_url(self):
        self.dirty = True
        at = self._app(ws="demo-a")
        self.switch.assert_not_called()
        self.assertEqual(self._labels(at)[0], "Keep editing in default")
        at = self._click(at.button[0])
        self.assertEqual(self._current(at), "default")
        self.assertIsNone(self._param(at))
        self.assertEqual(self._labels(at), [])

    def test_bad_deep_link_warns_once_and_stays(self):
        for value in ("team-a", "../x"):
            at = self._app(ws=value)
            self.assertIn("does not exist or is not available; staying in default", at.warning[0].value)
            self.assertEqual(self._current(at), "default")
            at = self._run(at)
            self.assertEqual(len(at.warning), 0)
        self.switch.assert_not_called()

    def test_list_is_read_once_per_cache_period(self):
        at = self._app()
        at = self._run(at)
        self.assertEqual(self.list_workspaces.call_count, 1)
        with patch.object(context_bar.time, "monotonic", return_value=10**9):
            at = self._run(at)
        self.assertEqual(self.list_workspaces.call_count, 2)

    def test_invalidate_rereads_the_list(self):
        at = self._app()
        at.session_state["context_ws_list_cache"] = None
        at = self._run(at)
        self.assertEqual(self.list_workspaces.call_count, 2)

    def test_list_error_offers_no_other_workspace(self):
        self.list_workspaces.side_effect = WorkspaceListError("GitHub answered 403.")
        at = self._app(ws="demo-a", workspace="demo-b")
        self.assertIn("Could not read the list of workspaces", at.error[0].value)
        self.assertIn("switching is unavailable until the list can be read", at.error[0].value)
        self.assertEqual(len(at.selectbox), 0)
        self.assertIn("Workspace: **demo-b**", self._text(at))
        self.assertFalse(at.session_state["context_ws_list_ok"])
        self.switch.assert_not_called()
        # The deep link is handled once the list can be read again.
        self.list_workspaces.side_effect = None
        at = self._run(at)
        self.assertTrue(at.session_state["context_ws_list_ok"])
        self.assertEqual(self._current(at), "demo-a")

    def _badges(self, at):
        return [m.value for m in at.markdown if "-badge[" in m.value]

    def test_chips(self):
        badges = self._badges(self._app())
        self.assertEqual(len(badges), 2)
        self.assertIn("blue-badge[:material/lock: Production]", badges[0])
        self.assertIn("Synced", badges[1])

    def test_chips_survive_exceptions(self):
        self.env.side_effect = RuntimeError("429 rate limit")
        self.sync.side_effect = RuntimeError("403")
        badges = self._badges(self._app())
        self.assertIn("Environment unknown", badges[0])
        self.assertIn("Sync status unknown", badges[1])

    def test_no_sync_chip_without_github_or_actions_access(self):
        self.sync.return_value = {"state": "hidden", "detail": "Token cannot read Actions."}
        self.assertEqual(len(self._badges(self._app())), 1)


class TestPagesUseTheContextBar(unittest.TestCase):
    def test_branch_selector_is_only_called_by_the_context_bar(self):
        calls = []
        for root, _dirs, files in os.walk(APP_DIR):
            for name in files:
                if not name.endswith(".py"):
                    continue
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    for line in f:
                        if "render_branch_selector(" in line and not line.lstrip().startswith("def "):
                            calls.append(name)
        self.assertEqual(calls, ["context_bar.py"])


if __name__ == "__main__":
    unittest.main()
