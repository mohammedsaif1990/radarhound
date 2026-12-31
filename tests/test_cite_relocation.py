"""#114: a cite that is a position in the hunter's diff is mapped back to
the line of the file it shows."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import findings as findings_mod
from radarhound import output as output_mod

NL = chr(10)


def _new_file_diff(path, lines):
    head = ["diff --git a/%s b/%s" % (path, path), "new file mode 100644",
            "index 0000000..1111111", "--- /dev/null", "+++ b/%s" % path,
            "@@ -0,0 +1,%d @@" % len(lines)]
    return NL.join(head + ["+" + line for line in lines])


def _change_diff(path, start, old, new):
    head = ["diff --git a/%s b/%s" % (path, path), "index 1..2 100644",
            "--- a/%s" % path, "+++ b/%s" % path,
            "@@ -%d,%d +%d,%d @@" % (start, len(old) + 1, start,
                                     len(new) + 1), " keep"]
    return NL.join(head + ["-" + line for line in old]
                   + ["+" + line for line in new])


class RelocateTest(unittest.TestCase):
    def setUp(self):
        self.snap = Path(tempfile.mkdtemp(prefix="rh-test-114-"))
        self.addCleanup(shutil.rmtree, str(self.snap), True)
        self.a_lines = ["a%d = %d" % (i, i) for i in range(1, 201)]
        self.b_lines = ["b%d = %d" % (i, i) for i in range(1, 68)]
        (self.snap / "a.py").write_text(NL.join(self.a_lines) + NL,
                                        encoding="utf-8")
        (self.snap / "b.py").write_text(NL.join(self.b_lines) + NL,
                                        encoding="utf-8")
        self.diffs = {"a.py": _new_file_diff("a.py", self.a_lines),
                      "b.py": _new_file_diff("b.py", self.b_lines)}
        chunk = NL.join([self.diffs["a.py"], self.diffs["b.py"]]).split(NL)
        # The position of b.py line 50 in the chunk's diff text.
        self.pos = chunk.index("+b50 = 50") + 1

    def test_a_diff_position_is_mapped_to_the_file_line(self):
        finding = {"chunk": 1, "file": "b.py", "line_start": self.pos,
                   "line_end": self.pos + 4,
                   "evidence": ["b.py:%d-%d" % (self.pos, self.pos + 4),
                                "a.py:3"],
                   "body": "see b.py:%d" % (self.pos + 12)}
        changed = findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py", "b.py"]}, self.diffs, self.snap)
        self.assertEqual(changed, 1)
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (50, 54))
        self.assertEqual(finding["evidence"], ["b.py:50-54", "a.py:3"])
        self.assertEqual(finding["body"], "see b.py:62")
        self.assertIn("b.py:%d -> 50" % self.pos, finding["cites_relocated"])
        # Nothing is past the end any more, so no UNSURE (#105).
        self.assertEqual(findings_mod.flag_bad_citations([finding],
                                                         self.snap), 0)
        self.assertNotEqual(finding.get("verdict"), "UNSURE")

    def test_a_changed_file_maps_through_its_hunk(self):
        diffs = {"a.py": _change_diff("a.py", 120, ["a121 = 0"],
                                      ["a121 = 121"])}
        finding = {"chunk": 1, "file": "a.py", "line_start": 300}
        position = diffs["a.py"].split(NL).index("+a121 = 121") + 1
        finding["line_start"] = position + 200
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py"]}, diffs, self.snap), 0)
        finding["line_start"] = position
        # Inside the file: not a past-end cite, so left alone.
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py"]}, diffs, self.snap), 0)

    def test_a_cite_that_maps_to_another_file_is_left_alone(self):
        chunk = NL.join([self.diffs["a.py"], self.diffs["b.py"]]).split(NL)
        pos_in_a = chunk.index("+a150 = 150") + 1
        finding = {"chunk": 1, "file": "b.py", "line_start": pos_in_a}
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py", "b.py"]}, self.diffs, self.snap), 0)
        self.assertEqual(finding["line_start"], pos_in_a)
        self.assertNotIn("cites_relocated", finding)

    def _other_file(self):
        """A finding on a.py whose text cites lib/c.py by its name alone,
        with the line's position in the diff."""
        lines = ["c%d = %d" % (i, i) for i in range(1, 41)]
        (self.snap / "lib").mkdir()
        (self.snap / "lib" / "c.py").write_text(NL.join(lines) + NL,
                                                encoding="utf-8")
        self.diffs["lib/c.py"] = _new_file_diff("lib/c.py", lines)
        chunk = NL.join([self.diffs["a.py"],
                         self.diffs["lib/c.py"]]).split(NL)
        pos = chunk.index("+c20 = 20") + 1
        return pos, {"chunk": 1, "file": "a.py", "line_start": 3,
                     "evidence": ["lib/c.py:%d" % pos],
                     "body": "The caller (c.py:%d-%d) drops it."
                             % (pos, pos + 2)}

    def test_a_bare_name_of_another_file_is_mapped_too(self):
        pos, finding = self._other_file()
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py", "lib/c.py"]}, self.diffs, self.snap), 1)
        self.assertEqual(finding["evidence"], ["lib/c.py:20"])
        self.assertEqual(finding["body"],
                         "The caller (c.py:20-22) drops it.")
        self.assertEqual(finding["line_start"], 3)
        self.assertEqual(findings_mod.flag_bad_citations([finding],
                                                         self.snap), 0)

    def test_a_bare_name_two_files_share_is_left_alone(self):
        pos, finding = self._other_file()
        (self.snap / "old").mkdir()
        (self.snap / "old" / "c.py").write_text("c1 = 1" + NL,
                                                encoding="utf-8")
        findings_mod.relocate_diff_positions(
            [finding], {1: ["a.py", "lib/c.py"]}, self.diffs, self.snap)
        self.assertEqual(finding["evidence"], ["lib/c.py:20"])
        self.assertIn("c.py:%d-%d" % (pos, pos + 2), finding["body"])
        # In a finding on one of the two, the name is that file.
        own = {"chunk": 1, "file": "lib/c.py", "line_start": 20,
               "body": "It (c.py:%d) drops it." % pos}
        findings_mod.relocate_diff_positions(
            [own], {1: ["a.py", "lib/c.py"]}, self.diffs, self.snap)
        self.assertEqual(own["body"], "It (c.py:20) drops it.")

    def test_the_file_own_diff_is_tried_when_the_chunk_is_unknown(self):
        position = self.diffs["b.py"].split(NL).index("+b65 = 65") + 1
        self.assertGreater(position, 67)
        finding = {"file": "b.py", "line_start": position}
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {}, self.diffs, self.snap), 1)
        self.assertEqual(finding["line_start"], 65)


