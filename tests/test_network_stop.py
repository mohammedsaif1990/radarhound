"""#320: calls that fail on a DNS or connection error stop the run early."""

import concurrent.futures
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import budget as budget_mod
from radarhound.engines import EngineResult, failure_reason
from tests import test_fail_streak as streak_tests

NET = "network error: ENOTFOUND"
# The last stderr line of a real codex call without a network (#328).
CODEX_OFFLINE = (
    "ERROR: stream disconnected before completion: error sending request "
    "for url (https://chatgpt.com/backend-api/codex/responses)")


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
        self.assertEqual(failure_reason(result),
                         "network error: " + result.text)

    def test_an_offline_codex_call_is_a_network_error(self):
        result = EngineResult(
            text="", rc=1,
            stderr_tail="ERROR: Reconnecting... 5/5\n" + CODEX_OFFLINE)
        self.assertEqual(failure_reason(result),
                         "network error: " + CODEX_OFFLINE)

    def test_the_real_offline_texts_of_other_engines(self):
        # What claude (in its answer) and opencode (on stderr) print when
        # the connection is refused, then when the name is not found.
        for text, tail in (
                ("API Error: Connection refused \u2014 a firewall or proxy "
                 "may be blocking it (ECONNREFUSED)", ""),
                ("API Error: Can't reach the API server \u2014 check your "
                 "internet or DNS (ENOTFOUND)", ""),
                ("", "Error: Cannot connect to API: ECONNREFUSED: Unable to "
                     "connect. Is the computer able to access the url?"),
                ("", "Error: getaddrinfo ENOTFOUND api.example.com")):
            with self.subTest(text=text, tail=tail):
                reason = failure_reason(
                    EngineResult(text=text, rc=1, stderr_tail=tail))
                self.assertEqual(reason, "network error: " + (tail or text))

    def test_a_codex_stream_that_ends_early_is_not_one(self):
        line = ("ERROR: stream disconnected before completion: stream "
                "closed before response.completed")
        result = EngineResult(text="", rc=1, stderr_tail=line)
        self.assertEqual(failure_reason(result), "exit 1: " + line)

    def test_error_answers_of_other_shapes_are_network_errors(self):
        for text in ("TypeError: fetch failed (ECONNREFUSED)",
                     "Connection error.",
                     "getaddrinfo EAI_AGAIN api.example.com",
                     "Failed to connect to api.example.com: ECONNREFUSED",
                     "Error connecting to api.example.com: ETIMEDOUT",
                     "fetch failed: ENOTFOUND",
                     "[ERROR] getaddrinfo ENOTFOUND api.example.com",
                     "Network is unreachable",
                     "dial tcp 192.0.2.1:443: network is unreachable",
                     "request to https://api.example.com/v1 failed, "
                     "reason: ECONNRESET",
                     "curl: (6) Could not resolve host: api.example.com",
                     "Claude API error: ENOTFOUND",
                     "API connection error: ECONNRESET",
                     "OpenAI API connection error: ECONNRESET",
                     "API stream error: ECONNRESET",
                     "Unexpected network error: ETIMEDOUT",
                     "Failed to fetch https://api.example.com: ENOTFOUND",
                     '{"type":"error","error":{"message":"ETIMEDOUT"}}'):
            with self.subTest(text=text):
                reason = failure_reason(EngineResult(text=text, rc=1))
                self.assertTrue(reason.startswith("network error: "), reason)

    def test_a_line_that_quotes_an_error_name_is_not_one(self):
        for text in ("Checking how client.py handles ECONNRESET.",
                     "The retry loop swallows every connection error it "
                     "gets.",
                     "Error handling for ETIMEDOUT is missing here.",
                     "Swallowed connection error: ECONNRESET is ignored.",
                     "Wrapped API connection error: ECONNRESET is lost.",
                     "The network error: ETIMEDOUT case is not handled."):
            with self.subTest(text=text):
                self.assertEqual(
                    failure_reason(EngineResult(text=text, rc=1)),
                    "exit 1: " + text)

    def test_an_error_answer_is_searched_up_to_300_characters(self):
        head = "API Error: ENOTFOUND "
        for size, want in ((300, "network error"), (301, "exit 1")):
            with self.subTest(size=size):
                text = head + "x" * (size - len(head))
                reason = failure_reason(EngineResult(text=text, rc=1))
                self.assertEqual(reason.split(":")[0], want)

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

    def test_two_offline_codex_calls_stop_the_run(self):
        budget = self._budget()
        error = failure_reason(
            EngineResult(text="", rc=1, stderr_tail=CODEX_OFFLINE))
        budget.note_outcome(1, 0, error=error, seconds=161.6)
        self.assertIsNone(budget.check())
        budget.note_outcome(1, 0, error=error, seconds=161.6)
        self.assertIn("engine failing: 2 calls", budget.check() or "")

    def test_quick_network_failures_wait_for_the_general_limit(self):
        budget = self._budget()
        for _ in range(5):
            budget.note_outcome(1, 0, error=NET, seconds=0.5)
            self.assertIsNone(budget.check())
        budget.note_outcome(1, 0, error=NET, seconds=0.5)
        self.assertIn("6 calls in a row", budget.check())

    def test_a_network_failure_without_a_duration_is_not_counted(self):
        budget = self._budget()
        for _ in range(5):
            budget.note_outcome(1, 0, error=NET)
            self.assertIsNone(budget.check())
        self.assertEqual(budget.net_streak, 0)
        self.assertEqual(budget.fail_streak, 5)

    def test_calls_cut_off_by_one_drop_count_once(self):
        budget = self._budget()
        clock = mock.Mock(return_value=1200.0)
        with mock.patch.object(budget_mod.time, "perf_counter", clock):
            budget.note_outcome(1, 0, error=NET, seconds=200.0,
                                started=1000.0)
            clock.return_value = 1201.0
            budget.note_outcome(1, 0, error=NET, seconds=180.0,
                                started=1021.0)
            self.assertEqual(budget.net_streak, 1)
            self.assertEqual(budget.fail_streak, 1)
            clock.return_value = 1400.0
            budget.note_outcome(1, 0, error=NET, seconds=198.0,
                                started=1202.0)
            self.assertEqual(budget.net_streak, 2)

    def test_calls_noted_late_count_by_their_own_times(self):
        # The sibling step notes its calls after the last one is in.
        budget = self._budget()
        with mock.patch.object(budget_mod.time, "perf_counter",
                               mock.Mock(return_value=1500.0)):
            budget.note_outcome(1, 0, error=NET, seconds=200.0,
                                started=1000.0)
            budget.note_outcome(1, 0, error=NET, seconds=180.0,
                                started=1250.0)
        self.assertEqual(budget.net_streak, 2)
        self.assertIsNotNone(budget.check())

    def test_quick_calls_cut_off_by_one_drop_count_once(self):
        budget = self._budget(limit=3)
        clock = mock.Mock(return_value=1010.0)
        with mock.patch.object(budget_mod.time, "perf_counter", clock):
            for begun in (1000.0, 1001.0, 1002.0):
                budget.note_outcome(1, 0, error=NET, seconds=1010.0 - begun,
                                    started=begun)
            self.assertEqual(budget.fail_streak, 1)
            self.assertIsNone(budget.failing())
            for begun in (1011.0, 1013.0):
                clock.return_value = begun + 1.0
                budget.note_outcome(1, 0, error=NET, seconds=1.0,
                                    started=begun)
        self.assertIn("3 calls in a row", budget.failing())

    def test_a_slow_call_cut_off_with_a_quick_one_starts_the_count(self):
        budget = self._budget()
        clock = mock.Mock(return_value=1010.0)
        with mock.patch.object(budget_mod.time, "perf_counter", clock):
            budget.note_outcome(1, 0, error=NET, seconds=10.0,
                                started=1000.0)
            clock.return_value = 1180.0
            budget.note_outcome(1, 0, error=NET, seconds=179.0,
                                started=1001.0)
            self.assertEqual((budget.fail_streak, budget.net_streak), (1, 1))
            budget.note_outcome(1, 0, error=NET, seconds=170.0,
                                started=1010.0)
            self.assertEqual((budget.fail_streak, budget.net_streak), (1, 1))

    def test_failing_leaves_calls_and_minutes_out(self):
        budget = budget_mod.Budget(1, 60, fail_streak_limit=2)
        budget.note_call()
        self.assertIn("max_calls_per_review", budget.check())
        self.assertIsNone(budget.failing())
        budget.note_outcome(1, 0)
        budget.note_outcome(1, 0)
        self.assertIn("engine failing: 2 calls", budget.failing())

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


