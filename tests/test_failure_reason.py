"""An incomplete review says why its engine calls failed (#54)."""

import json
import tempfile
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import calllog as calllog_mod
from radarhound.engines import EngineResult, failure_reason


class FailureReasonTest(unittest.TestCase):
    def test_each_kind_of_failure_has_a_reason(self):
        timeout = EngineResult(text="", rc=124, stderr_tail="killed\n")
        crashed = EngineResult(text="", rc=2,
                               stderr_tail="loading\nError: 429 rate limit\n\n")
        empty = EngineResult(text="  ", rc=0)
        fine = EngineResult(text="answer", rc=0)
        self.assertEqual(failure_reason(timeout), "timed out: killed")
        self.assertEqual(failure_reason(crashed), "exit 2: Error: 429 rate limit")
        self.assertEqual(failure_reason(empty), "empty answer")
        self.assertIsNone(failure_reason(fine))
        self.assertEqual(failure_reason(None, 1, ""), "exit 1")

    def test_a_one_line_answer_is_the_reason_when_stderr_has_none(self):
        self.assertEqual(failure_reason(None, 1, "Prompt is too long\n"),
                         "exit 1: Prompt is too long")
        self.assertEqual(
            failure_reason(None, 1, "see `a.py` in <x> | #5"),
            "exit 1: see 'a.py' in ‹x› / #\u200b5")

    def test_a_long_or_split_answer_or_a_timeout_adds_nothing(self):
        self.assertEqual(failure_reason(None, 1, "one\ntwo"), "exit 1")
        self.assertEqual(failure_reason(None, 1, "x" * 301), "exit 1")
        self.assertEqual(failure_reason(None, 124, "half an answer"),
                         "timed out")
        long_line = EngineResult(text="", rc=1, stderr_tail="x" * 500)
        self.assertLessEqual(len(failure_reason(long_line)), 210)

    def test_an_error_object_is_named_by_its_message(self):
        lines = ["Error: {", '  "name": "UnknownError",', '  "data": {',
                 '    "message": "no subscription",', '    "ref": "err_1"',
                 "  }", "}"]
        result = EngineResult(text="", rc=1, stderr_tail="\n".join(lines))
        self.assertEqual(failure_reason(result), "exit 1: no subscription")
        lines[3:5] = [r'    "x": {"message":"no \"pro\" plan","ref":"err_1"}']
        result.stderr_tail = "\n".join(lines)
        self.assertEqual(failure_reason(result), r'exit 1: no \"pro\" plan')
        result.stderr_tail = "\n".join([
            '{"level": "warn", "message": "retrying in 2s"}', "Error: {",
            '  "code": 401', "}"])
        self.assertEqual(failure_reason(result), 'exit 1: "code": 401')
        result.stderr_tail = "\n".join(["quota exceeded", "}", ""])
        self.assertEqual(failure_reason(result), "exit 1: quota exceeded")


class StackTraceTest(unittest.TestCase):
    def test_the_frames_that_end_the_output_are_not_the_reason(self):
        frames = [
            "    at doSetup (file:///opt/cli/bundle/chunk.js:310019:5)",
            "    at Array.map (<anonymous>)",
            "    at process.run (node:internal/process/task_queues:95:5)"]
        result = EngineResult(text="", rc=1, stderr_tail="\n".join(
            ["warming up", "IneligibleTierError: not supported"] + frames
            + [""]))
        self.assertEqual(failure_reason(result),
                         "exit 1: IneligibleTierError: not supported")
        # Nothing but frames: the first one is better than no reason.
        result.stderr_tail = "\n".join(frames)
        self.assertEqual(failure_reason(result), "exit 1: " +
                         frames[0].strip())
        # A sentence that starts with "at" is no frame.
        result.stderr_tail = "quota exceeded\nat 10:30:00 it resets"
        self.assertEqual(failure_reason(result),
                         "exit 1: at 10:30:00 it resets")

    def test_every_frame_form_and_the_version_under_it_are_passed_over(self):
        result = EngineResult(text="", rc=1, stderr_tail="\n".join([
            "Error: quota exceeded",
            "    at file:///opt/cli/bundle/chunk.js:10:5",
            "    at JSON.parse (native)",
            "    at async Promise.all (index 0)",
            "",
            "Node.js v22.3.0",
            ""]))
        self.assertEqual(failure_reason(result),
                         "exit 1: Error: quota exceeded")
        # An indented "at" line that names no place is no frame.
        result.stderr_tail = "quota exceeded\n    at the next reset"
        self.assertEqual(failure_reason(result), "exit 1: at the next reset")

    def test_an_indented_time_and_a_line_at_the_margin_are_no_frames(self):
        result = EngineResult(text="", rc=1, stderr_tail=(
            "Rate limited, quota resets\n    at 10:30:00"))
        self.assertEqual(failure_reason(result), "exit 1: at 10:30:00")
        result.stderr_tail = "boom\nat /opt/cli/chunk.js:1:2"
        self.assertEqual(failure_reason(result),
                         "exit 1: at /opt/cli/chunk.js:1:2")

    def test_the_properties_of_an_error_are_passed_over(self):
        result = EngineResult(text="", rc=1, stderr_tail="\n".join([
            "Error: quota exceeded",
            "    at run (file:///opt/cli/chunk.js:1:2) {",
            "  code: 'E_QUOTA',",
            "  errno: -3008",
            "}",
            "",
            "Node.js v22.3.0",
            ""]))
        self.assertEqual(failure_reason(result),
                         "exit 1: Error: quota exceeded")
        # A cause is printed inside the block, with a trace and a block.
        result.stderr_tail = "\n".join([
            "TypeError: fetch failed",
            "    at process.run (node:internal/process/task_queues:95:5) {",
            "  [cause]: Error: getaddrinfo ENOTFOUND api.example.com",
            "      at GetAddrInfoReqWrap.onlookup (node:dns:107:26) {",
            "    code: 'ENOTFOUND'",
            "  }",
            "}"])
        self.assertEqual(
            failure_reason(result),
            "network error: (cause): Error: getaddrinfo ENOTFOUND "
            "api.example.com")

    def test_only_a_block_that_ends_the_output_is_passed_over(self):
        result = EngineResult(text="", rc=1, stderr_tail="\n".join([
            "Error: a",
            "    at x (file:///a.js:1:2) {",
            "  code: 1",
            "}",
            "Request failed {",
            "  status: 429",
            "}"]))
        self.assertEqual(failure_reason(result), "exit 1: status: 429")
        # An error object with a quoted message is read as before.
        result.stderr_tail = "\n".join([
            "Error: a",
            "    at x (file:///a.js:1:2) {",
            '  "message": "quota exceeded"',
            "}"])
        self.assertEqual(failure_reason(result), "exit 1: quota exceeded")