class TaskLineTest(unittest.TestCase):
    """#397: an engine reads its task as a file, so a line it knows only
    from the diff is counted from the top of the task."""

    def setUp(self):
        self.snap = Path(tempfile.mkdtemp(prefix="rh-test-397-"))
        self.addCleanup(shutil.rmtree, str(self.snap), True)
        self.diffs = {}
        for name, size in (("a.py", 200), ("t.py", 67)):
            lines = ["%s%d = %d" % (name[0], i, i)
                     for i in range(1, size + 1)]
            (self.snap / name).write_text(NL.join(lines) + NL,
                                          encoding="utf-8")
            self.diffs[name] = _new_file_diff(name, lines)

    def _run(self, files, offset, body):
        """``body`` with each <N> replaced by the line of the task that
        shows line N of t.py; returns the finding and those lines."""
        task = NL.join(["."] * offset + [self.diffs[name]
                                         for name in files]).split(NL)
        lines = {i: task.index("+t%d = %d" % (i, i)) + 1
                 for i in range(1, 68)}
        for number, line in lines.items():
            body = body.replace("<%d>" % number, str(line))
        finding = {"chunk": 1, "file": "a.py", "line_start": 116,
                   "line_end": 118, "evidence": ["a.py:139"],
                   "body": body, "diff_offset": offset}
        findings_mod.relocate_diff_positions(
            [finding], {1: files}, self.diffs, self.snap)
        return finding, lines

    def test_a_line_of_the_task_becomes_the_line_of_the_file(self):
        finding, lines = self._run(
            ["a.py", "t.py"], 209,
            "t.py:<15> and <20> pin this, t.py:<34>-<42> too.")
        # A list of lines is no cite in words.
        self.assertIn("t.py:%d -> 20" % lines[20],
                      finding["cites_relocated"])
        self.assertEqual(finding["body"],
                         "t.py:15 and 20 pin this, t.py:34-42 too.")
        self.assertEqual((finding["line_start"], finding["line_end"],
                          finding["evidence"]), (116, 118, ["a.py:139"]))
        self.assertIn("t.py:%d -> 15" % lines[15],
                      finding["cites_relocated"])
        self.assertEqual(
            findings_mod.flag_bad_citations([finding], self.snap), 0)
        self.assertNotIn("diff_offset", finding)

    def _two_readings(self, body, **more):
        """A finding on n.py, a new file of 300 lines whose lines start
        105 lines down in the chunk: line 359 of a task with 209 lines
        before the diff is line 45 there, position 359 of the diff is
        line 254."""
        lines = ["n%d = %d" % (i, i) for i in range(1, 301)]
        (self.snap / "n.py").write_text(NL.join(lines) + NL,
                                        encoding="utf-8")
        self.diffs["b.py"] = _new_file_diff("b.py", ["b"] * 93)
        self.diffs["n.py"] = _new_file_diff("n.py", lines)
        text = NL.join([self.diffs["b.py"], self.diffs["n.py"]]).split(NL)
        self.assertEqual(text[359 - 209 - 1], "+n45 = 45")
        self.assertEqual(text[359 - 1], "+n254 = 254")
        finding = dict({"chunk": 1, "file": "n.py", "line_start": 359,
                        "body": body, "diff_offset": 209}, **more)
        findings_mod.relocate_diff_positions(
            [finding], {1: ["b.py", "n.py"]}, self.diffs, self.snap)
        return finding

    def test_a_number_with_two_readings_stays(self):
        # Task or diff: nothing says which one was counted.
        finding = self._two_readings("Lines 359-360 say so.")
        self.assertEqual(finding["line_start"], 359)
        self.assertEqual(finding["body"], "Lines 359-360 say so.")
        self.assertNotIn("cites_relocated", finding)

    def test_the_quoted_code_settles_two_readings(self):
        for number in (45, 254):
            with self.subTest(number):
                finding = self._two_readings(
                    "`n%d = %d` is wrong, see lines 359-360."
                    % (number, number))
                self.assertEqual(finding["line_start"], number)
                self.assertIn("lines %d-%d" % (number, number + 1),
                              finding["body"])
                self.assertEqual(finding["cites_relocated"], [
                    "n.py:359 -> %d" % number,
                    "n.py:360 -> %d" % (number + 1)])

    def test_the_cites_of_one_file_move_together(self):
        # <5> is a line that t.py has as well, <40> is past its end.
        finding, lines = self._run(["t.py"], 40, "See t.py:<5>-<40>.")
        self.assertLess(lines[5], 67)
        self.assertGreater(lines[40], 67)
        self.assertEqual(finding["body"], "See t.py:5-40.")
        self.assertEqual(finding["line_start"], 116)
        # A cite inside the file that is no end of that range stays.
        finding, lines = self._run(["t.py"], 40, "t.py:50, t.py:<5>-<40>.")
        self.assertEqual(finding["body"], "t.py:50, t.py:5-40.")

    def test_the_rest_of_a_list_moves_with_a_quoted_line(self):
        # The own line is inside the file and moves because of the quote.
        lines = self.diffs["t.py"].split(NL)
        first = lines.index("+t9 = 9") + 1 + 40
        last = lines.index("+t40 = 40") + 1 + 40
        self.assertLess(first, 67)
        finding = {"chunk": 1, "file": "t.py", "line_start": first,
                   "body": "`t9 = 9`: t.py:%d and %d." % (first, last),
                   "diff_offset": 40}
        findings_mod.relocate_diff_positions(
            [finding], {1: ["t.py"]}, self.diffs, self.snap)
        self.assertEqual(finding["body"], "`t9 = 9`: t.py:9 and 40.")

    def test_a_number_that_is_no_line_stays(self):
        for tail in (" and 900", ", <20> rows", " and 3 more"):
            with self.subTest(tail):
                finding, lines = self._run(
                    ["a.py", "t.py"], 209, "t.py:<15>" + tail)
                self.assertEqual(
                    finding["body"],
                    "t.py:15" + tail.replace("<20>", str(lines[20])))

    def test_a_position_in_the_diff_is_still_mapped(self):
        finding = {"chunk": 1, "file": "t.py", "line_start": 71,
                   "diff_offset": 209}
        findings_mod.relocate_diff_positions(
            [finding], {1: ["t.py"]}, self.diffs, self.snap)
        self.assertEqual(finding["cites_relocated"], ["t.py:71 -> 65"])


