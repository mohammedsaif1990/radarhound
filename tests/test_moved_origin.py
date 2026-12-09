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


def _diff(path, removed=(), added=(), new=False):
    head = ["diff --git a/%s b/%s" % (path, path)]
    if new:
        head += ["new file mode 100644", "--- /dev/null"]
    else:
        head += ["--- a/%s" % path]
    head += ["+++ b/%s" % path, "@@ -1,%d +1,%d @@" % (len(removed),
                                                       len(added))]
    return NL.join(head + ["-" + line for line in removed]
                   + ["+" + line for line in added])


class ReviewFixesTest(unittest.TestCase):
    """#200 review: what does not count as moved unchanged."""

    def _run(self, diffs, finding):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path=path, status="M") for path in diffs])
        findings_mod.correct_origins([finding], scope, diffs)
        return finding["origin"]

    def test_re_indented_code_is_not_moved_unchanged(self):
        diffs = {"a.py": _diff("a.py",
                               removed=["    total = compute(value)"],
                               added=["    if cfg:",
                                      "        total = compute(value)"])}
        finding = {"file": "a.py", "line_start": 2, "line_end": 2,
                   "origin": "introduced", "cause": "none"}
        self.assertEqual(self._run(diffs, finding), "introduced")

    def test_a_missing_import_after_a_move_stays_introduced(self):
        finding = _finding(1, 3, cause="none")
        finding["title"] = "json is not imported in small.py"
        findings_mod.correct_origins([finding], _scope(), _diffs())
        self.assertEqual(finding["origin"], "introduced")

    def test_a_new_short_line_among_moved_ones_is_new(self):
        extra = ["    return None"]
        finding = _finding(1, 4)
        findings_mod.correct_origins([finding], _scope(), _diffs(extra))
        self.assertEqual(finding["origin"], "introduced")

    def test_a_prefixed_or_absolute_cause_on_a_written_line(self):
        extra = ["CACHE_SIZE_LIMIT = compute_limit()"]
        for cause in ("./small.py:4", "b/small.py:4", "/work/snap/small.py:4"):
            finding = _finding(1, 3, cause=cause)
            findings_mod.correct_origins([finding], _scope(), _diffs(extra))
            self.assertEqual(finding["origin"], "introduced", cause)

    def test_a_cause_range_is_checked_on_every_line(self):
        extra = ["CACHE_SIZE_LIMIT = compute_limit()"]
        finding = _finding(1, 3, cause="small.py:2-4")
        findings_mod.correct_origins([finding], _scope(), _diffs(extra))
        self.assertEqual(finding["origin"], "introduced")

    def test_a_common_line_written_more_than_removed_is_new(self):
        line = 'raise ValueError("invalid input")'
        diffs = {"old.py": _diff("old.py", removed=["    " + line]),
                 "new.py": _diff("new.py", added=["def a():", "    " + line,
                                                  "def b():", "    " + line],
                                 new=True)}
        finding = {"file": "new.py", "line_start": 4, "line_end": 4,
                   "origin": "introduced"}
        self.assertEqual(self._run(diffs, finding), "introduced")


class SecondReviewTest(unittest.TestCase):
    """#200 second review: cause ranges, common cause lines, paths and
    lines that look like headers."""

    def test_a_reversed_or_huge_cause_range_keeps_it_introduced(self):
        extra = ["CACHE_SIZE_LIMIT = compute_limit()"]
        for cause in ("small.py:4-2", "small.py:1-9999999999"):
            finding = _finding(1, 3, cause=cause)
            findings_mod.correct_origins([finding], _scope(), _diffs(extra))
            self.assertEqual(finding["origin"], "introduced", cause)

    def test_a_common_cause_line_written_again_is_written(self):
        line = "    return result"
        diffs = _diffs([line, line])
        diffs["other.py"] = _diff("other.py", removed=[line])
        scope = SimpleNamespace(files=list(_scope().files) + [
            SimpleNamespace(path="other.py", status="M")])
        finding = _finding(1, 3, cause="small.py:4")
        findings_mod.correct_origins([finding], scope, diffs)
        self.assertEqual(finding["origin"], "introduced")

    def test_the_exact_key_wins_over_a_prefixed_one(self):
        texts = {"b/util.py": "", "util.py": ""}
        self.assertEqual(findings_mod._texts_key("util.py", texts),
                         "util.py")
        self.assertEqual(findings_mod._texts_key("b/util.py", texts),
                         "b/util.py")
        self.assertEqual(findings_mod._texts_key("./util.py", texts),
                         "util.py")

    def test_an_absolute_path_takes_the_longest_tail(self):
        for texts in ({"a.py": "", "pkg/a.py": ""},
                      {"pkg/a.py": "", "a.py": ""}):
            self.assertEqual(
                findings_mod._texts_key("/snap/pkg/a.py", texts), "pkg/a.py")
            self.assertEqual(
                findings_mod._texts_key("/snap/other/a.py", texts), "a.py")
        self.assertIsNone(findings_mod._texts_key(
            "/snap/b.py", {"a.py": "", "pkg/a.py": ""}))

    def test_the_range_bound_is_1000_lines(self):
        for cause, origin in (("small.py:1-1001", "pre-existing"),
                              ("small.py:1-1002", "introduced")):
            finding = _finding(1, 3, cause=cause)
            findings_mod.correct_origins([finding], _scope(), _diffs())
            self.assertEqual(finding["origin"], origin, cause)

    def test_a_nested_cause_path_is_not_a_root_file(self):
        self.assertIsNone(findings_mod._texts_key(
            "x/pkg/small.py", {"small.py": ""}))
        self.assertEqual(findings_mod._texts_key(
            "/work/snap/small.py", {"small.py": ""}), "small.py")

    def test_lines_that_look_like_headers_are_counted(self):
        text = _diff("q.sql", removed=["-- fallback", "select 1;"],
                     added=["++ x"])
        runs, removed, added = findings_mod._removed_runs({"q.sql": text})
        self.assertEqual(runs, [["-- fallback", "select 1;"]])
        self.assertEqual(added["++ x"], 1)


if __name__ == "__main__":
    unittest.main()
