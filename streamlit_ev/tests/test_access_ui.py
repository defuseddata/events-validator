"""The Access and Admins parts of the Admin page: admin, member, outsider; dialogs and errors."""

import json
import os
import sys
import unittest
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import test_access_enforcement as enforcement
import test_admin
from helpers import access_admin, access_store, authz
from helpers.access_model import parse_access

ALICE, BOB, DANA = "alice@example.com", "bob@example.com", "dana@example.com"
LIST = parse_access(json.dumps({
    "version": 1, "admins": [ALICE, DANA],
    "workspaces": {"demo-a": {"members": [BOB, "*@agency.example.com"]}},
}))
SENT = {"ok": True, "message": access_admin.SENT_MESSAGE, "url": "https://github.com/o/r/pull/9",
        "applied": False}


class AccessPageTests(test_admin.AdminPageTests):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"ACCESS_CONTROL": "enforced", "LOCAL_DEV_USER": ALICE,
                                      "BREAK_GLASS_ADMINS": "operator@example.com",
                                      "IAP_AUDIENCE": "", "K_SERVICE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.access = access_store.AccessState(access_store.OK, access=LIST)
        self.members = self._patch(access_admin, "change_members", return_value=SENT)
        self.admins = self._patch(access_admin, "change_admins", return_value=SENT)

    def test_people_column(self):
        text = self._text(self._app())
        self.assertIn("**People**", text)
        self.assertIn("2 entries", text)
        self.assertIn("Admins only", text)

    def test_access_section(self):
        at = self._app(admin_selected="demo-a")
        text = self._text(at)
        self.assertIn("**Access**", text)
        self.assertIn(BOB, [e.value for e in at.text])
        self.assertIn("**Everyone at agency.example.com**", text)
        self.assertIn(admin_hint(), text)
        self.assertIn(f"admin_rm:demo-a:{BOB}", self._keys(at))

    def test_empty_workspace(self):
        self.assertIn("**Only admins can open this workspace.**", self._text(self._app(admin_selected="demo-b")))

    def test_admins_section(self):
        at = self._app()
        keys = self._keys(at)
        self.assertIn(f"admin_rm:_admins:{DANA}", keys)
        self.assertNotIn(f"admin_rm:_admins:{ALICE}", keys)          # yourself
        self.assertNotIn("admin_rm:_admins:operator@example.com", keys)
        self.assertIn("You cannot remove yourself.", self._text(at))
        self.assertIn("operator@example.com", [e.value for e in at.text])

    def test_add_dialog_safe_button_first_errors_then_send(self):
        at = self._click(self._app(admin_selected="demo-a"), "admin_add_people")
        self.assertEqual(self._dialog_labels(at, "admin_add_cancel") + self._dialog_labels(at, "admin_add_send"),
                         ["Cancel", "Send for approval"])
        self.assertLess(self._keys(at).index("admin_add_cancel_1"), self._keys(at).index("admin_add_send_1"))
        at.text_area(key="admin_add_text_1").input(f"bob@example\n{BOB}\n*@gmail.com\ngroup:x@example.com")
        at = self._run(at.button(key="admin_add_send_1").click())
        self.assertEqual([e.value for e in at.error], [
            "`bob@example` is not a complete email address.",
            f"`{BOB}` is already on the list.",
            "A whole public email domain cannot be added. Add people one by one.",
            "Groups are not supported yet. Add people one by one."])
        self.members.assert_not_called()
        at.text_area(key="admin_add_text_1").input("Erin@example.com")
        at = self._submit(at, "admin_add_send_1")
        self.members.assert_called_once_with("demo-a", added=["erin@example.com"])
        self.assertEqual([s.value for s in at.success], [access_admin.SENT_MESSAGE])
        self.assertNotIn("admin_dialog", at.session_state)

    def test_add_admin_refuses_a_listed_admin_and_a_domain(self):
        at = self._click(self._app(), "admin_add_admin")
        at.text_area(key="admin_add_text_1").input(f"{DANA}\n*@example.com")
        at = self._run(at.button(key="admin_add_send_1").click())
        errors = [e.value for e in at.error]
        self.assertIn(f"`{DANA}` is already on the list.", errors)
        self.assertTrue(any("An admin must be one person" in e for e in errors))
        self.admins.assert_not_called()

    def test_lone_operator_admin_can_add_their_own_address_to_an_empty_list(self):
        self.access = access_store.AccessState(access_store.MISSING)
        os.environ["LOCAL_DEV_USER"] = "operator@example.com"
        at = self._click(self._app(), "admin_add_admin")
        at.text_area(key="admin_add_text_1").input("operator@example.com")
        at = self._submit(at, "admin_add_send_1")
        self.assertEqual([e.value for e in at.error], [])
        self.admins.assert_called_once_with(added=["operator@example.com"])

    def test_an_operator_address_on_the_list_is_shown_and_removable(self):
        self.access = access_store.AccessState(access_store.OK, access=parse_access(json.dumps({
            "version": 1, "admins": [ALICE, "operator@example.com"], "workspaces": {}})))
        at = self._app()
        keys = {b.key for b in at.button}
        self.assertIn("admin_rm:_admins:operator@example.com", keys)
        text = self._text(at)  # st.badge renders as badge markdown
        self.assertIn("Also set by the operator", text)
        self.assertNotIn("Set by the operator", text)  # one row, not a second operator row

    def test_removing_an_operator_address_says_it_stays_an_admin(self):
        self.access = access_store.AccessState(access_store.OK, access=parse_access(json.dumps({
            "version": 1, "admins": [ALICE, "operator@example.com"], "workspaces": {}})))
        at = self._click(self._app(), "admin_rm:_admins:operator@example.com")
        text = self._text(at)
        self.assertIn("but stays an admin", text)
        self.assertNotIn("will no longer be an admin", text)

    def test_remove_dialog_safe_button_first(self):
        at = self._click(self._app(admin_selected="demo-a"), f"admin_rm:demo-a:{BOB}")
        self.assertEqual(self._dialog_labels(at, "admin_rm_"), ["Keep access", "Send removal request"])
        kept = self._click(at, "admin_rm_keep_1")
        self.assertNotIn("admin_dialog", kept.session_state)
        self.members.assert_not_called()
        at = self._click(kept, f"admin_rm:demo-a:{BOB}")
        self._submit(at, "admin_rm_send_2")
        self.members.assert_called_once_with("demo-a", removed=[BOB])

    def test_remove_admin(self):
        at = self._click(self._app(), f"admin_rm:_admins:{DANA}")
        self._submit(at, "admin_rm_send_1")
        self.admins.assert_called_once_with(removed=[DANA])

    def test_gcs_labels(self):
        self.github = False
        at = self._click(self._app(admin_selected="demo-a"), "admin_add_people")
        self.assertEqual(self._dialog_labels(at, "admin_add_cancel") + self._dialog_labels(at, "admin_add_send"),
                         ["Cancel", "Add people"])

    def test_pending_access_request_blocks_edits_with_a_reason(self):
        self.pending = [{"action": "access", "id": "demo-a", "url": "https://github.com/o/r/pull/9",
                         "title": "Update access for demo-a", "number": 9,
                         "added": ["erin@example.com"], "removed": []}]
        at = self._app(admin_selected="demo-a")
        self.assertTrue(at.button(key="admin_add_people").disabled)
        self.assertNotIn(f"admin_rm:demo-a:{BOB}", self._keys(at))
        self.assertIn("access for `demo-a`", at.info[0].value)
        self.assertIn("add `erin@example.com`", at.info[0].value)
        self.assertIn("Unavailable while a request is waiting", self._text(at))
        self.assertTrue(at.button(key="admin_rename").disabled)
        at = self._app()
        self.assertTrue(at.button(key="admin_add_admin").disabled)
        self.assertTrue(at.button(key="admin_new").disabled)

    def test_no_list_yet(self):
        self.access = access_store.AccessState(access_store.MISSING)
        os.environ["LOCAL_DEV_USER"] = "operator@example.com"
        at = self._app(admin_selected="demo-a")
        self.assertTrue(at.button(key="admin_add_people").disabled)
        self.assertIn("Add the first admin", self._text(at))
        at = self._app()
        self.assertFalse(at.button(key="admin_add_admin").disabled)
        self.assertIn("No admins on the list yet.", self._text(at))

    def test_unreadable_list_is_not_shown_or_edited(self):
        self.access = access_store.AccessState(access_store.INVALID, error="bad")
        os.environ["LOCAL_DEV_USER"] = "operator@example.com"
        at = self._app(admin_selected="demo-a")
        self.assertIn("cannot be read", self._text(at))
        self.assertNotIn("admin_add_people", self._keys(at))
        self.assertNotIn("admin_add_admin", self._keys(self._app()))
        self.assertIn("Unknown", self._text(self._app()))


