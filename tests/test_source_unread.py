"""#207: a verdict whose verifier could not read source it wanted says so
in the report."""

import unittest

from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound.passes import verify as verify_mod


class SourceUnreadTest(unittest.TestCase):
    def test_the_wording_is_recognised(self):
        for text in ("Access denied reading the Go module cache",
                     "I could not read the driver source",
                     "permission was denied for /root/go/pkg/mod",
                     "Unable to open site-packages/requests/api.py",
                     "not allowed to read paths outside the snapshot"):
            self.assertTrue(verify_mod.source_unread(text), text)
        for text in ("The reader reads the file twice",
                     "A denied request returns 403",
                     "", None):
            self.assertFalse(verify_mod.source_unread(text), text)

    def test_the_verdict_carries_the_flag(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3}
        verdict = {"verdict": "CONFIRMED", "why": "Access denied reading "
                   "the module cache; from memory the driver retries."}
        kind, clean = verify_mod._split_verdict(finding, verdict)
        self.assertEqual(kind, "kept")
        self.assertTrue(clean.get("source_unread"))
        kind, clean = verify_mod._split_verdict(
            finding, {"verdict": "CONFIRMED", "why": "Line 3 drops it."})
        self.assertNotIn("source_unread", clean)

    def test_the_line_is_in_the_comment(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3,
                   "line_end": 3, "severity": "Major", "body": "b",
                   "verdict": "CONFIRMED", "origin": "introduced",
                   "source_unread": True}
        self.assertIn("could not read some source",
                      output_mod.source_unread_line(finding))
        body = github_mod.comment_body(
            {"id": "r1", "findings": [finding]}, "o/r", "a" * 40)
        self.assertIn("could not read some source", body)


if __name__ == "__main__":
    unittest.main()
