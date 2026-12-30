"""Writes of the access list: pull requests (GitHub), generation-matched objects (GCS), delete."""

import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import test_workspace_admin as workspace_tests
from helpers import access_admin, access_store, authz, gcp, identity, storage
from helpers import workspace_admin as wa
from helpers.access_model import parse_access

ALICE, BOB, DANA = "alice@example.com", "bob@example.com", "dana@example.com"
LIST = {"version": 1, "admins": [ALICE, DANA],
        "workspaces": {"demo-a": {"members": [BOB]}, "default": {"members": []}}}


def env(test, control="enforced", user=ALICE, break_glass=""):
    patcher = patch.dict(os.environ, {"ACCESS_CONTROL": control, "LOCAL_DEV_USER": user,
                                      "BREAK_GLASS_ADMINS": break_glass, "IAP_AUDIENCE": "", "K_SERVICE": ""})
    patcher.start()
    test.addCleanup(patcher.stop)
    load = patch.object(access_store, "load", return_value=access_store.AccessState(
        access_store.OK, access=parse_access(json.dumps(LIST))))
    load.start()
    test.addCleanup(load.stop)


class ParseTests(unittest.TestCase):
    def test_addresses_and_domains_are_normalised_and_deduped(self):
        new, problems = access_admin.parse_entries(
            "  Anna@Example.com\n*@Agency.example.com, anna@example.com;\n", [BOB], admin=False)
        self.assertEqual((new, problems), (["anna@example.com", "*@agency.example.com"], []))

    def test_problems(self):
        cases = [("bob@example", "`bob@example` is not a complete email address."),
                 ("BOB@example.com", "`bob@example.com` is already on the list."),
                 ("*@gmail.com", "A whole public email domain cannot be added. Add people one by one."),
                 ("group:team@example.com", "Groups are not supported yet. Add people one by one."),
                 ("*@example", "`*@example` is not a complete domain."),
                 ("zoë@example.com", "`zoë@example.com` is not a complete email address."),
                 ("", access_admin.EMPTY_MESSAGE)]
        for typed, expected in cases:
            with self.subTest(typed=typed):
                self.assertEqual(access_admin.parse_entries(typed, [BOB], admin=False), ([], [expected]))

    def test_an_admin_is_one_person(self):
        new, problems = access_admin.parse_entries("*@example.com", [], admin=True)
        self.assertEqual(new, [])
        self.assertIn("An admin must be one person", problems[0])


