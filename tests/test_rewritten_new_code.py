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


if __name__ == "__main__":
    unittest.main()
