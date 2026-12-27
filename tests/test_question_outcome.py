"""#326: each "Questions checked" line states that question's own outcome."""

import unittest

from radarhound import output as output_mod
from radarhound.router import Decision
from radarhound.scope import Scope


def _q(rank, status="ok", found=0, why=None):
    return {"q": "claim %d" % rank, "file": "a.py", "line": rank,
            "risk": 3, "lens": "", "look_at": [], "chunk": 1,
            "order": rank, "kept": True, "rank": rank,
            "dropped_reason": None, "probe_status": status,
            "probe_findings": found, "no_defect_why": why}


def _f(title, question=None, verdict="CONFIRMED"):
    finding = {"file": "a.py", "line_start": 3, "line_end": 3,
               "title": title, "body": "b", "severity": "Minor",
               "category": "tests", "evidence": [],
               "verdict": verdict}
    if question is not None:
        finding["question"] = question
    return finding


class QuestionOutcomeTest(unittest.TestCase):
    def _line(self, question, findings=(), refuted=(), **lists):
        scope = Scope(base_sha="b" * 40, head_sha="h" * 40,
                      range_from="b" * 40, files=[], incremental=False)
        decision = Decision(review=True, depth="light", reason="test")
        payload = output_mod.build_payload(
            "r1", scope, decision, [], list(findings), list(refuted),
            [], [], [], None, {"hunt": "fake", "verify": "fake"}, 1.0,
            hunt_mode="questions", questions=[question],
            probe_failures=[], probe_skipped=[])
        payload.update(lists)
        text = output_mod.render_markdown(payload, [], scope)
        start = "%d. a.py:" % question["rank"]
        rows = [row for row in text.splitlines() if row.startswith(start)]
        self.assertEqual(len(rows), 1)
        return rows[0].split(" -> ", 1)[1]

    def test_a_finding_of_no_question_is_not_an_outcome(self):
        self.assertEqual(
            self._line(_q(1, why="checked"), [_f("Unrelated")]),
            "no defect: checked")

    def test_a_wrong_line_in_the_reason_is_said(self):
        why = "the caller checks it (b.py:314-316)"
        self.assertEqual(
            self._line(dict(_q(1, why=why), bad_cites=[
                "b.py:314 (the file has 62 lines)",
                "b.py:316 (the file has 62 lines)"])),
            "not settled: \"no defect\" rests on a line the file "
            "does not have: %s [Check the citation: `b.py:314` (the file has 62 "
            "lines), `b.py:316` (the file has 62 lines) are past the end of "
            "the file, so the line it means is elsewhere.]" % why)

    def test_found_names_every_finding_of_the_question(self):
        self.assertEqual(
            self._line(_q(2, found=2), [_f("One", 2), _f("Other", 1),
                                        _f("Two", 2)]),
            "found: One; found: Two")

    def test_unsure_is_not_proven(self):
        self.assertEqual(
            self._line(_q(1, found=1), [_f("Maybe", 1, "UNSURE")]),
            "not proven either way: Maybe")

    def test_refuted(self):
        self.assertEqual(
            self._line(_q(1, found=1), refuted=[
                {"finding": _f("Wrong", 1), "reason": "guarded"}]),
            "refuted: Wrong")

    def test_set_aside_findings_say_where_they_went(self):
        for key, where in (("mode_hidden", "hidden by the report mode"),
                           ("tracked", "already in the backlog"),
                           ("suppressed", "declined before")):
            with self.subTest(key=key):
                self.assertEqual(
                    self._line(_q(1, found=1), **{key: [_f("T", 1)]}),
                    "found, %s: T" % where)
                self.assertEqual(
                    self._line(_q(1, found=1),
                               **{key: [_f("T", 1, "UNSURE")]}),
                    "not proven either way, %s: T" % where)

    def test_a_finding_that_left_the_report_is_said(self):
        self.assertTrue(self._line(_q(1, found=1)).startswith(
            "found, but not listed on its own"))

    def test_no_answer_is_said(self):
        self.assertEqual(self._line(_q(1, None)), "not answered")
        for status in ("skipped", "failed", "unparsed"):
            with self.subTest(status=status):
                self.assertEqual(self._line(_q(1, status)),
                                 "not answered (probe %s)" % status)

    def test_an_answer_with_no_reason_is_not_called_unanswered(self):
        self.assertEqual(self._line(_q(1)),
                         "no defect reported (the probe gave no reason)")


if __name__ == "__main__":
    unittest.main()
