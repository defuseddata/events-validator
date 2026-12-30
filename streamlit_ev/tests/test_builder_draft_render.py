"""The draft flag against a real Builder render: loading a schema must not look like an edit.

The Builder rewrites the core fields 0 and 1 on every render (without the `description` a loaded
schema carries), which once made every loaded schema look changed and would have opened the
"Unsaved changes" dialog on every workspace switch.
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

import requests
from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

from helpers import github, storage

SCRIPT = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
st.session_state.setdefault("schema_branch", "test")
if "loaded_once" not in st.session_state:
    st.session_state.loaded_once = True
    from helpers.helpers import readSchemaAndSetState
    readSchemaAndSetState({{
        "event_name": {{"value": "purchase", "description": "A completed order"}},
        "version": {{"value": 2, "description": "second version"}},
        "currency": {{"type": "string", "value": "EUR"}},
        "items": {{"type": "array", "items": {{"item_id": {{"type": "string"}}}}}},
    }})
import builder
builder.render_builder()
from helpers.draft import is_builder_draft_dirty
from helpers.helpers import export_schema
st.session_state["DIRTY"] = is_builder_draft_dirty()
st.session_state["EXPORT"] = export_schema()
"""


def fake_get(url, **kwargs):
    r = MagicMock()
    r.json.return_value = []
    if url.endswith("/contents/schemas"):
        r.status_code, r.json.return_value = 200, [{"name": "purchase.json", "type": "file"}]
    elif url.endswith("/branches/test"):
        r.status_code = 200
    elif url.endswith("/branches"):
        r.status_code, r.json.return_value = 200, [{"name": "main"}, {"name": "test"}]
    else:  # repo.json and anything else: not found -> Builder falls back to {}
        r.status_code = 404
    if r.status_code >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(str(r.status_code))
    return r


class TestDraftAfterBuilderRender(unittest.TestCase):
    def setUp(self):
        github.invalidate_schema_list_cache()
        for p in (
            patch.object(storage, "GITHUB_CONFIGURED", True),
            patch.object(github, "SCHEMA_REPO_OWNER", "o"),
            patch.object(github, "SCHEMA_REPO_NAME", "r"),
            patch.object(github, "DEFAULT_BRANCH", "main"),
            patch.object(requests, "get", side_effect=fake_get),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.at = AppTest.from_string(SCRIPT, default_timeout=30)
        self.at.run()
        self.assertEqual(len(self.at.exception), 0, [e.value for e in self.at.exception])

    def test_loaded_schema_is_not_dirty_after_renders(self):
        self.assertFalse(self.at.session_state["DIRTY"])
        self.at.run()
        self.assertFalse(self.at.session_state["DIRTY"])

    def test_descriptions_of_event_name_and_version_survive_renders(self):
        # The saved file is built by export_schema(); the Builder used to drop these two descriptions.
        self.at.run()
        export = self.at.session_state["EXPORT"]
        self.assertEqual(export["event_name"]["description"], "A completed order")
        self.assertEqual(export["version"]["description"], "second version")
        self.assertEqual(export["event_name"]["value"], "purchase")
        self.assertEqual(export["version"]["value"], 2)

    def test_an_edit_through_a_widget_makes_it_dirty(self):
        # Edits go through the Builder's widgets (a value written straight into session state is
        # overwritten by the widget on the next render), so the test uses one: the version field.
        self.at.number_input(key="schema_version_input").set_value(3).run()
        self.assertTrue(self.at.session_state["DIRTY"])



# Fields the Builder's renders rewrite without changing the saved file: a boolean (True -> "true"),
# a type-only string (its empty "value" is dropped) and a regex field.
REWRITTEN_FIELDS = (
    '"is_member": {{"type": "boolean", "value": True}}, '
    '"coupon": {{"type": "string"}}, '
    '"email": {{"type": "string", "regex": "^.+@.+$"}},'
)


class TestDraftWithFieldsTheBuilderRewrites(TestDraftAfterBuilderRender):
    def setUp(self):
        global SCRIPT
        original = SCRIPT
        SCRIPT = SCRIPT.replace('"currency": {{"type": "string", "value": "EUR"}},'.replace("{{", "{").replace("}}", "}"),
                                REWRITTEN_FIELDS.replace("{{", "{").replace("}}", "}"))
        assert SCRIPT != original
        try:
            super().setUp()
        finally:
            SCRIPT = original



class TestDraftLoadedWithFieldsCollapsed(TestDraftWithFieldsTheBuilderRewrites):
    """Collapsed fields are not rendered, so they are rewritten only when expanded later."""

    def setUp(self):
        global SCRIPT
        original = SCRIPT
        SCRIPT = SCRIPT.replace('st.session_state.setdefault("schema_branch", "test")',
                                'st.session_state.setdefault("schema_branch", "test")\n'
                                'st.session_state.setdefault("expanded_schema_builder", False)')
        assert SCRIPT != original
        try:
            super().setUp()
        finally:
            SCRIPT = original

    def test_expanding_the_fields_later_is_not_an_edit(self):
        self.assertFalse(self.at.session_state["DIRTY"])
        self.at.session_state["expanded_schema_builder"] = True
        self.at.run()
        self.assertFalse(self.at.session_state["DIRTY"])

    def test_an_edit_through_a_widget_makes_it_dirty(self):
        self.at.session_state["expanded_schema_builder"] = True
        self.at.run()
        super().test_an_edit_through_a_widget_makes_it_dirty()


if __name__ == "__main__":
    unittest.main()
