"""#137: the grouping step sees what it needs to join two wordings of
one defect at the same line."""

import unittest

from radarhound.passes import group as group_mod


class SameSiteTaskTest(unittest.TestCase):
    def test_the_task_shows_each_trigger(self):
        task = group_mod.build_group_task([
            {"severity": "Minor", "file": "cli.py", "line_start": 10,
             "title": "An abbreviated value option is missed",
             "body": "b", "trigger": "run with --ou before the value",
             "origin": "introduced"},
            {"severity": "Minor", "file": "cli.py", "line_start": 10,
             "title": "t", "body": "b", "origin": "introduced"}])
        self.assertIn("    Trigger: run with --ou before the value", task)
        self.assertEqual(task.count("Trigger:"), 1)

    def test_the_prompt_names_the_same_line_rule(self):
        prefix = " ".join(group_mod.load_group_prefix().split())
        self.assertIn("same file and lines whose triggers describe the "
                      "same input and the same outcome", prefix)


if __name__ == "__main__":
    unittest.main()
