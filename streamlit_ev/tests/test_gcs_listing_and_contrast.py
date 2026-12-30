"""GCS mode: a failed schema listing is an error, never "no schemas". Plus readable labels."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

from helpers import components, gcp, storage  # noqa: E402

EXPLORER = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
import explorer
from helpers import storage
# Other test modules replace these on the shared module: put the real ones back.
explorer.list_schemas = storage.list_schemas
explorer.read_schemas_parallel = storage.read_schemas_parallel
explorer.is_github_mode = storage.is_github_mode
explorer.render_storage_status = lambda: None
st.session_state.setdefault("repo", {{}})
explorer.render_explorer()
"""

BUILDER = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
import streamlit as st
st.session_state.setdefault("event_name", "purchase")
st.session_state.setdefault("repo", {{"currency": {{"type": "string", "value": "PLN"}}}})
import builder
builder.render_builder()
"""


def failing_bucket():
    bucket = MagicMock()
    bucket.list_blobs.side_effect = RuntimeError("403 forbidden")
    return bucket


class GcsListingTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(storage, "GITHUB_CONFIGURED", False),
                  patch.object(gcp, "get_bucket", return_value=failing_bucket()),
                  patch.dict(os.environ, {"ACCESS_CONTROL": "", "K_SERVICE": "", "IAP_AUDIENCE": ""})):
            p.start()
            self.addCleanup(p.stop)

    def _app(self, script):
        at = AppTest.from_string(script, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def test_listing_raises(self):
        with self.assertRaisesRegex(RuntimeError, "403"):
            storage.list_schemas()

    def test_a_working_listing_can_still_be_empty_or_list_schemas(self):
        def blob(name):
            b = MagicMock()
            b.name = name
            return b
        bucket = MagicMock()
        bucket.list_blobs.return_value = []
        with patch.object(gcp, "get_bucket", return_value=bucket):
            self.assertEqual(storage.list_schemas(), [])  # an empty workspace is not an error
            bucket.list_blobs.return_value = [blob("purchase.json"), blob("repo.json"), blob("notes.txt")]
            self.assertEqual(storage.list_schemas(), ["purchase.json"])

    def test_no_client_raises(self):
        with patch.object(gcp, "get_bucket", return_value=None), self.assertRaises(RuntimeError):
            storage.list_schemas()

    def test_explorer_shows_the_error_instead_of_no_schemas(self):
        at = self._app(EXPLORER)
        self.assertTrue(any("Failed to fetch schemas" in e.value for e in at.error))
        self.assertFalse(any("No schemas found" in i.value for i in at.info))

    def test_builder_blocks_the_save(self):
        with patch.object(gcp, "readRepoFromJson", return_value={}):
            at = self._app(BUILDER)
        self.assertTrue(any("Cannot verify existing schemas" in e.value for e in at.error))
        self.assertTrue(at.button(key="send_gcp_btn").disabled)


class ContrastTests(unittest.TestCase):
    def test_repo_badge_is_not_gray(self):
        script = f"""
import sys
sys.path.insert(0, {APP_DIR!r})
from helpers import components
components.render_branch_selector(key="k")
"""
        with patch.object(components, "is_github_mode", return_value=True), \
             patch.object(components, "get_storage_info", return_value={"configured": True, "owner": "o", "repo": "r"}), \
             patch.object(components, "list_branches", return_value=["main"]), \
             patch.object(components, "get_current_branch", return_value="main"), \
             patch.dict(os.environ, {"ACCESS_CONTROL": "", "K_SERVICE": "", "IAP_AUDIENCE": ""}):
            at = AppTest.from_string(script, default_timeout=30).run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn(":blue-badge[GitHub · o/r @ main]", [m.value for m in at.markdown])

    def test_builder_revert_hint_is_full_contrast_small_text(self):
        with open(os.path.join(APP_DIR, "builder.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn(":gray[", source)
        self.assertEqual(source.count('cols[0].markdown(":small[Differs from'), 2)


if __name__ == "__main__":
    unittest.main()
