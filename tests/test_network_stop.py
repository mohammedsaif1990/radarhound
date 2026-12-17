"""#320: calls that fail on a DNS or connection error stop the run early."""

import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound.engines import EngineResult, failure_reason
from tests import test_fail_streak as streak_tests

NET = "network error: ENOTFOUND"


class NetworkReasonTest(unittest.TestCase):
    def test_a_dns_error_is_named_a_network_error(self):
        result = EngineResult(
            text="", rc=1,
            stderr_tail="API Error: getaddrinfo ENOTFOUND api.example.com")
        self.assertTrue(
            failure_reason(result).startswith("network error"))

    def test_an_error_in_a_one_line_answer_is_a_network_error(self):
        result = EngineResult(
            text="API Error: Unable to connect to API (ENOTFOUND)", rc=1)
        self.assertEqual(failure_reason(result), "network error")

    def test_a_long_answer_is_not_searched(self):
        result = EngineResult(
            text="The code handles ECONNRESET.\nMore text.", rc=1)
        self.assertEqual(failure_reason(result), "exit 1")

    def test_a_recovered_retry_is_not_the_cause(self):
        result = EngineResult(
            text="", rc=2,
            stderr_tail="ECONNRESET, retrying\n429 rate limited")
        self.assertEqual(failure_reason(result), "exit 2: 429 rate limited")

    def test_a_timeout_without_a_network_line_stays_timed_out(self):
        result = EngineResult(text="", rc=124, stderr_tail="killed")
        self.assertEqual(failure_reason(result), "timed out: killed")


class NetworkStreakTest(unittest.TestCase):
    def _budget(self, limit=6):
        return budget_mod.Budget(100, 60, fail_streak_limit=limit)

    def test_two_slow_network_failures_in_a_row_stop_the_run(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        self.assertIsNone(budget.check())
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        reason = budget.check()
        self.assertTrue(reason.startswith("engine failing: 2 calls"))
        self.assertIn("last: network error", reason)

    def test_quick_network_failures_wait_for_the_general_limit(self):
        budget = self._budget()
        for _ in range(5):
            budget.note_outcome(1, 0, error=NET, seconds=0.5)
            self.assertIsNone(budget.check())
        budget.note_outcome(1, 0, error=NET, seconds=0.5)
        self.assertIn("6 calls in a row", budget.check())

    def test_a_mixed_streak_does_not_stop_early(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        budget.note_outcome(1, 0, error="exit 2: bad flag", seconds=180.0)
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        self.assertIsNone(budget.check())

    def test_a_success_resets_the_network_streak(self):
        budget = self._budget()
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        budget.note_outcome(0, 10, seconds=180.0)
        budget.note_outcome(1, 0, error=NET, seconds=180.0)
        self.assertIsNone(budget.check())

    def test_limit_zero_switches_the_early_stop_off(self):
        budget = self._budget(limit=0)
        for _ in range(4):
            budget.note_outcome(1, 0, error=NET, seconds=180.0)
        self.assertIsNone(budget.check())


class _OfflineStub:
    name = "stub"

    def __init__(self):
        self.calls = []

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name=None):
        self.calls.append(task)
        return EngineResult(
            text="API Error: Unable to connect to API (ENOTFOUND)",
            seconds=180.0, rc=1)


class OfflineRunTest(unittest.TestCase):
    N_FILES = 8

    def test_an_offline_run_stops_after_two_calls(self):
        from radarhound import canary as canary_mod
        from radarhound import engines as engines_mod
        from radarhound.cli import main as cli_main
        from radarhound.review import run_review

        stub = _OfflineStub()
        repo = streak_tests.FailStreakEndToEndTest._repo(self)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(repo)
        engines_mod.register("stub", stub)
        self.addCleanup(engines_mod.unregister, "stub")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main(["init"]), 0)
            streak_tests._write_config(
                repo,
                'hunt_engines = ["stub"]\nverify_engine = "stub"\n'
                'hunt_mode = "sweep"\nparallel = 1\n'
                'chunk_diff_lines = 1\n')
            (repo / ".radarhound" / "canary.json").write_text(
                json.dumps({"stub": {
                    "engine": "stub", "find": True, "write_blocked": True,
                    "shell_blocked": True, "effort_names": [],
                    "seconds": 0.1, "help_excerpt": "",
                    "ts": "2026-01-01T00:00:00+00:00",
                    "cmd_hash": canary_mod.engine_cmd_hash(stub)}}),
                encoding="utf-8")
            info = run_review()
        self.assertEqual(info["status"], "incomplete")
        self.assertIn("last: network error", info["budget_hit"] or "")
        self.assertEqual(len(stub.calls), 2)


if __name__ == "__main__":
    unittest.main()