def admin_hint():
    import admin
    return admin.DOMAIN_HINT


class NonAdminTests(enforcement.AppBase):
    def test_member_sees_who_to_ask_and_nothing_to_change(self):
        at = self.run_app(self.run_app(self.app("admin").button(key="admin_details_demo-a").click()))
        self.assertIn("**Only admins can change access.** Ask one of:", self.text(at))
        self.assertIn("alice@example.com", self.text(at))
        self.assertNotIn("**Admins**", self.text(at))
        self.assertEqual([b.label for b in at.button], ["All workspaces"])

    def test_outsider_gets_no_admin_page(self):
        os.environ["LOCAL_DEV_USER"] = "eve@example.org"
        at = self.app("admin")
        self.assertIn("You don't have access to any workspace yet", self.text(at))
        self.assertEqual([b.label for b in at.button], [])


def load_tests(loader, tests, pattern):
    """Only the classes written here: the imported bases already run in their own modules."""
    suite = unittest.TestSuite()
    for name in ("test_people_column", "test_access_section", "test_empty_workspace", "test_admins_section",
                 "test_add_dialog_safe_button_first_errors_then_send",
                 "test_add_admin_refuses_a_listed_admin_and_a_domain",
                 "test_lone_operator_admin_can_add_their_own_address_to_an_empty_list",
                 "test_an_operator_address_on_the_list_is_shown_and_removable",
                 "test_removing_an_operator_address_says_it_stays_an_admin",
                 "test_remove_dialog_safe_button_first",
                 "test_remove_admin", "test_gcs_labels", "test_pending_access_request_blocks_edits_with_a_reason",
                 "test_no_list_yet", "test_unreadable_list_is_not_shown_or_edited"):
        suite.addTest(AccessPageTests(name))
    suite.addTests(loader.loadTestsFromTestCase(NonAdminTests))
    return suite


if __name__ == "__main__":
    unittest.main()
