"""#137: two findings for the same defect at the same line are grouped."""

import unittest

from radarhound.passes import group as group_mod


def _item(title, trigger, line=10, end=None, origin="introduced",
          path="cli.py"):
    return {"file": path, "line_start": line, "line_end": end or line,
            "title": title, "trigger": trigger, "origin": origin}


ONE = _item("An abbreviated value option is missed, so its value is "
            "rewritten",
            "run with --out abbreviated as --ou before the value")
TWO = _item("An abbreviated option before the value is not protected and "
            "fails with a confusing error",
            "pass --ou with the value after it")


class SameSiteTest(unittest.TestCase):
    def test_the_same_defect_worded_twice_is_one_group(self):
        groups = group_mod.join_same_site([[1], [2]], [ONE, TWO])
        self.assertEqual(groups, [[1, 2]])

    def test_different_defects_on_one_line_stay_apart(self):
        other = _item("The timeout is read in seconds but passed as "
                      "milliseconds", "set timeout to 5")
        groups = group_mod.join_same_site([[1], [2]], [ONE, other])
        self.assertEqual(groups, [[1], [2]])

    def test_another_line_stays_apart(self):
        moved = dict(TWO, line_start=40, line_end=40)
        groups = group_mod.join_same_site([[1], [2]], [ONE, moved])
        self.assertEqual(groups, [[1], [2]])

    def test_another_origin_stays_apart(self):
        old = dict(TWO, origin="pre-existing")
        groups = group_mod.join_same_site([[1], [2]], [ONE, old])
        self.assertEqual(groups, [[1], [2]])

    def test_groups_already_joined_keep_their_members(self):
        third = _item("Docs omit the flag", "read the docs", line=3,
                      path="README.md")
        groups = group_mod.join_same_site([[1, 3], [2]], [ONE, TWO, third])
        self.assertEqual(groups, [[1, 3, 2]])


if __name__ == "__main__":
    unittest.main()
