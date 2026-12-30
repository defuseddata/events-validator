import os
import unittest

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))

SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
from helpers import components

components.is_github_mode = lambda: True
components.list_branches = lambda: ["main", "feat/x"]
components.get_current_branch = lambda: "{{branch}}"
components.get_storage_info = lambda: {{"mode": "github", "owner": "o", "repo": "r"}}
components.render_branch_selector(key="t_branch")
"""


def _run(branch):
    return AppTest.from_string(SCRIPT.replace("{branch}", branch), default_timeout=30).run()


class TestBranchBar(unittest.TestCase):
    def test_repo_badge_on_default_branch(self):
        # "Production" is shown by the environment chip of the context bar, not by the branch bar.
        at = _run("main")
        self.assertEqual([e.value for e in at.exception], [])
        text = " ".join(m.value for m in at.markdown)
        self.assertIn("GitHub · o/r @ main", text)
        self.assertNotIn("production", text)
        self.assertEqual({b.key for b in at.button}, {"t_branch_refresh", "t_branch_create_btn"})

    def test_no_production_badge_on_feature_branch(self):
        at = _run("feat/x")
        text = " ".join(m.value for m in at.markdown)
        self.assertIn("@ feat/x", text)
        self.assertNotIn("production", text)



REQUESTS_SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
from helpers import components
st.session_state.setdefault("branch", "{{branch}}")
components.is_github_mode = lambda: True
components.list_branches = lambda: ["main", "feat/x", "workspace/rename/demo-a/20261230-1", "access/20261230-1"]
components.get_current_branch = lambda: st.session_state["branch"]
components.set_current_branch = lambda b: st.session_state.update(branch=b)
components.get_storage_info = lambda: {{"mode": "github", "owner": "o", "repo": "r"}}
components.render_branch_selector(key="t_branch")
"""


class TestRequestBranchesHidden(unittest.TestCase):
    """Branches of admin requests hold no editable schemas: they are not offered, also to admins."""

    def run_on(self, branch):
        at = AppTest.from_string(REQUESTS_SCRIPT.replace("{branch}", branch), default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def test_not_in_the_list(self):
        at = self.run_on("main")
        self.assertEqual(at.selectbox(key="t_branch").options, ["main", "feat/x"])

    def test_nobody_is_left_on_one(self):
        at = self.run_on("workspace/rename/demo-a/20261230-1")
        self.assertEqual(at.session_state["branch"], "main")
        self.assertEqual(at.selectbox(key="t_branch").value, "main")
        self.assertNotIn("workspace/rename/demo-a/20261230-1", at.selectbox(key="t_branch").options)


if __name__ == "__main__":
    unittest.main()
