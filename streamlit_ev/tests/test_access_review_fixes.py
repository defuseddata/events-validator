"""Regressions for the review of the access bridge and the Admin page (2026-12-29)."""

import json
import os
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import test_access_enforcement as enforcement
import test_admin
import test_workspace_admin as workspace_tests
from helpers import access_store, authz, storage, workspace_admin as wa
from helpers.access_model import parse_access
from helpers.context_bar import invalidate_workspace_list

APP_DIR = enforcement.APP_DIR

OLD_LIST = {"version": 1, "admins": ["alice@example.com"],
            "workspaces": {"demo-c": {"members": ["bob@example.com"]}}}


# --------------------------------------------------------------------------- 1. failed repo save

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


# --------------------------------------------------------------------------- 2. unreadable list

class UnreadableWorkspaceListTests(enforcement.AppBase):
    def test_never_switches_to_an_id_from_the_access_list(self):
        self.list_workspaces.side_effect = RuntimeError("down")
        at = self.app("explorer")  # bob may not open `default`
        self.assertEqual(self.ws(at), "default")
        text = self.text(at)
        self.assertIn("We can't open a workspace for you right now", [h.value for h in at.header])
        self.assertIn("list of workspaces could not be read", text)
        self.assertNotIn("keep working in the current workspace", text)
        self.assertEqual(len(at.selectbox), 0)

    def test_allowed_current_workspace_is_kept(self):
        self.list_workspaces.side_effect = RuntimeError("down")
        at = self.app("explorer", workspace="demo-a")
        self.assertEqual(self.ws(at), "demo-a")
        self.assertNotIn("open a workspace for you", self.text(at))


# --------------------------------------------------------------------------- 3. leftover access

class ReusedIdGitHubTests(workspace_tests.GitHubCase):
    files = {**workspace_tests.BASE_FILES, "access.json": json.dumps(OLD_LIST)}

    def test_create_is_refused(self):
        result = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(result["ok"])
        self.assertIn("still has an entry in the access list", result["message"])
        self.assertEqual(self.writes(), [])

    def test_other_ids_are_not_affected(self):
        self.assertTrue(wa.create_workspace("demo-d", "Demo D")["ok"])


class BrokenAccessGitHubTests(workspace_tests.GitHubCase):
    files = {**workspace_tests.BASE_FILES, "access.json": "{"}

    def test_create_is_refused(self):
        result = wa.create_workspace("demo-d", "Demo D")
        self.assertFalse(result["ok"])
        self.assertIn("is broken", result["message"])
        self.assertEqual(self.writes(), [])


class ReusedIdGcsTests(workspace_tests.GcsTests):
    def test_create_is_refused(self):
        with patch.object(access_store, "read_file", return_value=(json.dumps(OLD_LIST).encode(), "1")):
            result = wa.create_workspace("demo-c", "")
        self.assertFalse(result["ok"])
        self.assertIn("still has an entry", result["message"])
        self.assertNotIn("demo-c/repo.json", self.objects)

    def test_failed_read_creates_nothing(self):
        with patch.object(access_store, "read_file", side_effect=RuntimeError("down")):
            self.assertFalse(wa.create_workspace("demo-c", "")["ok"])
        self.assertNotIn("demo-c/repo.json", self.objects)


class AdminAccessWarningTests(test_admin.AdminPageTests):
    def test_entries_for_unknown_workspaces_are_listed(self):
        self.access = access_store.AccessState(access_store.OK, access=parse_access(json.dumps(OLD_LIST)))
        at = self._app()
        warnings = "\n".join(w.value for w in at.warning)
        self.assertIn("workspaces that do not exist", warnings)
        self.assertIn("demo-c", warnings)

    def test_dialog_refuses_such_an_id(self):
        self.access = access_store.AccessState(access_store.OK, access=parse_access(json.dumps(OLD_LIST)))
        at = self._click(self._app(), "admin_new")
        at.text_input(key="admin_new_id_1").input("demo-c")
        at = self._run(at)
        self.assertIn("still has an entry", "\n".join(e.value for e in at.error))
        self.assertTrue(at.button(key="admin_create_send_1").disabled)


# --------------------------------------------------------------------------- 4. no list yet

class NotSetUpTests(enforcement.AppBase):
    def test_missing_list_has_its_own_screen(self):
        self.state = access_store.AccessState(access_store.MISSING)
        at = self.app("explorer")
        text = self.text(at)
        self.assertIn("Access to this app has not been set up yet", text)
        self.assertNotIn("cannot be read", text)
        self.assertIn("root@example.org", text)
        self.assertEqual(authz.require(authz.SCHEMA_SAVE, "demo-a"), authz.NOT_SET_UP_MESSAGE)

    def test_without_operator_admins(self):
        os.environ["BREAK_GLASS_ADMINS"] = ""
        self.state = access_store.AccessState(access_store.MISSING)
        self.assertIn("ask whoever installed", self.text(self.app("explorer")).lower())


def load_tests(loader, tests, pattern):
    """Only the classes written here: the imported bases already run in their own modules."""
    suite = unittest.TestSuite()
    for case in (FailedRepoSaveTests,):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for case in (UnreadableWorkspaceListTests, ReusedIdGitHubTests, BrokenAccessGitHubTests,
                 ReusedIdGcsTests, AdminAccessWarningTests, NotSetUpTests):
        for name in loader.getTestCaseNames(case):
            if name in vars(case):
                suite.addTest(case(name))
    return suite
