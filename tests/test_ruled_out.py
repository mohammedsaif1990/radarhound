"""#355: the verifier sees what earlier reviews of the branch refuted."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import findings as findings_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import verify as verify_mod
from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _git, _make_repo, _write_config_canary)

REASON = "A saved row gets the highest id, so its entry is last (f.py:1)."


def _refuted(title, line, reason=REASON, name="f.py"):
    return {"finding": {"file": name, "line_start": line, "title": title},
            "reason": reason}


def _hunted(title, line=1):
    return json.dumps({
        "severity": "Major", "category": "state", "file": "f.py",
        "line_start": line, "line_end": line, "title": title,
        "body": "The rule is caught.", "trigger": "Save a rule.",
        "evidence": ["f.py:%d" % line]}) + "\n"


class AttachTest(unittest.TestCase):
    def test_the_nearest_claims_of_the_file_with_the_newest_reason(self):
        finding = {"file": "f.py", "line_start": 50, "title": "New"}
        other = {"file": "g.py", "line_start": 50, "title": "New"}
        findings_mod.attach_ruled_out([finding, other], {
            "20260101-000000-a": {"refuted": [
                _refuted("Far", 390, "oldest"), _refuted("Near", 48),
                _refuted("Middle", 90), _refuted("Farthest", 900),
                _refuted("No reason", 50, ""), "not a finding"]},
            "20260101-000001-c": {"findings": 7, "refuted": True},
            "20260102-000000-b": {
                "refuted": [_refuted("Far", 400, "newest")]}})
        self.assertEqual(
            [(claim["title"], claim["line_start"], claim["why"])
             for claim in finding["ruled_out"]],
            [("Near", 48, REASON), ("Middle", 90, REASON),
             ("Far", 400, "newest")])
        self.assertNotIn("ruled_out", other)

    def test_a_later_review_that_confirms_a_claim_ends_it(self):
        def shown(*answers):
            finding = {"file": "f.py", "line_start": 1, "title": "New"}
            findings_mod.attach_ruled_out([finding], {
                "2026010%d-000000-a" % day: (
                    {"refuted": [_refuted("A claim", 1)]}
                    if answer == "REFUTED" else
                    {"findings": [{"file": "f.py", "title": "a  claim",
                                   "verdict": answer}], "refuted": None})
                for day, answer in enumerate(answers, 1)})
            return [claim["title"] for claim in finding.get("ruled_out", [])]

        self.assertEqual(shown("REFUTED", "CONFIRMED"), [])
        self.assertEqual(shown("CONFIRMED", "REFUTED"), ["A claim"])
        self.assertEqual(shown("REFUTED", "UNSURE"), ["A claim"])

    def test_the_stored_reviews_come_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            for age, name in enumerate(("20260102-000000-a",
                                        "20260101-000000-b",
                                        "20260101-000000-c")):
                path = Path(tmp, name + ".json")
                path.write_text(json.dumps({"id": name, "branch": "feat"}),
                                encoding="utf-8")
                os.utime(path, (1000 - age, 1000 - age))
            # A folder lists its files in any order.
            listed = sorted(Path(tmp).glob("*.json"))
            for paths in (listed, listed[::-1]):
                with self.subTest(first=paths[0].name), mock.patch.object(
                        Path, "glob", return_value=paths):
                    self.assertEqual(
                        list(review_mod._branch_reviews(tmp, "feat")),
                        ["20260101-000000-c", "20260101-000000-b",
                         "20260102-000000-a"])


class TaskTest(unittest.TestCase):
    def test_the_task_holds_the_claim_the_reason_and_the_rule(self):
        finding = {"file": "f.py", "line_start": 1, "title": "New"}
        plain = verify_mod.build_task([finding])
        findings_mod.attach_ruled_out(
            [finding], {"a": {"refuted": [_refuted("Old claim", 7)]}})
        task = verify_mod.build_task([finding])
        for text in ("Old claim", REASON, verify_mod.RULED_OUT_INSTRUCTION):
            self.assertIn(text, task)
            self.assertNotIn(text, plain)

    def test_the_claims_stay_out_of_the_result(self):
        finding = {"file": "f.py", "title": "New", "ruled_out": [{}]}
        for verdict in ("CONFIRMED", "REFUTED"):
            _kind, entry = verify_mod._split_verdict(
                finding, {"verdict": verdict, "why": "w",
                          "evidence": ["f.py:1"]})
            self.assertNotIn("ruled_out", json.dumps(entry))


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def _verify_tasks(self, title, verdict="REFUTED", **kwargs):
        """The verify tasks of a review whose hunt finds ``title``."""
        tasks = []

        def respond(task, workdir, tools, model, effort):
            if "## Findings under review" not in task:
                return _hunted(title) + '{"done": true, "files_read": 1}\n'
            tasks.append(task)
            return json.dumps({"index": 0, "verdict": verdict,
                               "why": REASON, "evidence": ["f.py:1"]})

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            review_mod.run_review(repo=self.repo, engines={
                "fake": FakeEngine(responses=respond)}, **kwargs)
        self.assertEqual(len(tasks), 1)
        return tasks[0]

    def test_the_next_review_shows_what_this_one_refuted(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "rule = 1\n")
        first = self._verify_tasks("A rule is hidden", base="main")
        self.assertNotIn(REASON, first)
        _commit(self.repo, "f.py", "rule = 2\n")
        second = self._verify_tasks("Only the draft is checked", base="main")
        self.assertIn('"A rule is hidden", "why"', second)
        self.assertIn(REASON, second)
        _commit(self.repo, "f.py", "rule = 4\n")
        self._verify_tasks("A rule is hidden", "CONFIRMED", base="main")
        _commit(self.repo, "f.py", "rule = 5\n")
        fourth = self._verify_tasks("One more", base="main")
        # As an earlier finding it is named; as a refuted claim it is not.
        self.assertNotIn('"A rule is hidden", "why"', fourth)
        self.assertIn("Only the draft is checked", fourth)
        _git(self.repo, "checkout", "-q", "-b", "other")
        _commit(self.repo, "f.py", "rule = 3\n")
        third = self._verify_tasks("Not of this branch", base="main")
        self.assertNotIn(REASON, third)

    def test_a_resumed_review_shows_what_its_first_part_refuted(self):
        from tests.test_resume import _payload, _question

        config = self.repo / ".radarhound" / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            '"sweep"', '"questions"'), encoding="utf-8")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        head = _commit(self.repo, "f.py", "rule = 1\n")
        source = _payload(
            "20260102-000000-%s" % head[:7], head=head, range_from=base,
            base_sha=base, incremental=False, branch="main", files=[],
            decision={"depth": "deep", "reason": "test"},
            calls={"count": 0}, chunks=[{"files": ["f.py"], "diff_lines": 1}],
            questions=[dict(_question(1, "failed"), file="f.py")],
            refuted=[_refuted("A rule is hidden", 1)])
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        task = self._verify_tasks("Only the draft is checked", resume=True)
        self.assertIn("A rule is hidden", task)
        self.assertIn(REASON, task)


if __name__ == "__main__":
    unittest.main()