class PositionMapTest(unittest.TestCase):
    def test_added_and_context_lines_are_mapped_removed_are_not(self):
        diff = _change_diff("x.py", 10, ["old"], ["new1", "new2"])
        mapping = findings_mod.diff_position_map(diff)
        lines = diff.split(NL)
        self.assertEqual(mapping[lines.index(" keep") + 1], ("x.py", 10))
        self.assertNotIn(lines.index("-old") + 1, mapping)
        self.assertEqual(mapping[lines.index("+new1") + 1], ("x.py", 11))
        self.assertEqual(mapping[lines.index("+new2") + 1], ("x.py", 12))


class ReviewFixesTest(unittest.TestCase):
    """#198 review: whole ranges, hunk-aware parsing, quoted paths."""

    def setUp(self):
        self.snap = Path(tempfile.mkdtemp(prefix="rh-test-198-"))
        self.addCleanup(shutil.rmtree, str(self.snap), True)
        self.lines = ["c%d = %d" % (i, i) for i in range(1, 31)]
        (self.snap / "c.py").write_text(NL.join(self.lines) + NL,
                                        encoding="utf-8")
        self.diff = _new_file_diff("c.py", self.lines)
        self.text = self.diff.split(NL)

    def test_a_range_across_the_end_is_mapped_whole(self):
        start = self.text.index("+c20 = 20") + 1
        end = self.text.index("+c28 = 28") + 1
        self.assertLessEqual(start, 30)
        self.assertGreater(end, 30)
        finding = {"chunk": 1, "file": "c.py", "line_start": start,
                   "line_end": end, "evidence": ["c.py:%d-%d" % (start, end)]}
        findings_mod.relocate_diff_positions(
            [finding], {1: ["c.py"]}, {"c.py": self.diff}, self.snap)
        self.assertEqual((finding["line_start"], finding["line_end"]),
                         (20, 28))
        self.assertEqual(finding["evidence"], ["c.py:20-28"])

    def test_an_added_line_that_looks_like_a_header_is_a_line(self):
        diff = NL.join([
            "diff --git a/d.py b/d.py", "--- a/d.py", "+++ b/d.py",
            "@@ -1,0 +1,3 @@", "+x = 1", "++++ b/other.py", "+y = 2"])
        positions = findings_mod.diff_position_map(diff)
        self.assertEqual(positions[6], ("d.py", 2))
        self.assertEqual(positions[7], ("d.py", 3))

    def test_one_off_does_not_cross_a_hunk_header(self):
        diff = NL.join([
            "diff --git a/c.py b/c.py", "--- a/c.py", "+++ b/c.py",
            "@@ -1,1 +1,1 @@", "-old", "+c1 = 1",
            "@@ -20,1 +20,1 @@", "-old", "+c20 = 20"])
        maps = findings_mod._diff_positions(diff)
        # Position 7 is the second hunk's header: not one off line 1.
        self.assertNotIn(7, maps[1])
        finding = {"chunk": 1, "file": "c.py", "line_start": 7,
                   "line_end": 7, "evidence": ["c.py:7"]}
        (self.snap / "c.py").write_text("x" + NL, encoding="utf-8")
        changed = findings_mod.relocate_diff_positions(
            [finding], {1: ["c.py"]}, {"c.py": diff}, self.snap)
        self.assertEqual(changed, 0)

    def test_a_quoted_non_ascii_path_is_unquoted(self):
        diff = NL.join([
            r'diff --git "a/caf\303\251.py" "b/caf\303\251.py"',
            r'--- "a/caf\303\251.py"', r'+++ "b/caf\303\251.py"',
            "@@ -0,0 +1,1 @@", "+x = 1"])
        positions = findings_mod.diff_position_map(diff)
        self.assertEqual(positions[5], ("caf" + chr(0xE9) + ".py", 1))

    def test_dedupe_keeps_the_mapped_cites(self):
        one = {"file": "c.py", "line_start": 3, "line_end": 3,
               "title": "same defect here", "body": "x", "severity": "major",
               "evidence": ["c.py:3"]}
        two = dict(one, cites_relocated=["c.py:40 -> 3"])
        kept, merged = findings_mod.dedupe([one, two])
        self.assertEqual(merged, 1)
        self.assertEqual(kept[0].get("cites_relocated"), ["c.py:40 -> 3"])

    def test_the_note_is_in_the_posted_comment(self):
        from radarhound import github as github_mod
        finding = {"file": "c.py", "line_start": 3, "line_end": 3,
                   "severity": "major", "title": "t", "body": "b",
                   "cites_relocated": ["c.py:40 -> 3"]}
        block = github_mod.comment_body({"id": "r1", "findings": [finding]})
        self.assertIn("mapped from the diff to the file: c.py:3 "
                      "(was diff position 40)", block)


