"""#175: a finding on code moved unchanged from another file of the change
is filed as pre-existing, not introduced."""

import unittest
from types import SimpleNamespace

from radarhound import findings as findings_mod

NL = chr(10)

MOVED = ["def load_config(path):",
         "    with open(path) as handle:",
         "        return json.loads(handle.read())"]


def _diffs(new_extra=()):
    old = NL.join([
        "diff --git a/big.py b/big.py", "--- a/big.py", "+++ b/big.py",
        "@@ -1,4 +1,1 @@", " import json"] + ["-" + line for line in MOVED])
    new_lines = list(MOVED) + list(new_extra)
    new = NL.join([
        "diff --git a/small.py b/small.py", "new file mode 100644",
        "--- /dev/null", "+++ b/small.py",
        "@@ -0,0 +1,%d @@" % len(new_lines)]
        + ["+" + line for line in new_lines])
    return {"big.py": old, "small.py": new}


def _scope():
    return SimpleNamespace(files=[
        SimpleNamespace(path="big.py", status="M"),
        SimpleNamespace(path="small.py", status="A"),
    ])


def _finding(start, end, cause=None, origin="introduced"):
    finding = {"file": "small.py", "line_start": start, "line_end": end,
               "origin": origin}
    if cause:
        finding["cause"] = cause
    return finding


class MovedOriginTest(unittest.TestCase):
    def test_a_finding_on_moved_lines_is_pre_existing(self):
        finding = _finding(1, 3)
        count = findings_mod.correct_origins([finding], _scope(), _diffs())
        self.assertEqual(count, 1)
        self.assertEqual(finding["origin"], "pre-existing")
        self.assertEqual(finding["origin_was"], "introduced")
        self.assertIn("moved unchanged", finding["origin_corrected"])

    def test_a_cause_on_a_written_line_keeps_it_introduced(self):
        extra = ["CACHE_SIZE_LIMIT = compute_limit()"]
        finding = _finding(1, 3, cause="small.py:4")
        findings_mod.correct_origins([finding], _scope(), _diffs(extra))
        self.assertEqual(finding["origin"], "introduced")

    def test_a_cause_on_a_moved_line_still_moves_it(self):
        finding = _finding(1, 3, cause="small.py:2")
        findings_mod.correct_origins([finding], _scope(), _diffs())
        self.assertEqual(finding["origin"], "pre-existing")

    def test_a_new_line_in_the_cite_keeps_it_introduced(self):
        extra = ["CACHE_SIZE_LIMIT = compute_limit()"]
        finding = _finding(2, 4)
        findings_mod.correct_origins([finding], _scope(), _diffs(extra))
        self.assertEqual(finding["origin"], "introduced")

    def test_nothing_removed_means_nothing_moved(self):
        diffs = _diffs()
        diffs["big.py"] = ""
        finding = _finding(1, 3)
        findings_mod.correct_origins([finding], _scope(), diffs)
        self.assertEqual(finding["origin"], "introduced")


if __name__ == "__main__":
    unittest.main()
