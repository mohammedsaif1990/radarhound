"""Budgets: stop scheduling new engine calls when over budget (B1b)."""

from __future__ import annotations

import time
import math
import sys

from .engines import NO_START

# #222: a failed call noted this long after a wake, on the monotonic
# clock, is taken for the sleep's: calls in flight across a sleep fail
# around the wake, several at once when they run in parallel.
WAKE_GRACE_S = 600.0
# #320: this many failed calls in a row, all on a network error, stop
# the run: no retry inside the run can fix a DNS or connection error.
# Only calls that ran this long count: a short drop fails the calls in
# flight fast and cheaply, and those stay with the general fail streak.
NETWORK_STREAK_LIMIT = 2
NETWORK_SLOW_S = 30.0

_GRACE_WARNED = set()


def _base_number(value):
    """Return ``value`` as a number, or None when it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def effective_max_calls(max_calls, calls_per_file, n_files, ceiling):
    """Return the call budget scaled by the range size (B15).

    ``min(max(max_calls, calls_per_file * n_files),
    max(ceiling, max_calls))``; any bad input falls back to
    ``max_calls``. ``calls_per_file = 0`` turns scaling off.
    """
    try:
        base = int(max_calls)
    except (TypeError, ValueError):
        return max_calls
    if isinstance(max_calls, bool):
        return max_calls
    per = _base_number(calls_per_file)
    if per is None or per < 0:
        return base
    try:
        count = int(n_files)
    except (TypeError, ValueError):
        return base
    if isinstance(n_files, bool) or count < 0:
        return base
    cap = _base_number(ceiling)
    if cap is None:
        return base
    if per == 0:
        scaled = base
    else:
        scaled = max(base, per * count)
    return min(scaled, max(cap, base))


def effective_max_minutes(max_minutes, minutes_per_file, n_files, ceiling):
    """Return the time budget scaled by the range size (B15).

    Same formula as :func:`effective_max_calls`; any bad input
    falls back to ``max_minutes``. ``minutes_per_file = 0`` off.
    """
    if isinstance(max_minutes, bool):
        return max_minutes
    try:
        base = float(max_minutes)
    except (TypeError, ValueError):
        return max_minutes
    per = _base_number(minutes_per_file)
    if per is None or per < 0:
        return base
    try:
        count = int(n_files)
    except (TypeError, ValueError):
        return base
    if isinstance(n_files, bool) or count < 0:
        return base
    cap = _base_number(ceiling)
    if cap is None:
        return base
    if per == 0:
        scaled = base
    else:
        scaled = max(base, per * count)
    result = min(scaled, max(cap, base))
    if isinstance(result, float) and result.is_integer():
        return int(result)
    return result


class Budget:
    """Track ``max_calls_per_review`` and ``max_minutes``.

    ``check()`` returns a reason string when no further call may be
    scheduled, else None. ``note_call()`` records one completed call.
    """

    def __init__(self, max_calls, max_minutes, started=None,
                 fail_streak_limit=0, slept=None, clock=None,
                 last_wake=None, overrun_grace_minutes=5.0):
        try:
            self.max_calls = int(max_calls)
        except (TypeError, ValueError):
            self.max_calls = 40
        try:
            self.max_minutes = float(max_minutes)
        except (TypeError, ValueError):
            self.max_minutes = 30.0
        try:
            self.fail_streak_limit = int(fail_streak_limit)
        except (TypeError, ValueError):
            self.fail_streak_limit = 0
        try:
            grace = float(overrun_grace_minutes)
            if isinstance(overrun_grace_minutes, bool):
                raise ValueError("bad grace")
            if not (grace >= 0.0):
                raise ValueError("bad grace")
            if grace != grace:
                raise ValueError("bad grace")
            if grace == float("inf") or grace == float("-inf"):
                raise ValueError("bad grace")
        except Exception:
            if overrun_grace_minutes is not None:
                _key = repr(overrun_grace_minutes)
                if _key not in _GRACE_WARNED:
                    _GRACE_WARNED.add(_key)
                    try:
                        sys.stderr.write(
                            "radarhound: warning: overrun_grace_minutes "
                            "must be a number of 0 or more, got %s; "
                            "using 5.0\n" % _key)
                    except Exception:
                        pass
            grace = 5.0
        self.overrun_grace_minutes = grace
        self.started = time.monotonic() if started is None else started
        # #222: seconds the computer slept so far (a callable); that time
        # is not charged to max_minutes, a sleeping machine is not a slow
        # review.
        self._slept = slept
        # Sleep before this budget was made is not this budget's: it is
        # neither taken off its minutes nor taken as a wake (#222 review).
        self._slept_at_init = self._slept_seconds()
        self._slept_seen = self._slept_at_init
        self._woke_at = None
        # The watcher's clock reading at the last wake (#222 review): the
        # wake time is the watcher's, not when this budget first saw it.
        self._last_wake = last_wake
        # time.monotonic stops while the computer sleeps on Linux and
        # macOS, so the time slept is counted on ``clock``, one that keeps
        # running (the sleep watcher's), or it would be taken off twice.
        self._clock = clock
        self._mono_at_init = time.monotonic()
        self._clock_at_init = self._read_clock()
        self.calls_made = 0
        self.hit = None
        self.fail_streak = 0
        self.last_failure = None
        # How many calls failed, by kind ("timed out", "exit 2").
        self.failure_kinds = {}
        self.no_start = None
        self.net_streak = 0
        self._net_noted_at = None

    def _slept_seconds(self):
        if self._slept is None:
            return 0.0
        try:
            return max(0.0, float(self._slept()))
        except Exception:
            return 0.0

    def _read_clock(self):
        if self._clock is None:
            return None
        try:
            return float(self._clock())
        except Exception:
            return None

    def _note_wake(self):
        """Read the sleep total; when it grew, remember the wake."""
        slept_now = self._slept_seconds()
        if slept_now > self._slept_seen:
            self._slept_seen = slept_now
            self._woke_at = time.monotonic()

    def _just_woke(self):
        """Whether the computer woke, after this budget was made, less
        than WAKE_GRACE_S ago."""
        if self._last_wake is not None:
            try:
                woke = self._last_wake()
                now = self._read_clock()
                if woke is None or now is None \
                        or self._clock_at_init is None:
                    return False
                woke = float(woke)
                return (woke > self._clock_at_init
                        and now - woke <= WAKE_GRACE_S)
            except Exception:
                return False
        return (self._woke_at is not None
                and time.monotonic() - self._woke_at <= WAKE_GRACE_S)

    def elapsed_minutes(self):
        """Minutes of running time spent, not counting time asleep."""
        now = time.monotonic()
        clock_now = self._read_clock()
        if self._slept is None or clock_now is None \
                or self._clock_at_init is None:
            return max(0.0, now - self.started) / 60.0
        # Time before this budget was made, on the monotonic clock, plus
        # time since on the clock that counts sleep, less the time slept.
        self._note_wake()
        elapsed = ((self._mono_at_init - self.started)
                   + (clock_now - self._clock_at_init)
                   - (self._slept_seen - self._slept_at_init))
        return max(0.0, elapsed) / 60.0

    def call_timeout_s(self, default_s):
        """Cap an in-flight call at the time left plus the grace."""
        try:
            grace = float(self.overrun_grace_minutes)
            if isinstance(self.overrun_grace_minutes, bool):
                raise ValueError("bad grace")
        except Exception:
            return default_s
        if grace == 0.0:
            return default_s
        try:
            if isinstance(default_s, bool):
                return default_s
            default = float(default_s)
        except Exception:
            return default_s
        if not (default > 0.0):
            return default_s
        try:
            remaining = max(
                0.0, float(self.max_minutes) - self.elapsed_minutes())
        except Exception:
            return default_s
        try:
            cap = max(60.0, (remaining + grace) * 60.0)
        except Exception:
            return default_s
        try:
            if default <= cap:
                return default_s
            return cap
        except Exception:
            return default_s

    def overrun_minutes(self):
        """How far past ``max_minutes`` the run has gone (never below 0)."""
        try:
            return max(
                0.0, self.elapsed_minutes() - float(self.max_minutes))
        except Exception:
            return 0.0

    def note_hit(self, reason):
        """Remember the first budget-stop reason."""
        if self.hit is None and reason:
            self.hit = reason

    def _call_limit(self, reserve_pct=0):
        """Return the call limit for a reserve percentage."""
        try:
            reserve = int(reserve_pct)
        except (TypeError, ValueError):
            reserve = 0
        if reserve < 0:
            reserve = 0
        if reserve > 100:
            reserve = 100
        call_limit = self.max_calls
        try:
            call_limit = self.max_calls * (100 - reserve) // 100
            if reserve > 0 and reserve < 100 and self.max_calls >= 1:
                if call_limit < 1:
                    call_limit = 1
        except (TypeError, ValueError):
            pass
        return call_limit

    def calls_left(self, reserve_pct=0):
        """Return how many calls may still be scheduled (never below 0)."""
        try:
            limit = int(self._call_limit(reserve_pct))
        except Exception:
            limit = self.max_calls
        try:
            left = int(limit) - int(self.calls_made)
        except Exception:
            return 0
        if left < 0:
            return 0
        return left

    def note_outcome(self, rc, answer_chars, error=None, seconds=None,
                     started=None):
        """Record one finished call's outcome for the fail streak.

        A call is failed when ``rc != 0`` or ``answer_chars == 0``;
        bad inputs count as failed. A failed call adds 1 to
        ``fail_streak``, any other call resets it to 0. ``started`` is
        the call's start on ``time.perf_counter()``: calls running side by
        side that one network drop cuts off count once, toward both
        streaks (#316). Never raises.
        """
        try:
            failed = False
            try:
                if int(rc) != 0:
                    failed = True
            except (TypeError, ValueError):
                failed = True
            try:
                if int(answer_chars) == 0:
                    failed = True
            except (TypeError, ValueError):
                failed = True
            self._note_wake()
            if failed and str(error or "").startswith(NO_START):
                # Kept until a call succeeds: calls that ran at the same
                # time often fail in another way (#21).
                self.no_start = NO_START
            if failed and self._just_woke():
                # #222: a call that fails just after the computer woke
                # most likely ran across the sleep; that is the sleep's
                # failure, not the engine's, and it does not count toward
                # the fail streak. Every call failing at the wake is
                # excused, not only the first one noted (#222 review).
                return
            if failed:
                if error:
                    kind = str(error).split(":", 1)[0]
                    self.failure_kinds[kind] = (
                        self.failure_kinds.get(kind, 0) + 1)
                network = str(error or "").startswith("network error")
                slow = (network and isinstance(seconds, (int, float))
                        and seconds >= NETWORK_SLOW_S)
                # When the call ended, never later than now: a pass may
                # note its calls only after the last one is in.
                ended = time.perf_counter()
                if (started is not None
                        and isinstance(seconds, (int, float))):
                    ended = min(ended, started + seconds)
                if (network and started is not None
                        and self._net_noted_at is not None
                        and started < self._net_noted_at):
                    # The drop that is counted already cut this one off.
                    if slow and not self.net_streak:
                        self.net_streak = 1
                        self._net_noted_at = ended
                    return
                self.fail_streak = self.fail_streak + 1
                if not network:
                    self.net_streak = 0
                    self._net_noted_at = None
                else:
                    if slow:
                        self.net_streak = self.net_streak + 1
                    self._net_noted_at = ended
                if error:
                    # Only the kind ("timed out", "exit 2") goes into the
                    # report and a posted comment; the engine's own text
                    # stays in the local calls log.
                    self.last_failure = str(error).split(":", 1)[0]
            else:
                self.fail_streak = 0
                self.net_streak = 0
                self._net_noted_at = None
                self.last_failure = None
                self.no_start = None
        except Exception:
            pass

    def failing(self):
        """Return why the engine counts as failing, or None."""
        try:
            limit = int(self.fail_streak_limit)
        except (TypeError, ValueError):
            limit = 0
        try:
            streak = int(self.fail_streak)
        except (TypeError, ValueError):
            streak = 0
        if limit > 0 and getattr(self, "no_start", None):
            # #21: every further call would fail the same way, at once.
            return "engine %s" % self.no_start
        if limit > 0 and streak >= limit:
            text = "engine failing: %d calls in a row failed" % streak
            if getattr(self, "last_failure", None):
                text += "; last: %s" % self.last_failure
            return text
        if (limit > 0 and getattr(self, "net_streak", 0)
                >= NETWORK_STREAK_LIMIT):
            return ("engine failing: %d calls in a row failed; last: "
                    "network error" % streak)
        return None

    def check(self, reserve_pct=0):
        """Return a budget-hit reason, or None when calls may continue."""
        reason = self.failing()
        if reason is not None:
            return reason
        try:
            reserve = int(reserve_pct)
        except (TypeError, ValueError):
            reserve = 0
        if reserve < 0:
            reserve = 0
        if reserve > 100:
            reserve = 100
        call_limit = self._call_limit(reserve)
        if self.calls_made >= call_limit:
            return "max_calls_per_review reached (%d)" % self.max_calls
        elapsed_minutes = self.elapsed_minutes()
        try:
            minute_limit = float(self.max_minutes) * (100 - reserve) / 100.0
        except (TypeError, ValueError):
            minute_limit = self.max_minutes
        if elapsed_minutes >= minute_limit:
            return "max_minutes reached (%s)" % self.max_minutes
        return None

    def note_call(self):
        """Record one completed engine call."""
        self.calls_made += 1

    def scale_minutes_for_questions(self, per_question, n_questions,
                                    ceiling):
        """Raise ``max_minutes`` by the kept questions (B260).

        ``wanted = max_minutes + per_question * n_questions``
        (additive: the questions add to the base, which already
        covers the hunt); the result is capped at
        ``max(ceiling, max_minutes)`` so the ceiling never lowers
        the current value. Bad or non-positive ``per_question``
        or ``n_questions`` changes nothing. Returns the current
        ``max_minutes``.
        """
        try:
            per = _base_number(per_question)
        except Exception:
            return self.max_minutes
        try:
            count = _base_number(n_questions)
        except Exception:
            return self.max_minutes
        try:
            cap = _base_number(ceiling)
        except Exception:
            return self.max_minutes
        if per is None or cap is None or count is None:
            return self.max_minutes
        try:
            if float(per) <= 0 or float(count) <= 0:
                return self.max_minutes
        except (TypeError, ValueError):
            return self.max_minutes
        try:
            if (not math.isfinite(float(per))
                    or not math.isfinite(float(count))
                    or math.isnan(float(cap))):
                return self.max_minutes
        except (TypeError, ValueError, OverflowError):
            return self.max_minutes
        try:
            current = float(self.max_minutes)
        except (TypeError, ValueError):
            return self.max_minutes
        try:
            wanted = current + float(per) * float(count)
        except (TypeError, ValueError):
            return self.max_minutes
        try:
            limit = max(float(cap), current)
        except (TypeError, ValueError):
            return self.max_minutes
        try:
            self.max_minutes = min(wanted, limit)
        except (TypeError, ValueError):
            pass
        return self.max_minutes
