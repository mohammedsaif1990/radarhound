"""#206: the members of a pre-existing group are listed under its head,
so no confirmed finding is missing from the report."""

import unittest

from tests.test_pre_existing_headings import _finding, _render, _section


class PreExistingMembersTest(unittest.TestCase):
    def test_members_are_listed_under_their_head(self):
        head = _finding("Pull job skips the lock", "code", "pre-existing",
                        "Major", group=1, group_head=True)
        member = _finding("Second pull job skips the lock", "code",
                          "pre-existing", "Major", group=1,
                          group_head=False, line_start=40, line_end=40)
        other = _finding("Unrelated old bug", "code", "pre-existing",
                         "Minor", group=2, group_head=True)
        text = _render([head, member, other])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("- Major: Pull job skips the lock (app.py:7)", pre)
        self.assertIn("  - Also: Major: Second pull job skips the lock "
                      "(app.py:40)", pre)
        self.assertEqual(pre.count("Also:"), 1)


if __name__ == "__main__":
    unittest.main()
