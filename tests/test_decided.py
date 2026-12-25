"""#25: facts the repository does not show, given with --decided."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import cli, compare, github, output
from radarhound import findings as findings_mod
from radarhound import review as review_mod
from radarhound.budget import Budget
from radarhound.engines.fake import FakeEngine
from radarhound.passes import verify as verify_mod
from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _git, _make_repo, _write_config_canary)
from tests.test_resume import _payload, _question

FACT = 'The nightly job that ran "clean.sh" is gone from the server.'
OTHER = "The old export screen is out of scope."
TITLE = "The nightly job breaks"


def _finding(**more):
    return dict({"severity": "Major", "category": "logic", "file": "f.py",
                 "line_start": 1, "line_end": 1, "title": TITLE,
                 "body": "It is deleted.", "trigger": "Wait for the night.",
                 "evidence": ["f.py:1"]}, **more)


def _verdict(**more):
    return json.dumps(dict({"index": 0, "verdict": "REFUTED",
                            "why": "The job is gone.", "evidence": []},
                           **more))


def _settled(**more):
    return {"finding": _finding(**more), "reason": "The job is gone.",
            "evidence": [], "decided": FACT}


class RepoTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        self.facts = self.repo / ".radarhound" / "facts.txt"
        self.facts.write_text("# Facts\n\n- %s\n%s\n" % (FACT, OTHER),
                              encoding="utf-8")


class FileTest(RepoTest):
    def _load(self, data=None, path=None):
        from radarhound import decided

        path = path or self.facts
        if data is not None:
            path.write_bytes(data)
        return decided.load(self.repo, str(path))

    def test_each_line_is_a_statement(self):
        self.assertEqual(self._load(), [FACT, OTHER])
        self.assertEqual(
            self._load(b"\xef\xbb\xbf## A heading\r\n  * one   fact \r\n\r\n"
                       b"#12 is out of scope\r\n-5 is allowed\r\n"),
            ["one fact", "#12 is out of scope", "-5 is allowed"])

    def test_a_file_that_cannot_be_used_ends_with_2(self):
        tracked = self.repo / "sub" / "facts.txt"
        tracked.parent.mkdir()
        tracked.write_bytes(b"x\n")
        _git(self.repo, "add", "sub/facts.txt")
        for data, path, why in (
                (None, self.repo / "none.txt", "cannot be read"),
                (FACT.encode("utf-16"), None, "cannot be read as UTF-8 text"),
                (b"# Only a heading\n\n", None, "holds no statement"),
                (b"x\n" * 21, None, "holds 21 statements, more than 20"),
                (b"x\n" + b"y" * 501, None,
                 "statement 2 has 501 characters, more than 500"),
                (None, tracked, "git has this file")):
            err = io.StringIO()
            with self.subTest(why), redirect_stderr(err):
                with self.assertRaises(SystemExit) as raised:
                    self._load(data, path)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(why, err.getvalue())


class VerdictTest(unittest.TestCase):
    def _split(self, answer):
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        return verify_mod._split_verdict(
            _finding(), verdict, decided=[OTHER, FACT])

    def test_a_statement_takes_the_place_of_a_line(self):
        for number in (2, "2"):
            kind, entry = self._split(_verdict(decided=number))
            self.assertEqual((kind, entry.get("decided")), ("refuted", FACT))

    def test_a_number_without_a_statement_settles_nothing(self):
        for number in (0, 3, -1, True, None, "the job", [2], "9" * 5000):
            kind, entry = self._split(_verdict(decided=number))
            self.assertEqual((kind, entry["verdict"]), ("kept", "UNSURE"))
        kind, entry = self._split(_verdict(decided=2, verdict="CONFIRMED"))
        self.assertEqual((kind, entry["verdict"]), ("kept", "CONFIRMED"))

    def test_the_task_quotes_each_statement_on_its_line(self):
        plain = verify_mod.build_task([_finding()])
        task = verify_mod.build_task([_finding()], decided=[FACT, OTHER])
        self.assertTrue(task.startswith(plain))
        self.assertIn(verify_mod.DECIDED_INTRO, task)
        self.assertIn("\n1. %s\n2. %s\n" % (
            json.dumps(FACT), json.dumps(OTHER)), task)


class ReviewTest(RepoTest):
    def _review(self, answer):
        """The stored review, its report and the tasks of the engine."""
        tasks = []

        def respond(task, workdir, tools, model, effort):
            tasks.append(task)
            if "## Findings under review" in task:
                return answer
            return (json.dumps(_finding())
                    + '\n{"done": true, "files_read": 1}\n')

        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "rule = 1\n")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=self.repo, base="main", decided=str(self.facts),
                engines={"fake": FakeEngine(responses=respond)})
        return (json.loads(Path(info["json"]).read_text(encoding="utf-8")),
                Path(info["md"]).read_text(encoding="utf-8"), tasks)

    def test_the_report_lists_what_a_statement_settled(self):
        payload, report, tasks = self._review(_verdict(decided=1))
        self.assertEqual(payload["findings"], [])
        self.assertEqual(payload["decided"], [FACT, OTHER])
        self.assertEqual(payload["decided_file"], str(self.facts))
        self.assertIn("Statements: 2 given with --decided; findings they "
                      "settled: 1\n", report)
        self.assertIn("## Settled by a statement you gave\n", report)
        self.assertIn('- Major: %s (f.py:1): "%s"; The job is gone.\n'
                      % (TITLE, FACT), report)
        self.assertIn("## Refuted by the verifier\n\n(none)\n", report)
        # Only the verify step reads them.
        self.assertEqual(
            [json.dumps(FACT) in task for task in tasks],
            ["## Findings under review" in task for task in tasks])

    def test_a_line_of_code_still_refutes_as_before(self):
        report = self._review(_verdict(evidence=["f.py:1"]))[1]
        self.assertIn("findings they settled: 0\n", report)
        self.assertNotIn("## Settled by a statement", report)
        self.assertIn("## Refuted by the verifier\n\n- " + TITLE, report)

    def test_the_flag_reaches_the_review_and_the_rerun_command(self):
        with mock.patch.object(review_mod, "run_review",
                               side_effect=SystemExit(9)) as run:
            with self.assertRaises(SystemExit):
                cli.main(["review", "--decided", "facts.txt"])
        self.assertEqual(run.call_args.kwargs["decided"], "facts.txt")
        self.assertIn(" --decided ", self._review(_verdict())[0]["command"])

    def test_a_skipped_review_names_the_statements(self):
        _git(self.repo, "checkout", "-q", "-b", "docs")
        _commit(self.repo, "notes.md", "Some words.\n")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=self.repo, base="main", decided=str(self.facts),
                engines={"fake": FakeEngine({"*": ""})})
        report = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("skipped", report)
        self.assertIn("Statements: 2 given with --decided; findings they "
                      "settled: 0\n", report)

    def test_a_resumed_review_keeps_the_statements(self):
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        _commit(self.repo, "f.py", "rule = 1\n")
        head = _git(self.repo, "rev-parse", "HEAD").strip()
        source = _payload(
            "20260102-000000-%s" % head[:7], head=head, range_from=base,
            base_sha=base, incremental=False, files=[],
            decision={"depth": "deep", "reason": "test"}, calls={"count": 0},
            chunks=[{"files": ["f.py"], "diff_lines": 1}],
            questions=[_question(1, "ok"), _question(2, "failed")],
            findings=[], decided=[FACT], decided_file="facts.txt")
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        tasks = []

        def respond(task, workdir, tools, model, effort):
            tasks.append(task)
            if "## Findings under review" in task:
                return _verdict(decided=1)
            return (json.dumps(_finding())
                    + '\n{"done": true, "files_read": 1}\n')

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=self.repo, resume=True, hunt_mode="questions",
                engines={"fake": FakeEngine(responses=respond)})
        self.assertTrue(any("\n1. %s\n" % json.dumps(FACT) in task
                            for task in tasks))
        report = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Statements: 1 given with --decided; findings they "
                      "settled: 1\n", report)
        self.assertIn("settled by a statement you gave: " + TITLE, report)
        merged = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(merged["decided_file"], "facts.txt")
        # It cannot be resumed again, so the command starts over.
        self.assertIn(" --decided facts.txt", merged["command"])

    def test_a_resumed_review_takes_no_other_statements(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            cli.main(["review", "--resume", "--decided", str(self.facts)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--resume cannot be used with --decided", err.getvalue())
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            review_mod.run_review(repo=self.repo, resume=True,
                                  decided=str(self.facts))
        self.assertIn("--resume cannot be used with --decided", err.getvalue())
        payload = _payload("r1", questions=[_question(1, "failed")])
        with mock.patch("radarhound.resume.refusal_reason", return_value=None):
            command = review_mod._finish_command(
                payload, {"decided": "facts.txt", "resume": False})
        self.assertEqual(command, "rh review --resume")


class ReaderTest(RepoTest):
    def test_an_earlier_finding_stays_open(self):
        item = _finding(fp="f1", touched=True)
        still, gone, _records = verify_mod.recheck_carried(
            [item], FakeEngine(responses={"*": _verdict(decided=1)}), "fake",
            SimpleNamespace(parallel=1, decided=[FACT]), str(self.repo),
            Budget(40, 30), str(self.repo / "calls.jsonl"), "r1")
        self.assertEqual((still, gone), ([item], []))
        self.assertIn("checked again: settled by a statement you gave (%s)"
                      % FACT, output.carried_note(item))
        self.assertTrue(output.recheck_line({"carried": still}).endswith(
            "not settled: 0, settled by a statement: 1."))

    def test_a_posted_comment_lists_them(self):
        payload = {"id": "r1", "range": "a..b", "findings": [],
                   "refuted": [_settled(line_start=n) for n in range(1, 23)]}
        body = github.comment_body(payload)
        self.assertIn("Left out because of a statement by the person who "
                      "started this review:\n\n- Major: %s (f.py:1)" % TITLE,
                      body)
        self.assertIn("(f.py:20)", body)
        self.assertNotIn("(f.py:21)", body)
        self.assertIn("- 2 more, in the full report\n", body)

    def test_later_runs_do_not_take_it_for_the_word_of_the_code(self):
        code = {"finding": _finding(title="Another claim"), "reason": "No.",
                "evidence": ["f.py:1"]}
        review = {"id": "r1", "refuted": [_settled(), code]}
        fresh = _finding(title="New")
        findings_mod.attach_ruled_out([fresh], {"r1": review})
        self.assertEqual([claim["title"] for claim in fresh["ruled_out"]],
                         ["Another claim"])
        self.assertEqual([row[0]["title"]
                          for row in compare.stored_findings(review)],
                         ["Another claim"])


if __name__ == "__main__":
    unittest.main()
