"""Notice when the computer slept while a review ran.

A sleeping computer freezes the review. On wake every running engine call
is past its timeout and is stopped, and the report then reads as engine
failures or a spent time budget. :class:`SleepWatch` lets the report say
what really happened.

A background thread wakes every few seconds and reads a clock that keeps
counting while the computer sleeps. A gap between two wake-ups far longer
than the interval means the process did not run in between: the computer
slept (or the process was suspended).

The clock is one that a change of the system time cannot move
(:func:`steady_clock`). Where the system has none, the wall clock is used,
and a large forward correction of the system time then reads as a sleep.
"""

from __future__ import annotations

import sys
import threading
import time

INTERVAL_S = 5.0
# A late wake-up under heavy load is not a sleep; a gap this much longer
# than the interval is.
THRESHOLD_S = 30.0

# The watch of the review that is running, so an engine call can tell
# that the computer slept while it ran (#244).
_ACTIVE = None


def current():
    """The :class:`SleepWatch` of the running review, or None."""
    return _ACTIVE


def attach_budget(budget):
    """Attach ``budget`` to the running watch so engine calls cap to it."""
    watch = current()
    if watch is None:
        return False
    try:
        watch.budget = budget
    except Exception:
        return False
    return True


def steady_clock():
    """A clock in seconds that counts sleep and ignores time changes.

    ``time.monotonic`` does not count sleep on Linux and macOS, so each
    system gets the clock that does. Returns ``time.time`` (the wall
    clock) when none is available.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            tick = ctypes.windll.kernel32.GetTickCount64
            tick.restype = ctypes.c_uint64
            tick()
            return lambda: tick() / 1000.0
        except Exception:
            return time.time
    # Linux: CLOCK_BOOTTIME. macOS: CLOCK_MONOTONIC_RAW keeps counting
    # during sleep (CLOCK_UPTIME_RAW is the one that stops).
    name = "CLOCK_MONOTONIC_RAW" if sys.platform == "darwin" else "CLOCK_BOOTTIME"
    clock_id = getattr(time, name, None)
    if clock_id is None:
        return time.time
    try:
        time.clock_gettime(clock_id)
    except (OSError, AttributeError):
        return time.time
    return lambda: time.clock_gettime(clock_id)


class SleepWatch:
    """Context manager that adds up the time the process did not run."""

    def __init__(self, interval=INTERVAL_S, threshold=THRESHOLD_S,
                 clock=None):
        self.interval = float(interval)
        self.threshold = float(threshold)
        self._clock = clock if clock is not None else steady_clock()
        self._last = None
        self._slept = 0.0
        self._woke = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        # The review's budget, when it set one: a call run again after a
        # sleep is held to it (#244).
        self.budget = None

    def tick(self):
        """Read the clock once and count the gap since the last read.

        The clock is read inside the lock, so two callers can never store
        their readings out of order and count one gap twice.
        """
        with self._lock:
            now = self._clock()
            if self._last is not None:
                gap = now - self._last - self.interval
                if gap > self.threshold:
                    self._slept += gap
                    self._woke = now
                if now < self._last:
                    return
            self._last = now

    def clock(self):
        """The watcher's clock reading, in seconds; it counts sleep."""
        return self._clock()

    def last_wake(self):
        """The clock reading when the last sleep was seen to end, or
        None when the computer has not slept."""
        self.tick()
        with self._lock:
            return self._woke

    def slept_seconds(self):
        """Seconds the process did not run so far.

        Reads the clock first: the review may ask right after a wake-up,
        before the thread has seen the gap.
        """
        self.tick()
        with self._lock:
            return self._slept

    def _run(self):
        while not self._stop.wait(self.interval):
            self.tick()

    def __enter__(self):
        global _ACTIVE
        self.tick()
        self._prev_active = _ACTIVE
        _ACTIVE = self
        self._thread = threading.Thread(
            target=self._run, name="rh-sleepwatch", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        global _ACTIVE
        if _ACTIVE is self:
            _ACTIVE = getattr(self, "_prev_active", None)
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2)
        return False


def minutes_text(seconds):
    """``"about 12 minutes"`` for a slept time, or None under a minute."""
    try:
        minutes = int(round(float(seconds) / 60.0))
    except (TypeError, ValueError):
        return None
    if minutes < 1:
        return None
    return "about %d minute%s" % (minutes, "" if minutes == 1 else "s")


__all__ = ["SleepWatch", "current", "minutes_text", "steady_clock"]
