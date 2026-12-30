import json
import os
import sys
import unittest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import access_model as am

GOOD = {
    "version": 1,
    "admins": ["alice@example.com"],
    "workspaces": {
        "default": {"members": []},
        "demo-a": {"members": ["bob@example.com", "*@agency.example.com"]},
    },
}


def text(**changes):
    return json.dumps({**GOOD, **changes})


class ParseTests(unittest.TestCase):
    def test_good_file(self):
        access = am.parse_access(json.dumps(GOOD))
        self.assertEqual(access.admins, ("alice@example.com",))
        self.assertEqual(access.members("default"), ())
        self.assertEqual(access.members("team-a"), ())
        self.assertTrue(access.is_member("demo-a", "Bob@Example.com "))

    def test_normalised_sorted_without_duplicates(self):
        access = am.parse_access(text(admins=[" Zed@Example.com", "amy@example.com", "zed@example.com"]))
        self.assertEqual(access.admins, ("amy@example.com", "zed@example.com"))
        self.assertEqual(am.parse_access(am.to_json(access)), access)

    def test_to_json_refuses_an_unusable_list(self):
        with self.assertRaises(am.AccessListError):
            am.to_json(am.AccessList(admins=()))

    def test_dots_and_plus_are_significant(self):
        access = am.parse_access(text(workspaces={"demo-a": {"members": ["a.b+x@example.com"]}}))
        self.assertTrue(access.is_member("demo-a", "a.b+x@example.com"))
        self.assertFalse(access.is_member("demo-a", "ab@example.com"))

    def test_bad_files(self):
        cases = {
            "not json": "{",
            "a list": "[]",
            "no version": json.dumps({"admins": ["a@example.com"], "workspaces": {}}),
            "version 2": text(version=2),
            "version string": text(version="1"),
            "version true": text(version=True),
            "version float": text(version=1.0),
            "unknown key": text(extra=1),
            "no admins": text(admins=[]),
            "admins not a list": text(admins="a@example.com"),
            "admin domain": text(admins=["*@example.com"]),
            "admin not a string": text(admins=[1]),
            "workspaces list": text(workspaces=[]),
            "bad id": text(workspaces={"Demo": {"members": []}}),
            "bad id newline": text(workspaces={"demo\n": {"members": []}}),
            "typo member": text(workspaces={"demo-a": {"member": []}}),
            "no members": text(workspaces={"demo-a": {}}),
            "extra in workspace": text(workspaces={"demo-a": {"members": [], "x": 1}}),
            "duplicate key": '{"version": 1, "admins": ["a@example.com"], "workspaces": '
                             '{"demo-a": {"members": []}, "demo-a": {"members": []}}}',
            "duplicate top key": '{"version": 1, "version": 1, "admins": ["a@example.com"], "workspaces": {}}',
            "too big": text() + " " * am.MAX_BYTES,
            "deep": "[" * 100000,
            "bad utf-8": b"\xff",
        }
        for label, content in cases.items():
            with self.subTest(label), self.assertRaises(am.AccessListError):
                am.parse_access(content)

    def test_bad_entries(self):
        for entry in ["bob@example", "bob", "a@b@example.com", "a b@example.com", "a@example..com",
                      "a@.example.com", "@example.com", "a,b@example.com", "x:a@example.com",
                      "a/b@example.com", "a\x00@example.com", "a\u200b@example.com",
                      "\u212a@example.com", "bob*@example.com", "*@com", "*@*.example.com",
                      "*@gmail.com", "*@GoogleMail.com", "group:team@example.com",
                      "a" * 250 + "@example.com"]:
            with self.subTest(entry), self.assertRaises(am.AccessListError):
                am.parse_access(text(workspaces={"demo-a": {"members": [entry]}}))

    def test_ui_messages(self):
        self.assertIn("public email domain", am.entry_problem("*@gmail.com"))
        self.assertIn("Groups are not supported", am.entry_problem("group:a@example.com"))
        self.assertIsNone(am.entry_problem("someone@gmail.com"))  # one person is fine

    def test_unknown_workspaces(self):
        access = am.parse_access(json.dumps(GOOD))
        self.assertEqual(am.unknown_workspaces(access, []), ["demo-a"])
        self.assertEqual(am.unknown_workspaces(access, ["demo-a"]), [])


class DomainEntryTests(unittest.TestCase):
    def setUp(self):
        self.access = am.parse_access(text(workspaces={
            "team-a": {"members": ["*@Example.com", "anna@other.example.org"]}}))

    def test_domain_needs_matching_hd(self):
        def member(email, hd):
            return self.access.is_member("team-a", email, hd)
        self.assertTrue(member("anna@example.com", "example.com"))
        self.assertTrue(member("Anna@Example.com", "Example.COM"))
        self.assertFalse(member("anna@example.com", None))
        self.assertFalse(member("anna@example.com", ""))
        self.assertFalse(member("anna@example.com", "other.example.org"))
        self.assertFalse(member("anna@sub.example.com", "example.com"))  # no subdomains
        self.assertFalse(member("anna@sub.example.com", "sub.example.com"))
        self.assertFalse(member("anna@badexample.com", "example.com"))
        self.assertFalse(member("anna@example.net", "example.com"))

    def test_exact_entry_needs_no_hd(self):
        self.assertTrue(self.access.is_member("team-a", "anna@other.example.org"))


if __name__ == "__main__":
    unittest.main()
