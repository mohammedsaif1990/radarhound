"""#360: the report says whether a cited test or doc line is one the change
added or one that was there before."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import config as config_mod
from radarhound import findings as findings_mod
from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.passes import verify as verify_mod
from tests import test_history_docs as docs_tests

DIFF = "\n".join([
    "diff --git a/t.py b/t.py", "--- a/t.py", "+++ b/t.py",
    "@@ -1,3 +1,4 @@", " one", "-two", "+TWO", "+more", " three"])


def _mark(path="t.py", status="M", text=DIFF, old_path=None, **finding):
    """The ``in_diff`` that a finding on t.py gets."""
    finding.setdefault("file", "t.py")
    scope = SimpleNamespace(files=[SimpleNamespace(
        path=path, status=status, old_path=old_path)])
    findings_mod.mark_changed_lines([finding], scope, {path: text})
    return finding.get("in_diff")


class MarkChangedLinesTest(unittest.TestCase):
    def test_a_cited_line_is_marked_by_the_diff(self):
        self.assertIs(_mark(line_start=2), True)
        self.assertIs(_mark(line_start=1, line_end=2), True)
        self.assertIs(_mark(line_start=1, line_end=1), False)
        self.assertIs(_mark(line_start=4, line_end=4), False)
        self.assertIs(_mark(file="./t.py", line_start=3), True)
        self.assertIs(_mark(file="other.py", line_start=2), False)

    def test_no_mark_when_the_diff_cannot_tell(self):
        self.assertIsNone(_mark())
        self.assertIsNone(_mark(line_start="x"))
        self.assertIsNone(_mark(file="", line_start=2))
        self.assertIsNone(_mark(line_start=2, text=""))
        self.assertIsNone(_mark(line_start=2, status="D"))
        self.assertIsNone(_mark(line_start=2, status="R090"))
        self.assertIsNone(_mark(line_start=2, old_path="s.py"))


class ReportMarkTest(docs_tests.FilterOrderTest):
    test_filter_runs_before_pre_existing_append = None

    def test_the_section_shows_the_marks(self):
        payload, scope = docs_tests._payload([
            docs_tests._finding("t_test.py", "test", title="New",
                                in_diff=True),
            docs_tests._finding("d.md", "doc", title="Old", in_diff=False),
        ])
        text = output_mod.render_markdown(payload, [], scope)
        self.assertIn("- Minor t_test.py:1 (changed line) New", text)
        self.assertIn("  - Minor d.md:1 (unchanged line) Old", text)

    def test_blocks_and_comments_show_the_marks(self):
        found = [
            docs_tests._finding("t_test.py", "test", "Major", in_diff=True),
            docs_tests._finding("d.md", "doc", "Major", in_diff=False),
            docs_tests._finding("app.py", "code", "Major", in_diff=True),
        ]
        payload, scope = docs_tests._payload(found)
        texts = {
            "report": output_mod.render_markdown(payload, [], scope),
            "comment": github_mod.comment_body(payload, "o/r", "a" * 40),
            "note": "\n".join(map(review_mod._finding_md_block, found)),
        }
        for name, text in texts.items():
            with self.subTest(name):
                marked = [line for line in text.splitlines()
                          if "changed line)" in line]
                self.assertEqual(len(marked), 2, marked)
                self.assertRegex(marked[0], r"t_test\.py.* \(changed line\)$")
                self.assertRegex(marked[1], r"d\.md.* \(unchanged line\)$")

    def test_a_comment_shows_the_mark_before_the_similar_count(self):
        payload, _scope = docs_tests._payload([docs_tests._finding(
            "t_test.py", "test", "Major", in_diff=True,
            also=[{"title": "Again", "origin": "introduced"}])])
        self.assertIn("#L1) (changed line) (+1 similar)\n",
                      github_mod.comment_body(payload, "o/r", "a" * 40))

    def test_a_review_marks_its_findings_and_the_structure_pins(self):
        self._fake_repo()
        cited = docs_tests._finding("app.py", "test", title="on the change")
        pin = docs_tests._finding("tests/test_old.py", "test", title="a pin")
        from radarhound import structure as structure_mod

        with mock.patch.object(
                verify_mod, "run_verify", return_value=([cited], [], [])), \
                mock.patch.object(
                    structure_mod, "stale_text_pins", return_value=[pin]), \
                redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            info = review_mod.run_review()
        marks = {item["file"]: item["in_diff"] for item in info["findings"]}
        self.assertEqual(marks, {"app.py": True, "tests/test_old.py": False})
        text = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("tests/test_old.py:1 (unchanged line) a pin", text)

    def test_an_eval_review_marks_its_findings(self):
        repo = self._fake_repo()
        cited = docs_tests._finding("app.py", "test", title="on the change")
        with mock.patch.object(
                verify_mod, "run_verify", return_value=([cited], [], [])), \
                redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            out = review_mod.run_eval_review(
                str(repo), "main", "feat", config_mod.load(repo),
                memory_lessons=[])
        self.assertEqual([item["in_diff"] for item in out["findings"]],
                         [True])


if __name__ == "__main__":
    unittest.main()
