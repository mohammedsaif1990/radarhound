"""#325: a line cite in words ("lines 574-576", "line 9 of lib.py") is
checked against the file, and mapped back from the diff, like path:line."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import findings as findings_mod
from radarhound import output as output_mod

NL = chr(10)
OWN = "src/app.py"
LIB = "src/lib.py"
SIZES = {OWN: 71, LIB: 60, "src/big.py": 600}


def _at(path, *lines):
    return "%s:%s" % (path, "-".join(str(line) for line in lines))


def _bad(path, line):
    return "%s (the file has %d lines)" % (_at(path, line), SIZES[path])


def _new_file_diff(path, count):
    return NL.join(["diff --git a/%s b/%s" % (path, path),
                    "new file mode 100644", "--- /dev/null", "+++ b/" + path,
                    "@@ -0,0 +1,%d @@" % count]
                   + ["+line %d" % n for n in range(1, count + 1)])


class ProseCiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-325-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        (self.tmp / "src").mkdir()
        for path, count in SIZES.items():
            (self.tmp / path).write_text(
                "".join("line %d%s" % (n, NL) for n in range(1, count + 1)),
                encoding="utf-8")
        # A file with no suffix and a second app.py, both long enough.
        (self.tmp / "src" / "b").mkdir()
        for path in ("Dockerfile", "run", "justfile", "src/b/app.py"):
            (self.tmp / path).write_text("x" + NL * 600, encoding="utf-8")

    def flag(self, body, **extra):
        finding = {"severity": "Minor", "file": OWN, "line_start": 47,
                   "line_end": 50, "title": "T", "body": body,
                   "evidence": [_at(OWN, 47)]}
        finding.update(extra)
        findings_mod.flag_bad_citations([finding], self.tmp)
        return finding

    def test_a_range_in_words_past_the_end_is_marked(self):
        for body in ("Lines 574-576 drop the value.",
                     "It is dropped at lines 574 to 576."):
            finding = self.flag(body)
            self.assertEqual(finding.get("bad_cites"),
                             [_bad(OWN, 574), _bad(OWN, 576)], body)
            self.assertIn("Check the citation: `%s`" % _at(OWN, 574),
                          output_mod.bad_cites_line(finding) or "")

    def test_the_file_before_or_after_the_line_is_the_one_checked(self):
        for body in ("See line 87 of src/lib.py.", "See line 87 in `lib.py`.",
                     "See lib.py, line 87.", "`src/lib.py` at lines 5-87."):
            finding = self.flag(body)
            self.assertEqual(finding.get("bad_cites"),
                             [_bad(LIB, 87)], body)
            self.assertIn("`%s`" % _at(LIB, 87),
                          output_mod.bad_cites_line(finding) or "", body)

    def test_the_reason_and_the_evidence_are_read(self):
        finding = self.flag("Fine.", why_call="Line 90 is the cause.",
                            evidence=["lib.py line 61", _at(OWN, 47)])
        self.assertEqual(finding.get("bad_cites"),
                         [_bad(LIB, 61), _bad(OWN, 90)])
        self.assertEqual(finding["evidence"], [_at(OWN, 47)])

    def test_evidence_of_another_file_explains_only_lines_near_it(self):
        own = _at(OWN, 47)
        finding = self.flag("Line 90 drops it.",
                            evidence=[_at("src/big.py", 12), own])
        self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)])
        for item in (_at("src/big.py", 80, 85), "big.py reads it."):
            finding = self.flag("Line 90 drops it.", evidence=[item, own])
            self.assertNotIn("bad_cites", finding, item)

    def test_a_number_that_counts_something_is_no_line(self):
        for body in ("On lines 12-15, 500 rows are lost.",
                     "Lines 12 and 15, 500 bytes each, are lost.",
                     "Lines 12-15 and 500 rows are lost."):
            self.assertNotIn("bad_cites", self.flag(body), body)

    def test_a_line_another_named_file_may_have_is_left_alone(self):
        for body in ("`big.py` drops it at lines 574-576.",
                     "big.py reads it. Line 574 is too late.",
                     "`big.load` does the same at lines 574-576.",
                     "argparse.py raises it on line 574.",
                     "The change removed old line 90.",
                     "It is line 90 of the diff.",
                     "It fails at line 90 of the CSV.",
                     "See line 90 in the original file.",
                     "`x.test.py` fails at line 90.",
                     "See src/b/app.py. Line 90 drops it.",
                     "Dockerfile copies it. Line 90 is too late.",
                     "It fails at line 90 of data.csv.",
                     "`run` starts it. Line 90 is too late.",
                     "Lines 47-50 are fine; it prints 574 lines."):
            finding = self.flag(body)
            self.assertNotIn("bad_cites", finding, body)

    def test_code_names_do_not_hide_a_cite(self):
        for body in ("`self.total` at line 90 is stale.",
                     "It is set on line 90 in obj.method.",
                     "`self.log` at line 90 is stale.",
                     "Then we run it. Line 90 drops it.",
                     "`resp.py()` is read. Line 90 drops it.",
                     "See line 90 of the file."):
            finding = self.flag(body)
            self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)], body)
            self.assertIn("`%s`" % _at(OWN, 90),
                          output_mod.bad_cites_line(finding) or "", body)

    def test_the_warning_is_not_shown_for_a_cite_of_another_file(self):
        finding = self.flag("See line 90 of web/app.js.",
                            evidence=[_at(OWN, 90)])
        self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)])
        self.assertIsNone(output_mod.bad_cites_line(finding))

    def test_every_line_of_a_list_is_checked(self):
        finding = self.flag("Lines 47, 90 and 95-99 drop it.")
        self.assertEqual(finding.get("bad_cites"),
                         [_bad(OWN, n) for n in (90, 95, 99)])
        self.assertIn("`%s`" % _at(OWN, 90),
                      output_mod.bad_cites_line(finding) or "")

    def test_evidence_is_kept_when_its_own_cite_is_good(self):
        items = ["big.py reads it. Line 574 is too late.",
                 _at(OWN, 47) + " drops what line 100 set"]
        finding = self.flag("Fine.", evidence=list(items))
        self.assertEqual(finding["evidence"], items)
        self.assertNotIn("evidence_dropped", finding)
        # Nothing names another file here: the cite in words is marked.
        finding = self.flag("Fine.", evidence=items[1:])
        self.assertEqual(finding["evidence"], items[1:])
        self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 100)])

    def relocate(self, finding):
        paths = ["src/big.py", OWN]
        diffs = {path: _new_file_diff(path, SIZES[path])
                 for path in paths}
        # Line 1 of src/app.py is position 611 of the chunk's diff text.
        return findings_mod.relocate_diff_positions(
            [finding], {1: paths}, diffs, self.tmp)

    def test_a_diff_position_in_words_is_mapped_to_the_file_line(self):
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [_at(OWN, 47)], "trigger": "Run line 657.",
                   "body": "Lines 657-660 drop it; see line 619 of app.py."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual(finding["body"],
                         "Lines 47-50 drop it; see line 9 of app.py.")
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (47, 50))
        self.assertEqual(finding["trigger"], "Run line 657.")
        self.assertIn(_at(OWN, 657) + " -> 47 (the cite in words)",
                      finding["cites_relocated"])
        self.assertEqual(
            findings_mod.flag_bad_citations([finding], self.tmp), 0)

    def relocate_beside_a_long_file(self, body, *evidence):
        # A file that does have the line: a bare cite could be its line.
        (self.tmp / "src" / "long.py").write_text("x" + NL * 700,
                                                  encoding="utf-8")
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": list(evidence), "body": body}
        self.relocate(finding)
        return finding["body"]

    def test_a_bare_line_the_finding_also_cites_by_path_is_mapped(self):
        # #527: the finding cites src/app.py:657 itself.
        body = ("The check (line %d) is the only one; `src/long.py:131` "
                "reads the text.")
        self.assertEqual(
            self.relocate_beside_a_long_file(body % 657, _at(OWN, 657)),
            body % 47)

    def test_a_bare_line_another_file_is_cited_near_stays(self):
        body = "`src/long.py:650` sets it and line 657 reads it."
        self.assertEqual(
            self.relocate_beside_a_long_file(body, _at(OWN, 657)), body)

    def test_a_bare_line_the_finding_does_not_cite_by_path_stays(self):
        body = "`src/long.py` holds the other half, and line 657 reads it."
        self.assertEqual(
            self.relocate_beside_a_long_file(body, _at(OWN, 660)), body)

    def test_a_file_named_without_a_line_keeps_the_bare_line(self):
        body = "`src/long.py` holds the other half, and line 657 reads it."
        self.assertEqual(
            self.relocate_beside_a_long_file(body, _at(OWN, 657)), body)

    def test_only_a_cite_near_the_line_keeps_it(self):
        # NEAR_LINES is the window, both ends in.
        for cited, mapped in ((657 - findings_mod.NEAR_LINES, False),
                              (656 - findings_mod.NEAR_LINES, True),
                              (657 + findings_mod.NEAR_LINES, False),
                              (658 + findings_mod.NEAR_LINES, True)):
            body = "`src/long.py:%d` sets it and line %d reads it."
            self.assertEqual(
                self.relocate_beside_a_long_file(body % (cited, 657),
                                                 _at(OWN, 657)),
                body % (cited, 47 if mapped else 657), cited)

    def test_a_list_only_partly_past_the_end_keeps_its_words(self):
        body = "`src/long.py:131` reads lines 47 and 657."
        self.assertEqual(
            self.relocate_beside_a_long_file(body, _at(OWN, 657)), body)

    def test_a_cite_of_the_trigger_alone_proves_nothing(self):
        (self.tmp / "src" / "long.py").write_text("x" + NL * 700,
                                                  encoding="utf-8")
        body = "The check (line 657) is read by `src/long.py:131`."
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [], "body": body,
                   "trigger": "Run %s." % _at(OWN, 657)}
        self.relocate(finding)
        self.assertEqual(finding["body"], body)

    def test_a_line_not_cited_by_path_stays_beside_a_far_cite(self):
        body = "The check (line 657) is read by `src/long.py:131`."
        self.assertEqual(
            self.relocate_beside_a_long_file(body, _at(OWN, 660)), body)

    def test_a_cite_in_evidence_counts_beside_a_trigger(self):
        (self.tmp / "src" / "long.py").write_text("x" + NL * 700,
                                                  encoding="utf-8")
        body = "The check (line %d) is read by `src/long.py:131`."
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [_at(OWN, 657)], "body": body % 657,
                   "trigger": "Run it."}
        self.relocate(finding)
        self.assertEqual(finding["body"], body % 47)

    def test_a_near_cite_in_any_text_keeps_the_bare_line(self):
        (self.tmp / "src" / "long.py").write_text("x" + NL * 700,
                                                  encoding="utf-8")
        body = "The check reads line 657."
        for extra in ({"why_call": "`src/long.py:650` sets it."},
                      {"evidence": ["src/long.py:650", _at(OWN, 657)]}):
            finding = {"chunk": 1, "file": OWN, "line_start": 47,
                       "line_end": 50, "evidence": [_at(OWN, 657)],
                       "body": body}
            finding.update(extra)
            self.relocate(finding)
            self.assertEqual(finding["body"], body, extra)

    def test_one_unmapped_cite_in_words_holds_back_nothing(self):
        finding = {"chunk": 1, "file": OWN, "line_start": 657,
                   "line_end": 660, "evidence": [_at(OWN, 657, 660)],
                   "body": "See line 619 and line 9999."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (47, 50))
        self.assertEqual(finding["evidence"], [_at(OWN, 47, 50)])
        self.assertEqual(finding["body"], "See line 9 and line 9999.")

    def test_a_list_in_words_is_mapped_whole(self):
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [], "body": "Lines 657, 660 and 662-663 drop."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual(finding["body"], "Lines 47, 50 and 52-53 drop.")

    def test_a_cite_in_words_moves_no_other_cite(self):
        finding = {"chunk": 1, "file": OWN, "line_start": 657,
                   "line_end": 9999, "evidence": [],
                   "body": "See line 657. It is not " + _at(OWN, 657) + "."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (657, 9999))
        self.assertEqual(finding["body"],
                         "See line 47. It is not " + _at(OWN, 657) + ".")
        self.assertEqual(finding["cites_relocated"],
                         [_at(OWN, 657) + " -> 47 (the cite in words)"])

    def test_one_line_never_gets_two_new_numbers(self):
        # Position 75 of the chunk is line 5 of src/app.py, and position
        # 75 of the file's own diff is line 69; line 14 is in the latter.
        chunk = ["src/lib.py", OWN]
        diffs = {path: _new_file_diff(path, SIZES[path]) for path in chunk}
        finding = {"chunk": 1, "file": OWN, "line_start": 75, "line_end": 78,
                   "evidence": [], "body": "Lines 14 and 75 drop it."}
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: chunk}, diffs, self.tmp), 1)
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (5, 8))
        self.assertEqual(finding["body"], "Lines 14 and 75 drop it.")

    def test_a_range_that_would_run_backwards_changes_nothing(self):
        # The second hunk is the earlier part of the file.
        lines = _new_file_diff(OWN, 20).split(NL)
        diff = NL.join(lines[:4] + ["@@ -0,0 +40,20 @@"] + lines[5:]
                       + ["@@ -0,0 +1,20 @@"] + lines[5:])
        big = _new_file_diff("src/big.py", 600)
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [], "body": "Lines 615-640 drop it."}
        before = dict(finding)
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: ["src/big.py", OWN]},
            {"src/big.py": big, OWN: diff}, self.tmp), 0)
        self.assertEqual(finding, before)

    def test_a_list_ends_only_at_a_number_that_counts_something(self):
        for body in ("Lines 47, 90 drop it.",
                     "Lines 12, 90 of the file are wrong.",
                     "Lines 47 and 90 always drop it.",
                     "Lines 12 and 90 miss the check."):
            self.assertEqual(self.flag(body).get("bad_cites"),
                             [_bad(OWN, 90)], body)
        for body in ("Lines 12-15 and 500-600 rows are lost.",
                     "Lines 12, 500 rows are lost.",
                     "Lines 12 and 500 bytes each are lost."):
            self.assertNotIn("bad_cites", self.flag(body), body)

    def test_a_list_cut_by_a_count_is_relocated_whole(self):
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [], "body": "Lines 656, 657 drop it."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual(finding["body"], "Lines 46, 47 drop it.")
        finding = {"chunk": 1, "file": OWN, "line_start": 47, "line_end": 50,
                   "evidence": [], "body": "Lines 656 and 657 always fail."}
        self.assertEqual(self.relocate(finding), 1)
        self.assertEqual(finding["body"], "Lines 46 and 47 always fail.")

    def test_stray_cite_groups_agree_with_each_other(self):
        chunk = ["src/lib.py", OWN]
        diffs = {path: _new_file_diff(path, SIZES[path]) for path in chunk}
        finding = {"chunk": 1, "file": OWN, "line_start": 80, "line_end": 82,
                   "evidence": [],
                   "body": "Line 75 is stale. Lines 14 and 75 drop it."}
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: chunk}, diffs, self.tmp), 1)
        # Line 75 moves once, with the first group; the second group would
        # have moved it again, so it stays as written.
        self.assertEqual(finding["body"],
                         "Line 5 is stale. Lines 14 and 75 drop it.")

    def test_code_names_and_products_are_no_files(self):
        for body in ("`console.log` at line 90 prints stale state.",
                     "`response.json` at line 90 is stale.",
                     "Unlike Node.js, this reads it twice. Line 90 drops it.",
                     "Vue.js renders it. Line 90 is too late."):
            self.assertEqual(self.flag(body).get("bad_cites"),
                             [_bad(OWN, 90)], body)
        for body in ("It fails at line 90 of data.json.",
                     "It fails at line 90 of notes.log."):
            self.assertNotIn("bad_cites", self.flag(body), body)
        finding = self.flag("See line 90 of data.json.",
                            evidence=[_at(OWN, 90)])
        self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)])
        self.assertIsNone(output_mod.bad_cites_line(finding))

    def test_a_bare_file_name_and_a_path_name_a_file(self):
        for body in ("justfile calls it. Line 90 is too late.",
                     "./run starts it. Line 90 is too late."):
            self.assertNotIn("bad_cites", self.flag(body), body)
        self.assertEqual(self.flag("Then we run it. Line 90 drops it.")
                         .get("bad_cites"), [_bad(OWN, 90)])

    def test_an_evidence_cite_speaks_for_its_own_lines_only(self):
        item = _at("src/big.py", 12) + " reads it; line 90 is stale"
        finding = self.flag("Fine.", evidence=[item])
        self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)])


if __name__ == "__main__":
    unittest.main()
