"""Verify pass: single vs batched calls, REFUTED dropped, UNSURE kept."""

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from unittest import mock

from radarhound import budget as budget_mod
from radarhound import findings as findings_mod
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


def _refute_line(index, evidence=("a.py:3",)):
    return json.dumps({"index": index, "verdict": "REFUTED",
                       "why": "not real", "evidence": list(evidence)})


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


class VerifyEvidenceTest(unittest.TestCase):
    def test_the_task_says_what_to_read_before_the_answer(self):
        for base_available in (True, False):
            task = verify_mod.build_task(
                [_finding()], base_available=base_available)
            rules = task.split("## Before you answer")[1].split(
                "## Verdict")[0]
            for issue, words in (
                    ("#257", "What the repository can answer, look up"),
                    ("#70", "read the pre-change code it is about first"),
                    ("#339", "A warning is not a failure"),
                    ("#485", "\"why\" begins \"Settle it by compiling\" and names what to build"),
                    ("lint", "it takes the output of the check on this code"),
                    ("lint", "\"why\" names the command to run"),
                    ("#490", "and theirs. When you did not, the finding is UNSURE"),
                    ("#422", "follow what its mocks return through the code"),
                    ("#422", "ends the function before X"),
                    ("#365", "declares how the component handles it"),
                    ("#362", "say in why_call that you did not see it"),
                    ("#318", "What a default turns on is no special case"),
                    ("#309", "comes from a search you ran"),
                    ("#317", "check that it settles the defect by itself"),
                    ("#317", "could not check that, say so in why_call"),
                    ("#256", "how far Y reaches is a choice of the change"),
                    ("#256", "is REFUTED; cite the line that adds Y"),
                    ("#256", "stands and its origin is introduced"),
                    ("#256", "A fix is no new behaviour"),
                    ("#256", "leaves out of another output of the same data"),
                    ("lost update",
                     "follow the value to the statement that stores it"),
                    ("lost update", "holds a lock on the row from its read "
                                    "to its write"),
                    ("lost update", "fields that the other one does not"),
                    ("lost update", "Neither a second read nor a transaction "
                                    "settles it by itself"),
                    ("lost update", "did not see that statement, the"),
                    ("#46", "rests on a file you name in \"unread\" is UNSURE"),
                    ("#46", "read the place that defines it"),
                    ("#46", "merged, released or deployed is not in the"),
                    ("#46", "a finding that needs it is UNSURE")):
                self.assertIn(words, rules, issue)


class VerifyTaskTest(unittest.TestCase):
    def test_the_task_asks_whether_the_trigger_is_accepted(self):
        # #392: a Major was confirmed with two flags that the command line
        # refuses together.
        task = verify_mod.build_task([_finding()])
        self.assertIn("open the code that reads the command, flags or input "
                      "it names", task)
        self.assertIn('add it as "trigger":"one sentence" (only in this case)',
                      task)
        self.assertIn("with none, the finding is REFUTED (cite the line that "
                      "refuses it)", task)

    def test_the_task_asks_whether_the_command_takes_the_argument(self):
        # #487: a Major was confirmed with an argument that the command
        # does not take.
        task = verify_mod.build_task([_finding()])
        self.assertIn("An argument or a flag that the command does not "
                      "declare is refused too: read where it declares its "
                      "arguments.", task)
        self.assertIn("that call is the accepted trigger; when no caller in "
                      "the repository passes such input, give "
                      "\"likelihood\":\"rare\".", task)

    def test_a_lint_complaint_is_minor_for_every_finder(self):
        from radarhound.passes import hunt as hunt_mod
        from radarhound.passes import questions as questions_mod

        for prefix in (hunt_mod.load_prefix(),
                       questions_mod.load_probe_prefix(),
                       questions_mod.load_probe_group_prefix()):
            self.assertRegex(prefix, r"Minor\b.* a format or lint complaint")

    def test_the_probes_ask_for_the_imports(self):
        # #490: "no defect" about an import that nobody had read.
        from radarhound.passes import questions as questions_mod

        for prefix in (questions_mod.load_probe_prefix(),
                       questions_mod.load_probe_group_prefix()):
            self.assertIn("statements of the repository modules it imports, "
                          "and theirs, before you say that there is no "
                          "defect.", " ".join(prefix.split()))


class VerifyRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-verify-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        from radarhound.config import default_config

        self.cfg = default_config()
        self.calls_file = self.tmp / "calls.jsonl"
        (self.tmp / "a.py").write_text("1\n2\n3\n", encoding="utf-8")

    def _run(self, findings, depth, respond):
        engine = FakeEngine(responses=respond)
        budget = budget_mod.Budget(40, 30)
        kept, refuted, records = verify_mod.run_verify(
            findings, depth, engine, "fake", self.cfg, self.tmp,
            budget, self.calls_file, "r1",
        )
        return engine, kept, refuted, records

    def test_the_accepted_trigger_replaces_the_refused_one(self):
        # #392: a CONFIRMED finding does not show the verdict's "why".
        answers = [("CONFIRMED", "Pass one flag."),
                   ("UNSURE", "Pass one flag."),
                   ("CONFIRMED", " Run it twice. "), ("CONFIRMED", None),
                   # The same trigger in other words, or no trigger.
                   ("CONFIRMED", "run it  twice"), ("CONFIRMED", "none"),
                   ("CONFIRMED", "N/A - it is accepted"),
                   ("CONFIRMED", False), ("CONFIRMED", "`Run it twice!`")]
        found = [_finding("Minor", "M%d" % index, 1)
                 for index in range(len(answers))]
        found.append(dict(_finding("Minor", "M9", 1), trigger=None))
        answers.append(("CONFIRMED", "Pass one flag."))
        lines = [json.dumps({"index": index, "verdict": verdict, "why": "x",
                             "evidence": [], "trigger": trigger})
                 for index, (verdict, trigger) in enumerate(answers)]
        engine, kept, refuted, records = self._run(
            found, "light", lambda *args: "\n".join(lines))
        both = ("Pass one flag. (from the verifier; the code refuses the "
                "first one: Run it twice.)")
        self.assertEqual([item["trigger"] for item in kept],
                           [both, both] + ["Run it twice."] * 7
                           + ["Pass one flag."])
        self.assertEqual(found[0]["trigger"], "Run it twice.")

    def test_a_flag_in_other_case_is_another_trigger(self):
        # The review of #392: "-V" can be accepted where "-v" is refused.
        for named in ("rh -V", "--post alone"):
            line = json.dumps({"index": 0, "verdict": "CONFIRMED",
                               "why": "x", "evidence": [], "trigger": named})
            kept = self._run([dict(_finding("Minor", "M", 1),
                                   trigger="rh -v")],
                             "light", lambda *args: line)[1]
            self.assertEqual(
                kept[0]["trigger"], named + " (from the verifier; the code "
                "refuses the first one: rh -v)")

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

    def test_the_progress_counts_only_the_calls_that_are_made(self):
        self.cfg.parallel = 1
        with mock.patch("radarhound.progress.note") as note:
            verify_mod.run_verify(
                [_finding("Major", "M%d" % index, 1) for index in range(4)],
                "deep", FakeEngine(responses={"*": _confirm_line(0)}),
                "fake", self.cfg, self.tmp, budget_mod.Budget(2, 30),
                self.calls_file, "r1")
        self.assertEqual([call.args for call in note.call_args_list],
                         [("verify", 0, 2), ("verify", 1, 2)])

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

    def test_a_refutation_without_a_line_is_unsure(self):
        # #91: the one verdict that removes a finding has to show why.
        (self.tmp / "empty.py").write_text("", encoding="utf-8")
        for evidence in ([], ["it is handled in a.py"], ["a.py:4"],
                         ["a.py:0"], ["gone.py:1"], ["empty.py:1"],
                         ["../a.py:1"], ["%s/a.py:1" % self.tmp.parent]):
            with self.subTest(evidence):
                _engine, kept, refuted, _records = self._run(
                    [_finding()], "light", {"*": _refute_line(0, evidence)})
                self.assertEqual(refuted, [])
                self.assertEqual(kept[0]["verdict"], "UNSURE")
                self.assertEqual(
                    kept[0]["unsure_why"],
                    "refuted without a line of code that shows it: not real")

    def test_a_refutation_keeps_the_lines_it_names(self):
        for name in (".rh-base/src/old.py", "src/new.py", "src/My file.py",
                     "app/(group)/[id].tsx"):
            path = self.tmp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("1\n2\n", encoding="utf-8")
        for cite in ("a.py:3", "a.py:2-9", "`a.py:1` returns early",
                     "guarded (src/new.py:2)", "gone.py:1, src/new.py:1",
                     "new.py:2", "b/src/new.py:1", ".rh-base/src/old.py:2",
                     "src/My file.py:1", "[src/new.py:2]", "guard(a.py:1)",
                     "see app/(group)/[id].tsx:1",
                     "(app/(group)/[id].tsx:1)",
                     "%s:2" % (self.tmp / "a.py")):
            with self.subTest(cite):
                _engine, kept, refuted, _records = self._run(
                    [_finding()], "light", {"*": _refute_line(0, [cite])})
                self.assertEqual(kept, [])
                self.assertEqual(refuted[0]["reason"], "not real")
                self.assertEqual(refuted[0]["evidence"],
                                 [cite.replace("\\", "/")])

    def test_a_line_outside_the_tree_shows_nothing(self):
        # The file exists, so only the limits of the tree refuse it.
        outside = Path(tempfile.mkdtemp(dir=self.tmp.parent)).resolve()
        self.addCleanup(shutil.rmtree, str(outside), True)
        (outside / "b.py").write_text("1\n", encoding="utf-8")
        for folder in ("../" + outside.name, str(outside)):
            with self.subTest(folder):
                _engine, kept, refuted, _records = self._run(
                    [_finding()], "light",
                    {"*": _refute_line(0, [folder + "/b.py:1"])})
                self.assertEqual(refuted, [])
                self.assertEqual(kept[0]["verdict"], "UNSURE")

    def test_a_path_on_another_drive_ends_no_search(self):
        other = "%s:2" % (self.tmp.parent / "gone.py")
        with mock.patch("os.path.relpath",
                        side_effect=ValueError("another drive")) as relpath:
            # The first cite opens nothing, so the search must go on.
            self.assertFalse(findings_mod.opens_a_cite([other], self.tmp))
            self.assertTrue(findings_mod.opens_a_cite(
                [other, "/a.py:2"], self.tmp))
        self.assertTrue(relpath.called)

    def test_what_stands_around_a_text_does_not_count(self):
        for mark in " .:;!`'" + '"':
            with self.subTest(mark):
                self.assertEqual(
                    verify_mod._fold(mark + "Run  it Twice" + mark),
                    "run it Twice")

    def test_a_path_from_the_top_of_the_tree_counts(self):
        (self.tmp / "src").mkdir()
        (self.tmp / "src" / "new.py").write_text("1\n", encoding="utf-8")
        _engine, kept, refuted, _records = self._run(
            [_finding()], "light", {"*": _refute_line(0, ["/src/new.py:1"])})
        self.assertEqual(kept, [])
        self.assertEqual(len(refuted), 1)

    def test_the_task_asks_a_refutation_for_its_line(self):
        task = verify_mod.build_task([_finding()])
        self.assertIn('so its "evidence" must name the line that shows',
                      task)
        self.assertIn("is UNSURE, never REFUTED", task)


if __name__ == "__main__":
    unittest.main()
