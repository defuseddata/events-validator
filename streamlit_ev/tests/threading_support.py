"""Helpers for tests of code that several Streamlit sessions run at once: a fetch that can be made
to hang (`Slow`) and a test case that runs calls in threads (`Threaded`). Not a test module."""

import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO


WAIT = 2  # generous: nothing here waits this long when the code is right


class Slow:
    """A fetch that can be made to hang until `release` is set."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0
        self.hang = False
        self.started, self.release = threading.Event(), threading.Event()

    def __call__(self):
        self.calls += 1
        answer = self.answer
        if self.hang:
            self.hang = False
            self.started.set()
            self.release.wait(10)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Threaded(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        out = redirect_stdout(StringIO())
        self.log = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def background(self, call):
        """Run `call` in a thread; the list gets its result (or exception)."""
        result = []

        def run():
            try:
                result.append(call())
            except Exception as e:  # noqa: BLE001
                result.append(e)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 15)
        return thread, result

    def hang(self, slow, call):
        slow.hang = True
        leader = self.background(call)
        self.addCleanup(slow.release.set)  # runs before the join
        self.assertTrue(slow.started.wait(WAIT))
        return leader

    def prompt(self, call):
        thread, result = self.background(call)
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "blocked behind the read of another session")
        return result[0]

    def finish(self, slow, leader):
        slow.release.set()
        leader[0].join(WAIT)
        return leader[1][0]
