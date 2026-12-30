"""Builder: a workspace switch does not carry the old schema version into the next draft (the version
input is a new widget). Runs the draft tests of `test_builder_draft_render` again with a switch.
Found by clicking through the UI (2026-12-30)."""

import os
import sys
import unittest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, APP_DIR)
sys.path.insert(0, os.path.dirname(__file__))

import test_builder_draft_render as render  # noqa: E402


SWITCH = render.SCRIPT.replace('''import builder
builder.render_builder()''', '''if st.session_state.get("SWITCH"):
    from helpers.workspace import set_current_workspace
    set_current_workspace("demo-b")
    st.session_state.SWITCH = False
import builder
builder.render_builder()''')


class VersionAfterSwitchTests(render.TestDraftAfterBuilderRender):
    def setUp(self):
        original = render.SCRIPT
        render.SCRIPT = SWITCH
        try:
            super().setUp()
        finally:
            render.SCRIPT = original

    def test_the_version_input_is_a_new_widget_after_a_switch(self):
        old = [w for w in self.at.number_input if w.label == "Schema Version"][0]
        self.assertEqual(old.value, 2)
        self.at.session_state["SWITCH"] = True
        self.at.run()
        new = [w for w in self.at.number_input if w.label == "Schema Version"][0]
        self.assertNotEqual(new.key, old.key)  # the browser cannot hand the old value back
        self.assertEqual(new.value, 0)
        self.assertEqual(self.at.session_state["schema_version"], 0)


if __name__ == "__main__":
    unittest.main()
