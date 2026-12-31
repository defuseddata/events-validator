import base64
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import github, storage, workspace_admin as wa

API = "https://api.github.com/repos/o/r/"


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)


class FakeGitHub:
    """A repository in memory that answers the Git Data, refs and pulls endpoints the module uses."""

    def __init__(self, files, prs=None, fail=None):
        self.blobs = {}
        self.commits = {}
        self.trees = {}
        self.refs = {}
        self.prs = list(prs or [])
        self.fail = fail or {}  # (method, path-prefix) -> status
        self.calls = []
        self.refs["main"] = self._commit(self._tree({p: self._blob(c) for p, c in files.items()}), [])

    def _blob(self, content):
        sha = f"b{len(self.blobs)}"
        self.blobs[sha] = content
        return sha

    def _tree(self, files):
        sha = f"t{len(self.trees)}"
        self.trees[sha] = dict(files)
        return sha

    def _commit(self, tree, parents, message="init"):
        sha = f"c{len(self.commits)}"
        self.commits[sha] = {"tree": tree, "parents": parents, "message": message}
        return sha

    def files_at(self, ref):
        tree = self.trees[self.commits[self.refs[ref]]["tree"]]
        return {p: self.blobs[s] for p, s in tree.items()}

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        path = url[len(API):]
        self.calls.append((method, path, json, params))
        for (m, prefix), status in self.fail.items():
            if m == method and path.startswith(prefix):
                return FakeResponse(status, {"message": f"forced {status}"})
        if method == "GET" and path.startswith("git/ref/heads/"):
            ref = path[len("git/ref/heads/"):]
            return FakeResponse(200, {"object": {"sha": self.refs[ref]}}) if ref in self.refs else FakeResponse(404, {})
        if method == "GET" and path.startswith("git/commits/"):
            return FakeResponse(200, {"tree": {"sha": self.commits[path.split("/")[-1]]["tree"]}})
        if method == "GET" and path.startswith("git/trees/"):
            tree = self.trees[path.split("/")[-1]]
            if not (params or {}).get("recursive"):
                tree = {p: s for p, s in tree.items() if "/" not in p}  # top level only
            return FakeResponse(200, {"truncated": False, "tree": [
                {"path": p, "type": "blob", "mode": "100644", "sha": s} for p, s in tree.items()]})
        if method == "GET" and path.startswith("git/blobs/"):
            content = self.blobs[path.split("/")[-1]]
            return FakeResponse(200, {"content": base64.b64encode(content.encode()).decode()})
        if method == "POST" and path == "git/trees":
            files = dict(self.trees[json["base_tree"]])
            for c in json["tree"]:
                if "content" in c:
                    files[c["path"]] = self._blob(c["content"])
                elif c.get("sha") is None:
                    files.pop(c["path"], None)
                else:
                    files[c["path"]] = c["sha"]
            return FakeResponse(201, {"sha": self._tree(files)})
        if method == "POST" and path == "git/commits":
            return FakeResponse(201, {"sha": self._commit(json["tree"], json["parents"], json["message"])})
        if method == "POST" and path == "git/refs":
            name = json["ref"][len("refs/heads/"):]
            if name in self.refs:
                return FakeResponse(422, {"message": "Reference already exists"})
            self.refs[name] = json["sha"]
            return FakeResponse(201, {})
        if method == "DELETE" and path.startswith("git/refs/heads/"):
            self.refs.pop(path[len("git/refs/heads/"):], None)
            return FakeResponse(204, {})
        if method == "POST" and path == "pulls":
            pr = {"number": 100 + len(self.prs), "state": "open", "title": json["title"], "body": json["body"],
                  "head": {"ref": json["head"]}, "base": {"ref": json["base"]},
                  "html_url": f"https://github.com/o/r/pull/{100 + len(self.prs)}"}
            self.prs.append(pr)
            return FakeResponse(201, pr)
        if method == "PATCH" and path.startswith("pulls/"):
            pr = next(p for p in self.prs if p["number"] == int(path.split("/")[1]))
            pr.update(json)
            return FakeResponse(200, pr)
        if method == "GET" and path == "pulls":
            page = int(params.get("page", 1))
            open_prs = [p for p in self.prs if p.get("state", "open") == "open"]
            return FakeResponse(200, open_prs[(page - 1) * 100: page * 100])
        raise AssertionError(f"unexpected call {method} {path}")


