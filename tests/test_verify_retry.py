"""#343: a verify call that returns nothing is tried once more."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import verify as verify_mod


def _finding(title):
    return {
        "severity": "Minor", "category": "logic", "file": "a.py",
        "line_start": 3, "line_end": 4, "title": title,
        "body": "Something is wrong.", "trigger": "Run it.",
        "evidence": [], "chunk": 1,
    }


def _line(index):
    return json.dumps({"index": index, "verdict": "CONFIRMED",
                       "why": "yes", "evidence": []})


class VerifyRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-retry-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, answers, findings, budget=None):
        seen = []

        def respond(task, workdir, tools, model, effort):
            seen.append(task)
            return answers[min(len(seen), len(answers)) - 1]

        self.calls = self.tmp / "calls.jsonl"
        engine = FakeEngine(responses=respond)
        cfg = config_mod.default_config()
        kept, refuted, records = verify_mod.run_verify(
            findings, "light", engine, "fake", cfg, self.tmp,
            budget or budget_mod.Budget(40, 30),
            self.calls, "r1")
        return kept, records, seen

    def test_an_empty_answer_is_asked_again_once(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run(
            ["", _line(0) + "\n" + _line(1)], findings)
        self.assertEqual(len(seen), 2)
        self.assertEqual([item["verdict"] for item in kept],
                         ["CONFIRMED", "CONFIRMED"])
        self.assertEqual([item["retry"] for item in records], [False, True])
        self.assertEqual([item["failed"] for item in records], [False, False])
        self.assertEqual([item.get("recovered") for item in records],
                         [True, None])

    def test_the_retry_call_is_marked_in_the_call_log(self):
        self._run(["", _line(0)], [_finding("A defect")])
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        stages = [json.loads(line).get("stage") for line in lines]
        self.assertEqual(stages, [None, "verify-retry"])

    def test_a_retry_that_still_misses_a_verdict_keeps_the_batch_failed(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run(["", _line(0)], findings)
        self.assertEqual([item["failed"] for item in records], [True, False])
        self.assertFalse(any(item.get("recovered") for item in records))

    def test_a_retry_answering_an_index_out_of_range_is_not_a_recovery(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run(
            ["", _line(0) + "\n" + _line(5)], findings)
        self.assertEqual([item["failed"] for item in records], [True, False])
        self.assertFalse(any(item.get("recovered") for item in records))

    def test_only_the_findings_without_a_verdict_are_asked_again(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run(
            [_line(0), _line(0)], findings)
        self.assertEqual(len(seen), 2)
        self.assertIn("Second defect", seen[1])
        self.assertNotIn("First defect", seen[1])
        self.assertEqual(sorted(item["title"] for item in kept),
                         ["First defect", "Second defect"])
        self.assertFalse(any(item.get("unsure") for item in kept))

    def test_a_second_empty_answer_says_it_was_retried(self):
        kept, records, seen = self._run(["", ""], [_finding("A defect")])
        self.assertEqual(len(seen), 2)
        self.assertEqual(kept[0]["unsure_why"],
                         "verify failed: empty answer (after a retry)")
        self.assertEqual([item["failed"] for item in records], [True, True])

    def test_a_still_missing_verdict_says_it_was_retried(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run([_line(0), ""], findings)
        by_title = {item["title"]: item for item in kept}
        self.assertEqual(by_title["First defect"]["verdict"], "CONFIRMED")
        self.assertEqual(
            by_title["Second defect"]["unsure_why"],
            "verify failed: empty answer (after a retry)")

    def test_a_verdict_still_missing_after_the_retry_fails_the_batch(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run([_line(0), _line(5)], findings)
        self.assertEqual([item["failed"] for item in records], [True, False])
        self.assertEqual(review_mod._review_status([], records)[0],
                         "incomplete")

    def test_a_partial_answer_with_no_retry_allowed_fails_the_batch(self):
        findings = [_finding("First defect"), _finding("Second defect")]
        kept, records, seen = self._run(
            [_line(0)], findings, budget=budget_mod.Budget(1, 30))
        self.assertEqual(len(seen), 1)
        self.assertEqual([item["failed"] for item in records], [True])
        self.assertEqual(review_mod._review_status([], records)[0],
                         "incomplete")

    def test_no_retry_when_the_call_budget_is_spent(self):
        kept, records, seen = self._run(
            ["", _line(0)], [_finding("A defect")],
            budget=budget_mod.Budget(1, 30))
        self.assertEqual(len(seen), 1)
        self.assertEqual(kept[0]["unsure_why"],
                         "verify failed: empty answer")
        self.assertEqual([item["failed"] for item in records], [True])

    def test_a_good_answer_is_not_asked_again(self):
        kept, records, seen = self._run(
            [_line(0)], [_finding("A defect")])
        self.assertEqual(len(seen), 1)
        self.assertEqual(kept[0]["verdict"], "CONFIRMED")
        self.assertEqual([item["retry"] for item in records], [False])


if __name__ == "__main__":
    unittest.main()