class NoteTest(unittest.TestCase):
    def test_the_note_names_the_diff_position_as_one(self):
        finding = {"cites_relocated": [
            "src/a.py:1055 -> 46",
            "C:/x.py:9 -> 2 (the cite in words)",
            "as stored"]}
        self.assertEqual(
            output_mod.relocated_cites_line(finding),
            "Cited lines mapped from the diff to the file: "
            "src/a.py:46 (was diff position 1055), "
            "C:/x.py:2 (was diff position 9) (the cite in words), "
            "as stored.")


class InFileOffsetTest(unittest.TestCase):
    """#211: a diff position that still lands inside the file is mapped
    only when the quoted code says so."""

    def setUp(self):
        self.snap = Path(tempfile.mkdtemp(prefix="rh-test-211-"))
        self.addCleanup(shutil.rmtree, str(self.snap), True)
        self.lines = ["b%d = %d" % (i, i) for i in range(1, 68)]
        (self.snap / "b.py").write_text(NL.join(self.lines) + NL,
                                        encoding="utf-8")
        self.diffs = {"b.py": _new_file_diff("b.py", self.lines)}
        self.pos = self.diffs["b.py"].split(NL).index("+b30 = 30") + 1
        self.assertLess(self.pos, 67)

    def _run(self, body):
        finding = {"chunk": 1, "file": "b.py", "line_start": self.pos,
                   "line_end": self.pos, "evidence": ["b.py:%d" % self.pos],
                   "body": body}
        changed = findings_mod.relocate_diff_positions(
            [finding], {1: ["b.py"]}, self.diffs, self.snap)
        return changed, finding

    def test_quoted_code_on_the_mapped_line_moves_the_cite(self):
        changed, finding = self._run("`b30 = 30` drops the value")
        self.assertEqual(changed, 1)
        self.assertEqual(finding["line_start"], 30)
        self.assertEqual(finding["evidence"], ["b.py:30"])
        self.assertIn("b.py:%d -> 30" % self.pos, finding["cites_relocated"])

    def test_quoted_code_on_the_cited_line_keeps_it(self):
        current = "b%d = %d" % (self.pos, self.pos)
        changed, finding = self._run("`%s` drops the value" % current)
        self.assertEqual(changed, 0)
        self.assertEqual(finding["line_start"], self.pos)

    def test_without_quoted_code_nothing_moves(self):
        changed, finding = self._run("the value is dropped")
        self.assertEqual(changed, 0)

    def test_a_quote_found_elsewhere_in_the_file_keeps_it(self):
        lines = list(self.lines)
        lines[59] = "b30 = 30"
        (self.snap / "b.py").write_text(NL.join(lines) + NL,
                                        encoding="utf-8")
        changed, finding = self._run("`b30 = 30` drops the value")
        self.assertEqual(changed, 0)

    def test_a_short_quote_does_not_shift_the_pairing(self):
        changed, finding = self._run(
            "The name `i` is set before `b30 = 30`, so it drops the value")
        self.assertEqual(changed, 1)
        self.assertEqual(finding["line_start"], 30)

    def test_a_quote_inside_a_longer_name_elsewhere_still_moves(self):
        lines = list(self.lines)
        lines[59] = "xb30 = 300"
        (self.snap / "b.py").write_text(NL.join(lines) + NL,
                                        encoding="utf-8")
        changed, finding = self._run("`b30 = 30` drops the value")
        self.assertEqual(changed, 1)
        self.assertEqual(finding["line_start"], 30)

    def test_a_quote_over_two_lines_found_elsewhere_keeps_it(self):
        lines = list(self.lines)
        lines[59], lines[60] = "x = 30", "b31 = 0"
        (self.snap / "b.py").write_text(NL.join(lines) + NL,
                                        encoding="utf-8")
        finding = {"chunk": 1, "file": "b.py", "line_start": self.pos,
                   "line_end": self.pos + 1,
                   "evidence": ["b.py:%d" % self.pos],
                   "body": "`30 b31` drops the value"}
        changed = findings_mod.relocate_diff_positions(
            [finding], {1: ["b.py"]}, self.diffs, self.snap)
        self.assertEqual(changed, 0)

    def test_a_cite_of_another_file_is_left_alone(self):
        (self.snap / "util.py").write_text(
            NL.join("u%d = %d" % (i, i) for i in range(1, 40)) + NL,
            encoding="utf-8")
        finding = {"chunk": 1, "file": "b.py", "line_start": self.pos,
                   "line_end": self.pos,
                   "evidence": ["b.py:%d" % self.pos, "util.py:12"],
                   "body": "`b30 = 30` drops the value"}
        findings_mod.relocate_diff_positions(
            [finding], {1: ["b.py"]}, self.diffs, self.snap)
        self.assertEqual(finding["evidence"], ["b.py:30", "util.py:12"])

    def test_quoted_code_on_neither_line_keeps_it(self):
        changed, finding = self._run("`nowhere_to_be_found()` is wrong")
        self.assertEqual(changed, 0)


if __name__ == "__main__":
    unittest.main()