class GitHubTests(workspace_tests.GitHubCase):
    files = {**workspace_tests.BASE_FILES, "access.json": json.dumps(LIST)}

    def setUp(self):
        super().setUp()
        env(self)

    def request_branch(self):
        found = [r for r in self.gh.refs if r.startswith("access/")]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_add_is_one_commit_and_a_signed_pull_request(self):
        result = access_admin.change_members("demo-a", ["Anna@example.com", "*@agency.example.com"])
        self.assertTrue(result["ok"], result["message"])
        self.assertFalse(result["applied"])
        self.assertIn("Request sent. The change applies once it is approved in GitHub.", result["message"])
        self.assertIn("They also need sign-in access to the app", result["message"])
        self.main_unchanged()
        branch = self.request_branch()
        self.assertRegex(branch, r"^access/\d{8}-\d{6}$")
        written = parse_access(self.gh.files_at(branch)["access.json"])
        self.assertEqual(written.members("demo-a"), ("*@agency.example.com", "anna@example.com", BOB))
        self.assertEqual(sum(1 for c in self.writes() if c[1] == "git/commits"), 1)
        commit = next(c for c in self.writes() if c[1] == "git/commits")[2]
        self.assertEqual(commit["message"], f"Update access for demo-a\n\nChanged-by: {ALICE}")
        pr = self.gh.prs[0]
        self.assertEqual(pr["title"], "Update access for demo-a")
        self.assertIn("Added: `*@agency.example.com`, `anna@example.com`", pr["body"])
        self.assertIn(f"Requested by `{ALICE}`", pr["body"])
        self.assertTrue(pr["body"].endswith(f"Changed-by: {ALICE}"))
        self.assertEqual(wa.pending_requests()[0],
                         {"action": "access", "id": "demo-a", "title": pr["title"], "url": pr["html_url"],
                          "number": pr["number"], "added": ["*@agency.example.com", "anna@example.com"],
                          "removed": []})

    def test_one_request_at_a_time_across_both_kinds(self):
        self.assertTrue(access_admin.change_members("demo-a", removed=[BOB])["ok"])
        for result in (access_admin.change_admins(["erin@example.com"]),
                       access_admin.change_members("demo-a", ["erin@example.com"]),
                       wa.create_workspace("demo-c", "Demo C"),
                       wa.rename_workspace("demo-a", "New"),
                       wa.delete_workspace("demo-a", "demo-a")):
            self.assertFalse(result["ok"])
            self.assertIn("change access for `demo-a` is waiting", result["message"])
        self.assertEqual(len(self.gh.prs), 1)

    def test_a_workspace_request_blocks_access_changes(self):
        self.assertTrue(wa.rename_workspace("demo-a", "New")["ok"])
        result = access_admin.change_admins(["erin@example.com"])
        self.assertIn("Another workspace request (rename `demo-a`)", result["message"])

    def test_admins_title_has_no_address(self):
        self.assertTrue(access_admin.change_admins(removed=[DANA])["ok"])
        self.assertEqual(self.gh.prs[0]["title"], "Update access admins")
        self.assertIn(f"Removed: `{DANA}`", self.gh.prs[0]["body"])
        self.assertIsNone(wa.pending_requests()[0]["id"])

    def test_refusals_send_nothing(self):
        cases = [access_admin.change_admins(removed=[ALICE]),                 # yourself
                 access_admin.change_members("demo-a", [BOB]),                 # duplicate
                 access_admin.change_members("demo-a", removed=["x@example.com"]),
                 access_admin.change_members("demo-a", ["*@gmail.com"]),
                 access_admin.change_members("demo-a", ["bob@example"]),
                 access_admin.change_members("demo-z", ["erin@example.com"]),  # no such workspace
                 access_admin.change_members("../x", ["erin@example.com"]),
                 access_admin.change_members("demo-a")]
        for result in cases:
            self.assertFalse(result["ok"], result)
        self.assertEqual(self.writes(), [])

    def test_member_cannot_change_access(self):
        os.environ["LOCAL_DEV_USER"] = BOB
        for result in (access_admin.change_members("demo-a", ["erin@example.com"]),
                       access_admin.change_admins(["erin@example.com"])):
            self.assertEqual(result["message"], authz.ADMIN_ONLY_ACCESS_MESSAGE)
        self.assertEqual(self.gh.calls, [])

    def test_the_fresh_list_decides_not_the_cached_one(self):
        os.environ["LOCAL_DEV_USER"] = DANA
        self.gh.refs["main"] = self.gh._commit(self.gh._tree(
            {"access.json": self.gh._blob(json.dumps({**LIST, "admins": [ALICE]}))}), [])
        result = access_admin.change_admins(["erin@example.com"])
        self.assertEqual(result["message"], authz.ADMIN_ONLY_ACCESS_MESSAGE)
        self.assertEqual(self.writes(), [])

    def test_delete_removes_the_entry_in_the_same_commit(self):
        self.assertTrue(wa.delete_workspace("demo-a", "demo-a")["ok"])
        files = self.gh.files_at(self.branch("delete", "demo-a"))
        self.assertNotIn("demo-a", parse_access(files["access.json"]).workspaces)
        self.assertIn("default", parse_access(files["access.json"]).workspaces)
        self.assertEqual(sum(1 for c in self.writes() if c[1] == "git/commits"), 1)
        self.assertIn("removes the access list entry", self.gh.prs[0]["body"])


class MissingFileGitHubTests(workspace_tests.GitHubCase):
    def setUp(self):
        super().setUp()
        env(self, control="off", user="")

    def test_first_admin_creates_the_file(self):
        result = access_admin.change_admins([ALICE])
        self.assertTrue(result["ok"], result["message"])
        branch = next(r for r in self.gh.refs if r.startswith("access/"))
        self.assertEqual(parse_access(self.gh.files_at(branch)["access.json"]).admins, (ALICE,))
        self.assertIn("Changed-by: unknown (access control off)", self.gh.prs[0]["body"])

    def test_members_need_an_admin_first(self):
        result = access_admin.change_members("demo-a", [BOB])
        self.assertEqual(result["message"], access_admin.NEED_ADMIN_MESSAGE)
        self.assertEqual(self.writes(), [])


class BrokenFileGitHubTests(workspace_tests.GitHubCase):
    files = {**workspace_tests.BASE_FILES, "access.json": "{"}

    def setUp(self):
        super().setUp()
        env(self, control="off")

    def test_a_broken_file_is_not_overwritten(self):
        result = access_admin.change_admins([ALICE])
        self.assertEqual(result["message"], authz.BROKEN_LIST_EDIT_MESSAGE)
        self.assertEqual(self.writes(), [])

    def test_delete_still_works_and_leaves_the_file_alone(self):
        self.assertTrue(wa.delete_workspace("demo-a", "demo-a")["ok"])
        self.assertEqual(self.gh.files_at(self.branch("delete", "demo-a"))["access.json"], "{")


class Conflict(Exception):
    code = 412  # what google.api_core.exceptions.PreconditionFailed carries


