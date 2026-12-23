"""Verify pass: single vs batched calls, REFUTED dropped, UNSURE kept."""

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import verify as verify_mod


def _finding(severity="Major", title="Some defect", chunk=1):
    return {
        "severity": severity,
        "category": "concurrency",
        "file": "a.py",
        "line_start": 3,
        "line_end": 4,
        "title": title,
        "body": "Something is wrong.",
        "trigger": "Run it twice.",
        "evidence": ["a.py:3"],
        "chunk": chunk,
    }


def _confirm_line(index):
    return json.dumps({"index": index, "verdict": "CONFIRMED",
                       "why": "yes", "evidence": ["a.py:3"]})


def _refute_line(index):
    return json.dumps({"index": index, "verdict": "REFUTED",
                       "why": "not real", "evidence": []})


class VerifyParseTest(unittest.TestCase):
    def test_verdicts_and_unknown_becomes_unsure(self):
        text = "\n".join([
            "prose",
            _confirm_line(0),
            json.dumps({"index": 1, "verdict": "bogus",
                        "why": "hmm", "evidence": []}),
        ])
        verdicts = verify_mod.parse_verdicts(text, 3)
        self.assertEqual(verdicts[0]["verdict"], "CONFIRMED")
        self.assertEqual(verdicts[1]["verdict"], "UNSURE")
        self.assertEqual(verdicts[2]["verdict"], "UNSURE")
        self.assertEqual(verdicts[2]["why"], "no verdict returned")

    def test_fences_and_stray_prose_tolerated(self):
        text = "```json\n%s\n```\nnot json\n" % _confirm_line(0)
        verdicts = verify_mod.parse_verdicts(text, 1)
        self.assertEqual(verdicts[0]["verdict"], "CONFIRMED")


class VerifyRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-verify-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        from radarhound.config import default_config

        self.cfg = default_config()
        self.calls_file = self.tmp / "calls.jsonl"

    def _run(self, findings, depth, respond):
        engine = FakeEngine(responses=respond)
        budget = budget_mod.Budget(40, 30)
        kept, refuted, records = verify_mod.run_verify(
            findings, depth, engine, "fake", self.cfg, self.tmp,
            budget, self.calls_file, "r1",
        )
        return engine, kept, refuted, records

    def _recheck(self, carried, budget):
        engine = FakeEngine(responses=_refute_line(0))
        still, gone, records = verify_mod.recheck_carried(
            carried, engine, "fake", self.cfg, self.tmp, budget,
            self.calls_file, "r1", raw_dir=str(self.tmp / "raw"))
        return engine, still, gone, records

    def test_only_carried_findings_in_changed_files_are_checked(self):
        old = dict(_finding(title="Elsewhere"), fp="f1", touched=False)
        new = dict(_finding(title="Changed"), fp="f2", touched=True)
        engine, still, gone, records = self._recheck(
            [old, new], budget_mod.Budget(40, 30))
        self.assertEqual(still, [old])
        self.assertNotIn("recheck", old)
        self.assertEqual([item["reason"] for item in gone], ["not real"])
        self.assertEqual(len(engine.calls), 1)
        self.assertNotIn("Elsewhere", engine.calls[0]["task"])
        self.assertEqual(len(records), 1)
        # Its answer does not replace the one of the verify pass.
        self.assertTrue(
            (self.tmp / "raw" / "recheck" / "verify-1.txt").exists())
        engine, still, gone, _records = self._recheck(
            [old], budget_mod.Budget(40, 30))
        self.assertEqual((engine.calls, still, gone), ([], [old], []))

    def test_no_budget_left_is_said_at_the_carried_finding(self):
        from radarhound import output as output_mod
        item = dict(_finding(), fp="f1", touched=True)
        budget = budget_mod.Budget(1, 30)
        budget.note_call()
        engine, still, gone, _records = self._recheck([item], budget)
        self.assertEqual((engine.calls, gone), ([], []))
        self.assertEqual(still[0]["recheck"], "skipped")
        self.assertIsNone(budget.hit)
        self.assertIn("its file changed in this range, but it was not "
                      "checked again (%s)" % still[0]["recheck_why"],
                      output_mod.carried_note(still[0]))
        self.assertIn("not settled: 1.",
                      output_mod.recheck_line({"carried": still}))

    def test_a_failing_engine_stops_the_batches_not_started(self):
        self.cfg.parallel = 1
        engine = FakeEngine(responses={"*": ""})
        budget = budget_mod.Budget(40, 30, fail_streak_limit=2)
        titles = ["M%d" % index for index in range(5)]
        kept, refuted, records = verify_mod.run_verify(
            [_finding("Major", title, 1) for title in titles], "deep",
            engine, "fake", self.cfg, self.tmp, budget, self.calls_file,
            "r1")
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(len(records), 2)
        self.assertEqual(budget.calls_made, 2)
        self.assertEqual([item["title"] for item in kept], titles)
        for item in kept[2:]:
            self.assertIn("verify skipped: engine failing: 2 calls",
                          item["unsure_why"])
        self.assertIn("engine failing", budget.hit)

    def test_a_running_call_that_succeeds_lets_the_rest_run(self):
        # The first call ends after two others failed in a row.
        failing = threading.Event()

        class Budget(budget_mod.Budget):
            def note_outcome(self, rc, chars, **kwargs):
                super().note_outcome(rc, chars, **kwargs)
                if self.failing():
                    failing.set()

        def respond(task, workdir, tools, model, effort):
            if "T2" in task or "T3" in task:
                return ""
            if "T1" in task:
                self.assertTrue(failing.wait(20))
            return _confirm_line(0)

        self.cfg.parallel = 2
        budget = Budget(40, 30, fail_streak_limit=2)
        engine = FakeEngine(responses=respond)
        kept, refuted, records = verify_mod.run_verify(
            [_finding("Major", "T%d" % index, 1) for index in range(1, 6)],
            "deep", engine, "fake", self.cfg, self.tmp, budget,
            self.calls_file, "r1")
        self.assertEqual([item["verdict"] for item in kept],
                         ["CONFIRMED", "UNSURE", "UNSURE", "CONFIRMED",
                          "CONFIRMED"])
        # T2 failed first, so it was asked once more (#343); T3 failed
        # when the engine was already failing, so it was not.
        self.assertEqual(len(engine.calls), 6)
        self.assertEqual(budget.calls_made, 6)
        self.assertIsNone(budget.hit)

    def test_an_early_answer_starts_the_next_batch_in_order(self):
        # The first call ends last: only batch 3, which starts when
        # batch 2 is in, lets it go on.
        third = threading.Event()

        def respond(task, workdir, tools, model, effort):
            if "T1" in task:
                self.assertTrue(third.wait(20))
            elif "T3" in task:
                third.set()
            return _confirm_line(0)

        noted = []

        class Budget(budget_mod.Budget):
            def note_outcome(self, rc, chars, **kwargs):
                noted.append(kwargs)
                super().note_outcome(rc, chars, **kwargs)

        self.cfg.parallel = 2
        kept, refuted, records = verify_mod.run_verify(
            [_finding("Major", "T%d" % index, 1) for index in (1, 2, 3)],
            "deep", FakeEngine(responses=respond), "fake", self.cfg,
            self.tmp, Budget(40, 30), self.calls_file, "r1")
        self.assertEqual([item["title"] for item in kept],
                         ["T1", "T2", "T3"])
        self.assertEqual([item["verdict"] for item in kept],
                         ["CONFIRMED"] * 3)
        self.assertEqual([item["batch"] for item in records], [1, 2, 3])
        self.assertEqual(len(noted), 3)
        for kwargs in noted:
            self.assertIsNotNone(kwargs.get("seconds"))
            self.assertIsNotNone(kwargs.get("started"))

    def test_deep_batches_minors_singles_for_critical_major(self):
        def respond(task, workdir, tools, model, effort):
            if '"index": 1' in task:
                return _confirm_line(0) + "\n" + _confirm_line(1)
            return _refute_line(0)

        findings = [
            _finding("Critical", "C1", 1),
            _finding("Major", "M1", 1),
            _finding("Minor", "m1", 1),
            _finding("Minor", "m2", 1),
        ]
        engine, kept, refuted, records = self._run(findings, "deep", respond)
        self.assertEqual(len(engine.calls), 3)
        self.assertEqual(len(records), 3)
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(f["verdict"] == "CONFIRMED" for f in kept))
        self.assertEqual(len(refuted), 2)
        self.assertEqual(refuted[0]["reason"], "not real")
        self.assertNotIn("chunk", kept[0])
        self.assertNotIn("chunk", refuted[0]["finding"])

    def test_light_batches_one_call_per_chunk(self):
        def respond(task, workdir, tools, model, effort):
            lines = []
            for index in (0, 1):
                if '"index": %d' % index in task:
                    lines.append(_confirm_line(index))
            return "\n".join(lines)

        findings = [_finding("Critical", "C1", 1), _finding("Minor", "m1", 1)]
        engine, kept, refuted, records = self._run(findings, "light", respond)
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(len(kept), 2)
        self.assertEqual(refuted, [])

    def test_unsure_kept_with_flag(self):
        engine = FakeEngine(responses={"*": _refute_line(0).replace(
            "REFUTED", "maybe")})
        budget = budget_mod.Budget(40, 30)
        kept, refuted, _records = verify_mod.run_verify(
            [_finding()], "light", engine, "fake", self.cfg, self.tmp,
            budget, self.calls_file, "r1",
        )
        self.assertEqual(refuted, [])
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0]["unsure"])
        self.assertEqual(kept[0]["verdict"], "UNSURE")


if __name__ == "__main__":
    unittest.main()
