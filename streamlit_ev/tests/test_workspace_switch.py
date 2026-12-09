import os
import sys
import unittest

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))

# Two workspaces with different schemas; the stubs answer for the *current* workspace,
# like the real storage layer does.
SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
import explorer
from helpers.workspace import get_current_workspace

DATA = {{
    "default": {{"a.json": {{"event": "a"}}}},
    "demo-b": {{"b.json": {{"event": "b"}}}},
}}

explorer.is_github_mode = lambda: True
explorer.get_current_branch = lambda: "main"
explorer.render_branch_selector = lambda **k: None
explorer.render_storage_status = lambda: None
explorer.render_commit_history = lambda **k: None
explorer.list_schemas = lambda: list(DATA[get_current_workspace()])
explorer.read_schemas_parallel = lambda files: {{f: DATA[get_current_workspace()][f] for f in files}}
explorer.check_schema_health = lambda content, repo: {{}}
explorer.read_repo = lambda: {{}}
st.session_state.setdefault("repo", {{}})
explorer.render_explorer()
"""


class TestWorkspaceSwitch(unittest.TestCase):
    def _cache(self, at):
        return at.session_state["explorer_cache"]

    def test_explorer_follows_the_workspace(self):
        at = AppTest.from_string(SCRIPT, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual(list(self._cache(at)["schemas"]), ["a.json"])
        self.assertEqual(self._cache(at)["workspace"], "default")

        # Switch without going through set_current_workspace: the cache must still notice.
        at.session_state["workspace"] = "demo-b"
        at.run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual(list(self._cache(at)["schemas"]), ["b.json"])
        self.assertEqual(self._cache(at)["workspace"], "demo-b")

        at.session_state["workspace"] = "default"
        at.run()
        self.assertEqual(list(self._cache(at)["schemas"]), ["a.json"])

    def test_cache_from_before_workspaces_is_treated_as_default(self):
        # A session cache created by the old code has no "workspace" key.
        at = AppTest.from_string(SCRIPT, default_timeout=30)
        at.session_state["explorer_cache"] = {
            "schemas": {"old.json": {}}, "health": {}, "last_sync": "x", "branch": "main",
        }
        at.run()
        self.assertEqual(list(self._cache(at)["schemas"]), ["old.json"])  # default, still valid

        at.session_state["workspace"] = "demo-b"
        at.run()
        self.assertEqual(list(self._cache(at)["schemas"]), ["b.json"])


if __name__ == "__main__":
    unittest.main()
