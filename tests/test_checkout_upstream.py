"""#180: the review clone's origin is a local checkout whose base branch
is behind that checkout's own upstream."""

import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tests.test_fetch_scope_timing import _git, _make_repo


class CheckoutUpstreamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-180-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.hosted = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.hosted), True)
        # "local" is the user's checkout; its main tracks the host.
        self.local = self.tmp / "local"
        _git(self.tmp, "clone", "--quiet", str(self.hosted), str(self.local))
        (self.hosted / "merged.py").write_text("merged = 1\n",
                                               encoding="utf-8")
        _git(self.hosted, "add", "merged.py")
        _git(self.hosted, "commit", "-m", "already merged upstream")
        # The review clone knows only the checkout.
        self.repo = self.tmp / "shadow"
        _git(self.tmp, "clone", "--quiet", str(self.local), str(self.repo))
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        _git(self.repo, "fetch", "--quiet", str(self.hosted),
             "main:refs/heads/hosted-main")
        _git(self.repo, "checkout", "--quiet", "-b", "feat", "hosted-main")
        (self.repo / "f.py").write_text("feat = 1\n", encoding="utf-8")
        _git(self.repo, "add", "f.py")
        _git(self.repo, "commit", "-m", "feat")

    def _review(self, **kwargs):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            kwargs.setdefault("head", "feat")
            try:
                info = run_review(repo=self.repo, base="origin/main",
                                  dry_run=True, **kwargs)
            except SystemExit as exc:
                return exc.code, err.getvalue(), None
        return 0, err.getvalue(), info

    def test_a_base_behind_the_checkouts_upstream_is_refused(self):
        local_head = _git(self.local, "rev-parse", "main").strip()
        code, err, _info = self._review()
        self.assertEqual(code, 2)
        self.assertIn("the base origin/main is this clone's copy of main "
                      "in the checkout origin points to", err)
        self.assertIn("and that main is 1 commit behind its own upstream "
                      "origin/main", err)
        # main is checked out there, so a fast-forward pull updates it.
        self.assertIn("to update main, run `git pull --ff-only` in that "
                      "checkout, or pass --no-fetch", err)
        # The user's checkout is left as it was.
        self.assertEqual(_git(self.local, "rev-parse", "main").strip(),
                         local_head)
        self.assertEqual(_git(self.local, "rev-parse", "origin/main").strip(),
                         local_head)

    def _follow_hint(self, err, cwd):
        # Run the printed command, word for word, where it says to.
        import re
        import shlex

        cmd = re.search(r"run `([^`]+)`", err).group(1)
        _git(cwd, *shlex.split(cmd)[1:])

    def test_each_printed_command_clears_the_refusal(self):
        code, err, _info = self._review()
        self.assertEqual(code, 2)
        self._follow_hint(err, self.local)
        self.assertEqual(self._review()[0], 0)

    def test_another_branch_checked_out_gets_a_fetch_into_main(self):
        for detach in (False, True):
            with self.subTest(detached=detach):
                if detach:
                    _git(self.local, "checkout", "--quiet", "--detach")
                else:
                    _git(self.local, "checkout", "--quiet", "-b", "other")
                code, err, _info = self._review()
                self.assertEqual(code, 2)
                self.assertIn("run `git fetch origin main:main` in that "
                              "checkout", err)
        self._follow_hint(err, self.local)
        self.assertEqual(self._review()[0], 0)

    def test_main_in_another_worktree_gets_a_pull_there(self):
        _git(self.local, "checkout", "--quiet", "-b", "other")
        tree = self.tmp / "main-tree"
        _git(self.local, "worktree", "add", "--quiet", str(tree), "main")
        code, err, _info = self._review()
        self.assertEqual(code, 2)
        self.assertIn("run `git pull --ff-only` in the worktree of that "
                      "checkout that has main checked out", err)
        self._follow_hint(err, tree)
        self.assertEqual(self._review()[0], 0)

    def test_a_remote_with_a_space_is_quoted(self):
        from radarhound import review as review_mod

        _git(self.local, "checkout", "--quiet", "-b", "other")
        hint = review_mod._update_hint(self.local, "main", "my up", "main")
        self.assertIn('`git fetch "my up" main:main`', hint)

    def test_an_updated_checkout_reviews_only_the_branch(self):
        _git(self.local, "pull", "--quiet", "--ff-only")
        code, _err, info = self._review()
        self.assertEqual(code, 0)
        self.assertEqual([item.path for item in info["scope"].files],
                         ["f.py"])

    def test_an_unreachable_upstream_is_said_and_no_upstream_is_skipped(self):
        _git(self.local, "remote", "set-url", "origin",
             str(self.tmp / "gone"))
        code, err, _info = self._review()
        self.assertEqual(code, 0)
        self.assertIn("could not fetch origin/main, the upstream of main "
                      "in the checkout origin points to (", err)
        self.assertIn("whether the base origin/main is behind it", err)
        _git(self.local, "branch", "--quiet", "--unset-upstream", "main")
        code, err, _info = self._review()
        self.assertEqual(code, 0)
        self.assertNotIn("could not fetch", err)

    def test_a_branch_cut_from_the_old_base_is_not_refused(self):
        # The range of a branch that lacks the newer commits holds only
        # its own commits (#182 review).
        _git(self.repo, "checkout", "--quiet", "-b", "old", "origin/main")
        (self.repo / "o.py").write_text("old = 1\n", encoding="utf-8")
        _git(self.repo, "add", "o.py")
        _git(self.repo, "commit", "-m", "old")
        code, _err, info = self._review(head="old")
        self.assertEqual(code, 0)
        self.assertEqual([item.path for item in info["scope"].files],
                         ["o.py"])

    def test_a_relative_or_file_url_or_url_valued_upstream_is_checked(self):
        # Relative to the checkout, not to the review clone.
        shutil.copytree(str(self.hosted), str(self.local / "sub" / "up"))
        _git(self.local, "remote", "set-url", "origin", "./sub/up")
        self.assertFalse((self.repo / "sub").exists())
        self.assertEqual(self._review()[0], 2)
        spaced = self.tmp / "my repo"
        shutil.copytree(str(self.hosted), str(spaced))
        url = "file:///" + str(spaced).replace("\\", "/").lstrip("/")
        _git(self.local, "remote", "set-url", "origin",
             url.replace(" ", "%20"))
        self.assertEqual(self._review()[0], 2)
        _git(self.local, "config", "branch.main.remote", str(spaced))
        code, err, _info = self._review()
        self.assertEqual(code, 2)
        self.assertIn("own upstream main (", err)

    def test_the_fetch_cannot_prompt(self):
        from radarhound import review as review_mod

        env = review_mod._quiet_fetch_env(self.repo)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["GCM_INTERACTIVE"], "never")
        _git(self.repo, "config", "core.sshCommand", "ssh -i key")
        self.assertNotIn("GIT_SSH_COMMAND",
                         review_mod._quiet_fetch_env(self.repo))

    def test_no_fetch_skips_the_check(self):
        self.assertEqual(self._review(no_fetch=True)[0], 0)

    def test_a_diverged_checkout_is_not_called_behind(self):
        (self.local / "own.py").write_text("own = 1\n", encoding="utf-8")
        _git(self.local, "config", "user.name", "RH Test")
        _git(self.local, "config", "user.email", "rh-test@example.com")
        _git(self.local, "add", "own.py")
        _git(self.local, "commit", "-m", "own")
        code, _err, _info = self._review()
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
