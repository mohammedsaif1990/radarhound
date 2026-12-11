"""#222: time the computer slept is not charged to the run budget, and a
call that failed while it slept does not count as an engine failure."""

import unittest
from unittest import mock

from radarhound import budget as budget_mod


class BudgetSleepTest(unittest.TestCase):
    def _budget(self, slept, **kwargs):
        # started at 1000 s on both clocks; _check_at moves them. The
        # sleep-counting clock follows monotonic unless told otherwise
        # (Windows, where monotonic counts sleep too).
        self.clock_now = [1000.0]
        with mock.patch("radarhound.budget.time.monotonic",
                        return_value=1000.0):
            return budget_mod.Budget(40, 120, started=1000.0, slept=slept,
                                     clock=lambda: self.clock_now[0],
                                     **kwargs)

    def _asleep_after(self, seconds, **kwargs):
        # A budget made awake, then a sleep of ``seconds``.
        slept = [0.0]
        budget = self._budget(lambda: slept[0], **kwargs)
        slept[0] = seconds
        return budget

    def _check_at(self, budget, now, clock=None):
        self.clock_now[0] = now if clock is None else clock
        with mock.patch("radarhound.budget.time.monotonic",
                        return_value=now):
            return budget.check()

    def test_without_sleep_the_minute_budget_is_spent(self):
        budget = self._budget(None)
        self.assertIn("max_minutes", self._check_at(budget, 1000 + 121 * 60))

    def test_ninety_five_minutes_asleep_are_not_charged(self):
        slept = [0.0]
        budget = self._budget(lambda: slept[0])
        slept[0] = 95 * 60.0
        # 121 minutes on the clock, 95 of them asleep: 26 minutes used
        self.assertIsNone(self._check_at(budget, 1000 + 121 * 60))

    def test_the_budget_still_ends_after_the_awake_time(self):
        budget = self._asleep_after(95 * 60.0)
        self.assertIn("max_minutes",
                      self._check_at(budget, 1000 + (95 + 121) * 60))

    def test_a_monotonic_clock_that_stops_in_sleep_is_not_cut_twice(self):
        # Linux and macOS: monotonic stops while asleep, so after 121
        # awake minutes and 95 asleep it reads 121 minutes and the
        # sleep-counting clock 216. The 95 come off the 216 only.
        budget = self._asleep_after(95 * 60.0)
        self.assertIn("max_minutes", self._check_at(
            budget, 1000 + 121 * 60, clock=1000 + 216 * 60))
        budget = self._asleep_after(95 * 60.0)
        self.assertIsNone(self._check_at(
            budget, 1000 + 26 * 60, clock=1000 + 121 * 60))

    def test_without_a_clock_time_asleep_is_not_taken_off(self):
        with mock.patch("radarhound.budget.time.monotonic",
                        return_value=1000.0):
            budget = budget_mod.Budget(40, 120, started=1000.0,
                                       slept=lambda: 95 * 60.0)
        with mock.patch("radarhound.budget.time.monotonic",
                        return_value=1000 + 121 * 60):
            self.assertIn("max_minutes", budget.check())

    def _fail_at(self, budget, now):
        with mock.patch("radarhound.budget.time.monotonic",
                        return_value=now):
            budget.note_outcome(1, 0, error="timed out")

    def test_a_failure_during_a_sleep_does_not_count(self):
        slept = [0.0]
        budget = self._budget(lambda: slept[0], fail_streak_limit=2)
        slept[0] = 600.0
        self._fail_at(budget, 1060.0)
        self.assertEqual(budget.fail_streak, 0)
        self.assertIsNone(self._check_at(budget, 1000 + 60))

    def test_every_call_failing_at_the_wake_is_excused(self):
        # #222 review: three calls in flight across one sleep all fail on
        # wake; only the first was excused, so the streak tripped.
        slept = [0.0]
        budget = self._budget(lambda: slept[0], fail_streak_limit=2)
        slept[0] = 600.0
        for now in (1060.0, 1061.0, 1062.0):
            self._fail_at(budget, now)
        self.assertEqual(budget.fail_streak, 0)

    def test_failures_after_the_wake_count_again(self):
        slept = [0.0]
        budget = self._budget(lambda: slept[0], fail_streak_limit=2)
        slept[0] = 600.0
        self._fail_at(budget, 1060.0)                  # the sleep's
        later = 1060.0 + budget_mod.WAKE_GRACE_S + 1
        self._fail_at(budget, later)
        self._fail_at(budget, later + 1)
        self.assertEqual(budget.fail_streak, 2)

    def test_a_sleep_before_the_budget_is_neither_excused_nor_taken_off(self):
        # #222 review: a sleep during setup, before the budget was made,
        # excused the first real failure and came off its minutes.
        budget = self._budget(lambda: 95 * 60.0, fail_streak_limit=2)
        self._fail_at(budget, 1060.0)
        self.assertEqual(budget.fail_streak, 1)
        self.assertIn("max_minutes", self._check_at(budget, 1000 + 121 * 60))

    def test_a_broken_sleep_reader_changes_nothing(self):
        def broken():
            raise RuntimeError("no clock")

        budget = self._budget(broken, fail_streak_limit=2)
        budget.note_outcome(1, 0, error="exit 2")
        self.assertEqual(budget.fail_streak, 1)


if __name__ == "__main__":
    unittest.main()
