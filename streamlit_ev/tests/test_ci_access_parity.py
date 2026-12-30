"""
The sync workflow's "Check access.json" step and `helpers.access_model.parse_access` must accept and
reject the same files: otherwise a list that passes CI could close the app, or a good one be blocked.
The CI script is taken from the workflow template itself and run on the same content.
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import access_model as am

TEMPLATE = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../terraform_backend/templates/sync-to-gcs.yml"))


def ci_script():
    with open(TEMPLATE, encoding="utf-8") as f:
        template = f.read()
    step = template.split("- name: Check access.json\n", 1)[1]
    body = step.split("python3 - <<'PY'\n", 1)[1]
    return textwrap.dedent(body.split("\n          PY\n", 1)[0]) + "\n"


def doc(**changes):
    data = {"version": 1, "admins": ["alice@example.com"], "workspaces": {"demo-a": {"members": []}}}
    data.update(changes)
    return json.dumps(data)


def members(*entries):
    return doc(workspaces={"demo-a": {"members": list(entries)}})


ENTRIES = [
    "bob@example.com", " Bob@Example.COM ", "a.b+x@example.com", "o'neil@example.com", "someone@gmail.com",
    "*@example.com", "*@Agency.Example.com", " *@example.com ", "*@gmail.com", "*@GoogleMail.com",
    "*@com", "*@*.example.com", "*@", "*@.example.com", "*@example.com.", "**@example.com",
    "group:team@example.com", "GROUP:x", "user:bob@example.com",
    "bob@example", "bob", "", " ", "@example.com", "bob@", "a@b@example.com", "a b@example.com",
    "a@example..com", "a@.example.com", "a,b@example.com", "a/b@example.com", "a:b@example.com",
    "bob*@example.com", "a\x00@example.com", "a\x7f@example.com", "a\tb@example.com",
    "bob@example.com\n", "a\u200b@example.com", "\u212a@example.com", "bob@ex\u00e4mple.com",
    "\u00a0bob@example.com\u00a0", "\u00a0*@example.com", "bob@example.com\u200b", "\ud800@example.com",
    "a" * 242 + "@example.com", "a" * 243 + "@example.com", " " + "a" * 242 + "@example.com ",
    1, 1.5, True, None, [], ["bob@example.com"], {}, {"email": "bob@example.com"},
]

FILES = {
    "good": doc(),
    "empty workspaces": doc(workspaces={}),
    "default": doc(workspaces={"default": {"members": ["*@example.com"]}}),
    "duplicate entries": members("bob@example.com", "BOB@example.com"),
    "not json": "{",
    "empty file": "",
    "trailing comma": '{"version": 1,}',
    "bom": "\ufeff" + doc(),
    "utf-16": doc().encode("utf-16"),
    "bad utf-8": b"\xff",
    "a list": "[]",
    "a string": '"x"',
    "null": "null",
    "too big": doc() + " " * am.MAX_BYTES,
    "just fits": doc() + " " * (am.MAX_BYTES - len(doc())),
    "deep": "[" * 100000,
    "huge number": '{"version": ' + "1" * 5000 + "}",
    "no version": json.dumps({"admins": ["a@example.com"], "workspaces": {}}),
    "version 2": doc(version=2),
    "version string": doc(version="1"),
    "version true": doc(version=True),
    "version float": doc(version=1.0),
    "unknown key": doc(extra=1),
    "no admins key": json.dumps({"version": 1, "workspaces": {}}),
    "no workspaces key": json.dumps({"version": 1, "admins": ["a@example.com"]}),
    "no admins": doc(admins=[]),
    "admins string": doc(admins="a@example.com"),
    "admins object": doc(admins={}),
    "admins null": doc(admins=None),
    "admin domain": doc(admins=["*@example.com"]),
    "admin group": doc(admins=["group:a@example.com"]),
    "admin not a string": doc(admins=[1]),
    "workspaces list": doc(workspaces=[]),
    "workspaces null": doc(workspaces=None),
    "workspace is a list": doc(workspaces={"demo-a": []}),
    "members string": doc(workspaces={"demo-a": {"members": "a@example.com"}}),
    "members object": doc(workspaces={"demo-a": {"members": {}}}),
    "typo member": doc(workspaces={"demo-a": {"member": []}}),
    "no members": doc(workspaces={"demo-a": {}}),
    "extra in workspace": doc(workspaces={"demo-a": {"members": [], "x": 1}}),
    "duplicate workspace": '{"version": 1, "admins": ["a@example.com"], "workspaces": '
                           '{"demo-a": {"members": []}, "demo-a": {"members": []}}}',
    "duplicate top key": '{"version": 1, "version": 1, "admins": ["a@example.com"], "workspaces": {}}',
    "duplicate members": '{"version": 1, "admins": ["a@example.com"], "workspaces": '
                         '{"demo-a": {"members": [], "members": []}}}',
}
for ws_id in ["team_b", "0", "a" * 63, "a" * 64, "Demo", "-a", "_a", "", "a b", "a/b", "demo\n", "\u00e9",
              "workspace", "access"]:
    FILES[f"workspace id {ws_id!r}"] = doc(workspaces={ws_id: {"members": []}})
for entry in ENTRIES:
    FILES[f"member {entry!r}"] = members(entry)
    FILES[f"admin {entry!r}"] = doc(admins=[entry])


class ParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.script = os.path.join(cls.tmp.name, "check_access.py")
        with open(cls.script, "w", encoding="utf-8") as f:
            f.write(ci_script())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_ci(self, content):
        with tempfile.TemporaryDirectory(dir=self.tmp.name) as repo:
            with open(os.path.join(repo, "access.json"), "wb") as f:
                f.write(content)
            result = subprocess.run([sys.executable, "-I", self.script], cwd=repo,
                                    capture_output=True, text=True, timeout=30)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn(result.returncode, (0, 1))
        return result.returncode == 0

    def test_same_files_are_accepted_and_rejected(self):
        verdicts = set()
        for label, content in FILES.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            try:
                am.parse_access(raw)
                accepted = True
            except am.AccessListError:
                accepted = False
            verdicts.add(accepted)
            with self.subTest(label):
                self.assertEqual(self.run_ci(raw), accepted)
        self.assertEqual(verdicts, {True, False})


if __name__ == "__main__":
    unittest.main()
