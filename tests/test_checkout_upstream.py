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
            try:
                info = run_review(repo=self.repo, base="origin/main",
                                  head="feat", dry_run=True, **kwargs)
            except SystemExit as exc:
                return exc.code, err.getvalue(), None
        return 0, err.getvalue(), info

    def test_a_base_behind_the_checkouts_upstream_is_refused(self):
        local_head = _git(self.local, "rev-parse", "main").strip()
        code, err, _info = self._review()
        self.assertEqual(code, 2)
        self.assertIn("origin/main is 1 commits behind origin/main in the "
                      "checkout origin points to", err)
        self.assertIn("update main in that checkout", err)
        # The user's checkout is left as it was.
        self.assertEqual(_git(self.local, "rev-parse", "main").strip(),
                         local_head)
        self.assertEqual(_git(self.local, "rev-parse", "origin/main").strip(),
                         local_head)

    def test_an_updated_checkout_reviews_only_the_branch(self):
        _git(self.local, "pull", "--quiet", "--ff-only")
        code, _err, info = self._review()
        self.assertEqual(code, 0)
        self.assertEqual([item.path for item in info["scope"].files],
                         ["f.py"])

    def test_no_upstream_unreachable_upstream_or_no_fetch_is_not_refused(self):
        _git(self.local, "remote", "set-url", "origin",
             str(self.tmp / "gone"))
        self.assertEqual(self._review()[0], 0)
        _git(self.local, "branch", "--quiet", "--unset-upstream", "main")
        self.assertEqual(self._review()[0], 0)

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
