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
        for path in ("Dockerfile", "src/b/app.py"):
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
                     "Lines 47-50 are fine; it prints 574 lines."):
            finding = self.flag(body)
            self.assertNotIn("bad_cites", finding, body)

    def test_code_names_do_not_hide_a_cite(self):
        for body in ("`self.total` at line 90 is stale.",
                     "It is set on line 90 in obj.method.",
                     "`resp.py()` is read. Line 90 drops it.",
                     "See line 90 of the file."):
            finding = self.flag(body)
            self.assertEqual(finding.get("bad_cites"), [_bad(OWN, 90)], body)
            self.assertIn("`%s`" % _at(OWN, 90),
                          output_mod.bad_cites_line(finding) or "", body)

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
        self.assertIn(_at(OWN, 657) + " -> 47", finding["cites_relocated"])
        self.assertEqual(
            findings_mod.flag_bad_citations([finding], self.tmp), 0)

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


if __name__ == "__main__":
    unittest.main()
