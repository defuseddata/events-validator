"""Repo page (parameter registry): a save that fails leaves the session as it was, so the same
click can be repeated. From the review of the access bridge (2026-12-29)."""

import json
import os
import sys
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))


REPO_SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
import repo
st.session_state.setdefault("repo", {{"p": {{"type": "string", "description": "old"}}}})
"""


class FailedRepoSaveTests(unittest.TestCase):
    """A save that fails leaves the session as it was, so the same click can be repeated."""

    def setUp(self):
        import repo
        self.saved = []
        self.works = False

        def write(content, branch=None, commit_message=None):
            if self.works:
                self.saved.append(json.loads(json.dumps(content)))
                return True, "ok"
            return False, "boom"

        for target, name, value in (
                (repo, "write_repo", write), (repo, "direct_default_branch_save_blocked", lambda: False),
                (repo, "access_refusal", lambda: None), (repo, "read_schemas_parallel", lambda names: {}),
                (repo, "render_diff_ui", lambda *a: None),
                (repo, "apply_updates", lambda updates: (len(updates), []))):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def click(self, at, label):
        next(b for b in at.button if b.label == label).click().run()
        self.assertEqual([e.value for e in at.exception], [])

    def test_new_parameter(self):
        at = AppTest.from_string(REPO_SCRIPT + "repo.newParamBuilder(0)\n", default_timeout=30).run()
        at.text_input(key="bp_name_0").input("color").run()
        self.click(at, "Save All Parameters")
        self.assertNotIn("color", at.session_state["repo"])
        self.works = True
        with patch("time.sleep"):
            self.click(at, "Save All Parameters")
        self.assertIn("color", self.saved[-1])

    def test_edit_without_schema_updates(self):
        at = AppTest.from_string(REPO_SCRIPT + 'repo.edit_param_dialog("p")\n', default_timeout=30).run()
        at.text_area(key="edit-p-description").input("new").run()
        self.click(at, "Save")
        self.assertEqual(at.session_state["repo"]["p"]["description"], "old")

    def test_confirm_updates(self):
        script = REPO_SCRIPT + """
st.session_state.setdefault("explorer_cache", {"schemas": {"a.json": {"v": 1}}, "health": {}})
st.session_state.setdefault("pending_confirmation",
                            {"draft_param_data": {"type": "string", "description": "new"}})
repo.confirm_update_dialog({"a.json": {"original": {"v": 1}, "new": {"v": 2}}}, "p")
"""
        at = AppTest.from_string(script, default_timeout=30).run()
        self.click(at, "Confirm & Update")
        self.assertEqual(at.session_state["repo"]["p"]["description"], "old")
        # The schema was written, so the Explorer shows it; the pending update stays for a retry.
        self.assertEqual(at.session_state["explorer_cache"]["schemas"]["a.json"], {"v": 2})
        self.assertIn("pending_confirmation", at.session_state)
        self.assertIn("1 schema(s) were already updated", at.warning[-1].value)

    def test_usage_tracking(self):
        script = REPO_SCRIPT + """
from helpers import helpers
helpers.write_repo = repo.write_repo
helpers.update_repo_with_schema_usage("s", {"p": {}})
"""
        from helpers import helpers
        with patch.object(helpers, "write_repo"):
            at = AppTest.from_string(script, default_timeout=30).run()
        self.assertNotIn("usedInSchemas", at.session_state["repo"]["p"])


if __name__ == "__main__":
    unittest.main()
