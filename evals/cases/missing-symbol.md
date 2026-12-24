# Expire idle sessions

Shape: a new test uses a name that does not exist

A session ends after 30 minutes without a request.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "tests/test_session.py",
    "quote": "from web.clock import FrozenClock",
    "body": "`web/clock.py` has `SystemClock` and `FixedClock`, but no `FrozenClock`. The import fails, so none of the new tests runs and the change is untested."
  }
]
~~~

## Before: web/clock.py

~~~python
"""Clocks, so that a test can choose the time."""

import time


class SystemClock:
    def now(self):
        """Seconds since 1970."""
        return time.time()


class FixedClock:
    """Always the same time, until ``advance`` moves it."""

    def __init__(self, now=0.0):
        self._now = now

    def now(self):
        return self._now

    def advance(self, seconds):
        self._now += seconds
~~~

## After: web/session.py

~~~python
"""Login sessions."""

IDLE_SECONDS = 30 * 60


class Session:
    def __init__(self, user_id, clock):
        self.user_id = user_id
        self._clock = clock
        self._last_request = clock.now()

    def expired(self):
        """True after 30 minutes without a request."""
        return self._clock.now() - self._last_request >= IDLE_SECONDS

    def touch(self):
        """Note a request; an expired session stays expired."""
        if not self.expired():
            self._last_request = self._clock.now()
~~~

## After: tests/test_session.py

~~~python
import unittest

from web.clock import FrozenClock
from web.session import IDLE_SECONDS, Session


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock(1000.0)
        self.session = Session(7, self.clock)

    def test_ends_after_the_idle_time(self):
        self.clock.advance(IDLE_SECONDS - 1)
        self.assertFalse(self.session.expired())
        self.clock.advance(1)
        self.assertTrue(self.session.expired())

    def test_a_request_starts_the_time_again(self):
        self.clock.advance(IDLE_SECONDS - 1)
        self.session.touch()
        self.clock.advance(IDLE_SECONDS - 1)
        self.assertFalse(self.session.expired())

    def test_an_expired_session_stays_expired(self):
        self.clock.advance(IDLE_SECONDS)
        self.session.touch()
        self.assertTrue(self.session.expired())
~~~
