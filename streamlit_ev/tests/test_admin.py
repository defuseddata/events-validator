import os
import sys
import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

import admin
from helpers import access_store, draft, gcp, github, storage, workspace_admin, workspace_stats
from helpers.health import ERROR, OK, SKIPPED, UNKNOWN, WARN

SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
from admin import render_admin
render_admin()
"""

WORKSPACES = [
    {"id": "default", "name": "default"},
    {"id": "team-a", "name": "Team A"},
    {"id": "demo-a", "name": "Demo A · web shop"},
    {"id": "demo-b", "name": "Demo B · mobile app"},
]
COUNTS = {"default": 28, "team-a": 3, "demo-a": 14, "demo-b": 0}
OK = {"ok": True, "message": "Request sent for approval.", "url": "https://github.com/o/r/pull/7", "applied": False}
CHECKED = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)


def _check(state, summary="Something is wrong.", detail="", action="", links=None):
    return {"check": "x", "state": state, "summary": summary, "detail": detail, "action": action,
            "links": links or {}}


def _health(*results):
    return {"checked_at": CHECKED, "overall": ERROR if any(r["state"] == ERROR for r in results) else OK,
            "results": list(results) or [_check(OK, "Connected to GitHub.")]}


PENDING_CREATE = {"action": "create", "id": "demo-c", "name": "Demo C", "url": "https://github.com/o/r/pull/8",
                  "title": "Create workspace demo-c", "number": 8}


class AdminHelpersTests(unittest.TestCase):
    def test_order(self):
        names = {w["id"]: w["name"] for w in WORKSPACES}
        self.assertEqual(admin.ordered_ids(names, "team-a"), ["default", "team-a", "demo-a", "demo-b"])
        self.assertEqual(admin.ordered_ids(names, "default"), ["default", "demo-a", "demo-b", "team-a"])

    def test_suggested_id_and_problems(self):
        self.assertEqual(admin.suggest_id("Demo C · landing pages"), "demo-c-landing-pages")
        self.assertEqual(admin.suggest_id("default"), "")
        self.assertIsNone(admin.id_problem("demo-c", {"demo-a"}))
        self.assertIn("already used", admin.id_problem("demo-a", {"demo-a"}))
        self.assertIn("reserved", admin.id_problem("default", set()))
        self.assertIn("already waiting", admin.id_problem("demo-c", set(), ["demo-c"]))
        self.assertIn("Try `demo-c`", admin.id_problem("Demo C", set()))

    def test_relative(self):
        today = date(2026, 12, 29)
        self.assertEqual(admin.relative(date(2026, 12, 28), today), "yesterday")
        self.assertEqual(admin.relative(None, today), "–")
        self.assertEqual(admin.relative("unknown", today), "unknown")

    def test_api_key_link(self):
        base = "https://console.cloud.google.com/apis/credentials"
        with patch.dict(os.environ, {"GCP_PROJECT": "demo-project", "VALIDATOR_API_KEY_UID": "1234-abcd"}):
            self.assertEqual(admin._credentials_url(), f"{base}/key/1234-abcd?project=demo-project")
        with patch.dict(os.environ, {"GCP_PROJECT": "demo-project", "VALIDATOR_API_KEY_UID": ""}):
            self.assertEqual(admin._credentials_url(), f"{base}?project=demo-project")

    def test_endpoint(self):
        with patch.dict(os.environ, {"VALIDATOR_GATEWAY_HOST": "https://gw.example.com/"}):
            self.assertEqual(admin.endpoint("default"), "https://gw.example.com/eventsValidator")
            self.assertEqual(admin.endpoint("demo-a"), "https://gw.example.com/eventsValidator/demo-a")
        with patch.dict(os.environ, {"VALIDATOR_GATEWAY_HOST": ""}):
            self.assertIsNone(admin.endpoint("demo-a"))


class AdminPageTests(unittest.TestCase):
    def setUp(self):
        self.pending = []
        self.dirty = False
        self.counts = dict(COUNTS)
        self.github = True
        self._patch(storage, "list_workspaces", side_effect=lambda: list(WORKSPACES))
        self._patch(storage, "is_github_mode", side_effect=lambda: self.github)
        self._patch(workspace_stats, "workspace_stats", side_effect=lambda ids: {
            i: {"schemas": self.counts[i], "last": date(2026, 12, 20)} for i in ids})
        self._patch(workspace_stats, "pending", side_effect=lambda: self.pending)
        self.health = self._patch(admin, "run_all", return_value=_health())
        self.folders = self._patch(workspace_stats, "bucket_folders",
                                   return_value=["demo-a", "demo-b", "team-a"])
        self.access = access_store.AccessState(access_store.MISSING)
        self._patch(access_store, "load", side_effect=lambda: self.access)
        self._patch(draft, "is_builder_draft_dirty", side_effect=lambda: self.dirty)
        self.create = self._patch(workspace_admin, "create_workspace", return_value=OK)
        self.rename = self._patch(workspace_admin, "rename_workspace", return_value=OK)
        self.delete = self._patch(workspace_admin, "delete_workspace", return_value=OK)
        env = patch.dict(os.environ, {"VALIDATOR_GATEWAY_HOST": "gw.example.com", "GCP_PROJECT": "demo-project"})
        env.start()
        self.addCleanup(env.stop)

    def _patch(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock

    def _app(self, **state):
        at = AppTest.from_string(SCRIPT, default_timeout=30)
        for key, value in state.items():
            at.session_state[key] = value
        return self._run(at)

    def _run(self, element):
        at = element.run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def _click(self, at, key):
        """Click, then run once more: the handlers call st.rerun() and AppTest keeps the
        elements of the interrupted run until the next clean one."""
        return self._run(self._run(at.button(key=key).click()))

    def _submit(self, at, key):
        """Click a button that closes a dialog with a text field: AppTest cannot run again
        with the closed field still in its tree."""
        return self._run(at.button(key=key).click())

    def _text(self, at):
        parts = [e.value for group in (at.markdown, at.warning, at.info, at.success, at.error, at.code)
                 for e in group]
        return "\n".join(parts)

    def _keys(self, at):
        return [b.key for b in at.button]

    def _dialog_labels(self, at, prefix):
        return [b.label for b in at.button if (b.key or "").startswith(prefix)]

    def test_list_order_and_columns(self):
        at = self._app(workspace="team-a")
        self.assertEqual([k for k in self._keys(at) if k.startswith("admin_details_")],
                         ["admin_details_default", "admin_details_team-a", "admin_details_demo-a",
                          "admin_details_demo-b"])
        text = self._text(at)
        self.assertIn("**Team A** :blue[**· current**]", text)
        self.assertNotIn("**Path**", text)
        self.assertIn("events are rejected", text)

    def test_health_all_ok_is_one_line(self):
        at = self._app()
        self.assertIn("All systems working", self._text(at))
        self.assertEqual(len(at.error), 0)
        self.assertEqual(len(at.warning), 0)
        self.assertIn("admin_health_again", self._keys(at))

    def test_health_urgent_is_an_error_banner(self):
        self.health.return_value = _health(_check(ERROR, "Events are not being validated.", "No response.",
                                                  "Ask your technical contact."))
        at = self._app()
        self.assertEqual(len(at.error), 1)
        self.assertEqual(len(at.warning), 0)
        self.assertIn(":red-badge[Urgent]", at.error[0].value)
        self.assertIn("Events are not being validated.", at.error[0].value)
        self.assertNotIn("All systems working", self._text(at))

    def test_health_warn_only_is_a_warning_banner(self):
        self.health.return_value = _health(_check(WARN, "The connection to GitHub expires in 20 days.",
                                                  "After Jan 18, 2027 nobody can save.", "Renew the token."))
        at = self._app()
        self.assertEqual(len(at.warning), 1)
        self.assertEqual(len(at.error), 0)
        self.assertIn(":yellow-badge[Check]", at.warning[0].value)

    def test_health_mixed_shows_what_to_do_once(self):
        shared = "Ask your technical contact."
        self.health.return_value = _health(
            _check(ERROR, "Events are not being validated.", "No response.", shared),
            _check(WARN, "Approved changes are being published.", "A few minutes.", shared),
            _check(UNKNOWN, "GitHub is busy right now.", "", ""),
        )
        at = self._app()
        self.assertEqual(len(at.error), 1)
        body = at.error[0].value
        self.assertEqual(body.count("What to do"), 1)
        self.assertIn(":red-badge[Urgent]", body)
        self.assertIn(":yellow-badge[Check]", body)
        self.assertIn("3 things need your attention", body)

    def test_health_skipped_checks_are_not_problems(self):
        self.health.return_value = _health(_check(OK, "Connected to Google Cloud."),
                                           _check(SKIPPED, "GitHub is not used by this installation."))
        self.assertIn("All systems working", self._text(self._app()))

    def test_health_raising_shows_a_warning_not_a_crash(self):
        self.health.side_effect = RuntimeError("boom")
        at = self._app()
        self.assertEqual(len(at.warning), 1)
        self.assertIn("could not run", at.warning[0].value)
        self.assertIn("admin_new", self._keys(at))

    def test_check_again_forces_a_fresh_check(self):
        at = self._app()
        self.assertFalse(any(c.kwargs["force"] for c in self.health.call_args_list))
        self._click(at, "admin_health_again")
        self.assertIn(True, [c.kwargs["force"] for c in self.health.call_args_list])

    def test_no_warnings_when_folders_match(self):
        self.assertEqual(len(self._app().warning), 0)

    def test_folder_warnings_github(self):
        self.folders.return_value = ["demo-a", "team-a", "sandbox-web"]
        text = " ".join(w.value for w in self._app().warning)
        self.assertIn("not in the workspace list: **sandbox-web**", text)
        self.assertIn("without a folder in the schema bucket: **demo-b**", text)

    def test_folder_warnings_gcs(self):
        self.github = False
        self.folders.return_value = ["demo-a", "Bad Folder", "default"]
        text = " ".join(w.value for w in self._app().warning)
        self.assertIn("**Bad Folder**, **default**", text)
        self.assertNotIn("**demo-a**", text)

    def test_folders_unreadable(self):
        self.folders.return_value = None
        self.assertIn("Could not check the folders", self._app().warning[0].value)

    def test_detail_shows_endpoint(self):
        at = self._app(admin_selected="demo-a")
        self.assertEqual(at.code[0].value, "https://gw.example.com/eventsValidator/demo-a")

    def test_detail_without_gateway_host(self):
        os.environ["VALIDATOR_GATEWAY_HOST"] = ""
        at = self._app(admin_selected="demo-a")
        self.assertEqual(len(at.code), 0)
        self.assertIn("Endpoint address not configured.", self._text(at))

    def test_default_cannot_be_deleted_or_renamed(self):
        at = self._app(admin_selected="default")
        self.assertTrue(at.button(key="admin_del_default").disabled)
        self.assertNotIn("admin_rename", self._keys(at))

    def test_gcs_has_no_rename(self):
        self.github = False
        self.assertNotIn("admin_rename", self._keys(self._app(admin_selected="demo-a")))

    def test_unknown_count_is_not_zero(self):
        self.counts["demo-a"] = "unknown"
        text = self._text(self._app(admin_selected="demo-a"))
        self.assertIn("Schema count **unknown**", text)
        self.assertNotIn("events sent here are rejected", text)

    def test_create_sends_the_suggested_id(self):
        at = self._click(self._app(), "admin_new")
        self.assertEqual(self._dialog_labels(at, "admin_create_"), ["Cancel", "Send for approval"])
        self.assertTrue(at.button(key="admin_create_send_1").disabled)
        at = self._run(at.text_input(key="admin_new_name_1").input("Demo C"))
        at = self._submit(at, "admin_create_send_1")
        self.create.assert_called_once_with("demo-c", "Demo C", False)
        self.assertIn("Request sent for approval.", at.success[0].value)
        self.assertNotIn("admin_dialog", at.session_state)

    def test_create_refuses_a_used_id_and_reopens_clean(self):
        at = self._click(self._app(), "admin_new")
        at = self._run(at.text_input(key="admin_new_id_1").input("demo-a"))
        self.assertIn("already used", at.error[0].value)
        self.assertTrue(at.button(key="admin_create_send_1").disabled)
        at = self._submit(at, "admin_create_cancel_1")
        self.assertNotIn("admin_dialog", at.session_state)
        # AppTest still sends the closed fields: give them a state so it can run again.
        at.session_state["admin_new_name_1"] = ""
        at.session_state["admin_new_id_1"] = "demo-a"
        at.session_state["admin_new_start_1"] = "Empty"
        at = self._click(at, "admin_new")
        self.assertEqual(at.text_input(key="admin_new_id_2").value, "")
        self.assertEqual(len(at.error), 0)
        self.create.assert_not_called()

    def test_failed_request_is_reported(self):
        self.create.return_value = {"ok": False, "message": "Could not create the workspace: rate limit.",
                                    "url": None, "applied": False}
        at = self._click(self._app(), "admin_new")
        at = self._run(at.text_input(key="admin_new_id_1").input("demo-c"))
        at = self._submit(at, "admin_create_send_1")
        self.assertIn("rate limit", at.error[0].value)

    def test_rename(self):
        at = self._click(self._app(admin_selected="demo-a"), "admin_rename")
        self.assertEqual(self._dialog_labels(at, "admin_ren_"), ["Cancel", "Send for approval"])
        self.assertTrue(at.button(key="admin_ren_send_1").disabled)  # same name
        at = self._run(at.text_input(key="admin_ren_name_1").input("Demo A2"))
        self._submit(at, "admin_ren_send_1")
        self.rename.assert_called_once_with("demo-a", "Demo A2")

    def test_delete_needs_the_exact_id(self):
        at = self._click(self._app(admin_selected="demo-a"), "admin_del_demo-a")
        self.assertEqual(self._dialog_labels(at, "admin_del_cancel") + self._dialog_labels(at, "admin_del_send"),
                         ["Cancel", "Send deletion request for demo-a"])
        keys = self._keys(at)
        self.assertLess(keys.index("admin_del_cancel_1"), keys.index("admin_del_send_1"))
        at = self._run(at.text_input(key="admin_del_typed_1").input("demo-b"))
        self.assertTrue(at.button(key="admin_del_send_1").disabled)
        self.assertNotIn(":red", at.button(key="admin_del_send_1").label)  # disabled must not look enabled
        self.delete.assert_not_called()
        at = self._run(at.text_input(key="admin_del_typed_1").input("demo-a"))
        self.assertEqual(at.button(key="admin_del_send_1").label, ":red[Send deletion request for demo-a]")
        self.assertFalse(at.button(key="admin_del_send_1").disabled)
        self._submit(at, "admin_del_send_1")
        self.delete.assert_called_once_with("demo-a", "demo-a")

    def test_gcs_delete_of_the_current_workspace_moves_to_default(self):
        self.github = False
        self.delete.return_value = {"ok": True, "message": "Workspace `demo-a` deleted.", "url": None,
                                    "applied": True}
        at = self._app(admin_selected="demo-a", workspace="demo-a")
        at = self._click(at, "admin_del_demo-a")
        self.assertEqual(at.button(key="admin_del_send_1").label, "Delete demo-a")
        text = self._text(at)
        self.assertNotIn("cannot be undone", text)
        self.assertIn("you cannot undo this in the app", text)
        self.assertIn("**You cannot undo this in the app.**", text)  # the danger zone
        self.assertIn("30 days by default", text)
        at = self._run(at.text_input(key="admin_del_typed_1").input("demo-a"))
        at = self._submit(at, "admin_del_send_1")
        self.assertEqual(at.session_state["workspace"], "default")

    def test_pending_request_blocks_changes(self):
        self.pending = [PENDING_CREATE]
        at = self._app()
        self.assertTrue(at.button(key="admin_new").disabled)
        self.assertIn(admin.BLOCKED_WHY, at.info[0].value)
        self.assertIn("new workspace `demo-c`", at.info[0].value)
        text = self._text(at)
        self.assertLess(text.index("**Demo C**"), text.index("**default**"))
        at = self._app(admin_selected="demo-a")
        self.assertTrue(at.button(key="admin_rename").disabled)
        self.assertTrue(at.button(key="admin_del_demo-a").disabled)
        self.assertIn("Unavailable while another request", self._text(at))

    def test_pending_delete(self):
        self.pending = [{"action": "delete", "id": "demo-a", "url": "https://github.com/o/r/pull/9"}]
        text = self._text(self._app(admin_selected="demo-a"))
        self.assertIn("deletion of `demo-a`", text)
        self.assertIn("close the request in GitHub", text)

    def test_open_in_builder_without_a_draft(self):
        at = self._app(admin_selected="demo-a")
        at = self._click(at, "admin_open_builder")
        self.assertEqual(at.session_state["workspace"], "demo-a")
        self.assertEqual(at.session_state["page"], "builder")

    def test_open_in_builder_with_a_draft_asks_first(self):
        self.dirty = True
        at = self._app(admin_selected="demo-a", event_name="purchase")
        at = self._click(at, "admin_open_builder")
        self.assertNotIn("workspace", at.session_state)
        self.assertNotIn("page", at.session_state)
        self.assertEqual(self._dialog_labels(at, "context_"), [
            "Keep editing in default", "Discard changes and open Demo A · web shop"])
        self.assertIn("in the Builder discards them", self._text(at))
        kept = self._click(at, "context_keep_1")
        self.assertNotIn("page", kept.session_state)
        self.assertNotIn("workspace", kept.session_state)
        at = self._click(kept, "admin_open_builder")
        at = self._click(at, "context_discard_2")
        self.assertEqual(at.session_state["workspace"], "demo-a")
        self.assertEqual(at.session_state["page"], "builder")

    def test_open_in_explorer(self):
        at = self._click(self._app(admin_selected="demo-b"), "admin_open_explorer")
        self.assertEqual(at.session_state["page"], "explorer")
        self.assertEqual(at.session_state["workspace"], "demo-b")


class StatsTests(unittest.TestCase):
    def setUp(self):
        workspace_stats.clear_cache()
        self.addCleanup(workspace_stats.clear_cache)
        workspace_stats._commit_files.clear()

    def _patch(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock

    def test_github_default_skips_commits_of_other_workspaces(self):
        self._patch(storage, "is_github_mode", return_value=True)
        self._patch(github, "SCHEMA_REPO_PATH", "schemas")
        self._patch(github, "list_schemas", return_value=["a.json", "b.json"])
        commits = [{"sha": s, "commit": {"committer": {"date": f"2026-12-{d}T10:00:00Z"}}}
                   for s, d in (("s2", 22), ("s1", 11))]
        files = {"s2": "schemas/demo-a/a.json", "s1": "schemas/a.json"}

        def get(resource, **params):
            if resource == "commits":
                self.assertEqual(params["path"], "schemas")
                return commits
            return {"files": [{"filename": files[resource.split("/")[1]]}]}
        self._patch(workspace_stats, "_github_get", side_effect=get)
        self.assertEqual(workspace_stats.workspace_stats(["default"])["default"],
                         {"schemas": 2, "last": date(2026, 12, 11)})

    def test_rate_limit_is_unknown_and_cached(self):
        self._patch(storage, "is_github_mode", return_value=True)
        listing = self._patch(github, "list_schemas", side_effect=github.GitHubListError("403"))
        self._patch(workspace_stats, "_github_get", side_effect=RuntimeError("429"))
        for _ in range(2):
            self.assertEqual(workspace_stats.workspace_stats(["demo-a"])["demo-a"],
                             {"schemas": "unknown", "last": "unknown"})
        self.assertEqual(listing.call_count, 1)

    def test_gcs_counts_schemas_and_takes_the_newest_update(self):
        self._patch(storage, "is_github_mode", return_value=False)

        def blob(name, day):
            b = MagicMock()
            b.name, b.updated = name, datetime(2026, 12, day, tzinfo=timezone.utc)
            return b
        bucket = MagicMock()
        bucket.list_blobs.return_value = [blob("demo-a/a.json", 1), blob("demo-a/repo.json", 5),
                                          blob("demo-a/notes.txt", 9)]
        self._patch(gcp, "get_bucket", return_value=bucket)
        self.assertEqual(workspace_stats.workspace_stats(["demo-a"])["demo-a"],
                         {"schemas": 1, "last": date(2026, 12, 5)})


if __name__ == "__main__":
    unittest.main()
