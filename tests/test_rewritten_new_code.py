"""#215: a finding on code the branch wrote into a rewritten line is not
filed as pre-existing."""

import unittest
from types import SimpleNamespace

from radarhound import findings as findings_mod

NL = chr(10)

DIFF = NL.join([
    "diff --git a/m.py b/m.py", "--- a/m.py", "+++ b/m.py",
    "@@ -10,1 +10,1 @@",
    "-    size = value",
    "+    size = clamp(value, 0, limit)"])


def _scope():
    return SimpleNamespace(files=[SimpleNamespace(path="m.py", status="M")])


def _finding(body):
    return {"file": "m.py", "line_start": 10, "line_end": 10,
            "origin": "pre-existing", "body": body}


class RewrittenNewCodeTest(unittest.TestCase):
    def test_quoted_new_code_in_a_rewritten_line_is_introduced(self):
        finding = _finding("`clamp(value, 0, limit)` hides an overflow")
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF})
        self.assertEqual(finding["origin"], "introduced")

    def test_quoted_old_code_keeps_it_pre_existing(self):
        finding = _finding("`size = value` was already wrong")
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_no_quote_keeps_the_rewrite_rule(self):
        finding = _finding("the size can overflow")
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_a_quote_also_in_a_removed_line_keeps_it(self):
        finding = _finding("`value` is never checked")
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_a_base_cause_still_keeps_quoted_new_code_pre_existing(self):
        finding = _finding("`clamp(value, 0, limit)` hides an overflow")
        finding["base_cause"] = "m.py:10"
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF},
                                     base_lines=lambda path: 40)
        self.assertEqual(finding["origin"], "pre-existing")
        self.assertEqual(finding["origin_base"], "m.py:10")

    def test_a_base_cause_past_the_old_file_does_not(self):
        finding = _finding("`clamp(value, 0, limit)` hides an overflow")
        finding["base_cause"] = "m.py:90"
        findings_mod.correct_origins([finding], _scope(), {"m.py": DIFF},
                                     base_lines=lambda path: 40)
        self.assertEqual(finding["origin"], "introduced")

    def test_a_short_quote_inside_a_removed_longer_name_still_counts(self):
        other = NL.join([
            "diff --git a/o.py b/o.py", "--- a/o.py", "+++ b/o.py",
            "@@ -3,1 +3,0 @@", "-    resize(img)"])
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="m.py", status="M"),
            SimpleNamespace(path="o.py", status="M")])
        diff = DIFF.replace("-    size = value", "-    n = value")
        finding = _finding("`size` is unchecked")
        findings_mod.correct_origins([finding], scope,
                                     {"m.py": diff, "o.py": other})
        self.assertEqual(finding["origin"], "introduced")

    def test_a_quote_over_two_new_indented_lines_is_introduced(self):
        diff = NL.join([
            "diff --git a/m.py b/m.py", "--- a/m.py", "+++ b/m.py",
            "@@ -10,2 +10,2 @@",
            "-    size = clamp(value,", "-        0)",
            "+    size = clamp(value,", "+        0, limit)"])
        finding = {"file": "m.py", "line_start": 10, "line_end": 11,
                   "origin": "pre-existing",
                   "body": "`clamp(value, 0, limit)` hides an overflow"}
        findings_mod.correct_origins([finding], _scope(), {"m.py": diff})
        self.assertEqual(finding["origin"], "introduced")

    def test_a_removed_line_starting_with_dashes_is_old_code(self):
        diff = NL.join([
            "diff --git a/q.sql b/q.sql", "--- a/q.sql", "+++ b/q.sql",
            "@@ -5,1 +5,1 @@",
            "--- retry the insert", "+retry the insert twice"])
        scope = SimpleNamespace(files=[SimpleNamespace(path="q.sql",
                                                       status="M")])
        finding = {"file": "q.sql", "line_start": 5, "line_end": 5,
                   "origin": "pre-existing",
                   "body": "`retry the insert` is not atomic"}
        findings_mod.correct_origins([finding], scope, {"q.sql": diff})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_code_moved_from_another_file_keeps_it(self):
        other = NL.join([
            "diff --git a/o.py b/o.py", "--- a/o.py", "+++ b/o.py",
            "@@ -3,1 +3,0 @@", "-    clamp(value, 0, limit)"])
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="m.py", status="M"),
            SimpleNamespace(path="o.py", status="M")])
        finding = _finding("`clamp(value, 0, limit)` hides an overflow")
        findings_mod.correct_origins([finding], scope,
                                     {"m.py": DIFF, "o.py": other})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_a_reformat_keeps_it(self):
        diff = DIFF.replace("-    size = value",
                            "-    size = clamp(value,0,limit)")
        finding = _finding("`clamp(value, 0, limit)` hides an overflow")
        findings_mod.correct_origins([finding], _scope(), {"m.py": diff})
        self.assertEqual(finding["origin"], "pre-existing")

    def test_a_quote_over_two_old_lines_keeps_it(self):
        diff = NL.join([
            "diff --git a/m.py b/m.py", "--- a/m.py", "+++ b/m.py",
            "@@ -10,2 +10,2 @@",
            "-    size = clamp(value,", "-        0)",
            "+    size = clamp(value,", "+        0, limit)"])
        finding = {"file": "m.py", "line_start": 10, "line_end": 11,
                   "origin": "pre-existing",
                   "body": "`clamp(value, 0` hides an overflow"}
        findings_mod.correct_origins([finding], _scope(), {"m.py": diff})
        self.assertEqual(finding["origin"], "pre-existing")


if __name__ == "__main__":
    unittest.main()