class ScrubTest(unittest.TestCase):
    def test_keys_home_paths_and_mentions_are_masked(self):
        line = ("Error: invalid API key sk-ant-api03-AbCdEf123456 at "
                "C:\\Users\\someone\\proj and /home/someone/x; "
                "Authorization: Bearer abc.def; @team please see; "
                "token=ghp_abcdefghijklmnop; " + "Q" * 40)
        reason = failure_reason(EngineResult(text="", rc=1,
                                             stderr_tail=line))
        for leaked in ("sk-ant-api03-AbCdEf123456", "someone", "abc.def",
                       "ghp_abcdefghijklmnop", "Q" * 40, " @team"):
            self.assertNotIn(leaked, reason)
        self.assertTrue(reason.startswith("exit 1: Error: invalid API key"))


class BudgetLastFailureTest(unittest.TestCase):
    def test_a_success_clears_the_last_failure(self):
        budget = budget_mod.Budget(max_calls=40, max_minutes=30,
                                   fail_streak_limit=1)
        budget.note_outcome(1, 0, error="exit 1: old")
        budget.note_outcome(0, 5)
        budget.note_outcome(1, 0)
        self.assertEqual(budget.check(0),
                         "engine failing: 1 calls in a row failed")

    def test_every_failure_is_counted_by_its_kind(self):
        budget = budget_mod.Budget(max_calls=40, max_minutes=30)
        budget.note_outcome(124, 0, error="timed out: killed")
        budget.note_outcome(0, 5)
        budget.note_outcome(2, 0, error="exit 2: Error: secret")
        budget.note_outcome(124, 0, error="timed out")
        budget.note_outcome(1, 0)
        self.assertEqual(budget.failure_kinds, {"timed out": 2, "exit 2": 1})

    def test_the_streak_stop_names_the_last_error(self):
        budget = budget_mod.Budget(max_calls=40, max_minutes=30,
                                   fail_streak_limit=2)
        budget.note_outcome(1, 0, error="exit 1: first")
        budget.note_outcome(2, 0, error="exit 2: Error: 429 rate limit")
        self.assertEqual(
            budget.check(0),
            "engine failing: 2 calls in a row failed; last: exit 2")

    def test_no_error_keeps_the_old_text(self):
        budget = budget_mod.Budget(max_calls=40, max_minutes=30,
                                   fail_streak_limit=1)
        budget.note_outcome(1, 0)
        self.assertEqual(budget.check(0),
                         "engine failing: 1 calls in a row failed")


class CallLogErrorTest(unittest.TestCase):
    def test_a_failed_call_records_its_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calls.jsonl"
            calllog_mod.record(
                path, engine="e", model=None, effort=None, tools="none",
                seconds=1.0, rc=124, task_chars=1, answer_chars=0,
                review_id="r", pass_name="hunt", error="timed out")
            calllog_mod.record(
                path, engine="e", model=None, effort=None, tools="none",
                seconds=1.0, rc=0, task_chars=1, answer_chars=3,
                review_id="r", pass_name="hunt")
            rows = [json.loads(line) for line in
                    path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["error"], "timed out")
        self.assertNotIn("error", rows[1])


class IncompleteWarningHintTest(unittest.TestCase):
    def test_an_engine_failing_stop_says_to_run_again(self):
        from radarhound import output as output_mod
        original = output_mod.incomplete_summary
        output_mod.incomplete_summary = lambda record: (
            3, 9, "questions",
            "engine failing: 3 calls in a row failed; last: timed out", 0)
        try:
            line = output_mod.incomplete_warning({})
        finally:
            output_mod.incomplete_summary = original
        self.assertIn("last: timed out", line)
        self.assertIn("calls.jsonl (with the engine", line)
        output_mod.incomplete_summary = lambda record: (
            3, 9, "questions", "engine failing: 3 calls in a row failed", 0)
        try:
            bare = output_mod.incomplete_warning({})
        finally:
            output_mod.incomplete_summary = original
        self.assertIn("Run the review again.", bare)
        self.assertNotIn("calls.jsonl", bare)


if __name__ == "__main__":
    unittest.main()
