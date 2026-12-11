"""#231/#235: a review clone with only remote branches and a stale base."""

import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from tests.test_fetch_scope_timing import _commit, _git, _make_repo


class StaleBaseMirrorTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        bare = Path(tempfile.mkdtemp(prefix="rh-235-bare-")).resolve()
        self.addCleanup(shutil.rmtree, str(bare), True)
        subprocess.run(["git", "init", "--bare", str(bare)],
                       capture_output=True, check=True)
        _git(self.repo, "remote", "add", "origin", str(bare))
        _git(self.repo, "push", "-u", "origin", "main")

    def _stale_main_and_feat(self, own_commit=False):
        # origin/main gains m.py; local main stays one commit behind.
        _commit(self.repo, "m.py", "merged = 1\n")
        _git(self.repo, "push", "origin", "main")
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _git(self.repo, "branch", "-f", "main", "main~1")
        if own_commit:
            _git(self.repo, "checkout", "-q", "main")
            _commit(self.repo, "own.py", "own = 1\n")
            _git(self.repo, "checkout", "-q", "feat")

    def _run(self, **kw):
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, dry_run=True, **kw)
        return info, err.getvalue()

    def _refused(self, **kw):
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, dry_run=True, **kw)
        self.assertEqual(raised.exception.code, 2)
        return err.getvalue()

    def test_config_base_with_no_own_commits_follows_upstream(self):
        self._stale_main_and_feat()
        info, err = self._run(head="feat")
        paths = [item.path for item in info["scope"].files]
        self.assertEqual(paths, ["f.py"])
        self.assertIn("local main is 1 commits behind origin/main and has "
                      "no commits of its own; reviewing against "
                      "origin/main", err)

    def test_explicit_base_still_refused_with_the_command(self):
        self._stale_main_and_feat()
        err = self._refused(base="main", head="feat")
        self.assertIn("local main is 1 commits behind origin/main", err)
        self.assertIn("`git branch -f main origin/main`", err)
        self.assertIn("--base origin/main", err)
        self.assertIn("--no-fetch", err)

    def test_checked_out_base_gets_a_fast_forward_command(self):
        self._stale_main_and_feat()
        _git(self.repo, "checkout", "-q", "main")
        err = self._refused(base="main", head="feat")
        self.assertIn("`git merge --ff-only origin/main`", err)

    def test_base_with_own_commits_is_refused(self):
        self._stale_main_and_feat(own_commit=True)
        err = self._refused(head="feat")
        self.assertIn("it has 1 commits of its own", err)
        self.assertNotIn("git branch -f", err)

    def test_bare_head_falls_back_to_the_remote_branch(self):
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _git(self.repo, "push", "origin", "feat")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "branch", "-D", "feat")
        for no_fetch in (False, True):
            info, err = self._run(head="feat", no_fetch=no_fetch)
            self.assertIn("no local branch feat; reviewing origin/feat",
                          err)
            self.assertEqual(
                [item.path for item in info["scope"].files], ["f.py"])

    def test_a_local_head_is_left_alone(self):
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        info, err = self._run(head="feat")
        self.assertNotIn("no local branch", err)

    def test_unknown_head_is_refused_not_a_git_traceback(self):
        err = self._refused(head="nope")
        self.assertIn("origin/nope", err)


if __name__ == "__main__":
    unittest.main()
