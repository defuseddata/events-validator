"""What the access gate shows when it cannot decide: "Try again" is throttled, the error handler
never shows a traceback, an unreadable workspace list and a missing access list have their own
screens. From the review of the access bridge (2026-12-29) and the third review round."""

import os
import sys
import unittest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(__file__))

import test_access_enforcement as enforcement
from helpers import access_store, authz
from helpers import access_store as store


class TryAgainTests(enforcement.AppBase):
    def test_try_again_cannot_force_read_after_read(self):
        now, calls = [1000.0], []

        def read():
            calls.append(1)
            return None

        real = store.AccessStore(read, clock=lambda: now[0])
        self.patch(store, "load", side_effect=real.load)
        self.patch(store, "_store", real)
        at = self.app("explorer")
        self.assertEqual(len(calls), 1)
        for _ in range(3):
            at = self.run_app(at.button(key="access_retry").click())
        self.assertEqual(len(calls), 1)
        now[0] += store.RETRY_SECONDS
        self.run_app(at.button(key="access_retry").click())
        self.assertEqual(len(calls), 2)


class ErrorHandlerTests(enforcement.AppBase):
    def test_no_traceback_when_the_admin_check_fails_too(self):
        import explorer
        self.patch(explorer, "render_explorer", side_effect=RuntimeError("secret-branch"))
        self.patch(authz, "session_is_admin", side_effect=RuntimeError("secret-check"))
        at = self.app("explorer")  # `run_app` asserts that no exception reached the page
        self.assertEqual([e.value for e in at.error],
                         ["Something went wrong. Reload the page. If it keeps happening, ask whoever "
                          "installed Events Validator."])
        self.assertNotIn("secret", self.text(at))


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


if __name__ == "__main__":
    unittest.main()