class GcsTests(unittest.TestCase):
    def setUp(self):
        env(self)
        self.objects = {"demo-a/repo.json": ("{}", 1), "demo-a/login.json": ("{}", 1),
                        access_store.ACCESS_BLOB: (json.dumps(LIST), 7)}
        self.race = False
        self.writes = []

        def blob(name):
            b = MagicMock()
            b.name = name
            b.size = len(self.objects.get(name, ("", 0))[0])
            b.generation = self.objects.get(name, ("", 0))[1]
            b.download_as_bytes.side_effect = lambda **_: self.objects[name][0].encode()

            def upload(data, content_type=None, if_generation_match=None):
                data = data.decode() if isinstance(data, bytes) else data
                current = self.objects.get(name, ("", 0))[1]
                if self.race and name == access_store.ACCESS_BLOB:
                    current += 1  # somebody else wrote in between
                if if_generation_match is not None and if_generation_match != current:
                    raise Conflict("412")
                self.writes.append((name, if_generation_match))
                self.objects[name] = (data, current + 1)

            b.upload_from_string.side_effect = upload
            b.delete.side_effect = lambda: self.objects.pop(name)
            return b

        bucket = MagicMock()
        bucket.blob.side_effect = blob
        bucket.get_blob.side_effect = lambda name, **_: blob(name) if name in self.objects else None
        bucket.list_blobs.side_effect = lambda prefix=None, delimiter=None: [
            blob(n) for n in sorted(self.objects) if n.startswith(prefix or "")]
        out = StringIO()
        redirect = redirect_stdout(out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.out = out
        for patcher in (patch.object(storage, "GITHUB_CONFIGURED", False),
                        patch.object(gcp, "get_bucket", return_value=bucket),
                        patch.object(gcp, "listWorkspaceFolders", return_value=["_access", "demo-a"]),
                        patch.object(access_store, "invalidate")):
            mock = patcher.start()
            self.addCleanup(patcher.stop)
        self.invalidate = mock

    def audit(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines() if line.startswith('{"event"')]

    def saved(self):
        return parse_access(self.objects[access_store.ACCESS_BLOB][0])

    def test_write_is_immediate_with_generation_history_and_audit(self):
        result = access_admin.change_members("demo-a", ["erin@example.com"], removed=[BOB])
        self.assertTrue(result["ok"] and result["applied"], result["message"])
        self.assertEqual(self.saved().members("demo-a"), ("erin@example.com",))
        self.assertIn((access_store.ACCESS_BLOB, 7), self.writes)
        history = [n for n in self.objects if n.startswith("_access/history/")]
        self.assertEqual(len(history), 1)
        self.assertEqual(parse_access(self.objects[history[0]][0]).members("demo-a"), (BOB,))
        line = self.audit()[-1]
        self.assertEqual((line["event"], line["actor"], line["action"], line["workspace"], line["added"],
                          line["removed"], line["result"], line["mode"]),
                         ("access_audit", ALICE, "access.members.edit", "demo-a", ["erin@example.com"],
                          [BOB], "ok", "gcs"))
        self.invalidate.assert_called()

    def test_generation_conflict(self):
        self.race = True
        result = access_admin.change_admins(["erin@example.com"])
        self.assertEqual((result["ok"], result["message"]), (False, access_admin.CONFLICT_MESSAGE))
        self.assertEqual(self.saved().admins, (ALICE, DANA))
        self.assertEqual((self.audit()[-1]["action"], self.audit()[-1]["result"]),
                         ("access.admins.edit", "error"))
        self.invalidate.assert_called()

    def test_missing_file_is_created_only_if_still_missing(self):
        del self.objects[access_store.ACCESS_BLOB]
        os.environ["ACCESS_CONTROL"] = "off"
        self.assertTrue(access_admin.change_admins([ALICE])["ok"])
        self.assertEqual(self.writes, [(access_store.ACCESS_BLOB, 0)])

    def test_delete_removes_the_entry(self):
        result = wa.delete_workspace("demo-a", "demo-a")
        self.assertTrue(result["ok"], result["message"])
        self.assertNotIn("demo-a", self.saved().workspaces)
        self.assertEqual([n for n in self.objects if n.startswith("demo-a/")], [])

    def test_delete_with_a_conflict_deletes_nothing(self):
        self.race = True
        result = wa.delete_workspace("demo-a", "demo-a")
        self.assertFalse(result["ok"])
        self.assertIn("nothing was deleted", result["message"])
        self.assertIn("demo-a/repo.json", self.objects)
        self.assertEqual(self.saved().members("demo-a"), (BOB,))

    def test_the_access_folder_is_not_a_folder_warning(self):
        from helpers import workspace_stats
        with patch.object(workspace_stats, "bucket_folders", return_value=["_access", "demo-a"]):
            self.assertEqual(workspace_stats.folder_problems(["default", "demo-a"]), {"invalid": []})


if __name__ == "__main__":
    unittest.main()
