"""#206: the members of a pre-existing group are listed under its head,
so no confirmed finding is missing from the report."""

import unittest

from radarhound import output as output_mod
from radarhound import review as review_mod
from tests.test_pre_existing_headings import _finding, _render, _section

NOTE = "Note: it also cites lines this change added or rewrote"


def _listed(finding):
    return _section(_render([finding]),
                    "## Pre-existing (not from this change)",
                    "## Tests and docs")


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

    def test_the_list_and_the_file_say_new_code_is_cited(self):
        finding = _finding("Old bug", "code", "pre-existing", "Major",
                           cites_new_code=True)
        self.assertIn("  - " + NOTE, _listed(finding))
        self.assertIn(NOTE, "\n".join(
            review_mod._pre_existing_entry_lines(finding)))

    def test_a_member_that_cites_new_code_is_noted(self):
        head = _finding("Old bug", "code", "pre-existing", "Major",
                        group=1, group_head=True, also=[
                            {"origin": "pre-existing", "file": "app.py",
                             "line_start": 40, "cites_new_code": True}])
        note = ("Note: the finding at app.py:40 grouped under it cites lines "
                "this change added or rewrote")
        self.assertIn("  - " + note, _listed(head))
        self.assertIn(note, "\n".join(
            review_mod._pre_existing_entry_lines(head)))
        self.assertNotIn(NOTE, _listed(head))

    def test_every_member_that_cites_new_code_is_named(self):
        head = _finding("Old bug", "code", "pre-existing", "Major",
                        group=1, group_head=True, also=[
                            {"origin": "pre-existing", "file": "app.py",
                             "line_start": 40, "cites_new_code": True},
                            {"origin": "pre-existing", "file": "app.py",
                             "line_start": 50},
                            {"origin": "pre-existing", "file": "b.py",
                             "line_start": 3, "cites_new_code": True}])
        self.assertIn("  - Note: the findings at app.py:40, b.py:3 grouped "
                      "under it cite lines", _listed(head))

    def test_the_head_and_a_member_are_both_named(self):
        head = _finding("Old bug", "code", "pre-existing", "Major",
                        cites_new_code=True, group=1, group_head=True, also=[
                            {"origin": "pre-existing", "file": "b.py",
                             "line_start": 3, "cites_new_code": True}])
        note = ("Note: it and the finding at b.py:3 grouped under it cite "
                "lines this change added or rewrote")
        self.assertIn("  - " + note, _listed(head))
        self.assertIn(note, "\n".join(
            review_mod._pre_existing_entry_lines(head)))

    def test_a_member_with_no_file_is_counted(self):
        member = {"origin": "pre-existing", "file": "", "line_start": "",
                  "cites_new_code": True}
        head = _finding("Old bug", "code", "pre-existing", "Major",
                        group=1, group_head=True, also=[member])
        self.assertIn("  - Note: 1 finding with no file location grouped "
                      "under it cites lines", _listed(head))
        head["also"] = [dict(member, file="app.py", line_start=40), member]
        self.assertIn("  - Note: the finding at app.py:40 and 1 finding with "
                      "no file location grouped under it cite lines",
                      _listed(head))

    def test_the_call_line_names_the_member(self):
        head = _finding("Old bug", "code", "pre-existing", "Major",
                        group=1, group_head=True, also=[
                            {"origin": "pre-existing", "file": "app.py",
                             "line_start": 40, "cites_new_code": True}])
        self.assertIn("pre-existing (the finding at app.py:40 grouped under "
                      "it cites lines", output_mod._call_line(head))

    def test_no_note_without_new_code(self):
        finding = _finding("Old bug", "code", "pre-existing", "Major")
        self.assertNotIn(NOTE, _listed(finding))
        self.assertNotIn(NOTE, "\n".join(
            review_mod._pre_existing_entry_lines(finding)))


if __name__ == "__main__":
    unittest.main()
