"""#56: a new defect and an older copy of it name each other."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import group as group_mod
from tests.test_pre_existing_headings import _render

NEW = "Older copies of this defect at: `tests/b_1.json:4`, `src/c.js:9`."
OLD = "An older copy of the new defect at: `src/a.js:2`."


def _finding(path, line, origin, **more):
    return dict({"severity": "Major", "category": "data", "file": path,
                 "line_start": line, "line_end": line, "title": "In " + path,
                 "body": "No guard.", "trigger": "Run it.", "evidence": [],
                 "origin": origin, "verdict": "CONFIRMED", "fp": path},
                **more)


class OlderCopiesTest(unittest.TestCase):
    def _group(self, found, groups):
        root = tempfile.mkdtemp(prefix="rh-older-copies-")
        self.addCleanup(shutil.rmtree, root, True)
        group_mod.group_findings(
            found, FakeEngine({"*": json.dumps({"groups": groups})}), "fake",
            config_mod.default_config(), root, budget_mod.Budget(9, 30),
            Path(root) / "calls.jsonl", "r1")
        return found

    def _found(self):
        return self._group([
            _finding("src/a.js", 2, "introduced"),
            _finding("tests/b_1.json", 4, "pre-existing", severity="Minor"),
            _finding("src/c.js", 9, "pre-existing"),
            _finding("src/d.js", 7, "worsened")], [[1, 2, 3], [4]])

    def test_the_two_parts_of_a_split_group_name_each_other(self):
        new, minor, old, alone = self._found()
        self.assertNotEqual(new["group"], old["group"])
        self.assertEqual(new["other_age"], ["tests/b_1.json:4", "src/c.js:9"])
        self.assertEqual(old["other_age"], ["src/a.js:2"])
        # The head speaks for its group, and one age alone has no copies.
        for finding in (minor, alone):
            self.assertNotIn("other_age", finding)
        # Grouped again, as in a resumed review, an old link is gone.
        self._group([new, old], [[1], [2]])
        self.assertNotIn("other_age", new)

    def test_every_list_of_findings_says_it(self):
        found = self._found()
        for mode in ("on", "off"):
            with self.subTest(pre_existing=mode):
                report = _render([dict(item) for item in found], mode)
                self.assertEqual(report.count(NEW), 1)
                self.assertEqual(report.count(OLD), 1)
        # That file is only added to, so a link would stay there for ever.
        self.assertNotIn(OLD, review_mod._pre_existing_entry_lines(found[2]))
        self.assertIn(NEW, github_mod.comment_body(
            {"id": "r1", "findings": [found[0]]}, "o/r", "a" * 40))

    def test_a_test_or_doc_row_says_it_below(self):
        for kind, indent in (("test", "  - "), ("doc", "    - ")):
            with self.subTest(kind=kind):
                report = _render([
                    _finding("src/a.js", 2, "introduced", kind="code"),
                    _finding("tests/b_1.json", 4, "pre-existing", kind=kind,
                             severity="Minor", other_age=["src/a.js:2"])])
                self.assertIn(" (pre-existing)\n" + indent + OLD + "\n",
                              report)

    def test_a_path_stays_inside_its_code_text(self):
        path = "src/x`\n\n@someone.js"
        finding = _finding(path, 3, "introduced", title="Cut", fp="f1",
                           same_at=[path + ":4"], other_age=[path + ":5"])
        for target in ((), ("o/r", "a" * 40)):
            body = github_mod.comment_body(
                {"id": "r1", "findings": [finding]}, *target)
            for line in (3, 4, 5):
                self.assertIn("`src/x' @someone.js:%d`" % line, body)
            self.assertNotIn("\n@", body)
        self.assertIn("/src/x%60%0A%0A%40someone.js#L3)", body)

    def test_a_long_list_is_cut(self):
        note = output_mod.other_age_line(
            {"origin": "introduced",
             "other_age": ["a.js:%d" % n for n in range(1, 8)]})
        self.assertIn("`a.js:5` and 2 more.", note)
        self.assertNotIn("a.js:6", note)
        for value in (None, [], "a.js:1"):
            self.assertIsNone(output_mod.other_age_line({"other_age": value}))


if __name__ == "__main__":
    unittest.main()
