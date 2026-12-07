"""#164: a finding's heading and its verdict line carry the same notes,
and a block with no file location or evidence says so."""

import unittest

from radarhound import output as output_mod
from tests.test_backlog_tracked import _payload


def _doc(**extra):
    base = {"fp": "d1", "kind": "doc", "severity": "Major",
            "title": "Ownership left with the wrong user", "file": "",
            "line_start": 0, "line_end": 0, "body": "Body.",
            "trigger": "", "evidence": [], "verdict": "CONFIRMED",
            "origin": "introduced"}
    base.update(extra)
    return base


class HeadingLabelTest(unittest.TestCase):
    def test_heading_and_verdict_line_agree(self):
        _payload_obj, md = _payload([_doc()])
        self.assertIn("### Major: Ownership left with the wrong user (docs)",
                      md)
        self.assertIn("# Major (docs): Ownership left with the wrong user",
                      md)

    def test_no_location_and_no_evidence_are_said(self):
        _payload_obj, md = _payload([_doc()])
        block = md.split("### Major: Ownership", 1)[1].split("## ", 1)[0]
        self.assertIn("(no file location)", block)
        self.assertIn("Evidence: (none)", block)
        self.assertNotIn(":0-0", block)

    def test_label_notes(self):
        self.assertEqual(output_mod._label_notes({"kind": "code"}), "")
        self.assertEqual(output_mod._label_notes({"kind": "test"}),
                         " (tests)")


if __name__ == "__main__":
    unittest.main()
