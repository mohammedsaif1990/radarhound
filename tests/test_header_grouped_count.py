"""#123: the header's counts add up to every finding in the JSON."""

import unittest

from tests.test_backlog_tracked import _payload


def _f(title, **extra):
    item = {"severity": "Minor", "category": "logic", "file": "a.py",
            "line_start": 1, "line_end": 1, "title": title, "body": "b",
            "trigger": "t", "evidence": ["a.py:1"], "verdict": "CONFIRMED",
            "call": "fix now", "fp": title}
    item.update(extra)
    return item


class HeaderCountTest(unittest.TestCase):
    def _lines(self, findings):
        payload, md = _payload(findings)
        lines = md.splitlines()
        proposed = next(line for line in lines if line.startswith("Proposed:"))
        breakdown = next((line for line in lines
                          if line.startswith("Findings:")), None)
        return payload, proposed, breakdown

    def test_plain_code_findings_need_no_breakdown(self):
        _payload_obj, proposed, breakdown = self._lines([_f("A"), _f("B")])
        self.assertEqual(proposed,
                         "Proposed: 2 fix now, 0 lean, 0 separate task")
        self.assertEqual(breakdown, "Findings: 2")

    def test_no_findings_still_has_the_line(self):
        _payload_obj, _proposed, breakdown = self._lines([])
        self.assertEqual(breakdown, "Findings: 0")

    def test_the_breakdown_adds_up_to_the_json(self):
        # The field report's shape: grouped members, a pre-existing code
        # head, and test findings outside the Proposed counts.
        findings = [
            _f("A", group=1, group_head=True),
            _f("B", group=1, group_head=False),
            _f("C", group=2, group_head=True, origin="pre-existing",
               call="separate task"),
            _f("T", group=3, group_head=True, file="tests/test_a.py",
               category="tests tell the truth", kind="test"),
            _f("D")]
        payload, proposed, breakdown = self._lines(findings)
        self.assertEqual(
            breakdown,
            "Findings: 5 in all: 3 code (1 of them pre-existing), "
            "1 tests and docs, 1 grouped with another finding")
        self.assertEqual(len(payload["findings"]), 5)
        self.assertNotIn("Also:", proposed)


if __name__ == "__main__":
    unittest.main()
