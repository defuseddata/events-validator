import os
import sys
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import pyarrow as pa
from google.cloud import bigquery
from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

import validation_report  # noqa: E402

START, END = date(2026, 12, 1), date(2026, 12, 7)

HOSTILE = [
    "x' OR 1=1 --",
    "demo-a`; DROP TABLE t; --",
    'a" OR "1"="1',
    "line\nbreak",
    "demo-b) OR (1=1",
]


def fake_client():
    client = MagicMock()
    client.query.return_value.to_arrow.return_value = pa.table({"event_name": ["purchase"]})
    return client


class TestWorkspaceQuery(unittest.TestCase):
    def setUp(self):
        validation_report.fetch_data.clear()
        self.client = fake_client()
        patches = [
            patch.object(validation_report, "get_bq_client", return_value=self.client),
            patch.object(validation_report, "BQ_PROJECT", "test-project"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(validation_report.fetch_data.clear)

    def _last_call(self):
        query = self.client.query.call_args.args[0]
        params = self.client.query.call_args.kwargs["job_config"].query_parameters
        return query, {p.name: p for p in params}

    def test_default_workspace_uses_is_null(self):
        validation_report.fetch_data(START, END, "default")
        query, params = self._last_call()
        self.assertIn("AND workspace IS NULL", query)
        self.assertNotIn("@workspace", query)
        self.assertNotIn("COALESCE", query)
        self.assertNotIn("workspace", params)
        self.assertEqual(set(params), {"start_date", "end_date"})

    def test_named_workspace_uses_a_parameter(self):
        validation_report.fetch_data(START, END, "demo-b")
        query, params = self._last_call()
        self.assertIn("AND workspace = @workspace", query)
        self.assertNotIn("IS NULL", query)
        self.assertNotIn("COALESCE", query)
        self.assertNotIn("demo-b", query)
        p = params["workspace"]
        self.assertIsInstance(p, bigquery.ScalarQueryParameter)
        self.assertEqual(p.type_, "STRING")
        self.assertEqual(p.value, "demo-b")

    def test_cache_key_differs_between_workspaces(self):
        validation_report.fetch_data(START, END, "default")
        validation_report.fetch_data(START, END, "default")
        self.assertEqual(self.client.query.call_count, 1)  # same workspace: served from cache

        validation_report.fetch_data(START, END, "demo-b")
        self.assertEqual(self.client.query.call_count, 2)  # other workspace: new query
        self.assertEqual(self._last_call()[1]["workspace"].value, "demo-b")

        validation_report.fetch_data(START, END, "default")
        self.assertEqual(self.client.query.call_count, 2)  # back to default: its own cache entry

    def test_hostile_workspace_values_never_reach_the_sql(self):
        for value in HOSTILE:
            with self.subTest(value=value):
                validation_report.fetch_data(START, END, value)
                query, params = self._last_call()
                self.assertNotIn(value, query)
                self.assertIn("workspace = @workspace", query)
                self.assertEqual(params["workspace"].value, value)


SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import polars as pl
import streamlit as st
import validation_report

calls = []
def fake_fetch(start_date, end_date, workspace):
    calls.append(workspace)
    st.session_state["fetched_for"] = list(calls)
    return pl.DataFrame()

# The module is shared with the other tests in this process: restore the real function.
real_fetch = validation_report.fetch_data
validation_report.fetch_data = fake_fetch
try:
    validation_report.render_validation_report()
finally:
    validation_report.fetch_data = real_fetch
"""


class TestReportShowsWorkspace(unittest.TestCase):
    def test_default(self):
        at = AppTest.from_string(SCRIPT, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn("Workspace: default", [c.value for c in at.caption])
        self.assertEqual(at.session_state["fetched_for"], ["default"])

    def test_the_report_says_it_shows_production_logs(self):
        at = AppTest.from_string(SCRIPT, default_timeout=30).run()
        self.assertIn(
            "This report shows what the live validator logged in production, not the branch selected in the app.",
            [c.value for c in at.caption],
        )

    def test_named_workspace(self):
        at = AppTest.from_string(SCRIPT, default_timeout=30)
        at.session_state["workspace"] = "demo-b"
        at.run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn("Workspace: demo-b", [c.value for c in at.caption])
        self.assertEqual(at.session_state["fetched_for"], ["demo-b"])



class TestErrorsAreNotCached(unittest.TestCase):
    def setUp(self):
        validation_report.fetch_data.clear()
        self.addCleanup(validation_report.fetch_data.clear)
        self.client = MagicMock()
        for p in (patch.object(validation_report, "get_bq_client", return_value=self.client),
                  patch.object(validation_report, "BQ_PROJECT", "test-project")):
            p.start()
            self.addCleanup(p.stop)

    def test_a_failed_query_is_retried_on_the_next_load(self):
        ok = MagicMock()
        ok.to_arrow.return_value = pa.table({"event_name": ["purchase"]})
        self.client.query.side_effect = [RuntimeError("transient 503"), ok]
        with patch.object(validation_report.st, "error") as err:
            first = validation_report.load_data(START, END, "demo-b")
        self.assertTrue(first.is_empty())
        self.assertIn("transient 503", err.call_args[0][0])
        second = validation_report.load_data(START, END, "demo-b")
        self.assertEqual(second["event_name"].to_list(), ["purchase"])  # not the cached failure
        self.assertEqual(self.client.query.call_count, 2)

    def test_missing_workspace_column_gets_a_clear_message(self):
        self.client.query.side_effect = RuntimeError("400 Unrecognized name: workspace at [12:15]")
        with patch.object(validation_report.st, "error") as err:
            df = validation_report.load_data(START, END, "default")
        self.assertTrue(df.is_empty())
        self.assertIn("no `workspace` column yet", err.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
