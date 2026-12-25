"""A line on stderr every few minutes while a review runs (#437).

A review prints nothing between its start and its report, and a long one
then looks hung. The line says how long it runs, which step it is in and
how many engine calls of that step have ended.
"""

from __future__ import annotations

import sys
import threading
import time

INTERVAL_S = 180.0

# The progress of the running review. ``rh eval`` reviews without one.
_ACTIVE = None


def note(step, done, total):
    """``done`` of the ``total`` engine calls of ``step`` have ended."""
    if _ACTIVE is not None:
        _ACTIVE.state = (step, done, total)


def clear():
    """The step has ended. The calls between two steps are not counted,
    so the line then gives only the time."""
    if _ACTIVE is not None:
        _ACTIVE.state = None


class Progress:
    """Context manager that prints the line until the review ends."""

    def __init__(self, interval=INTERVAL_S):
        self.interval = float(interval)
        self.state = None
        self._started = 0.0
        self._stop = threading.Event()
        self._thread = None

    def line(self):
        minutes = int((time.monotonic() - self._started) / 60)
        text = "radarhound: still running after %d minute%s" % (
            minutes, "" if minutes == 1 else "s")
        if self.state is not None:
            text += " (%s: %d of %d engine calls done)" % self.state
        return text

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                print(self.line(), file=sys.stderr, flush=True)
            except (OSError, ValueError):
                return  # nobody reads stderr any more

    def __enter__(self):
        global _ACTIVE
        self._started = time.monotonic()
        _ACTIVE = self
        self._thread = threading.Thread(
            target=self._run, name="rh-progress", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        global _ACTIVE
        _ACTIVE = None
        self._stop.set()
        self._thread.join(timeout=2)
        return False
