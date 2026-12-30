"""#355: the verifier sees what earlier reviews of the branch refuted."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import feedback as feedback_mod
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

    def _two_commits(self):
        """The base and two commits on it that no branch names."""
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "-q", "-b", "feat")
        first = _commit(self.repo, "f.py", "rule = 1\n")
        second = _commit(self.repo, "f.py", "rule = 2\n")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "branch", "-q", "-D", "feat")
        return base, first, second

    def _store_review(self, rid, branch, head, **extra):
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (rid + ".json")).write_text(json.dumps(
            dict(extra, id=rid, branch=branch, head_sha=head)),
            encoding="utf-8")

    def test_a_head_given_as_a_commit_still_has_earlier_reviews(self):
        base, first, second = self._two_commits()
        self._verify_tasks("A rule is hidden", base=base, head=first)
        task = self._verify_tasks(
            "Only the draft is checked", base=base, head=second)
        self.assertIn(REASON, task)

    def test_a_decline_is_shown_to_the_review_of_the_next_commit(self):
        base, first, second = self._two_commits()
        self._verify_tasks(
            "A rule is hidden", "CONFIRMED", base=base, head=first)
        (fp,) = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        feedback_mod.apply_verdict(self.repo, fp, "decline", "said")
        task = self._verify_tasks(
            "Only the draft is checked", base=base, head=second)
        self.assertIn('"A rule is hidden"', task)
        # An open finding is listed too: the status is the decline.
        self.assertIn('"status": "declined"', task)

    def test_which_stored_reviews_count_by_their_head(self):
        base, first, head = self._two_commits()
        self._store_review("20260101-000000-a", first, first)
        self._store_review("20260101-000001-b", "other", first)
        self._store_review("20260101-000002-c", "feat", None)
        self._store_review("20260101-000003-d", base, base)
        self._store_review("20260101-000004-e", "feat", ["damaged"])

        def found(key, start=base):
            scope = SimpleNamespace(base_sha=start, head_sha=head)
            return [rid[-1] for rid in review_mod._branch_reviews(
                self.repo / ".radarhound" / "reviews", key, self.repo, scope)]

        # A named branch: its own, and those filed under a commit of the range.
        self.assertEqual(found("feat"), ["a", "c", "e"])
        # A bare commit: every review of a commit of its range.
        self.assertEqual(found(head), ["a", "b"])
        # git cannot say what the range holds.
        self.assertEqual(found("feat", "0" * 40), ["c", "e"])

    def test_a_finding_of_the_branch_below_is_compared(self):
        # The base branch of a stacked one was told the opposite.
        _git(self.repo, "checkout", "-q", "-b", "below")
        _commit(self.repo, "f.py", "price = typed\n")
        self._verify_tasks("The typed price hides the current one",
                           "CONFIRMED", base="main")
        _git(self.repo, "checkout", "-q", "-b", "above")
        _commit(self.repo, "f.py", "price = current\n")

        def respond(task, workdir, tools, model, effort):
            if "## Findings under review" not in task:
                return (_hunted("The current price hides the typed one")
                        + '{"done": true, "files_read": 1}\n')
            return json.dumps({
                "index": 0, "verdict": "CONFIRMED", "why": "w",
                "evidence": ["f.py:1"], "relation": {"E1": "reverses"}})

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(repo=self.repo, base="below", engines={
                "fake": FakeEngine(responses=respond)})
        self.assertIn("Reverses: the earlier pass's finding",
                      Path(info["md"]).read_text(encoding="utf-8"))

    def test_which_reviews_of_other_branches_are_in_the_history(self):
        base, first, head = self._two_commits()
        for day, commit in ((1, first), (2, base), (3, "f" * 40)):
            self._store_review("2026010%d-000000-%s" % (day, commit[:7]),
                               "other", commit)
        self._store_review("20260104-000000-%s-2" % head[:7], "other", head)
        self._store_review("notes", "other", head)

        def known(commit):
            return sorted(rid[7] for rid in review_mod._known_reviews(
                self.repo / ".radarhound" / "reviews",
                {"20260109-000000-c": {}}, self.repo,
                SimpleNamespace(base_sha=base, head_sha=commit)))

        self.assertEqual(known(head), ["1", "2", "4", "9"])
        self.assertEqual(known(base), ["2", "9"])
        # git does not know the commit: the branch's own reviews.
        self.assertEqual(known("0" * 40), ["9"])

    def test_a_resumed_review_counts_a_review_of_an_earlier_commit(self):
        from tests.test_resume import _payload, _question

        config = self.repo / ".radarhound" / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            '"sweep"', '"questions"'), encoding="utf-8")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        first = _commit(self.repo, "f.py", "rule = 1\n")
        head = _commit(self.repo, "f.py", "rule = 2\n")
        self._store_review(
            "20260101-000000-%s" % first[:7], first, first,
            refuted=[_refuted("A rule is hidden", 1)])
        source = _payload(
            "20260102-000000-%s" % head[:7], head=head, range_from=base,
            base_sha=base, incremental=False, branch="main", files=[],
            decision={"depth": "deep", "reason": "test"},
            calls={"count": 0}, chunks=[{"files": ["f.py"], "diff_lines": 1}],
            questions=[dict(_question(1, "failed"), file="f.py")])
        self._store_review(source.pop("id"), "main", source.pop("head_sha"),
                           **{k: v for k, v in source.items() if k != "branch"})
        task = self._verify_tasks("Only the draft is checked", resume=True)
        self.assertIn(REASON, task)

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
