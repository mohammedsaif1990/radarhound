"""#203: a run with no new commits since the last review is not a clean
pass: it exits 4 and says why."""

import io
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout

from tests.test_fetch_scope_timing import (_chdir_init, _commit,
                                           _empty_engines, _git, _make_repo,
                                           _write_config_canary)


class NothingNewTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def _review(self, **kwargs):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines(), **kwargs)
        return info, err.getvalue()

    def test_a_second_run_on_the_same_head_exits_4(self):
        self._review()
        for kwargs in ({}, {"scope_choice": "latest"}):
            with self.assertRaises(SystemExit) as raised:
                self._review(**kwargs)
            self.assertEqual(raised.exception.code, 4)

    def test_it_says_why(self):
        self._review()
        err = io.StringIO()
        from radarhound.review import run_review

        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                self.assertRaises(SystemExit):
            run_review(repo=self.repo, base="main", head="feat",
                       engines=_empty_engines(), scope_choice="latest")
        self.assertIn("no new commits since the last review", err.getvalue())
        self.assertNotIn("GitHub may not show the push yet", err.getvalue())

    def test_a_new_commit_is_reviewed(self):
        self._review()
        _commit(self.repo, "f.py", "feat = 2\n")
        info, _err = self._review()
        self.assertTrue(info["scope"].incremental)


    def test_dry_run_and_again_keep_their_path(self):
        self._review()
        for kwargs in ({"dry_run": True}, {"again": True}):
            self._review(**kwargs)

    def test_commits_that_only_merged_the_base_are_nothing_new(self):
        self._review()
        _git(self.repo, "checkout", "-q", "main")
        _commit(self.repo, "m.py", "m = 1" + chr(10))
        _git(self.repo, "checkout", "-q", "feat")
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, base="main", head="feat",
                       engines=_empty_engines())
        self.assertEqual(raised.exception.code, 4)
        self.assertIn("other than merging the base: nothing to review",
                      err.getvalue())


if __name__ == "__main__":
    unittest.main()
