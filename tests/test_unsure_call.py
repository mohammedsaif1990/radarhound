"""#163: an UNSURE finding is not a "fix now" and its origin is a question."""

import unittest

from radarhound import output as output_mod


def _finding(**extra):
    base = {"call": "fix now", "cost": "quick", "origin": "introduced",
            "cause": "a.py:3", "stakes": "none", "likelihood": "occasional",
            "visible": False, "verdict": "CONFIRMED"}
    base.update(extra)
    return base


class UnsureCallTest(unittest.TestCase):
    def test_a_confirmed_finding_is_unchanged(self):
        self.assertEqual(
            output_mod._call_line(_finding()),
            "Call: fix now · quick · introduced (cause a.py:3) · "
            "stakes none · occasional · silent")

    def test_an_unsure_finding_is_checked_first(self):
        for unsure in ({"verdict": "UNSURE"}, {"unsure": True}):
            line = output_mod._call_line(_finding(**unsure))
            self.assertEqual(
                line, "Call: check first · quick · introduced? (cause "
                      "a.py:3) · stakes none · occasional · silent", unsure)

    def test_worsened_and_other_calls(self):
        line = output_mod._call_line(_finding(
            verdict="UNSURE", origin="worsened", call="lean", cause=None))
        self.assertTrue(line.startswith("Call: lean · quick · worsened? ·"),
                        line)
        line = output_mod._call_line(_finding(
            verdict="UNSURE", origin="pre-existing", call="separate task"))
        self.assertIn("separate task · quick · pre-existing ·", line)

    def test_an_unsure_fix_now_is_not_counted(self):
        self.assertEqual(output_mod._proposed_counts(
            [_finding(), _finding(verdict="UNSURE"), _finding(unsure=True),
             _finding(call="lean")]), (1, 1, 0))


if __name__ == "__main__":
    unittest.main()
