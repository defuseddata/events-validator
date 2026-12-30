import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import access_store, authz, identity
from helpers.identity import Identity

LIST = json.dumps({
    "version": 1,
    "admins": ["alice@example.com"],
    "workspaces": {"default": {"members": []},
                   "demo-a": {"members": ["bob@example.com"]},
                   "team-a": {"members": ["*@example.com"]}},
}).encode()


def person(email, hd=None):
    return Identity(email, "s", hd, "iap")


ADMIN = person("alice@example.com")
BOB = person("bob@example.com")
ANNA = person("anna@example.com", "example.com")
STRANGER = person("eve@example.org")
BOSS = person("root@example.org")  # break-glass


class Base(unittest.TestCase):
    def setUp(self):
        self.answer = (LIST, "r")
        fake = access_store.AccessStore(self.read)
        self.fake = fake
        env = patch.dict(os.environ, {"ACCESS_CONTROL": "enforced",
                                      "BREAK_GLASS_ADMINS": " Root@Example.org, *@example.org,, bad"})
        store_patch = patch.object(access_store, "_store", fake)
        who = patch.object(identity, "current_identity", side_effect=lambda: self.who)
        for p in (env, store_patch, who):
            p.start()
            self.addCleanup(p.stop)
        self.who = BOB
        out = redirect_stdout(StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def read(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def break_list(self, answer):
        self.answer = answer
        self.fake.invalidate()


class MatrixTests(Base):
    def test_actions_by_role(self):
        for action in authz.ACTIONS:
            with self.subTest(action):
                self.assertTrue(authz.can(ADMIN, action, "demo-a"))
                self.assertTrue(authz.can(BOSS, action, "demo-a"))
                self.assertEqual(authz.can(BOB, action, "demo-a"), action in authz.MEMBER_ACTIONS)
                self.assertFalse(authz.can(BOB, action, "default"))
                self.assertFalse(authz.can(STRANGER, action, "demo-a"))
                self.assertFalse(authz.can(None, action, "demo-a"))

    def test_allowed_workspaces(self):
        ids = ["default", "demo-a", "demo-b", "team-a"]
        self.assertEqual(authz.allowed_workspaces(ADMIN, ids), ids)
        self.assertEqual(authz.allowed_workspaces(BOB, ids), ["demo-a"])
        self.assertEqual(authz.allowed_workspaces(ANNA, ids), ["team-a"])
        self.assertEqual(authz.allowed_workspaces(person("anna@example.com"), ids), [])  # no hd

    def test_unknown_action_and_missing_workspace(self):
        for mode in ("enforced", "off"):
            os.environ["ACCESS_CONTROL"] = mode
            self.assertFalse(authz.can(ADMIN, "schema.delete", "demo-a"))
            for workspace in (None, "", "../x", "Demo"):
                self.assertFalse(authz.can(ADMIN, authz.SCHEMA_SAVE, workspace))
            self.assertIsNotNone(authz.require("nope"))

    def test_mode_values(self):
        for value, enforced in (("", False), ("off", False), (" OFF ", False),
                                ("enforced", True), ("on", True), ("false", True)):
            os.environ["ACCESS_CONTROL"] = value
            self.assertEqual(authz.is_enforced(), enforced, repr(value))
        os.environ.pop("ACCESS_CONTROL")
        self.assertFalse(authz.is_enforced())

    def test_break_glass_parsing(self):
        self.assertEqual(authz.break_glass_admins(), ("root@example.org",))

    def test_off_allows_everything_without_identity(self):
        os.environ["ACCESS_CONTROL"] = "off"
        self.who = None
        self.break_list(OSError("down"))
        for action in authz.ACTIONS:
            self.assertIsNone(authz.require(action, "demo-a"))
        self.assertTrue(authz.is_admin(None))
        self.assertEqual(authz.notices(None)[0][0], "warning")
        self.assertEqual(authz.actor(), authz.UNKNOWN_ACTOR)

    def test_messages(self):
        self.assertIsNone(authz.require(authz.SCHEMA_SAVE, "demo-a"))
        self.assertEqual(authz.require(authz.SCHEMA_SAVE, "default"), authz.SAVE_REFUSED_MESSAGE)
        self.assertEqual(authz.require(authz.WORKSPACE_VIEW, "default"), authz.NO_ACCESS_MESSAGE)
        self.assertEqual(authz.require(authz.MEMBERS_EDIT), authz.ADMIN_ONLY_ACCESS_MESSAGE)
        self.assertEqual(authz.require(authz.WORKSPACE_DELETE), authz.ADMIN_ONLY_MESSAGE)
        self.who = None
        self.assertEqual(authz.require(authz.SCHEMA_SAVE, "demo-a"), authz.NO_IDENTITY_MESSAGE)

    def test_actor(self):
        self.assertEqual(authz.actor(), "bob@example.com")


class BrokenListTests(Base):
    def test_missing_invalid_unavailable_close_for_everyone_but_break_glass(self):
        for answer in (None, (b'{"version": 2}', "r"), OSError("down")):
            self.break_list(answer)
            for who in (ADMIN, BOB, ANNA):
                self.assertFalse(authz.can(who, authz.WORKSPACE_VIEW, "demo-a"))
                self.assertFalse(authz.is_admin(who))
            self.assertTrue(authz.can(BOSS, authz.WORKSPACE_VIEW, "demo-a"))
            self.assertEqual(authz.require(authz.WORKSPACE_VIEW, "demo-a"),
                             authz.NOT_SET_UP_MESSAGE if answer is None else authz.LIST_CLOSED_MESSAGE)
            self.assertEqual(authz.notices(BOB), [])
            self.assertEqual(len(authz.notices(BOSS)), 1)

    def test_invalid_list_cannot_be_edited_missing_one_can_be_created(self):
        self.who = BOSS
        self.break_list((b"{", "r"))
        self.assertFalse(authz.can(BOSS, authz.ADMINS_EDIT))
        self.assertEqual(authz.require(authz.MEMBERS_EDIT), authz.BROKEN_LIST_EDIT_MESSAGE)
        self.break_list(None)
        self.assertTrue(authz.can(BOSS, authz.ADMINS_EDIT))

    def test_stale_list_still_serves(self):
        now = [0.0]
        self.fake._clock = lambda: now[0]
        authz.can(BOB, authz.WORKSPACE_VIEW, "demo-a")
        self.answer = OSError("down")
        now[0] = 61
        self.assertTrue(authz.can(BOB, authz.WORKSPACE_VIEW, "demo-a"))
        self.assertIn("could not be refreshed", authz.notices(BOB)[0][1])
        now[0] = 301
        self.assertFalse(authz.can(BOB, authz.WORKSPACE_VIEW, "demo-a"))


class BranchTests(Base):
    BRANCHES = ["main", "demo-a/x", "demo-b/x", "feature", "workspace/create/demo-a/1", "access/1"]

    def test_member_saves_only_to_own_prefix(self):
        self.assertIsNone(authz.require_branch("demo-a/new-event", "demo-a"))
        for branch in ("main", "demo-b/x", "feature", "demo-a/", "demo-ab/x"):
            self.assertIsNotNone(authz.require_branch(branch, "demo-a"), branch)
        self.assertEqual(authz.require_branch("feature", "demo-a"), authz.NO_WORKSPACE_BRANCH_MESSAGE.format(prefix="demo-a/"))
        self.assertEqual(authz.require_branch("demo-b/x", "demo-b"), authz.SAVE_REFUSED_MESSAGE)

    def test_technical_branches_are_blocked_for_everyone_in_both_modes(self):
        for mode in ("enforced", "off"):
            os.environ["ACCESS_CONTROL"] = mode
            for self.who in (ADMIN, BOSS, BOB, None):
                for branch in self.BRANCHES[-2:]:
                    self.assertEqual(authz.require_branch(branch, "demo-a"),
                                     authz.TECHNICAL_BRANCH_MESSAGE)

    def test_admin_and_off_are_not_restricted(self):
        self.who = ADMIN
        self.assertIsNone(authz.require_branch("feature", "demo-a"))
        self.assertEqual(authz.visible_branches(ADMIN, self.BRANCHES, "main"), self.BRANCHES)
        os.environ["ACCESS_CONTROL"] = "off"
        self.assertIsNone(authz.require_branch("demo-b/x", "demo-a"))
        self.assertEqual(authz.visible_branches(None, self.BRANCHES, "main"), self.BRANCHES)

    def test_member_sees_default_and_own_branches(self):
        self.assertEqual(authz.visible_branches(BOB, self.BRANCHES, "main"), ["main", "demo-a/x"])
        self.assertEqual(authz.visible_branches(None, self.BRANCHES, "main"), ["main"])


if __name__ == "__main__":
    unittest.main()
