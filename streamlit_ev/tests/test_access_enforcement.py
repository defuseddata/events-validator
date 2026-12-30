"""Access control wired into the app: every write refuses, signatures, the gate and the screens."""

import ast
import json
import os
import pathlib
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

from helpers import (access_store, audit, authz, context_bar, environment, gcp, github, storage,
                     sync_status, workspace_admin, workspace_stats)
from helpers.access_model import parse_access

LIST = parse_access(json.dumps({
    "version": 1,
    "admins": ["alice@example.com"],
    "workspaces": {"default": {"members": []},
                   "demo-a": {"members": ["bob@example.com"]},
                   "demo-b": {"members": ["carol@example.com", "anna@example.com"]},
                   "team-a": {"members": ["anna@example.com"]}},
}))
WORKSPACES = [{"id": i, "name": i} for i in ("default", "demo-a", "demo-b", "team-a")]
BOB, ALICE, EVE, BOSS = "bob@example.com", "alice@example.com", "eve@example.org", "root@example.org"
ANNA = "anna@example.com"
BRANCHES = ["main", "demo-a/new", "demo-b/theirs", "workspace/create/demo-c/20261229-100000", "old-branch"]


class Base(unittest.TestCase):
    """Access control on, the person given by LOCAL_DEV_USER, no network and no bucket."""

    user = BOB
    control = "enforced"

    def setUp(self):
        self.env = patch.dict(os.environ, {
            "ACCESS_CONTROL": self.control, "LOCAL_DEV_USER": self.user, "BREAK_GLASS_ADMINS": BOSS,
            "IAP_AUDIENCE": "", "K_SERVICE": "", "ALLOW_SAVE_TO_DEFAULT_BRANCH": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.state = access_store.AccessState(access_store.OK, access=LIST)
        self.patch(access_store, "load", side_effect=lambda: self.state)
        self.patch(github, "SCHEMA_REPO_OWNER", "o")
        self.patch(github, "SCHEMA_REPO_NAME", "r")
        self.patch(github, "DEFAULT_BRANCH", "main")
        self.patch(github, "GITHUB_TOKEN", "t")
        out = StringIO()
        redirect = redirect_stdout(out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.out = out

    def patch(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock

    def workspace(self, ws):
        self.patch(authz, "get_current_workspace", return_value=ws)
        self.patch(github, "get_current_workspace", return_value=ws)
        self.patch(gcp, "get_current_workspace", return_value=ws)

    def audit_lines(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines() if line.startswith('{"event"')]


class GitHubWriteTests(Base):
    def setUp(self):
        super().setUp()
        self.put = self.patch(github.requests, "put")
        self.post = self.patch(github.requests, "post")
        self.patch(github.requests, "get", return_value=MagicMock(
            status_code=200, json=MagicMock(return_value={"object": {"sha": "s"}, "sha": "s"})))
        # The deleted-workspace check has its own tests (test_workspace_deleted).
        self.patch(github, "deleted_workspace_refusal", return_value=None)

    def writers(self, branch):
        """Every GitHub write of the app, aimed at `branch`."""
        return {
            "write_schema": lambda: github.write_schema("purchase", {}, branch)[:2],
            "write_repo_json": lambda: github.write_repo_json({}, branch),
            "write_multiple": lambda: (lambda n, e: (n > 0, e))(*github.write_multiple_schemas({"a": {}}, branch)),
            "create_branch": lambda: github.create_branch(branch, "main"),
            "create_pull_request": lambda: github.create_pull_request("t", "b", branch)[:2],
        }

    def assert_all(self, branch, allowed):
        for name, call in self.writers(branch).items():
            with self.subTest(name=name, branch=branch):
                self.put.reset_mock()
                self.post.reset_mock()
                ok, _ = call()
                self.assertEqual(ok, allowed)
                if not allowed:
                    self.put.assert_not_called()
                    self.post.assert_not_called()

    def test_member_writes_only_to_own_prefix(self):
        self.workspace("demo-a")
        self.assert_all("demo-a/new", True)
        for branch in ("main", "demo-b/x", "old-branch", "demo-a", "demo-a/", "workspace/x", "access/x"):
            self.assert_all(branch, False)

    def test_member_of_another_workspace_is_refused(self):
        self.workspace("demo-b")
        self.assert_all("demo-b/x", False)

    def test_admin_and_break_glass_write_anywhere_but_technical(self):
        self.workspace("demo-b")
        for user in (ALICE, BOSS):
            os.environ["LOCAL_DEV_USER"] = user
            self.assert_all("old-branch", True)
            self.assert_all("workspace/x", False)

    def test_closed_list_refuses_members_not_break_glass(self):
        self.workspace("demo-a")
        self.state = access_store.AccessState(access_store.UNAVAILABLE)
        self.assert_all("demo-a/new", False)
        os.environ["LOCAL_DEV_USER"] = BOSS
        self.assert_all("demo-a/new", True)

    def test_no_identity(self):
        self.workspace("demo-a")
        os.environ["LOCAL_DEV_USER"] = ""
        self.assert_all("demo-a/new", False)

    def test_member_cannot_branch_from_a_foreign_branch(self):
        self.workspace("demo-a")
        ok, message = github.create_branch("demo-a/copy", "demo-b/theirs")
        self.assertFalse(ok)
        self.assertIn("no access", message)
        self.post.assert_not_called()

    def test_default_branch_message(self):
        self.workspace("demo-a")
        self.assertIn("Only admins", github.write_repo_json({}, "main")[1])

    def test_off_writes_as_before_but_not_to_technical_branches(self):
        os.environ["ACCESS_CONTROL"] = "off"
        self.workspace("demo-b")
        self.assert_all("main", True)
        self.assert_all("any/branch", True)
        self.assert_all("workspace/x", False)

    def test_commit_trailer(self):
        self.workspace("demo-a")
        github.write_schema("purchase", {}, "demo-a/new", "Update schema: x\n\nChanged-by: fake@example.com")
        self.assertEqual(self.put.call_args.kwargs["json"]["message"],
                         "Update schema: x Changed-by: fake@example.com\n\nChanged-by: bob@example.com")
        github.write_repo_json({}, "demo-a/new")
        self.assertTrue(self.put.call_args.kwargs["json"]["message"].endswith("\n\nChanged-by: bob@example.com"))
        github.create_pull_request("t", "Body", "demo-a/new")
        self.assertEqual(self.post.call_args.kwargs["json"]["body"], "Body\n\nChanged-by: bob@example.com")

    def test_trailer_when_off_without_identity(self):
        os.environ.update({"ACCESS_CONTROL": "off", "LOCAL_DEV_USER": ""})
        github.write_repo_json({}, "main")
        self.assertTrue(self.put.call_args.kwargs["json"]["message"]
                        .endswith("\n\nChanged-by: unknown (access control off)"))


class GcsWriteTests(Base):
    def setUp(self):
        super().setUp()
        self.bucket = MagicMock()
        self.bucket.get_blob.return_value = None  # no access list file
        self.blob = self.bucket.blob.return_value
        self.blob.name = "demo-a/purchase.json"
        self.patch(gcp, "get_bucket", return_value=self.bucket)
        self.patch(gcp, "listWorkspaceFolders", return_value=["demo-a", "demo-b"])
        self.patch(storage, "GITHUB_CONFIGURED", False)

    def test_refused(self):
        self.workspace("demo-b")
        self.assertFalse(storage.write_schema("purchase.json", {})[0])
        self.assertFalse(storage.write_repo({})[0])
        self.assertEqual(storage.write_multiple_schemas({"a.json": {}})[0], 0)
        gcp.uploadJson({}, "purchase.json", silent=True)
        self.assertFalse(gcp.writeRepoToJson({}))
        self.blob.upload_from_string.assert_not_called()

    def test_reading_the_repo_does_not_create_it_without_access(self):
        self.blob.exists.return_value = False
        self.patch(gcp, "workspace_folder", return_value="")
        self.workspace("default")
        self.assertEqual(gcp.readRepoFromJson(), {})
        self.blob.upload_from_string.assert_not_called()

    def test_metadata_and_audit_line(self):
        self.workspace("demo-a")
        self.assertTrue(storage.write_schema("purchase.json", {})[0])
        self.assertEqual(self.blob.metadata["changed-by"], BOB)
        self.assertRegex(self.blob.metadata["changed-at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(self.audit_lines(), [{
            "event": "access_audit", "actor": BOB, "action": "schema.write", "workspace": "demo-a",
            "object": "demo-a/purchase.json", "result": "ok", "mode": "gcs"}])

    def test_failed_write_is_logged_and_reported(self):
        self.workspace("demo-a")
        self.blob.upload_from_string.side_effect = RuntimeError("quota")
        self.assertFalse(storage.write_repo({})[0])
        self.assertEqual(self.audit_lines()[-1]["result"], "error")

    def test_workspace_admin_logs_and_signs(self):
        os.environ["LOCAL_DEV_USER"] = ALICE
        self.patch(gcp, "listWorkspaceFolders", return_value=[])
        self.blob.exists.return_value = False
        self.assertTrue(workspace_admin.create_workspace("demo-c", "")["ok"])
        self.assertEqual(self.blob.metadata["changed-by"], ALICE)
        self.bucket.list_blobs.return_value = [self.blob]
        self.assertTrue(workspace_admin.delete_workspace("demo-c", "demo-c")["ok"])
        actions = [line["action"] for line in self.audit_lines()]
        self.assertEqual(actions, ["schema.write", "workspace.create", "schema.delete", "workspace.delete"])


class WorkspaceAdminTests(Base):
    def test_members_cannot_create_rename_delete(self):
        for github_mode in (True, False):
            self.patch(storage, "GITHUB_CONFIGURED", github_mode)
            call = self.patch(workspace_admin.requests, "request")
            bucket = self.patch(gcp, "get_bucket")
            for result in (workspace_admin.create_workspace("demo-c", "Demo C"),
                           workspace_admin.rename_workspace("demo-a", "New"),
                           workspace_admin.delete_workspace("demo-a", "demo-a")):
                self.assertEqual((result["ok"], result["message"]), (False, authz.ADMIN_ONLY_MESSAGE))
            call.assert_not_called()
            bucket.assert_not_called()

    def test_commit_and_pull_request_are_signed(self):
        os.environ["LOCAL_DEV_USER"] = ALICE
        sent = {}

        def request(method, url, json=None, **kwargs):
            sent[(method, url.rsplit("/", 1)[-1])] = json
            return MagicMock(json=MagicMock(return_value={"sha": "s", "number": 1, "html_url": "u"}))

        self.patch(workspace_admin.requests, "request", side_effect=request)
        self.patch(workspace_admin, "pending_requests", return_value=[])
        workspace_admin._open_request("rename", "demo-a", [], {"tree": "t", "head": "h"}, "Rename workspace demo-a",
                                      "Renames it.")
        self.assertEqual(sent[("POST", "commits")]["message"],
                         "Rename workspace demo-a\n\nChanged-by: alice@example.com")
        self.assertEqual(sent[("POST", "pulls")]["body"], "Renames it.\n\nChanged-by: alice@example.com")
        self.assertEqual(sent[("POST", "pulls")]["title"], "Rename workspace demo-a")

    def test_reserved_ids(self):
        import admin
        for ws in ("workspace", "access"):
            self.assertIn("reserved", workspace_admin.check_id(ws))
            self.assertIn("reserved", admin.id_problem(ws, set()))
            self.assertEqual(admin.suggest_id(ws), "")
            self.assertIn(f"`{ws}`", admin.ID_RULE)


# --------------------------------------------------------------------------- guard

# Writes that need no check of their own, and why.
UNGUARDED = {
    ("helpers/gcp.py", "_write_json"): "only called by the guarded writers of this module",
    ("helpers/health.py", "check_endpoint"): "dry-run probe of the validator, stores nothing",
    ("helpers/workspace_admin.py", "_call"): "transport of the public functions",
    ("helpers/workspace_admin.py", "_open_request"): "only reached from the public functions",
    ("helpers/workspace_admin.py", "_withdraw"): "only reached from _open_request",
    ("helpers/workspace_admin.py", "_gcs_create"): "only reached from create_workspace",
    ("helpers/workspace_admin.py", "_gcs_delete"): "only reached from delete_workspace",
    ("helpers/workspace_admin.py", "_gcs_remove_access"): "only reached from _gcs_delete",
    ("helpers/access_admin.py", "_github_change"): "only reached from change_members / change_admins",
    ("helpers/access_admin.py", "write_gcs"): "reached from change_* and from delete_workspace",
}
GUARDS = {"require", "require_branch", "write_refusal", "new_branch_refusal"}


def _name(call):
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _writes(call):
    name = _name(call)
    first = call.args[0].value if call.args and isinstance(call.args[0], ast.Constant) else None
    owner = getattr(getattr(call.func, "value", None), "id", "")
    return (name in ("upload_from_string", "upload_from_file", "upload_from_filename", "copy_blob",
                     "rename_blob", "_write_json", "_call") and (name != "_call" or first != "GET")
            or (name in ("delete", "patch") and isinstance(call.func, ast.Attribute))
            or (owner == "requests" and name in ("put", "post", "patch", "delete", "request")))


class GuardTests(unittest.TestCase):
    def test_every_write_function_checks_access(self):
        found, root = [], pathlib.Path(APP_DIR)
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            tree = ast.parse(path.read_text())
            inside = set()
            for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
                calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
                inside.update(id(c) for c in calls)
                if any(map(_writes, calls)) and not GUARDS & {_name(c) for c in calls}:
                    if (rel, function.name) not in UNGUARDED:
                        found.append(f"{rel}: {function.name}")
            found += [f"{rel}: module level, line {n.lineno}" for n in ast.walk(tree)
                      if isinstance(n, ast.Call) and id(n) not in inside and _writes(n)]
        self.assertEqual(found, [], "a function writes without checking access")

    def test_public_workspace_functions_check_access(self):
        tree = ast.parse(pathlib.Path(workspace_admin.__file__).read_text())
        for function in tree.body:
            if isinstance(function, ast.FunctionDef) and function.name.endswith("_workspace"):
                names = {_name(n) for n in ast.walk(function) if isinstance(n, ast.Call)}
                self.assertIn("require", names, function.name)


# --------------------------------------------------------------------------- the app

APP = os.path.join(APP_DIR, "app.py")


class AppBase(Base):
    def setUp(self):
        super().setUp()
        self.patch(storage, "GITHUB_CONFIGURED", True)
        self.list_workspaces = self.patch(storage, "list_workspaces", return_value=WORKSPACES)
        # The pages import these by name, so they are patched where they are used.
        import builder, explorer, repo
        from helpers import components
        self.patch(components, "list_branches", side_effect=lambda: list(BRANCHES))
        self.patch(builder, "list_schemas", return_value=[])
        self.patch(explorer, "list_schemas", return_value=[])
        self.patch(explorer, "read_schemas_parallel", return_value={})
        self.reads = [self.patch(m, "read_repo", return_value={}) for m in (builder, explorer, repo)]
        self.patch(storage, "get_commit_history", return_value=[])
        self.patch(environment, "get_environment",
                   return_value={"state": "green", "label": "Production", "detail": "d"})
        self.patch(sync_status, "get_sync_status", return_value={"state": "ok", "detail": "d"})
        self.stats = self.patch(workspace_stats, "workspace_stats", side_effect=lambda ids: {
            i: {"schemas": 1, "last": None} for i in ids})
        self.pending = self.patch(workspace_stats, "pending", return_value=[])
        self.patch(workspace_stats, "folder_problems", return_value={})
        import admin
        self.health = self.patch(admin, "run_all", side_effect=RuntimeError("no health in tests"))

    def app(self, page="home", ws=None, **state):
        at = AppTest.from_file(APP, default_timeout=30)
        at.session_state["page"] = page
        if ws is not None:
            at.query_params["ws"] = ws
        for key, value in state.items():
            at.session_state[key] = value
        return self.run_app(at)

    def run_app(self, at):
        at = at.run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def text(self, at):
        kinds = ("markdown", "warning", "info", "error", "header", "subheader", "text", "title")
        return "\n".join(str(e.value) for kind in kinds for e in at.get(kind))

    def ws(self, at):
        return at.session_state["workspace"] if "workspace" in at.session_state else "default"


class GateTests(AppBase):
    def test_member_lands_on_own_workspace_without_a_warning(self):
        at = self.app()
        self.assertEqual(self.ws(at), "demo-a")
        self.assertEqual(at.query_params.get("ws"), ["demo-a"])
        self.assertNotIn("no longer have access", self.text(at))
        self.assertIn("Local development identity", self.text(at))
        self.assertNotIn("not enforced", self.text(at))

    def test_switcher_lists_only_allowed_workspaces(self):
        os.environ["LOCAL_DEV_USER"] = ANNA
        at = self.app("explorer")
        self.assertEqual(at.selectbox(key="context_ws").options, ["demo-b", "team-a"])

    def test_foreign_deep_link(self):
        at = self.app("explorer", ws="demo-b")
        self.assertEqual(self.ws(at), "demo-a")
        self.assertIn("'demo-b' does not exist or is not available", self.text(at))

    def test_allowed_deep_link(self):
        os.environ["LOCAL_DEV_USER"] = ANNA
        self.assertEqual(self.ws(self.app("explorer", ws="team-a")), "team-a")

    def test_no_access_screen_and_nothing_else(self):
        os.environ["LOCAL_DEV_USER"] = EVE
        at = self.app("builder")
        self.assertIn("don't have access to any workspace yet", self.text(at))
        self.assertIn(ALICE, self.text(at))
        self.assertIn(BOSS, self.text(at))
        self.assertEqual(len(at.selectbox), 0)

    def test_closed_list(self):
        self.state = access_store.AccessState(access_store.INVALID, error="bad")
        at = self.app("explorer")
        self.assertIn("the app is closed for now", self.text(at))
        self.assertEqual(len(at.selectbox), 0)
        self.assertEqual([b.label for b in at.button], ["Try again"])

    def test_break_glass_gets_in_with_a_banner(self):
        os.environ["LOCAL_DEV_USER"] = BOSS
        self.state = access_store.AccessState(access_store.INVALID, error="`version` must be 1")
        at = self.app()
        self.assertIn("Only admins set by the operator can get in", at.error[0].value)

    def test_no_identity_screen(self):
        os.environ["LOCAL_DEV_USER"] = ""
        at = self.app("builder")
        self.assertIn("We could not confirm who you are", self.text(at))
        self.assertEqual(len(at.selectbox), 0)

    def test_off_is_unchanged_with_a_banner_on_admin_only(self):
        os.environ.update({"ACCESS_CONTROL": "off", "LOCAL_DEV_USER": ""})
        at = self.app("explorer")
        self.assertEqual(at.selectbox(key="context_ws").options, [w["id"] for w in WORKSPACES])
        self.assertNotIn("not enforced", self.text(at))
        self.assertNotIn("Local development identity", self.text(at))
        self.assertIn("not enforced yet", self.text(self.app("admin")))

    def test_losing_access_with_a_draft(self):
        os.environ["LOCAL_DEV_USER"] = ANNA
        at = self.app("home", workspace="team-a")
        at.session_state["event_name"] = "purchase"
        at.session_state["pending_confirmation"] = {"map": {}}
        self.state = access_store.AccessState(access_store.OK, access=parse_access(json.dumps(
            {"version": 1, "admins": [ALICE], "workspaces": {"demo-b": {"members": [ANNA]}}})))
        at = self.run_app(at)
        self.assertEqual(self.ws(at), "demo-b")
        warning = at.warning[0].value
        self.assertIn("no longer have access to `team-a`", warning)
        self.assertIn("discarded", warning)
        self.assertNotIn("purchase", str(at.session_state.filtered_state.get("event_name")))
        self.assertNotIn("pending_confirmation", at.session_state)

    def test_closed_list_keeps_the_draft(self):
        at = self.app("home")
        at.session_state["event_name"] = "purchase"
        self.state = access_store.AccessState(access_store.UNAVAILABLE)
        at = self.run_app(at)
        self.assertEqual(at.session_state["event_name"], "purchase")

    def test_foreign_branch_is_left(self):
        at = self.app("explorer", schema_branch="demo-b/theirs")
        self.assertEqual(at.session_state["schema_branch"], "main")
        self.assertEqual(at.selectbox(key="context_branch").options, ["main", "demo-a/new"])

    def test_default_history_hidden_from_members(self):
        os.environ["LOCAL_DEV_USER"] = ANNA
        self.state = access_store.AccessState(access_store.OK, access=parse_access(json.dumps(
            {"version": 1, "admins": [ALICE], "workspaces": {"default": {"members": [ANNA]}}})))
        history = storage.get_commit_history
        at = self.app("explorer")
        self.assertIn("Only admins can see recent changes of `default`", self.text(at))
        history.assert_not_called()

    def test_errors_show_no_traceback_to_members(self):
        for read in self.reads:
            read.side_effect = RuntimeError("secret demo-b/theirs")
        at = self.app("explorer")
        self.assertIn("Something went wrong", self.text(at))
        self.assertNotIn("secret", self.text(at))


class AdminPageAccessTests(AppBase):
    def test_member_view_is_read_only(self):
        at = self.app("admin")
        labels = [b.label for b in at.button]
        self.assertIn("You see the workspaces you have access to.", self.text(at))
        self.assertNotIn("New workspace", labels)
        self.assertNotIn("Check again", labels)
        self.assertNotIn("demo-b", self.text(at))
        self.health.assert_not_called()
        self.pending.assert_not_called()
        at = self.run_app(self.run_app(at.button(key="admin_details_demo-a").click()))
        text = self.text(at)
        self.assertIn("Only admins can change access", text)
        self.assertIn(ALICE, text)
        self.assertEqual([b.label for b in at.button], ["All workspaces"])

    def test_admin_keeps_the_page(self):
        os.environ["LOCAL_DEV_USER"] = ALICE
        at = self.app("admin")
        self.assertIn("New workspace", [b.label for b in at.button])


class SaveButtonTests(AppBase):
    def test_reason_and_disabled_on_an_unprefixed_save(self):
        os.environ["ALLOW_SAVE_TO_DEFAULT_BRANCH"] = "1"
        at = self.app("builder", event_name="purchase")
        self.assertIn("Only admins can save to the default branch", self.text(at))
        self.assertTrue(at.button(key="send_gcp_btn").disabled)

    def test_enabled_on_own_branch(self):
        at = self.app("builder", event_name="purchase", workspace="demo-a", schema_branch="demo-a/new")
        self.assertFalse(at.button(key="send_gcp_btn").disabled)


DIALOG = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
from helpers.components import _show_create_branch_dialog
_show_create_branch_dialog()
"""


class BranchDialogTests(Base):
    def setUp(self):
        super().setUp()
        from helpers import components
        self.create = self.patch(components, "create_branch", return_value=(False, "stop here"))

    def submit(self, typed):
        at = AppTest.from_string(DIALOG, default_timeout=30)
        at.session_state["workspace"] = "demo-a"
        at.run()
        at.text_input[0].input(typed).run()
        next(b for b in at.button if b.label == "Create").click().run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def test_member_prefix_is_fixed(self):
        at = self.submit("new-event")
        self.assertEqual(at.text_input[0].label, "Branch name after `demo-a/`")
        self.assertEqual(self.create.call_args.args[0], "demo-a/new-event")

    def test_member_who_types_the_prefix_does_not_get_it_twice(self):
        self.submit("demo-a/x")
        self.assertEqual(self.create.call_args.args[0], "demo-a/x")

    def test_admin_and_off_only_get_a_suggestion(self):
        os.environ["LOCAL_DEV_USER"] = ALICE
        for control in ("enforced", "off"):
            os.environ["ACCESS_CONTROL"] = control
            at = self.submit("anything")
            self.assertEqual(at.text_input[0].placeholder, "demo-a/my-new-schema")
            self.assertEqual(self.create.call_args.args[0], "anything")


if __name__ == "__main__":
    unittest.main()