BASE_FILES = {
    "README.md": "readme\n",
    "schemas/purchase.json": '{"event_name": {"value": "purchase"}}',
    "schemas/view_item.json": '{"event_name": {"value": "view_item"}}',
    "schemas/repo.json": '{"currency": {}}',
    "schemas/demo-a/repo.json": "{}",
    "schemas/demo-a/login.json": '{"event_name": {"value": "login"}}',
    "schemas/demo-a/archive/old.json": "{}",
    "workspaces.json": json.dumps({"workspaces": [{"id": "demo-a", "name": "Demo A", "owner": "team-a"}],
                                   "note": "kept"}),
}


class GitHubCase(unittest.TestCase):
    files = BASE_FILES
    prs = None
    fail = None

    def setUp(self):
        self.gh = FakeGitHub(self.files, self.prs, self.fail)
        self.patches = [
            patch.object(github, "SCHEMA_REPO_OWNER", "o"), patch.object(github, "SCHEMA_REPO_NAME", "r"),
            patch.object(github, "SCHEMA_REPO_PATH", "schemas"), patch.object(github, "DEFAULT_BRANCH", "main"),
            patch.object(github, "GITHUB_TOKEN", "t"), patch.object(storage, "GITHUB_CONFIGURED", True),
            patch.object(wa.requests, "request", side_effect=self.gh.request),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def main_unchanged(self):
        self.assertEqual(self.gh.files_at("main"), self.files)

    def writes(self):
        return [c for c in self.gh.calls if c[0] != "GET"]

    def ws_json(self, ref):
        return json.loads(self.gh.files_at(ref)["workspaces.json"])

    def branch(self, action, ws_id):
        """The one request branch of this kind (names carry a timestamp)."""
        found = [r for r in self.gh.refs if r.startswith(f"workspace/{action}/{ws_id}/")]
        self.assertEqual(len(found), 1, found)
        return found[0]


class ValidationTests(unittest.TestCase):
    def test_ids(self):
        self.assertIsNone(wa.check_id("demo-c"))
        self.assertIsNone(wa.check_id("a_1"))
        for bad in ("", None, "default", "Demo", "-x", "a/b", "a" * 64, "web shop", "demo\n"):
            with self.subTest(bad=bad):
                self.assertIsNotNone(wa.check_id(bad))

    def test_names(self):
        self.assertEqual(wa.clean_name("  Demo C · landing  "), ("Demo C · landing", None))
        for bad in ("", "   ", None, "a\nb", "x" * 81):
            with self.subTest(bad=bad):
                self.assertIsNotNone(wa.clean_name(bad)[1])

    def test_branch_names_are_unique_per_request_and_round_trip(self):
        from datetime import datetime, timezone
        at = datetime(2026, 12, 28, 15, 30, 12, tzinfo=timezone.utc)
        self.assertEqual(wa.branch_for("create", "demo-c", at), "workspace/create/demo-c/20261228-153012")
        self.assertEqual(wa.parse_branch("workspace/delete/demo-c/20261228-153012"), ("delete", "demo-c"))
        self.assertEqual(wa.parse_branch("workspace/rename-demo-c"), ("rename", "demo-c"))  # first version
        for bad in ("feature/x", "workspace/move/demo-c/20261228-153012", "workspace/create/Demo/20261228-153012",
                    "workspace/create/demo-c/today"):
            with self.subTest(bad=bad):
                self.assertIsNone(wa.parse_branch(bad))


class CreateGitHubTests(GitHubCase):
    def test_empty_workspace_is_one_commit_on_a_new_branch_with_a_pr(self):
        r = wa.create_workspace("demo-c", "  Demo C  ")
        self.assertTrue(r["ok"], r["message"])
        self.assertFalse(r["applied"])
        self.assertEqual(r["url"], "https://github.com/o/r/pull/100")
        self.main_unchanged()
        files = self.gh.files_at(self.branch("create", "demo-c"))
        self.assertEqual(files["schemas/demo-c/repo.json"], "{}\n")
        self.assertNotIn("schemas/demo-c/purchase.json", files)
        self.assertEqual(self.ws_json(self.branch("create", "demo-c")), {
            "workspaces": [{"id": "demo-a", "name": "Demo A", "owner": "team-a"},
                           {"id": "demo-c", "name": "Demo C"}],
            "note": "kept"})
        self.assertEqual(sum(1 for c in self.writes() if c[1] == "git/commits"), 1)
        pr = self.gh.prs[0]
        self.assertEqual((pr["head"]["ref"], pr["base"]["ref"]), (self.branch("create", "demo-c"), "main"))
        self.assertIn("/eventsValidator/demo-c", pr["body"])

    def test_copy_of_default_reuses_blobs_and_skips_other_workspaces(self):
        r = wa.create_workspace("demo-c", "Demo C", copy_default=True)
        self.assertTrue(r["ok"], r["message"])
        files = self.gh.files_at(self.branch("create", "demo-c"))
        self.assertEqual(files["schemas/demo-c/purchase.json"], BASE_FILES["schemas/purchase.json"])
        self.assertEqual(files["schemas/demo-c/view_item.json"], BASE_FILES["schemas/view_item.json"])
        self.assertEqual(files["schemas/demo-c/repo.json"], BASE_FILES["schemas/repo.json"])
        self.assertNotIn("schemas/demo-c/login.json", files)
        self.assertNotIn("schemas/demo-c/workspaces.json", files)
        tree_call = next(c for c in self.writes() if c[1] == "git/trees")
        copies = [c for c in tree_call[2]["tree"] if c["path"].startswith("schemas/demo-c/") and "sha" in c]
        self.assertEqual(len(copies), 3)  # by blob sha, no content sent
        self.assertIn("3 files", self.gh.prs[0]["body"])

    def test_listed_id_is_refused(self):
        r = wa.create_workspace("demo-a", "X")
        self.assertFalse(r["ok"])
        self.assertIn("already exists", r["message"])
        self.assertEqual(self.writes(), [])
        self.main_unchanged()

    def test_invalid_and_default_ids_never_touch_github(self):
        for ws_id in ("default", "Bad", ""):
            self.assertFalse(wa.create_workspace(ws_id, "X")["ok"])
        self.assertEqual(self.gh.calls, [])

    def test_empty_name_is_refused(self):
        r = wa.create_workspace("demo-c", "   ")
        self.assertFalse(r["ok"])
        self.assertEqual(self.writes(), [])

    def test_only_one_request_waits_at_a_time(self):
        self.assertTrue(wa.create_workspace("demo-c", "Demo C")["ok"])
        r = wa.create_workspace("demo-d", "Demo D")
        self.assertFalse(r["ok"])
        self.assertIn("Another workspace request (create `demo-c`)", r["message"])
        self.assertIn("pull/100", r["message"])
        self.assertIn("Another workspace request", wa.delete_workspace("demo-a", "demo-a")["message"])
        self.assertEqual(len(self.gh.prs), 1)

    def test_second_request_for_the_same_id_is_refused(self):
        self.assertTrue(wa.create_workspace("demo-c", "Demo C")["ok"])
        r = wa.create_workspace("demo-c", "Demo C again")
        self.assertFalse(r["ok"])
        self.assertIn("already waiting", r["message"])
        self.assertIn("pull/100", r["message"])
        self.assertEqual(len(self.gh.prs), 1)


class CopyWithoutDefaultRegistryTests(GitHubCase):
    files = {k: v for k, v in BASE_FILES.items() if k != "schemas/repo.json"}

    def test_copy_adds_an_empty_registry_when_default_has_none(self):
        self.assertTrue(wa.create_workspace("demo-c", "Demo C", copy_default=True)["ok"])
        files = self.gh.files_at(self.branch("create", "demo-c"))
        self.assertEqual(files["schemas/demo-c/repo.json"], "{}\n")
        self.assertIn("schemas/demo-c/purchase.json", files)
        self.assertIn("a copy of the 2 files", self.gh.prs[0]["body"])


class CopyFromRepoRootTests(GitHubCase):
    """SCHEMA_REPO_PATH="": default's schemas sit next to the app's own files."""

    files = {"purchase.json": "{}", "repo.json": "{}",
             "access.json": '{"version": 1, "admins": ["a@example.com"], "workspaces": {}}',
             "workspaces.json": '{"workspaces": []}'}

    def test_the_copy_leaves_the_app_files_behind(self):
        with patch.object(github, "SCHEMA_REPO_PATH", ""):
            r = wa.create_workspace("demo-c", "Demo C", copy_default=True)
        self.assertTrue(r["ok"], r["message"])
        files = self.gh.files_at(self.branch("create", "demo-c"))
        self.assertEqual(sorted(p for p in files if p.startswith("demo-c/")),
                         ["demo-c/purchase.json", "demo-c/repo.json"])


class RaceTests(GitHubCase):
    """Two admins pass the "one request at a time" check in the same moment."""

    def test_the_newer_of_two_racing_requests_is_withdrawn(self):
        self.gh.prs.append({"number": 50, "state": "open", "title": "Create workspace demo-d",
                            "head": {"ref": "workspace/create/demo-d/20261228-120000"},
                            "html_url": "https://github.com/o/r/pull/50"})
        with patch.object(wa, "_blocked_by_pending", return_value=None):  # both passed the check
            r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertIn("same moment", r["message"])
        self.assertIn("pull/50", r["message"])
        mine = next(p for p in self.gh.prs if p["number"] != 50)
        self.assertEqual(mine["state"], "closed")
        self.assertFalse([b for b in self.gh.refs if b.startswith("workspace/create/demo-c/")])
        self.main_unchanged()

    def test_the_older_one_stays(self):
        self.gh.prs.append({"number": 999, "state": "open", "title": "Create workspace demo-d",
                            "head": {"ref": "workspace/create/demo-d/20261228-120000"},
                            "html_url": "https://github.com/o/r/pull/999"})
        with patch.object(wa, "_blocked_by_pending", return_value=None):
            r = wa.create_workspace("demo-c", "Demo C")
        self.assertTrue(r["ok"], r["message"])


class CreateFolderWithoutEntryTests(GitHubCase):
    files = {**BASE_FILES, "schemas/demo-z/repo.json": "{}"}

    def test_folder_without_entry_counts_as_existing(self):
        r = wa.create_workspace("demo-z", "Z")
        self.assertFalse(r["ok"])
        self.assertIn("already exists", r["message"])


class CreateWithoutWorkspacesFileTests(GitHubCase):
    files = {k: v for k, v in BASE_FILES.items() if k != "workspaces.json"}

    def test_creates_the_file(self):
        self.assertTrue(wa.create_workspace("demo-c", "Demo C")["ok"])
        self.assertEqual(self.ws_json(self.branch("create", "demo-c")), {"workspaces": [{"id": "demo-c", "name": "Demo C"}]})


class BrokenWorkspacesFileTests(GitHubCase):
    files = {**BASE_FILES, "workspaces.json": json.dumps([{"id": "demo-a"}])}

    def test_wrong_shape_is_an_error_and_nothing_is_written(self):
        r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertIn("unexpected shape", r["message"])
        self.assertEqual(self.writes(), [])


class StaleBranchTests(GitHubCase):
    def test_branches_of_finished_requests_do_not_block_new_ones(self):
        # GitHub keeps head branches after a merge or close unless auto-delete is on (the sandbox: off).
        self.gh.refs["workspace/rename/demo-a/20261201-090000"] = self.gh.refs["main"]
        self.gh.refs["workspace/rename-demo-a"] = self.gh.refs["main"]  # first-version name
        r = wa.rename_workspace("demo-a", "Demo A again")
        self.assertTrue(r["ok"], r["message"])

    def test_same_second_collision_asks_to_retry(self):
        self.gh.refs["workspace/create/demo-c/20261228-153012"] = self.gh.refs["main"]
        with patch.object(wa, "branch_for", return_value="workspace/create/demo-c/20261228-153012"):
            r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertIn("Try again", r["message"])
        self.assertEqual(self.gh.prs, [])


class PullRequestFailsTests(GitHubCase):
    fail = {("POST", "pulls"): 403}

    def test_branch_is_removed_when_the_pr_cannot_be_opened(self):
        r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertFalse([r for r in self.gh.refs if r.startswith("workspace/")])
        self.main_unchanged()


class TokenRejectedTests(GitHubCase):
    fail = {("GET", "git/ref/"): 401}

    def test_auth_problem_is_explained_not_raised(self):
        r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertIn("token", r["message"].lower())


class NonObjectErrorBodyTests(GitHubCase):
    def test_json_null_error_body_gives_a_message_not_an_exception(self):
        original = self.gh.request

        def null_body(method, url, **kw):
            if method == "POST" and url.endswith("git/trees"):
                return FakeResponse(502, None)
            return original(method, url, **kw)

        with patch.object(wa.requests, "request", side_effect=null_body):
            r = wa.create_workspace("demo-c", "Demo C")
        self.assertFalse(r["ok"])
        self.assertIn("Could not create the workspace: HTTPError", r["message"])


class PendingTests(GitHubCase):
    prs = [{"number": 7, "title": "Delete workspace demo-a", "head": {"ref": "workspace/delete-demo-a"},
            "html_url": "https://github.com/o/r/pull/7"},
           {"number": 8, "title": "Add purchase", "head": {"ref": "feature/purchase"},
            "html_url": "https://github.com/o/r/pull/8"}]

    def test_lists_only_workspace_requests(self):
        self.assertEqual(wa.pending_requests(), [{"action": "delete", "id": "demo-a", "title": "Delete workspace demo-a",
                                                  "url": "https://github.com/o/r/pull/7", "number": 7}])

    def test_pending_request_blocks_rename_and_delete(self):
        self.assertIn("already waiting", wa.rename_workspace("demo-a", "New")["message"])
        self.assertIn("already waiting", wa.delete_workspace("demo-a", "demo-a")["message"])
        self.assertEqual(self.writes(), [])

    def test_pagination(self):
        self.gh.prs = [{"number": i, "title": "t", "head": {"ref": f"feature/{i}"}, "html_url": "u"} for i in range(100)]
        self.gh.prs.append({"number": 200, "title": "t", "head": {"ref": "workspace/create/x/20261228-120000"}, "html_url": "u"})
        self.assertEqual([p["id"] for p in wa.pending_requests()], ["x"])


class RenameTests(GitHubCase):
    def test_only_the_name_changes(self):
        r = wa.rename_workspace("demo-a", " Demo A · web shop ")
        self.assertTrue(r["ok"], r["message"])
        ref = self.branch("rename", "demo-a")
        files = self.gh.files_at(ref)
        self.assertEqual(self.ws_json(ref), {
            "workspaces": [{"id": "demo-a", "name": "Demo A · web shop", "owner": "team-a"}], "note": "kept"})
        self.assertEqual({k: v for k, v in files.items() if k != "workspaces.json"},
                         {k: v for k, v in BASE_FILES.items() if k != "workspaces.json"})
        self.main_unchanged()
        tree_reads = [c for c in self.gh.calls if c[0] == "GET" and c[1].startswith("git/trees/")]
        self.assertEqual([c[3] for c in tree_reads], [None])  # top level only, no recursive listing

    def test_refusals(self):
        self.assertIn("cannot be renamed", wa.rename_workspace("default", "X")["message"])
        self.assertIn("no workspace", wa.rename_workspace("demo-q", "X")["message"])
        self.assertIn("already the workspace's name", wa.rename_workspace("demo-a", "Demo A")["message"])
        self.assertIn("Enter a name", wa.rename_workspace("demo-a", " ")["message"])
        self.assertEqual(self.writes(), [])


class DeleteTests(GitHubCase):
    def test_removes_the_whole_folder_and_the_entry(self):
        r = wa.delete_workspace("demo-a", "demo-a")
        self.assertTrue(r["ok"], r["message"])
        ref = self.branch("delete", "demo-a")
        files = self.gh.files_at(ref)
        self.assertFalse([p for p in files if p.startswith("schemas/demo-a/")])  # archive/ too
        self.assertEqual(self.ws_json(ref), {"workspaces": [], "note": "kept"})
        self.assertEqual(files["schemas/purchase.json"], BASE_FILES["schemas/purchase.json"])
        body = self.gh.prs[0]["body"]
        self.assertIn("and its 1 schema.", body)  # login.json; archive/old.json is not a schema the validator reads
        self.assertIn("Merge no other changes to `demo-a`", body)
        self.main_unchanged()

    def test_refusals(self):
        self.assertIn("cannot be deleted", wa.delete_workspace("default", "default")["message"])
        self.assertIn("Type `demo-a`", wa.delete_workspace("demo-a", "demo-b")["message"])
        self.assertIn("no workspace", wa.delete_workspace("demo-q", "demo-q")["message"])
        self.assertEqual(self.writes(), [])


class DeleteFolderWithoutEntryTests(GitHubCase):
    files = {**BASE_FILES, "schemas/demo-z/repo.json": "{}", "schemas/demo-z/a.json": "{}"}

    def test_workspaces_json_is_left_alone(self):
        self.assertTrue(wa.delete_workspace("demo-z", "demo-z")["ok"])
        tree_call = next(c for c in self.writes() if c[1] == "git/trees")
        self.assertEqual(sorted(c["path"] for c in tree_call[2]["tree"]), ["schemas/demo-z/a.json", "schemas/demo-z/repo.json"])


class GcsTests(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.object(storage, "GITHUB_CONFIGURED", False)]
        for p in self.patches:
            p.start()
        self.objects = {"purchase.json": "{}", "repo.json": "{}", "notes.txt": "x",
                        "demo-a/repo.json": "{}", "demo-a/login.json": "{}"}
        bucket = MagicMock()
        bucket.get_blob.return_value = None  # no access list

        def blob_obj(name):
            b = MagicMock()
            b.name = name
            b.exists.side_effect = lambda: name in self.objects
            b.upload_from_string.side_effect = lambda data, content_type=None: self.objects.__setitem__(name, data)
            b.delete.side_effect = lambda: self.objects.pop(name)
            return b

        def list_blobs(prefix=None, delimiter=None):
            names = [n for n in self.objects if (prefix is None or n.startswith(prefix))]
            if delimiter and prefix is None:
                names = [n for n in names if "/" not in n]
            return [blob_obj(n) for n in names]

        bucket.blob.side_effect = blob_obj
        bucket.list_blobs.side_effect = list_blobs
        bucket.copy_blob.side_effect = lambda b, _bucket, new: self.objects.__setitem__(new, self.objects[b.name])
        from helpers import gcp
        self.patches += [patch.object(gcp, "get_bucket", return_value=bucket),
                         patch.object(gcp, "listWorkspaceFolders",
                                      side_effect=lambda: sorted({n.split("/")[0] for n in self.objects if "/" in n})),
                         patch.object(gcp, "repo_file_name", "repo.json")]
        for p in self.patches[1:]:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_create_empty_is_applied_at_once(self):
        r = wa.create_workspace("demo-c", "ignored in GCS")
        self.assertTrue(r["ok"] and r["applied"])
        self.assertEqual(self.objects["demo-c/repo.json"], "{}")
        self.assertEqual([n for n in self.objects if n.startswith("demo-c/")], ["demo-c/repo.json"])

    def test_create_copy_takes_root_json_only(self):
        self.assertTrue(wa.create_workspace("demo-c", "", copy_default=True)["ok"])
        self.assertEqual(sorted(n for n in self.objects if n.startswith("demo-c/")),
                         ["demo-c/purchase.json", "demo-c/repo.json"])

    def test_existing_folder_is_refused(self):
        self.assertIn("already exists", wa.create_workspace("demo-a", "")["message"])

    def test_failed_copy_leaves_no_half_built_workspace(self):
        from helpers import gcp
        bucket = gcp.get_bucket()
        calls = {"n": 0}

        def flaky(blob, _bucket, new):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("quota exceeded")
            self.objects[new] = self.objects[blob.name]

        bucket.copy_blob.side_effect = flaky
        before = dict(self.objects)
        r = wa.create_workspace("demo-c", "", copy_default=True)
        self.assertFalse(r["ok"])
        self.assertIn("quota exceeded", r["message"])
        self.assertEqual(self.objects, before)  # the one file copied before the failure is gone again
        bucket.copy_blob.side_effect = lambda b, _b, new: self.objects.__setitem__(new, self.objects[b.name])
        self.assertTrue(wa.create_workspace("demo-c", "", copy_default=True)["ok"])  # a retry works

    def test_delete_removes_every_object_of_the_folder_only(self):
        r = wa.delete_workspace("demo-a", "demo-a")
        self.assertTrue(r["ok"] and r["applied"])
        self.assertEqual(sorted(self.objects), ["notes.txt", "purchase.json", "repo.json"])

    def test_delete_removes_the_registry_last(self):
        order = []
        from helpers import gcp
        bucket = gcp.get_bucket()
        original = bucket.list_blobs.side_effect

        def listing(prefix=None, delimiter=None):
            blobs = original(prefix=prefix, delimiter=delimiter)
            for b in blobs:
                b.delete.side_effect = (lambda name: (lambda: (order.append(name), self.objects.pop(name))))(b.name)
            return sorted(blobs, key=lambda b: b.name, reverse=True)  # repo.json listed first

        bucket.list_blobs.side_effect = listing
        self.assertTrue(wa.delete_workspace("demo-a", "demo-a")["ok"])
        self.assertEqual(order[-1], "demo-a/repo.json")

    def test_delete_stopped_halfway_says_how_far_and_can_be_finished(self):
        from helpers import gcp
        bucket = gcp.get_bucket()
        original = bucket.list_blobs.side_effect
        state = {"fail": True}

        def listing(prefix=None, delimiter=None):
            blobs = original(prefix=prefix, delimiter=delimiter)
            for b in blobs:
                if b.name == "demo-a/repo.json" and state["fail"]:
                    b.delete.side_effect = RuntimeError("503 backend error")
            return blobs

        bucket.list_blobs.side_effect = listing
        r = wa.delete_workspace("demo-a", "demo-a")
        self.assertFalse(r["ok"])
        self.assertIn("Deleted 1 of 2 files", r["message"])
        self.assertIn("Run the delete again", r["message"])
        self.assertIn("demo-a/repo.json", self.objects)  # the registry is the one left
        state["fail"] = False
        self.assertTrue(wa.delete_workspace("demo-a", "demo-a")["ok"])
        self.assertFalse([n for n in self.objects if n.startswith("demo-a/")])

    def test_delete_unknown_and_rename(self):
        self.assertIn("no workspace", wa.delete_workspace("demo-q", "demo-q")["message"])
        self.assertIn("not available", wa.rename_workspace("demo-a", "X")["message"])


if __name__ == "__main__":
    unittest.main()
