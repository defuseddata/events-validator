"""One script run gets one answer about the access list; the next run asks again."""
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../app")))

from helpers import access_store, authz
from helpers.identity import Identity


def _document(*admins):
    return json.dumps({"version": 1, "admins": list(admins),
                       "workspaces": {"demo-a": {"members": ["bob@example.com"]}}}).encode()


GOOD = _document("alice@example.com")


class Fake:
    """A store on a scripted file and clock, installed as the store of the app."""

    def __init__(self):
        self.now = 1000.0
        self.answer = (GOOD, "r1")
        self.calls = 0
        self.seen = []
        self.store = access_store.AccessStore(self.read, clock=lambda: self.now)

    def read(self):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def later(self, answer=None, seconds=61):
        """The cache runs out, and the file may say something else by now."""
        self.now += seconds
        if answer is not None:
            self.answer = answer

    def look(self):
        state = access_store.load()
        self.seen.append((state.status, state.revision))


FAKE = None  # read by the scripts below


def _twice_script():
    from test_access_store_per_run import FAKE as fake
    fake.look()
    fake.later()
    fake.look()


def _write_script():
    from helpers import access_store
    from test_access_store_per_run import FAKE as fake
    fake.look()
    fake.answer = (fake.answer[0], "r2")
    access_store.invalidate()
    fake.look()
    fake.later((fake.answer[0], "r3"))
    fake.look()


def _retry_script():
    from helpers import access_store
    from test_access_store_per_run import FAKE as fake
    fake.look()
    fake.later(seconds=access_store.RETRY_SECONDS + 1)
    state = access_store.refresh_if_due()
    fake.seen.append((state.status, state.revision))
    fake.look()


def _next_run_script():
    """What Streamlit does before every rerun, also of a fragment or dialog only, which never
    gets to `gate.check()`. AppTest cannot rerun a fragment alone, so the reset is called here."""
    from streamlit.runtime.scriptrunner_utils.script_run_context import get_script_run_ctx
    from test_access_store_per_run import FAKE as fake
    fake.look()
    fake.later((fake.answer[0], "r2"))
    get_script_run_ctx().reset(fragment_ids_this_run=["part"])
    fake.look()


class PerRunTests(unittest.TestCase):
    def setUp(self):
        global FAKE
        FAKE = self.fake = Fake()
        # The scripts import this module by name, whatever name the test runner loaded it under.
        for patcher in (patch.dict(sys.modules, {"test_access_store_per_run": sys.modules[__name__]}),
                        patch.object(access_store, "_store", self.fake.store),
                        patch.dict(os.environ, {"ACCESS_CONTROL": "enforced", "BREAK_GLASS_ADMINS": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)
        out = redirect_stdout(StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def run_app(self, script):
        at = script if isinstance(script, AppTest) else AppTest.from_function(script, default_timeout=30)
        at.run()
        self.assertEqual([e.value for e in at.exception], [])
        return at

    def test_one_answer_within_a_run_and_a_new_one_in_the_next(self):
        at = AppTest.from_function(_twice_script, default_timeout=30)
        self.fake.answer = (GOOD, "r1")
        self.run_app(at)
        self.assertEqual(self.fake.seen, [(access_store.OK, "r1")] * 2)
        self.assertEqual(self.fake.calls, 1)
        self.fake.answer = (GOOD, "r2")
        self.run_app(at)
        self.assertEqual(self.fake.seen[2:], [(access_store.OK, "r2")] * 2)

    def test_slow_read_cannot_change_the_answer_halfway(self):
        """The waiter gave up; the other session's read finishes before the run is over."""
        def look_twice():
            import threading
            from helpers import access_store
            from test_access_store_per_run import FAKE as fake
            fake.store._flight = flight = threading.Event()  # somebody else is reading
            fake.look()
            fake.store._flight = None                        # ... and is now done
            flight.set()
            fake.look()

        with patch.object(access_store, "WAIT_SECONDS", 0.01):
            self.run_app(look_twice)
        self.assertEqual(self.fake.seen, [(access_store.UNAVAILABLE, None)] * 2)

    def test_listed_admin_is_not_admin_and_member_in_one_run(self):
        def check():
            from helpers import access_store, authz
            from helpers.identity import Identity
            from test_access_store_per_run import FAKE as fake
            admin = authz.is_admin(Identity("alice@example.com", "1", None, "iap"))
            fake.later((fake.good, "r2"))  # the file can be read again
            fake.seen.append((admin, access_store.load().access))

        self.fake.answer = access_store.ReadError("down")
        self.fake.good = GOOD
        self.run_app(check)
        self.assertEqual(self.fake.seen, [(False, None)])

    def test_own_write_is_seen_at_once(self):
        self.run_app(_write_script)
        self.assertEqual([revision for _, revision in self.fake.seen], ["r1", "r2", "r2"])

    def test_try_again_reads_anew_and_the_run_keeps_that_answer(self):
        self.fake.answer = access_store.ReadError("down")
        at = AppTest.from_function(_retry_script, default_timeout=30)
        with patch.object(self.fake.store, "_read",
                          side_effect=[access_store.ReadError("down"), (GOOD, "r2")]):
            self.run_app(at)
        self.assertEqual(self.fake.seen, [(access_store.UNAVAILABLE, None),
                                          (access_store.OK, "r2"), (access_store.OK, "r2")])

    def test_fragment_rerun_asks_again(self):
        self.run_app(_next_run_script)
        self.assertEqual(self.fake.seen, [(access_store.OK, "r1"), (access_store.OK, "r2")])

    def test_outside_a_run_nothing_is_remembered(self):
        identity = Identity("alice@example.com", "1", None, "iap")
        self.assertTrue(authz.is_admin(identity))
        self.fake.later((_document("carol@example.com"), "r2"))
        self.assertFalse(authz.is_admin(identity))


if __name__ == "__main__":
    unittest.main()
