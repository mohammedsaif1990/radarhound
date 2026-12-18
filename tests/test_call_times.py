"""#316: every pass tells the budget how long a call ran and when it began."""

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import budget as budget_mod
from radarhound.passes import group as group_mod
from tests import test_ask_caps_triage as triage_tests
from tests import test_sibling_step as sibling_tests


class _Recorder(budget_mod.Budget):
    def __init__(self):
        super().__init__(40, 30)
        self.noted = []

    def note_outcome(self, rc, answer_chars, error=None, seconds=None,
                     started=None):
        self.noted.append((seconds, started))
        super().note_outcome(rc, answer_chars, error=error,
                             seconds=seconds, started=started)


class CallTimesTest(unittest.TestCase):
    def _check(self, budget, count, begun):
        self.assertEqual(len(budget.noted), count)
        for seconds, started in budget.noted:
            self.assertIsInstance(seconds, float)
            self.assertIsInstance(started, float)
            self.assertGreaterEqual(started, begun)
            self.assertLessEqual(started, time.perf_counter())

    def test_the_group_call(self):
        class Engine:
            def run(self, *args, **kwargs):
                return SimpleNamespace(text='{"groups": [[1, 2]]}', rc=0,
                                       seconds=0.5, usage=None)

        findings = [{"title": title, "file": "a.py", "line_start": line,
                     "line_end": line, "severity": "Major", "body": "b",
                     "trigger": "t"}
                    for title, line in (("one", 3), ("two", 9))]
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-316-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        budget = _Recorder()
        begun = time.perf_counter()
        group_mod.group_findings(findings, Engine(), "fake", None, None,
                                 budget, tmp / "calls.jsonl", "r1")
        self._check(budget, 1, begun)

    def test_the_triage_call(self):
        case = triage_tests.TriageB9b1Test("test_triage_picks_ids_in_order")
        case.setUp()
        self.addCleanup(case.doCleanups)
        budget = _Recorder()
        begun = time.perf_counter()
        out = case._run([('{"ids": [5, 3]}', 0)], budget=budget)
        self.assertEqual(len(out["triage"].calls), 1)
        self._check(budget, len(out["ask"].calls) + 1
                    + len(out["probe"].calls), begun)

    def test_the_sibling_call(self):
        case = sibling_tests.SiblingRunB9b2Test("test_sibling_call_and_claim")
        case.setUp()
        self.addCleanup(case.doCleanups)
        budget = _Recorder()
        begun = time.perf_counter()
        out = case._run(case._ask_text(), case._sibling_text(),
                        budget=budget)
        self.assertEqual([call["task_name"] for call in out["ask"].calls
                          if call["task_name"].startswith("sibling-")],
                         ["sibling-1.md"])
        self._check(budget, len(out["ask"].calls)
                    + len(out["probe"].calls), begun)

    def _siblings(self, engine, guards, budget, **cfg):
        """Run the sibling step for ``guards`` guards with ``engine``."""
        case = sibling_tests.SiblingRunB9b2Test("test_sibling_call_and_claim")
        case.setUp()
        self.addCleanup(case.doCleanups)
        ask_text = "\n".join(
            [sibling_tests._guard_line(guard="guard %d" % number,
                                       file="a.py", line=2, grep="def"[:number])
             for number in range(1, guards)] + [case._ask_text()])
        with mock.patch.object(sibling_tests, "_RcEngine", engine):
            return case._run(ask_text, case._sibling_text(), budget=budget,
                             cfg_extra=cfg)

    def test_sibling_calls_are_noted_in_the_order_they_end(self):
        second_noted = threading.Event()

        class Recorder(_Recorder):
            def note_outcome(self, rc, answer_chars, error=None,
                             seconds=None, started=None):
                super().note_outcome(rc, answer_chars, error=error,
                                     seconds=seconds, started=started)
                if seconds == 100.0:
                    second_noted.set()

        class Engine(sibling_tests._RcEngine):
            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                result = super().run(task, workdir, tools, model, effort,
                                     task_name)
                if task_name == "sibling-1.md":
                    second_noted.wait(5)
                result.seconds = {"sibling-1.md": 500.0,
                                  "sibling-2.md": 100.0}.get(task_name, 0.5)
                return result

        budget = Recorder()
        self._siblings(Engine, 2, budget, parallel=2)
        self.assertTrue(second_noted.is_set())
        self.assertEqual([seconds for seconds, _started in budget.noted
                          if seconds >= 100], [100.0, 500.0])

    def test_a_wait_before_the_sibling_call_is_not_its_time(self):
        ended = []

        class Engine(sibling_tests._RcEngine):
            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                result = super().run(task, workdir, tools, model, effort,
                                     task_name)
                if task_name.startswith("sibling-"):
                    time.sleep(0.3)  # the engine's start gap
                    result.seconds = 0.015
                    ended.append(time.perf_counter())
                return result

        budget = _Recorder()
        self._siblings(Engine, 1, budget)
        (seconds, started), = [item for item in budget.noted
                               if item[0] == 0.015]
        self.assertGreaterEqual(started + seconds, ended[0] - 0.001)

    def test_a_raised_sibling_call_keeps_its_start(self):
        ended = []

        class Engine(sibling_tests._RcEngine):
            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                if task_name.startswith("sibling-"):
                    time.sleep(0.3)  # the engine's start gap
                    ended.append(time.perf_counter())
                    raise OSError("ECONNRESET")
                return super().run(task, workdir, tools, model, effort,
                                   task_name)

        budget = _Recorder()
        self._siblings(Engine, 1, budget)
        (seconds, started), = [item for item in budget.noted
                               if item[0] == 0.0]
        self.assertLess(started, ended[0] - 0.2)

    def test_a_failing_engine_stops_the_queued_sibling_calls(self):
        class Engine(sibling_tests._RcEngine):
            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                result = super().run(task, workdir, tools, model, effort,
                                     task_name)
                if task_name.startswith("sibling-"):
                    result.text, result.rc = "", 124
                return result

        budget = budget_mod.Budget(40, 30, fail_streak_limit=2)
        out = self._siblings(Engine, 3, budget)
        self.assertEqual([call["task_name"] for call in out["ask"].calls
                          if call["task_name"].startswith("sibling-")],
                         ["sibling-1.md", "sibling-2.md"])
        self.assertIn("sibling step stopped (engine failing: 2 calls in a "
                      "row failed; last: timed out); 1 of 3 guards not "
                      "searched", out["stderr"])
        self.assertEqual(budget.calls_made,
                         len(out["ask"].calls) + len(out["probe"].calls))

    def test_the_probe_repair_call(self):
        case = triage_tests.ProbeRepairB9b1Test(
            "test_repair_ok_marks_repaired")
        case.setUp()
        self.addCleanup(case.doCleanups)
        budget = _Recorder()
        begun = time.perf_counter()
        _findings, _meta, engine = case._run(
            triage_tests._probe_ok_answer(), budget=budget)
        self.assertEqual(len(engine.calls), 2)
        self._check(budget, 2, begun)


if __name__ == "__main__":
    unittest.main()
