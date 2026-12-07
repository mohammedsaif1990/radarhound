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

    def test_posted_bodies_and_lists_say_no_location(self):
        # #171 review: the GitHub comment, the GitLab block, the
        # pre-existing summary and pre-existing.md use the same wording.
        from radarhound import github as github_mod
        from radarhound import review as review_mod
        body = github_mod.comment_body(
            {"id": "r1", "findings": [_doc()]}, "o/r", "a" * 40)
        self.assertIn("### Major: Ownership left with the wrong user (docs)",
                      body)
        self.assertIn("(no file location)", body)
        self.assertNotIn(chr(10) + "``" + chr(10), body)
        block = review_mod._finding_md_block(_doc())
        self.assertIn("(docs)", block)
        self.assertIn("(no file location)", block)
        self.assertNotIn(":-", block)
        entry = review_mod._pre_existing_entry_lines(
            _doc(origin="pre-existing"))
        self.assertIn("no file location", entry)
        _payload_obj, md = _payload([_doc(origin="pre-existing")])
        self.assertNotIn("(:0)", md)
        self.assertNotIn("(:)", md)
        self.assertEqual(output_mod._where({"file": "a.py",
                                            "line_start": 3}), "a.py:3")
        self.assertEqual(output_mod._where({"file": "a.py"}), "a.py")

    def test_a_pre_existing_code_heading_has_no_notes(self):
        _payload_obj, md = _payload([_doc(kind="code", file="a.py",
                                          line_start=3, line_end=3,
                                          origin="pre-existing")])
        self.assertNotIn("Ownership left with the wrong user (", md)

    def test_label_notes(self):
        self.assertEqual(output_mod._label_notes({"kind": "code"}), "")
        self.assertEqual(output_mod._label_notes({"kind": "test"}),
                         " (tests)")


if __name__ == "__main__":
    unittest.main()
