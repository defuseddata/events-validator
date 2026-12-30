import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import draft  # noqa: E402
from helpers.draft import BASELINE_KEY, is_builder_draft_dirty, mark_builder_clean, snapshot  # noqa: E402
from helpers import workspace  # noqa: E402


def _schema(name="purchase"):
    return {
        0: {"key": "event_name", "type": "string", "value": name},
        1: {"key": "version", "type": "number", "value": 1},
        2: {"key": "demo-a", "type": "string", "value": "x"},
    }


class DraftTestCase(unittest.TestCase):
    def setUp(self):
        self.session = {}
        fake_st = types.SimpleNamespace(session_state=self.session)
        patchers = [patch.object(draft, "st", fake_st), patch.object(workspace, "st", fake_st)]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)


class TestSnapshot(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(snapshot({}), {"event_name": "", "schema": {"saved": {}, "unnamed": {}},
                                        "schema_version": 0})

    def test_compares_what_save_writes(self):
        # A render turns a loaded True into "true" and drops an empty value: the file is the same.
        loaded = {2: {"key": "is_member", "type": "boolean", "value": True, "description": ""},
                  3: {"key": "coupon", "type": "string", "value": "", "description": ""}}
        rendered = {2: {"key": "is_member", "type": "boolean", "value": "true", "description": ""},
                    3: {"key": "coupon", "type": "string", "description": ""}}
        self.assertEqual(snapshot({"schema": loaded}), snapshot({"schema": rendered}))
        rendered[2]["value"] = "false"
        self.assertNotEqual(snapshot({"schema": loaded}), snapshot({"schema": rendered}))

    def test_a_field_named_like_a_core_entry_still_counts(self):
        loaded = {2: {"key": "version", "type": "string", "value": "a", "description": ""}}
        edited = {2: {**loaded[2], "value": "b"}}
        self.assertNotEqual(snapshot({"schema": loaded}), snapshot({"schema": edited}))

    def test_a_field_without_a_name_is_unsaved_work(self):
        # Save leaves it out, but switching workspace must not drop it silently.
        loaded = {2: {"key": "currency", "type": "string", "value": "EUR", "description": ""}}
        building = dict(loaded)
        building[3] = {"key": "", "type": "number", "value": "5", "description": "price"}
        self.assertNotEqual(snapshot({"schema": loaded}), snapshot({"schema": building}))
        nested = {2: {"key": "items", "type": "array", "description": "",
                      "nestedSchema": {"0": {"key": "", "type": "string", "value": "x"}}}}
        self.assertNotEqual(snapshot({"schema": nested}),
                            snapshot({"schema": {2: {**nested[2], "nestedSchema": {}}}}))

    def test_strips_event_name_and_keeps_values(self):
        snap = snapshot({"event_name": "  add_to_cart ", "schema": {2: {"key": "a"}}, "schema_version": 3})
        self.assertEqual(snap["event_name"], "add_to_cart")
        self.assertEqual(snap["schema"], {2: {"key": "a"}})
        self.assertEqual(snap["schema_version"], 3)

    def test_leaves_out_the_core_fields(self):
        # The Builder rewrites fields 0 and 1 on every render; their content is compared through
        # event_name and schema_version.
        snap = snapshot({"schema": {0: {"key": "event_name", "description": "x"}, 1: {"key": "version"},
                                    2: {"key": "currency"}}})
        self.assertEqual(snap["schema"], {2: {"key": "currency"}})

    def test_is_deep_copy(self):
        state = {"event_name": "purchase", "schema": {2: {"key": "demo-b", "nestedSchema": {}}}, "schema_version": 1}
        snap = snapshot(state)
        state["schema"][2]["key"] = "changed"
        state["schema"][2]["nestedSchema"]["3"] = {"key": "new"}
        self.assertEqual(snap["schema"], {2: {"key": "demo-b", "nestedSchema": {}}})


class TestDirty(DraftTestCase):
    def test_not_dirty_without_content_and_without_baseline(self):
        self.assertFalse(is_builder_draft_dirty())

    def test_dirty_with_content_and_without_baseline(self):
        self.session["event_name"] = "demo-a"
        self.assertTrue(is_builder_draft_dirty())

    def test_dirty_with_fields_and_without_baseline(self):
        self.session["schema"] = {2: {"key": "purchase", "type": "string", "value": ""}}
        self.assertTrue(is_builder_draft_dirty())

    def test_not_dirty_right_after_mark_clean(self):
        self.session.update(event_name="purchase", schema=_schema(), schema_version=1)
        mark_builder_clean()
        self.assertIn(BASELINE_KEY, self.session)
        self.assertFalse(is_builder_draft_dirty())

    def test_dirty_after_schema_change(self):
        self.session.update(event_name="purchase", schema=_schema(), schema_version=1)
        mark_builder_clean()
        self.session["schema"][2]["value"] = "y"
        self.assertTrue(is_builder_draft_dirty())

    def test_dirty_after_event_name_change(self):
        self.session.update(event_name="purchase", schema=_schema(), schema_version=1)
        mark_builder_clean()
        self.session["event_name"] = "add_to_cart"
        self.assertTrue(is_builder_draft_dirty())

    def test_dirty_after_version_change(self):
        self.session.update(event_name="purchase", schema=_schema(), schema_version=1)
        mark_builder_clean()
        self.session["schema_version"] = 2
        self.assertTrue(is_builder_draft_dirty())

    def test_not_dirty_after_clear_builder_state_with_nothing_loaded(self):
        self.session.update(event_name="purchase", schema=_schema(), schema_version=1)
        mark_builder_clean()
        workspace.clear_builder_state()
        self.assertNotIn(BASELINE_KEY, self.session)
        self.assertFalse(is_builder_draft_dirty())


if __name__ == "__main__":
    unittest.main()
