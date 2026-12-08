"""#114: a cite that is a position in the hunter's diff is mapped back to
the line of the file it shows."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import findings as findings_mod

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

    def test_the_file_own_diff_is_tried_when_the_chunk_is_unknown(self):
        position = self.diffs["b.py"].split(NL).index("+b65 = 65") + 1
        self.assertGreater(position, 67)
        finding = {"file": "b.py", "line_start": position}
        self.assertEqual(findings_mod.relocate_diff_positions(
            [finding], {}, self.diffs, self.snap), 1)
        self.assertEqual(finding["line_start"], 65)


class PositionMapTest(unittest.TestCase):
    def test_added_and_context_lines_are_mapped_removed_are_not(self):
        diff = _change_diff("x.py", 10, ["old"], ["new1", "new2"])
        mapping = findings_mod.diff_position_map(diff)
        lines = diff.split(NL)
        self.assertEqual(mapping[lines.index(" keep") + 1], ("x.py", 10))
        self.assertNotIn(lines.index("-old") + 1, mapping)
        self.assertEqual(mapping[lines.index("+new1") + 1], ("x.py", 11))
        self.assertEqual(mapping[lines.index("+new2") + 1], ("x.py", 12))


if __name__ == "__main__":
    unittest.main()
