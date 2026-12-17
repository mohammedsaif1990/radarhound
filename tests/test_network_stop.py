"""#320: calls that fail on a DNS or connection error stop the run early."""

import unittest

from radarhound import budget as budget_mod
from radarhound.engines import EngineResult, failure_reason


class NetworkReasonTest(unittest.TestCase):
    def test_a_dns_error_is_named_a_network_error(self):
        result = EngineResult(
            text="", rc=1,
            stderr_tail="API Error: getaddrinfo ENOTFOUND api.example.com")
        self.assertTrue(
            failure_reason(result).startswith("network error"))

    def test_a_timeout_without_a_network_line_stays_timed_out(self):
        result = EngineResult(text="", rc=124, stderr_tail="killed")
        self.assertEqual(failure_reason(result), "timed out: killed")

    def test_a_plain_exit_keeps_its_reason(self):
        result = EngineResult(text="", rc=2, stderr_tail="bad flag")
        self.assertEqual(failure_reason(result), "exit 2: bad flag")


class NetworkStreakTest(unittest.TestCase):
    def _budget(self, limit=6):
        return budget_mod.Budget(100, 60, fail_streak_limit=limit)

    def test_two_network_failures_in_a_row_stop_the_run(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        self.assertIsNone(budget.check())
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        reason = budget.check()
        self.assertTrue(reason.startswith("engine failing: 2 calls"))
        self.assertIn("last: network error", reason)

    def test_a_mixed_streak_does_not_stop_early(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        budget.note_outcome(1, 0, error="exit 2: bad flag")
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        self.assertIsNone(budget.check())

    def test_a_success_resets_the_network_streak(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        budget.note_outcome(0, 10)
        budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        self.assertIsNone(budget.check())

    def test_limit_zero_switches_the_early_stop_off(self):
        budget = self._budget(limit=0)
        for _ in range(4):
            budget.note_outcome(1, 0, error="network error: ENOTFOUND")
        self.assertIsNone(budget.check())


if __name__ == "__main__":
    unittest.main()
