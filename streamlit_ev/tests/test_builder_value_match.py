"""Builder: an unchanged boolean field without a value does not look edited (`builder.values_match`).
Found by clicking through the UI (2026-12-30)."""

import os
import sys
import unittest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)

import builder  # noqa: E402


class BooleanValuesTests(unittest.TestCase):
    def test_no_value_and_any_match(self):
        for repo in ("", None, "Any"):
            self.assertTrue(builder.values_match("Any", repo, "boolean"), repo)
            self.assertTrue(builder.values_match("", repo, "boolean"), repo)

    def test_true_and_its_spellings_match(self):
        self.assertTrue(builder.values_match(True, "true", "boolean"))
        self.assertTrue(builder.values_match("True", True, "boolean"))

    def test_real_differences_stay(self):
        self.assertFalse(builder.values_match("true", "false", "boolean"))
        self.assertFalse(builder.values_match("Any", "true", "boolean"))
        self.assertFalse(builder.values_match("a", "b", "string"))


if __name__ == "__main__":
    unittest.main()
