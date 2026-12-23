"""#21: an engine that cannot start for lack of memory stops the run."""

import errno
import sys
import tempfile
import unittest
from unittest import mock

from radarhound import budget as budget_mod
from radarhound import output as output_mod
from radarhound.engines import NO_START, EngineResult, failure_reason
from radarhound.engines import template as template_mod
from tests import test_network_stop as network_tests

DLL_INIT_FAILED = 0xC0000142


class StartFailureTest(unittest.TestCase):
    N_FILES = 8

    def test_the_exit_codes_of_a_failed_start_are_named(self):
        for rc, want in ((0xC0000017, NO_START), (0xC000012D, NO_START),
                         (DLL_INIT_FAILED, NO_START),
                         (DLL_INIT_FAILED - 2 ** 32, NO_START),
                         (0xC0000005, "exit 3221225477"),
                         (-9, "exit -9"), (1, "exit 1")):
            with self.subTest(rc=rc):
                self.assertEqual(
                    failure_reason(EngineResult(text="", rc=rc)), want)

    def test_one_failed_start_stops_the_run_until_a_call_succeeds(self):
        for limit, want in ((6, "engine cannot start: out of memory"),
                            (0, None)):
            for woke in (False, True):
                with self.subTest(limit=limit, woke=woke), mock.patch.object(
                        budget_mod.Budget, "_just_woke", return_value=woke):
                    budget = budget_mod.Budget(
                        40, 60, fail_streak_limit=limit)
                    budget.note_outcome(1, 0, error=NO_START + ": x")
                    self.assertEqual(budget.failing(), want)
                    self.assertEqual(budget.check(), want)
                    # A call that ran at the same time fails its own way.
                    budget.note_outcome(2, 0, error="exit 2: killed")
                    self.assertEqual(budget.failing(), want)
                    budget.note_outcome(0, 1)
                    self.assertIsNone(budget.failing())

    def test_no_memory_for_the_process_is_a_failed_start(self):
        engine = template_mod.TemplateEngine(
            "stub", {"cmd_tools": [sys.executable, "{prompt}"],
                     "tools": "readonly"})
        paging_file = OSError(errno.EINVAL, "The paging file is too small")
        paging_file.winerror = 1455
        with tempfile.TemporaryDirectory() as workdir:
            for exc in (OSError(errno.ENOMEM, "Cannot allocate memory"),
                        paging_file):
                with self.subTest(exc=str(exc)), mock.patch.object(
                        template_mod.subprocess, "Popen", side_effect=exc):
                    result = engine.run("task", workdir, "readonly")
                    reason = failure_reason(result)
                    self.assertTrue(reason.startswith(NO_START + ": "))
                    self.assertIn(exc.args[1], reason)
            with mock.patch.object(
                    template_mod.subprocess, "Popen",
                    side_effect=PermissionError(errno.EACCES, "denied")):
                with self.assertRaises(PermissionError):
                    engine.run("task", workdir, "readonly")

    def test_a_review_stops_after_the_first_call_and_says_why(self):
        class NoMemoryStub(network_tests._OfflineStub):
            def run(self, *args, **kwargs):
                super().run(*args, **kwargs)
                return EngineResult(text="", rc=DLL_INIT_FAILED)

        stub = NoMemoryStub()
        info = network_tests.OfflineRunTest._run(self, [stub], parallel=1)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(info["status"], "incomplete")
        self.assertEqual(info["budget_hit"],
                         "engine cannot start: out of memory")

    def test_the_warning_says_what_to_do(self):
        for slept in (0, 600):
            text = output_mod.incomplete_warning({
                "status": "incomplete", "chunks": [1, 2],
                "hunt_failures": [1], "hunt_skipped": [2],
                "budget_hit": "engine " + NO_START, "slept_seconds": slept})
            with self.subTest(slept=slept):
                self.assertIn("2 of 2 hunt chunks not answered", text)
                self.assertIn(NO_START, text)
                self.assertIn(
                    "Free some memory, then run the review again.", text)
                self.assertIn(".radarhound/calls.jsonl", text)
                self.assertNotIn("slept", text)


if __name__ == "__main__":
    unittest.main()
