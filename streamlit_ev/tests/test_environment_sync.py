import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import environment, github, storage, sync_status

sync_status_evaluate = sync_status.evaluate
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def iso(seconds_ago):
    return (NOW - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit(sha="abc", seconds_ago=600, message="feat: x (#7)"):
    return {"sha": sha, "html_url": f"https://github.com/o/r/commit/{sha}", "message": message,
            "date": iso(seconds_ago)}


def run(sha="abc", status="completed", conclusion="success"):
    return {"head_sha": sha, "status": status, "conclusion": conclusion,
            "html_url": f"https://github.com/o/r/actions/runs/1"}


def resp(status, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    return r


class ClassifyTests(unittest.TestCase):
    def test_gcs_is_red(self):
        self.assertEqual(environment.classify(False, "main", "main", True)["state"], "red")

    def test_production_view_is_green(self):
        self.assertEqual(environment.classify(True, "main", "main", False)["state"], "green")

    def test_direct_saves_to_default_are_red(self):
        self.assertEqual(environment.classify(True, "main", "main", True)["state"], "red")

    def test_differing_branch_is_amber(self):
        self.assertEqual(environment.classify(True, "feat", "main", False, True)["state"], "amber")

    def test_identical_branch_is_green(self):
        e = environment.classify(True, "feat", "main", False, False)
        self.assertEqual((e["state"], e["reason"]), ("green", "branch-identical"))

    def test_unknown_comparison_is_amber_not_green(self):
        self.assertEqual(environment.classify(True, "feat", "main", False, None)["state"], "amber")


class DiffTests(unittest.TestCase):
    def _differs(self, files, workspace="default", status=200, pages=None, repo_path="schemas"):
        pages = pages or [files]
        responses = [resp(status, {"files": [{"filename": f} for f in page]}) for page in pages]
        with patch.object(github, "_get_headers", return_value={}), \
             patch.object(github, "SCHEMA_REPO_PATH", repo_path), \
             patch.object(environment.requests, "get", side_effect=responses) as get:
            result = environment.branch_differs_from_default("feat", "main", workspace)
        self._calls = get.call_count
        return result

    def test_default_counts_only_its_own_files(self):
        self.assertTrue(self._differs(["schemas/a.json"]))
        self.assertFalse(self._differs(["schemas/demo-b/a.json"]))  # another workspace

    def test_workspace_counts_only_its_folder(self):
        self.assertTrue(self._differs(["schemas/demo-b/a.json"], "demo-b"))
        self.assertFalse(self._differs(["schemas/a.json", "schemas/other/a.json"], "demo-b"))

    def test_other_files_do_not_count(self):
        self.assertFalse(self._differs(["README.md", "workspaces.json"]))

    def test_nested_folders_are_not_published_so_they_do_not_count(self):
        # Neither the sync nor the validator read anything deeper than <workspace>/<file>.json.
        self.assertFalse(self._differs(["schemas/demo-b/archive/old.json"], "demo-b"))
        self.assertFalse(self._differs(["schemas/demo-b/archive/old.json"]))  # default too
        self.assertTrue(self._differs(["schemas/demo-b/archive/old.json", "schemas/demo-b/a.json"], "demo-b"))

    def test_only_json_files_count(self):
        # Inside the schema folder, but the sync does not publish them.
        self.assertFalse(self._differs(["schemas/README.md", "schemas/demo-b/notes.txt"]))
        self.assertFalse(self._differs(["schemas/demo-b/README.md"], "demo-b"))
        self.assertTrue(self._differs(["schemas/demo-b/repo.json"], "demo-b"))

    def test_repo_root_schema_path_ignores_non_schema_files(self):
        # SCHEMA_REPO_PATH empty: the root holds README, workflows, ... next to the schemas.
        self.assertFalse(self._differs(["README.md", ".github/workflows/x.yml"], repo_path=""))
        self.assertTrue(self._differs(["a.json"], repo_path=""))

    def test_error_is_unknown(self):
        self.assertIsNone(self._differs([], status=404))

    def test_match_on_a_later_page_is_found(self):
        page1 = [f"docs/{i}.md" for i in range(100)]
        self.assertTrue(self._differs(None, pages=[page1, ["schemas/a.json"]]))
        self.assertEqual(self._calls, 2)

    def test_truncated_list_without_a_match_is_unknown(self):
        page = [f"docs/{i}.md" for i in range(100)]
        self.assertIsNone(self._differs(None, pages=[page, page, page]))


class ComparePaginationTests(unittest.TestCase):
    """The compare file list comes in pages of 100."""

    def _differs(self, pages, workspace="default"):
        responses = [resp(200, {"files": page}) for page in pages]
        with patch.object(github, "_get_headers", return_value={}), \
             patch.object(github, "SCHEMA_REPO_PATH", "schemas"), \
             patch.object(environment.requests, "get", side_effect=responses) as get:
            result = environment.branch_differs_from_default("feat", "main", workspace)
        self.assertEqual([c.kwargs["params"] for c in get.call_args_list],
                         [{"per_page": 100, "page": n} for n in range(1, len(pages) + 1)])
        return result

    FULL = [{"filename": f"docs/{i}.md"} for i in range(100)]

    def test_match_on_the_first_page_stops_there(self):
        self.assertIs(self._differs([[{"filename": "schemas/a.json"}] + self.FULL[1:]]), True)

    def test_full_page_then_short_page_without_a_match(self):
        self.assertIs(self._differs([self.FULL, [{"filename": "README.md"}]]), False)

    def test_three_full_pages_without_a_match_are_cut_off(self):
        self.assertIsNone(self._differs([self.FULL] * 3))

    def test_non_200_on_a_later_page(self):
        responses = [resp(200, {"files": self.FULL}), resp(429, {})]
        with patch.object(github, "_get_headers", return_value={}), \
             patch.object(environment.requests, "get", side_effect=responses):
            self.assertIsNone(environment.branch_differs_from_default("feat", "main", "default"))

    def test_a_file_moved_out_of_the_workspace_matches_by_previous_filename(self):
        moved = {"filename": "archive/a.json", "previous_filename": "schemas/demo-b/a.json"}
        self.assertIs(self._differs([[moved]], "demo-b"), True)
        self.assertIs(self._differs([[moved]]), False)  # not a file of default


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(github, "SCHEMA_REPO_OWNER", "o")
        p.start(); self.addCleanup(p.stop)
        p = patch.object(github, "SCHEMA_REPO_NAME", "r")
        p.start(); self.addCleanup(p.stop)

    def ev(self, c, runs, wf="active"):
        return sync_status.evaluate(c, runs, wf, NOW)

    def test_success(self):
        r = self.ev(commit(), [run()])
        self.assertEqual(r["state"], "ok")
        self.assertEqual(r["links"]["run"], "https://github.com/o/r/actions/runs/1")
        self.assertEqual(r["links"]["pr"], "https://github.com/o/r/pull/7")

    def test_run_is_matched_by_sha_not_by_position(self):
        self.assertEqual(self.ev(commit("new"), [run("old")])["state"], "not_started")

    def test_in_progress_is_syncing(self):
        self.assertEqual(self.ev(commit(), [run(status="in_progress", conclusion=None)])["state"], "syncing")

    def test_failure_states(self):
        for c in ("failure", "cancelled", "timed_out"):
            self.assertEqual(self.ev(commit(), [run(conclusion=c)])["state"], "failed", c)

    def test_no_run_yet_is_syncing_then_not_started(self):
        self.assertEqual(self.ev(commit(seconds_ago=30), [])["state"], "syncing")
        self.assertEqual(self.ev(commit(seconds_ago=300), [])["state"], "not_started")

    def test_workflow_problems_win(self):
        self.assertEqual(self.ev(commit(), [run()], "missing")["state"], "missing")
        self.assertEqual(self.ev(commit(), [run()], "disabled_manually")["state"], "disabled")

    def test_no_schema_commit_is_ok(self):
        self.assertEqual(self.ev(None, [])["state"], "ok")

    def test_no_pr_link_without_a_pr_number(self):
        self.assertNotIn("pr", self.ev(commit(message="plain"), [run()])["links"])


class FetchTests(unittest.TestCase):
    def setUp(self):
        sync_status._cache.update(at=0.0, key=None, value=None)
        for target, value in (("SCHEMA_REPO_OWNER", "o"), ("SCHEMA_REPO_NAME", "r")):
            p = patch.object(github, target, value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(github, "_get_headers", return_value={})
        p.start(); self.addCleanup(p.stop)

    def _routes(self, wf, commits, runs):
        def get(url, **kw):
            if url.endswith("/runs"):
                return runs
            if "/actions/workflows/" in url:
                return wf
            return commits
        return patch.object(sync_status.requests, "get", side_effect=get)

    def test_no_actions_permission_hides_the_chip(self):
        with self._routes(resp(403), resp(200, []), resp(403)):
            self.assertEqual(sync_status.fetch_sync_status()["state"], "hidden")

    def test_missing_workflow(self):
        with self._routes(resp(404), resp(200, []), resp(404)):
            self.assertEqual(sync_status.fetch_sync_status()["state"], "missing")

    def test_network_error_is_unknown(self):
        with patch.object(sync_status.requests, "get", side_effect=requests.exceptions.ConnectionError("x")):
            self.assertEqual(sync_status.fetch_sync_status()["state"], "unknown")

    def test_rebase_merge_run_on_a_descendant_still_matches(self):
        c = [{"sha": "abc", "html_url": "u", "commit": {"message": "m", "committer": {"date": iso(0)}}}]
        runs = resp(200, {"workflow_runs": [run("tip")]})  # push tip, not the schema commit

        def get(url, **kw):
            if "/compare/" in url:
                return resp(200, {"status": "ahead"})
            if url.endswith("/runs"):
                return runs
            if "/actions/workflows/" in url:
                return resp(200, {"state": "active"})
            return resp(200, c)
        with patch.object(sync_status.requests, "get", side_effect=get):
            self.assertEqual(sync_status.fetch_sync_status()["state"], "ok")

    def test_unrelated_run_does_not_match(self):
        c = [{"sha": "abc", "html_url": "u", "commit": {"message": "m", "committer": {"date": "2026-12-11T11:50:00Z"}}}]

        def get(url, **kw):
            if "/compare/" in url:
                return resp(200, {"status": "behind"})
            if url.endswith("/runs"):
                return resp(200, {"workflow_runs": [run("older")]})
            if "/actions/workflows/" in url:
                return resp(200, {"state": "active"})
            return resp(200, c)
        fixed_now = lambda: NOW
        with patch.object(sync_status.requests, "get", side_effect=get), \
             patch.object(sync_status, "evaluate", lambda c, r, w, now=None: sync_status_evaluate(c, r, w, NOW)):
            self.assertEqual(sync_status.fetch_sync_status()["state"], "not_started")

    def test_full_happy_path_and_cache(self):
        c = [{"sha": "abc", "html_url": "u", "commit": {"message": "m", "committer": {"date": iso(0)}}}]
        runs = resp(200, {"workflow_runs": [run("abc")]})
        with self._routes(resp(200, {"state": "active"}), resp(200, c), runs) as get:
            self.assertEqual(sync_status.get_sync_status()["state"], "ok")
            calls = get.call_count
            sync_status.get_sync_status()
            self.assertEqual(get.call_count, calls)  # second call served from the cache
        self.assertEqual(calls, 3)


class WriteInvalidatesEnvironmentCacheTests(unittest.TestCase):
    def setUp(self):
        environment._cache.clear()
        self.addCleanup(environment._cache.clear)

    def _fill(self):
        environment._cache[("feat", "default")] = (time.monotonic(), False)

    def _storage(self):
        return patch.object(storage, "GITHUB_CONFIGURED", True), \
            patch.object(storage, "get_current_branch", return_value="feat"), \
            patch.object(github, "DEFAULT_BRANCH", "main")

    def test_each_write_clears_the_cached_comparison(self):
        calls = [
            ("write_schema", lambda: storage.write_schema("a", {}, branch="feat"), (True, "ok")),
            ("write_multiple_schemas", lambda: storage.write_multiple_schemas({"a": {}}, branch="feat"), (1, [])),
            ("write_repo_json", lambda: storage.write_repo({}, branch="feat"), (True, "ok")),
        ]
        for gh_name, call, result in calls:
            self._fill()
            a, b, c = self._storage()
            with a, b, c, patch.object(github, gh_name, return_value=result):
                call()
            self.assertEqual(environment._cache, {}, gh_name)

    def test_a_failing_write_still_clears_it(self):
        self._fill()
        a, b, c = self._storage()
        with a, b, c, patch.object(github, "write_schema", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                storage.write_schema("a", {}, branch="feat")
        self.assertEqual(environment._cache, {})

    def test_a_blocked_default_branch_write_changes_nothing_and_keeps_the_cache(self):
        self._fill()
        with patch.object(storage, "GITHUB_CONFIGURED", True), \
             patch.object(storage, "get_current_branch", return_value="main"), \
             patch.object(github, "DEFAULT_BRANCH", "main"), \
             patch.dict(os.environ, {"ALLOW_SAVE_TO_DEFAULT_BRANCH": ""}):
            ok_, _msg = storage.write_schema("a", {}, branch="main")
        self.assertFalse(ok_)
        self.assertEqual(len(environment._cache), 1)


if __name__ == "__main__":
    unittest.main()