class _OnlineStub(_OfflineStub):
    name = "backup"

    def run(self, *args, **kwargs):
        super().run(*args, **kwargs)
        return EngineResult(text='{"done": true}', seconds=1.0, rc=0)


class OfflineRunTest(unittest.TestCase):
    N_FILES = 8

    def _run(self, stubs, parallel):
        from radarhound import canary as canary_mod
        from radarhound import engines as engines_mod
        from radarhound.cli import main as cli_main
        from radarhound.review import run_review

        repo = streak_tests.FailStreakEndToEndTest._repo(self)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(repo)
        for stub in stubs:
            engines_mod.register(stub.name, stub)
            self.addCleanup(engines_mod.unregister, stub.name)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main(["init"]), 0)
            streak_tests._write_config(
                repo,
                'hunt_engines = %s\nverify_engine = "%s"\n'
                'hunt_mode = "sweep"\nparallel = %d\n'
                'chunk_diff_lines = 1\n'
                % (json.dumps([stub.name for stub in stubs]),
                   stubs[-1].name, parallel))
            (repo / ".radarhound" / "canary.json").write_text(
                json.dumps({stub.name: {
                    "engine": stub.name, "find": True,
                    "write_blocked": True, "shell_blocked": True,
                    "effort_names": [], "seconds": 0.1,
                    "help_excerpt": "",
                    "ts": "2026-01-01T00:00:00+00:00",
                    "cmd_hash": canary_mod.engine_cmd_hash(stub)}
                    for stub in stubs}),
                encoding="utf-8")
            return run_review()

    def test_an_offline_run_stops_after_two_calls(self):
        stub = _OfflineStub()
        info = self._run([stub], parallel=1)
        self.assertEqual(info["status"], "incomplete")
        self.assertIn("last: network error", info["budget_hit"] or "")
        self.assertEqual(len(stub.calls), 2)

    def test_the_fallback_is_tried_after_one_drop_fails_two_calls(self):
        # One drop ends both running calls before the next one starts.
        real_wait = concurrent.futures.wait
        primary = _OfflineStub()
        fallback = _OnlineStub()
        with mock.patch.object(concurrent.futures, "wait",
                               lambda calls, **_kw: real_wait(calls)):
            info = self._run([primary, fallback], parallel=2)
        self.assertEqual(len(primary.calls), 2)
        self.assertGreaterEqual(len(fallback.calls), self.N_FILES)
        self.assertNotIn("network error", info["budget_hit"] or "")


if __name__ == "__main__":
    unittest.main()
