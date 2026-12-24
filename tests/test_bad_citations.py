"""#59: a cited line past the end of its file is flagged."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import findings as findings_mod
from radarhound import github as github_mod
from radarhound import output as output_mod


# src/app.py (10 lines in the tree) gained lines 2-6; old line 6 was
# removed (#248).
_APP_DIFF = ("--- a/src/app.py\n+++ b/src/app.py\n@@ -1,6 +1,10 @@\n"
             " one\n+a\n+b\n+c\n+d\n+e\n two\n three\n four\n-gone\n"
             " five\n")
_DIFFS = {"src/app.py": _APP_DIFF}


def _finding(**extra):
    finding = {
        "severity": "Minor",
        "category": "logic",
        "file": "src/app.py",
        "line_start": 3,
        "line_end": 4,
        "title": "Other side drops the value",
        "body": "The reader at src/app.py:4 trusts the writer.",
        "trigger": "Save twice.",
        "evidence": ["src/app.py:3"],
        "fp": "abc123",
    }
    finding.update(extra)
    return finding


class FlagTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-cites-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        (self.tmp / "src").mkdir()
        (self.tmp / "src" / "app.py").write_text(
            "".join("line %d\n" % n for n in range(1, 11)), encoding="utf-8")
        (self.tmp / "src" / "lib.py").write_text("a\nb\nc\n", encoding="utf-8")

    def test_lines_inside_the_file_pass(self):
        finding = _finding()
        self.assertEqual(
            findings_mod.flag_bad_citations([finding], self.tmp), 0)
        self.assertNotIn("bad_cites", finding)

    def test_the_reason_of_a_closed_question_is_checked_too(self):
        def question(why):
            return {"file": "src/app.py", "no_defect_why": why}

        questions = [question("the caller checks it (src/lib.py:314-316)"),
                     question("see lines 2-40"),
                     question("src/lib.py:2 returns first"),
                     question(None), "no question"]
        findings_mod.flag_question_citations(questions, self.tmp)
        self.assertEqual(
            [item.get("bad_cites") for item in questions[:4]],
            [["src/lib.py:314 (the file has 3 lines)",
              "src/lib.py:316 (the file has 3 lines)"],
             ["src/app.py:40 (the file has 10 lines)"], None, None])

    def test_evidence_past_the_end_is_flagged(self):
        finding = _finding(evidence=["src/app.py:3", "src/lib.py:769"])
        self.assertEqual(
            findings_mod.flag_bad_citations([finding], self.tmp), 1)
        self.assertEqual(finding["bad_cites"],
                         ["src/lib.py:769 (the file has 3 lines)"])

    def test_a_bad_evidence_entry_is_removed_and_said_so(self):
        # #105: flagged, but it still sat in Evidence as if it were proof.
        finding = _finding(evidence=["src/app.py:3", "src/lib.py:769",
                                     "src/lib.py:2-40"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["evidence"], ["src/app.py:3"])
        self.assertEqual(finding["evidence_dropped"],
                         ["src/lib.py:769", "src/lib.py:2-40"])
        self.assertNotIn("unsure", finding)
        # #155: removed from Evidence and cited nowhere else: no note.
        self.assertIsNone(output_mod.bad_cites_line(finding))

    def test_a_location_past_the_end_makes_the_finding_unsure(self):
        finding = _finding(line_start=808, line_end=845,
                           evidence=["src/app.py:808-845"],
                           verdict="CONFIRMED")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["verdict"], "UNSURE")
        self.assertTrue(finding["unsure"])
        self.assertEqual(finding["unsure_why"],
                         "its own location, src/app.py:808, is past the end "
                         "of the file (10 lines)")
        self.assertEqual(finding["evidence"], [])
        # The finding's own location is still past the end: say so.
        self.assertIn("Check the citation: `src/app.py:808`",
                      output_mod.bad_cites_line(finding))

    def test_a_location_past_the_end_moves_to_the_verifiers_cause(self):
        # #248: the hunter gave line 855 of a 10-line file; the verifier's
        # cause names line 6 of the same file.
        finding = _finding(line_start=855, line_end=855, evidence=[],
                           body="The out-of-scope line contradicts item 4.",
                           verdict="CONFIRMED", cause="src/app.py:6")
        findings_mod.flag_bad_citations([finding], self.tmp, _DIFFS)
        self.assertEqual(finding["verdict"], "CONFIRMED")
        self.assertNotIn("unsure", finding)
        self.assertEqual((finding["line_start"], finding["line_end"]), (6, 6))
        self.assertEqual(finding["anchored_at_cause"], "src/app.py:855 -> 6")
        self.assertNotIn("bad_cites", finding)
        self.assertIsNone(output_mod.bad_cites_line(finding))
        self.assertEqual(
            output_mod.relocated_cites_line(finding),
            "Its own line was past the end of the file; it is shown at the "
            "verifier's cause (src/app.py:855 -> 6).")

    def test_a_cause_range_moves_and_other_bad_cites_stay(self):
        finding = _finding(line_start=808, line_end=845,
                           evidence=["src/lib.py:769"],
                           cause="./src/app.py:2-4")
        findings_mod.flag_bad_citations([finding], self.tmp, _DIFFS)
        self.assertEqual((finding["line_start"], finding["line_end"]), (2, 4))
        self.assertEqual(finding["anchored_at_cause"],
                         "src/app.py:808 -> 2-4")
        self.assertEqual(finding["bad_cites"],
                         ["src/lib.py:769 (the file has 3 lines)"])

    def test_a_cause_that_cannot_anchor_leaves_it_unsure(self):
        cases = {
            "other file": "src/lib.py:2",
            "past the end too": "src/app.py:40",
            "backwards": "src/app.py:5-2",
            "none": "none",
            "no line": "src/app.py",
            # A removed line is in base numbering: not a head line.
            "removed line": "src/app.py:9",
            "unchanged line": "src/app.py:7-8",
        }
        for name, cause in cases.items():
            finding = _finding(line_start=808, line_end=808, cause=cause,
                               verdict="CONFIRMED")
            findings_mod.flag_bad_citations([finding], self.tmp, _DIFFS)
            self.assertEqual(finding["verdict"], "UNSURE", name)
            self.assertEqual(finding["line_start"], 808, name)
            self.assertNotIn("anchored_at_cause", finding, name)

    def test_without_the_diff_the_finding_stays_unsure(self):
        finding = _finding(line_start=855, line_end=855,
                           verdict="CONFIRMED", cause="src/app.py:6")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["verdict"], "UNSURE")
        self.assertNotIn("anchored_at_cause", finding)

    def test_a_line_end_that_is_not_a_number_still_moves(self):
        finding = _finding(line_start=855, line_end="abc",
                           verdict="CONFIRMED", cause="src/app.py:6")
        findings_mod.flag_bad_citations([finding], self.tmp, _DIFFS)
        self.assertEqual((finding["line_start"], finding["line_end"]), (6, 6))
        self.assertEqual(finding["anchored_at_cause"], "src/app.py:855 -> 6")

    def test_the_move_is_said_in_the_report(self):
        finding = _finding(line_start=855, line_end=855, evidence=[],
                           verdict="CONFIRMED", cause="src/app.py:6")
        findings_mod.flag_bad_citations([finding], self.tmp, _DIFFS)
        self.assertIn("shown at the verifier's cause",
                      github_mod.comment_body(
                          {"id": "r1", "findings": [finding]}))

    def test_bare_name_evidence_means_the_findings_own_file(self):
        # lib.py is the only file of that name, so it is checked too (#150).
        finding = _finding(evidence=["app.py:30", "app.py:3", "lib.py:30"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["evidence"], ["app.py:3"])
        self.assertEqual(finding["evidence_dropped"],
                         ["app.py:30", "lib.py:30"])
        # A second pass keeps what the first one removed.
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["evidence_dropped"],
                         ["app.py:30", "lib.py:30"])

    def test_body_range_and_location(self):
        finding = _finding(
            line_start=12, line_end=14,
            body="See src/lib.py:2-9 and `./src/app.py:40`.",
            why_call="Compare a/src/lib.py:3.")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["bad_cites"], [
            "src/app.py:12 (the file has 10 lines)",
            "src/app.py:14 (the file has 10 lines)",
            "src/lib.py:9 (the file has 3 lines)",
            "src/app.py:40 (the file has 10 lines)",
        ])

    def test_windows_separators_and_duplicates(self):
        finding = _finding(evidence=["src\\lib.py:7", "src/lib.py:7"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["bad_cites"],
                         ["src/lib.py:7 (the file has 3 lines)"])

    def test_unknown_path_is_left_alone(self):
        finding = _finding(evidence=["other/thing.py:999", "README:5"],
                           body="See https://example.com/x.py:80 and v1.2:900.")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertNotIn("bad_cites", finding)

    def test_outside_the_tree_is_left_alone(self):
        outside = self.tmp.parent / ("rh-outside-%s.txt" % self.tmp.name)
        outside.write_text("x"+chr(10), encoding="utf-8")
        self.addCleanup(outside.unlink)
        finding = _finding(evidence=["../../%s:50" % outside.name],
                           body="See ../../%s:60." % outside.name)
        findings_mod.flag_bad_citations([finding], self.tmp / "src")
        self.assertNotIn("bad_cites", finding)

    def test_symlink_is_left_alone(self):
        import os
        try:
            os.symlink(str(self.tmp / "src" / "lib.py"),
                       str(self.tmp / "src" / "link.py"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        finding = _finding(evidence=["src/link.py:50"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertNotIn("bad_cites", finding)

    def test_bare_name_means_the_findings_own_file(self):
        (self.tmp / "app.py").write_text("one"+chr(10), encoding="utf-8")
        (self.tmp / "lib.py").write_text("one"+chr(10), encoding="utf-8")
        finding = _finding(body="app.py:9 is fine; lib.py:9 is ambiguous; "
                                "app.py:30 is past the end.")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["bad_cites"],
                         ["src/app.py:30 (the file has 10 lines)"])

    def test_a_bare_name_one_file_has_is_that_file(self):
        # #150: "other.py:442" in a body, where only src/other.py has that
        # name, was skipped because it is not the finding's own file.
        (self.tmp / "src" / "other.py").write_text(
            "one" + chr(10) + "two" + chr(10), encoding="utf-8")
        finding = _finding(body="other.py:442 marks it failed.",
                           evidence=["other.py:500", "src/lib.py:1"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["bad_cites"],
                         ["src/other.py:500 (the file has 2 lines)",
                          "src/other.py:442 (the file has 2 lines)"])
        self.assertEqual(finding["evidence"], ["src/lib.py:1"])
        self.assertEqual(finding["evidence_dropped"], ["other.py:500"])

    def test_a_symlink_does_not_make_a_name_ambiguous(self):
        # #153 review: a symlink named like the one real file hid it.
        import os
        (self.tmp / "src" / "only.py").write_text("one" + chr(10),
                                                  encoding="utf-8")
        try:
            os.symlink(str(self.tmp / "src" / "only.py"),
                       str(self.tmp / "only.py"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        finding = _finding(body="only.py:9 is past the end.")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertEqual(finding["bad_cites"],
                         ["src/only.py:9 (the file has 1 lines)"])

    def test_trigger_is_not_read(self):
        finding = _finding(trigger="A finding cites src/lib.py:900.")
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertNotIn("bad_cites", finding)

    def test_stale_flag_is_cleared(self):
        finding = _finding(bad_cites=["old"])
        findings_mod.flag_bad_citations([finding], self.tmp)
        self.assertNotIn("bad_cites", finding)


class RenderTest(unittest.TestCase):
    BAD = ["src/lib.py:769 (the file has 3 lines)"]
    BODY = "The reader at src/lib.py:769 trusts it; see app.py:40."

    def test_line_text(self):
        self.assertIsNone(output_mod.bad_cites_line(_finding()))
        self.assertEqual(
            output_mod.bad_cites_line(_finding(bad_cites=self.BAD,
                                               body=self.BODY)),
            "Check the citation: `src/lib.py:769` (the file has 3 lines) is "
            "past the end of the file, so the line it means is elsewhere.")
        two = output_mod.bad_cites_line(
            _finding(bad_cites=self.BAD + ["src/app.py:40 (the file has 10 lines)"],
                     body=self.BODY))
        self.assertIn(" are past the end", two)

    def test_report_carries_it_after_evidence(self):
        from tests.test_backlog_tracked import _payload
        _payload_obj, md = _payload([_finding(bad_cites=self.BAD,
                                              body=self.BODY)])
        evidence = md.index("Evidence: src/app.py:3")
        check = md.index("Check the citation: `src/lib.py:769`")
        self.assertLess(evidence, check)

    def test_dunder_path_stays_literal(self):
        line = output_mod.bad_cites_line(_finding(
            bad_cites=["radarhound/__init__.py:900 (the file has 3 lines)"],
            body="See radarhound/__init__.py:900."))
        self.assertIn("`radarhound/__init__.py:900`", line)

    def test_path_with_parenthesis_stays_in_the_code_span(self):
        line = output_mod.bad_cites_line(_finding(
            bad_cites=["docs/a (old).md:50 (the file has 3 lines)"],
            why_call="Per docs/a (old).md:50."))
        self.assertIn("`docs/a (old).md:50` (the file has 3 lines)", line)

    def test_github_comment_carries_it(self):
        payload = {"id": "r1", "findings": [_finding(bad_cites=self.BAD,
                                                     body=self.BODY)]}
        body = github_mod.comment_body(payload, "o/r", "a" * 40)
        self.assertIn("**Check the citation: `src/lib.py:769`", body)

    def test_a_cite_only_in_dropped_evidence_is_not_shown(self):
        # #155: the note sent readers of a correct finding to a line that
        # does not exist, after the cite was already gone from Evidence.
        self.assertIsNone(output_mod.bad_cites_line(_finding(
            bad_cites=self.BAD, evidence=["src/app.py:3"],
            evidence_dropped=["src/lib.py:769"])))
        line = output_mod.bad_cites_line(_finding(
            bad_cites=self.BAD + ["src/app.py:90 (the file has 10 lines)"],
            body="It is set at app.py:90.",
            evidence_dropped=["src/lib.py:769"]))
        self.assertEqual(
            line, "Check the citation: `src/app.py:90` (the file has 10 "
                  "lines) is past the end of the file, so the line it means "
                  "is elsewhere.")
        self.assertNotIn("lib.py", line)

    def test_a_range_in_the_body_counts_either_end(self):
        for body in ("See src/lib.py:2-769.", "See lib.py:769-800.",
                     "See src\\lib.py:769."):
            self.assertIn("`src/lib.py:769`", output_mod.bad_cites_line(
                _finding(bad_cites=self.BAD, body=body)), body)

    def test_a_same_named_file_elsewhere_is_not_the_cite(self):
        for body in ("See tests/lib.py:769.", "See lib.py:7690.",
                     "See mylib.py:769."):
            self.assertIsNone(output_mod.bad_cites_line(
                _finding(bad_cites=self.BAD, body=body)), body)

    def test_an_unreadable_line_number_keeps_the_other(self):
        line = output_mod.bad_cites_line(_finding(
            file="src/lib.py", line_start=float("inf"), line_end=769,
            bad_cites=self.BAD))
        self.assertIn("`src/lib.py:769`", line)


if __name__ == "__main__":
    unittest.main()
