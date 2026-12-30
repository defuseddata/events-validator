"""Readable labels: the repo badge is not gray and the Builder's revert hint is full-contrast small
text (contrast at least 4.5:1, 2026-12-30)."""

import os
import sys
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

from helpers import components  # noqa: E402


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
