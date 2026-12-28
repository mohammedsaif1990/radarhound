"""#63: the report says when several rounds found one problem again."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import variants as variants_mod
from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _git, _make_repo, _write_config_canary)

TASK_MARK = "Several review rounds of one branch"
ANSWER = {"ids": ["R1.1", "R2.1", "R3.1"], "where": "_norm_cause",
          "problem": "guesses the cause from free text.",
          "instead": "a strict format of the cause line."}


def _finding(fp, name="f.py", **more):
    return dict({"fp": fp, "file": name, "line_start": 3, "title": "T " + fp,
                 "body": "Body of %s." % fp, "verdict": "CONFIRMED",
                 "origin": "introduced"}, **more)


def _rounds(now, reviews, store=None, head_sha=None):
    found = variants_mod.rounds_of(now, reviews, store or {},
                                   config_mod.Config(), head_sha)
    return [(review_id, [item["fp"] for item in items])
            for review_id, items in found]


class RoundsTest(unittest.TestCase):
    def test_only_new_defects_of_the_same_files_make_a_round(self):
        reviews = {
            "a": {"findings": [_finding("1"), _finding("2", "g.py")]},
            "b": {"findings": [_finding("1"), _finding("3")],
                  "mode_hidden": [_finding("4")]},
            "c": {"findings": [
                _finding("5", verdict="UNSURE"),
                _finding("6", origin="pre-existing"),
                _finding("7", "docs/f.md"), _finding("8"), "no finding"]},
            "d": {"findings": None}}
        self.assertEqual(
            _rounds([_finding("9"), _finding("3")], reviews,
                    {"8": {"status": "declined"}, "1": {"status": "fixed"}}),
            [("a", ["1"]), ("b", ["3", "4"]), ("", ["9"])])
        self.assertEqual(_rounds([_finding("3")], reviews), [])

    def test_the_reviews_of_one_commit_are_one_round(self):
        reviews = {
            "a": {"findings": [_finding("1")], "head_sha": "c1"},
            "b": {"findings": [_finding("1"), _finding("2")],
                  "head_sha": "c1"},
            "c": {"findings": [_finding("3")], "head_sha": "c2"}}
        now = [_finding("3"), _finding("4")]
        self.assertEqual(
            _rounds(now, reviews, head_sha="c3"),
            [("b", ["1", "2"]), ("c", ["3"]), ("", ["4"])])
        self.assertEqual(
            _rounds(now, reviews, head_sha="c2"),
            [("b", ["1", "2"]), ("", ["3", "4"])])

    def test_a_group_counts_once_even_without_its_head(self):
        def group(head, **more):
            return [_finding("m1", group=1, group_head=False),
                    _finding("m2", group=1, group_head=False),
                    _finding(head, group=1, group_head=True, **more)]

        for findings, store, want in (
                (group("h"), {}, ["h"]),
                (group("h", verdict="UNSURE"), {}, ["m1"]),
                (group("h"), {"h": {"status": "declined"}}, ["m1"])):
            with self.subTest(want=want, store=store):
                self.assertEqual(
                    _rounds(findings, {}, store), [("", want)])
        # An earlier round had the same defect: the group is not new.
        self.assertEqual(
            _rounds(group("h") + [_finding("n", group=2, group_head=True)],
                    {"a": {"findings": [_finding("h")]}}),
            [("a", ["h"]), ("", ["n"])])

    def test_the_newest_ten_rounds_are_kept(self):
        reviews = {"r%02d" % number: {"findings": [_finding(str(number))]}
                   for number in range(12)}
        found = _rounds([_finding("now")], reviews)
        self.assertEqual([found[0][0], found[-1][0], len(found)],
                         ["r03", "", 10])


class AnswerTest(unittest.TestCase):
    ROUNDS = [("a", [_finding("1"), _finding("2")]), ("b", [_finding("3")]),
              ("", [_finding("4")])]

    def _parse(self, **changes):
        return variants_mod.parse_variants("Here: " + json.dumps(
            {"variants": [dict(ANSWER, **changes)]}), self.ROUNDS)

    def test_the_task_names_each_finding_by_its_round(self):
        task = variants_mod.build_task(self.ROUNDS)
        self.assertTrue(task.startswith(TASK_MARK))
        for line in ("[R1.2] f.py:3 | T 2", "    Body of 3.",
                     "## Round 3 (this review)", "[R3.1] f.py:3 | T 4"):
            self.assertIn("\n%s\n" % line, task)

    def test_an_answer_holds_with_this_round_and_two_earlier_ones(self):
        found = self._parse()
        self.assertEqual(
            (found["rounds"], found["where"], found["instead"],
             [(item["review"], item["fp"]) for item in found["findings"]]),
            (3, "_norm_cause", "a strict format of the cause line",
             [("a", "1"), ("b", "3"), ("", "4")]))
        for ids in (["R1.1", "R1.2", "R3.1"], ["R1.1", "R2.1", "R2.9"],
                    ["R1.1", "R2.1"], [], "R1.1 R2.1 R3.1", [["R1.1"]]):
            self.assertEqual(self._parse(ids=ids), {}, ids)
        self.assertEqual(self._parse(instead=" "), {})

    def test_an_answer_that_cannot_be_read_is_none(self):
        for text in ("", "none", "[]", '{"variants": 3}', '{"other": []}'):
            self.assertIsNone(
                variants_mod.parse_variants(text, self.ROUNDS), text)
        self.assertEqual(
            variants_mod.parse_variants('{"variants": []}', self.ROUNDS), {})

    def test_the_last_of_two_answers_holds(self):
        full = json.dumps({"variants": [ANSWER]})
        none = '{"variants": []}'
        self.assertEqual(variants_mod.parse_variants(
            full + "\nNo, they differ.\n" + none, self.ROUNDS), {})
        self.assertEqual(variants_mod.parse_variants(
            none + "\nNo, they are one.\n" + full, self.ROUNDS)["rounds"], 3)


class ReportTest(unittest.TestCase):
    def test_the_section_names_the_problem_and_its_findings(self):
        found = variants_mod.parse_variants(
            json.dumps({"variants": [ANSWER]}), AnswerTest.ROUNDS)
        text = "\n".join(output_mod.variants_lines(found))
        for part in ("## Variants of one problem",
                     "3 findings in 3 rounds are variants of one problem in "
                     "_norm_cause: guesses the cause from free text. ",
                     "would end it: a strict format of the cause line.",
                     "- f.py:3 T 1 (review a)", "- f.py:3 T 4 (this review)"):
            self.assertIn(part, text)
        for nothing in (None, {}, [], {"findings": []}):
            self.assertEqual(output_mod.variants_lines(nothing), [])


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        _git(self.repo, "checkout", "-q", "-b", "feat")

    def _review(self, number, answer=None):
        """Review a new commit, see ``_run``."""
        _commit(self.repo, "f.py", "rule = %d\n" % number)
        return self._run(number, answer, base="main")

    def _run(self, number, answer=None, **kwargs):
        """Run a review whose hunt finds defect ``number``. Returns the
        stored review, the report, the tasks of the new call, stderr."""
        tasks = []

        def respond(task, workdir, tools, model, effort):
            if task.startswith(TASK_MARK):
                tasks.append((tools, task))
                return answer or json.dumps({"variants": [ANSWER]})
            if "## Findings under review" in task:
                return json.dumps({"index": 0, "verdict": "CONFIRMED",
                                   "why": "Seen (f.py:1).",
                                   "evidence": ["f.py:1"]})
            return json.dumps({
                "severity": "Major", "category": "logic", "file": "f.py",
                "line_start": 1, "line_end": 1,
                "title": "Input %s is misread" % ("abcde"[number] * 9),
                "body": "The guess fails on it.", "trigger": "Send it.",
                "evidence": ["f.py:1"]}) + '\n{"done": true}\n'

        errors = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(errors):
            review_mod.run_review(repo=self.repo, engines={
                "fake": FakeEngine(responses=respond)}, **kwargs)
        newest = max((self.repo / ".radarhound" / "reviews").glob("*.json"),
                     key=lambda path: path.stat().st_mtime_ns)
        return (json.loads(newest.read_text(encoding="utf-8")),
                newest.with_suffix(".md").read_text(encoding="utf-8"),
                tasks, errors.getvalue())

    def test_the_third_round_says_so(self):
        for number in (0, 1):
            stored, report, tasks, _errors = self._review(number)
            self.assertEqual(tasks, [])
            self.assertNotIn("variants", stored)
            self.assertNotIn("## Variants of one problem", report)
        stored, report, tasks, _errors = self._review(2)
        self.assertEqual([tools for tools, _task in tasks], ["none"])
        for title in ("aaaaaaaaa", "bbbbbbbbb", "ccccccccc"):
            self.assertIn("Input %s is misread" % title, tasks[0][1])
        self.assertEqual(stored["variants"]["rounds"], 3)
        self.assertIn("3 findings in 3 rounds are variants", report)

    def test_an_unreadable_answer_leaves_the_review_as_it_is(self):
        for number in (0, 1):
            self._review(number)
        stored, report, tasks, errors = self._review(2, "I cannot say.")
        self.assertEqual(len(tasks), 1)
        self.assertNotIn("variants", stored)
        self.assertNotIn("## Variants of one problem", report)
        self.assertIn("the look for variants of one problem was skipped "
                      "(unparsed)", errors)
        self.assertEqual(len(stored["findings"]), 1)

    def test_a_step_that_fails_leaves_the_review_as_it_is(self):
        with mock.patch.object(variants_mod, "rounds_of",
                               side_effect=RuntimeError("no rounds")):
            stored, _report, tasks, errors = self._review(0)
        self.assertEqual(tasks, [])
        self.assertIn("was skipped (no rounds)", errors)
        self.assertEqual(len(stored["findings"]), 1)

    def test_an_answer_that_breaks_the_reader_is_a_failed_call(self):
        for number in (0, 1):
            self._review(number)
        with mock.patch.object(variants_mod, "parse_variants",
                               side_effect=RecursionError("too deep")):
            _stored, _report, tasks, errors = self._review(2)
        self.assertEqual(len(tasks), 1)
        self.assertIn("was skipped (too deep)", errors)
        self.assertIn(": 1 calls failed", errors)

    def test_a_commit_reviewed_again_is_no_new_round(self):
        self._review(0)
        for number in (1, 2):
            stored, _report, tasks, _errors = self._run(
                number, base="main", again=True, full=True)
            self.assertEqual(len(stored["findings"]), 1)
            self.assertEqual(tasks, [])

    def test_a_resumed_review_is_one_round_with_its_first_part(self):
        from tests.test_resume import _payload, _question

        config = self.repo / ".radarhound" / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            '"sweep"', '"questions"'), encoding="utf-8")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        head = _commit(self.repo, "f.py", "rule = 1\n")
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        for day, fp in enumerate(("first", "second", "third"), 1):
            stored = _payload(
                "2026010%d-000000-%s" % (day, head[:7]),
                  head=head if fp == "third" else fp * 7,
                status="incomplete" if fp == "third" else "complete",
                range_from=base, base_sha=base, incremental=False,
                branch="feat", files=[], calls={"count": 0},
                decision={"depth": "deep", "reason": "test"},
                chunks=[{"files": ["f.py"], "diff_lines": 1}],
                questions=[dict(_question(1, "failed"), file="f.py")],
                findings=[_finding(fp, line_end=3, severity="Major",
                                     group=1, group_head=True)])
            (reviews / (stored["id"] + ".json")).write_text(
                json.dumps(stored), encoding="utf-8")
        stored, report, tasks, _errors = self._run(0, resume=True)
        self.assertEqual(len(tasks), 1)
        for line in ("[R2.1] f.py:3 | T second", "[R3.1] f.py:3 | T third",
                     "[R3.2] f.py:1 | Input aaaaaaaaa is misread"):
            self.assertIn(line, tasks[0][1])
        self.assertNotIn("## Round 4", tasks[0][1])
        self.assertEqual(stored["variants"]["rounds"], 3)
        self.assertIn("## Variants of one problem", report)


if __name__ == "__main__":
    unittest.main()
