"""#187: an incremental range after merging the base into the branch
leaves out the files only that merge changed."""

import io
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import scope as scope_mod
from tests.test_fetch_scope_timing import _commit, _git, _make_repo


class BaseMergedRangeTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.last = _commit(self.repo, "f.py", "feat = 1\n")
        _git(self.repo, "checkout", "-q", "main")
        _commit(self.repo, "merged.py", "merged = 1\n")
        _git(self.repo, "checkout", "-q", "feat")
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        _commit(self.repo, "f.py", "feat = 2\n")

    def test_files_only_the_base_merge_changed_are_left_out(self):
        scope = scope_mod.resolve(self.repo, base="main", head="feat",
                                  state={"feat": self.last}, key="feat")
        self.assertTrue(scope.incremental)
        self.assertEqual([item.path for item in scope.files], ["f.py"])
        self.assertEqual(scope.base_only, ["merged.py"])

    def test_without_a_base_merge_nothing_is_left_out(self):
        _git(self.repo, "reset", "-q", "--hard", self.last)
        _commit(self.repo, "g.py", "g = 1\n")
        scope = scope_mod.resolve(self.repo, base="main", head="feat",
                                  state={"feat": self.last}, key="feat")
        self.assertEqual([item.path for item in scope.files], ["g.py"])
        self.assertEqual(scope.base_only, [])

    def test_a_head_on_the_base_itself_keeps_its_files(self):
        _git(self.repo, "checkout", "-q", "main")
        first = _git(self.repo, "rev-parse", "HEAD").strip()
        _commit(self.repo, "m2.py", "m = 2\n")
        scope = scope_mod.resolve(self.repo, base="main", head="main",
                                  state={"main": first}, key="main")
        self.assertEqual([item.path for item in scope.files], ["m2.py"])
        self.assertEqual(scope.base_only, [])

    def test_the_review_says_what_it_left_out(self):
        from radarhound.review import run_review
        from tests.test_fetch_scope_timing import (
            _chdir_init, _empty_engines, _write_config_canary)

        _git(self.repo, "reset", "-q", "--hard", self.last)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        with redirect_stderr(io.StringIO()):
            run_review(repo=self.repo, base="main", head="feat",
                       engines=_empty_engines())
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        _commit(self.repo, "f.py", "feat = 3\n")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines())
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py", err.getvalue())
        self.assertEqual([item.path for item in info["scope"].files],
                         ["f.py"])
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py)", md)

    def test_the_mr_scope_leaves_them_out_too(self):
        from radarhound import review as review_mod

        base = _git(self.repo, "rev-parse", "main").strip()
        head = _git(self.repo, "rev-parse", "feat").strip()
        scope = review_mod._resolve_mr_scope(
            self.repo, base, head, "feat", False, {"feat": self.last})
        self.assertTrue(scope.incremental)
        self.assertEqual([item.path for item in scope.files], ["f.py"])
        self.assertEqual(scope.base_only, ["merged.py"])

    def test_the_posted_comment_names_them(self):
        from radarhound import github as github_mod

        payload = {"id": "r1", "findings": [], "scope_choice": "latest",
                   "incremental": True,
                   "scope_note": "1 file changed only by merging the base "
                                 "into the branch left out: merged.py"}
        body = github_mod.comment_body(payload, "o/r", "a" * 40)
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py.", body)


if __name__ == "__main__":
    unittest.main()
