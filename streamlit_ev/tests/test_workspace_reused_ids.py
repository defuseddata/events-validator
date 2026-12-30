"""A workspace id that still has entries in the access list (left over from a deleted workspace):
creating it is refused in GitHub and GCS mode, a broken access list refuses too, and the Workspaces
page warns about such entries. From the review of the access bridge (2026-12-29)."""

import json
import os
import sys
import unittest
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

import test_admin
import test_workspace_admin as workspace_tests
from helpers import access_store, workspace_admin as wa
from helpers.access_model import parse_access


OLD_LIST = {"version": 1, "admins": ["alice@example.com"],
            "workspaces": {"demo-c": {"members": ["bob@example.com"]}}}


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


def load_tests(loader, tests, pattern):
    """Only the tests written here: the imported bases already run in their own modules."""
    suite = unittest.TestSuite()
    for case in (ReusedIdGitHubTests, BrokenAccessGitHubTests, ReusedIdGcsTests, AdminAccessWarningTests):
        for name in loader.getTestCaseNames(case):
            if name in vars(case):
                suite.addTest(case(name))
    return suite

