"""#484: a base that only the clone's source tracks."""

import io
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import gitutil, scope
from radarhound import review as review_mod
from tests.test_fetch_scope_timing import _commit, _git, _make_repo


class SourceTrackingRefTest(unittest.TestCase):
    def setUp(self):
        self.source = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.source), True)
        _git(self.source, "checkout", "-q", "-b", "tmp")
        _commit(self.source, "r.txt", "r\n")
        self.sha = _git(self.source, "rev-parse", "HEAD").strip()
        for name in ("host/dev", "origin/dev"):
            _git(self.source, "update-ref", "refs/remotes/" + name, self.sha)
        _git(self.source, "checkout", "-q", "main")
        _git(self.source, "branch", "-q", "-D", "tmp")
        self.clone = Path(str(self.source) + "-clone")
        _git(self.source.parent, "clone", "-q", "--no-local",
             str(self.source), str(self.clone))
        self.addCleanup(shutil.rmtree, str(self.clone), True)

    def _error(self, base):
        with self.assertRaises(gitutil.GitError) as raised:
            scope.resolve(self.clone, base, "HEAD", False, {})
        return str(raised.exception)

    def test_the_error_names_the_commit_and_the_fetch_brings_it(self):
        for base in ("host/dev", "refs/remotes/host/dev"):
            with self.subTest(base=base):
                text = self._error(base)
                self.assertIn("is not a branch, tag or commit in this clone; "
                              "refs/remotes/host/dev is a remote-tracking ref "
                              "of ", text)
                self.assertIn("run git fetch origin refs/remotes/host/dev in "
                              "this clone, then pass --base " + self.sha, text)
        _git(self.clone, "fetch", "-q", "origin", "refs/remotes/host/dev")
        result = scope.resolve(self.clone, self.sha, "HEAD", False, {})
        self.assertEqual(result.base_sha, _git(
            self.clone, "rev-parse", "HEAD").strip())

    def test_a_base_that_reads_as_an_option_is_refused(self):
        self.assertIn("--base '--independent' reads as an option",
                      self._error("--independent"))

    def test_an_option_like_name_reaches_no_git_call(self):
        name = "--output=./out"
        config = self.clone / ".radarhound" / "config.toml"
        config.parent.mkdir()
        config.write_text('target_branch = "%s"\n' % name, encoding="utf-8")
        real, seen = gitutil.run, []

        def run(args, *rest, **kwargs):
            seen.extend(arg for arg in args if name in str(arg))
            return real(args, *rest, **kwargs)

        for what, given in (("--base", {"base": name}),
                            ("target_branch", {}),
                            ("--head", {"base": "HEAD", "head": name})):
            with self.subTest(what=what), \
                    mock.patch.object(gitutil, "run", run):
                with self.assertRaises(gitutil.GitError) as raised:
                    review_mod.run_review(
                        repo=self.clone, dry_run=True, **given)
                self.assertIn("%s %r reads as an option" % (what, name),
                              str(raised.exception))
                self.assertEqual(seen, [])
        with self.assertRaises(gitutil.GitError) as raised:
            scope.resolve(self.clone, "HEAD", "--independent", False, {})
        self.assertIn("--head '--independent' reads as an option",
                      str(raised.exception))

    def test_other_names_keep_the_branch_list(self):
        _git(self.source, "tag", "later", "main")  # not in the clone
        for base in ("host/nowhere", "host/dev~1", "refs/tags/later"):
            with self.subTest(base=base):
                self.assertIn("in this clone; branches: ", self._error(base))
        _git(self.clone, "remote", "set-url", "origin",
             "https://example.invalid/x")
        self.assertIn("in this clone; branches: ", self._error("host/dev"))

    def test_a_failed_fetch_of_the_base_names_the_commit(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            review_mod._ensure_base_fresh(self.clone, "origin/dev", False)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("could not fetch origin/dev (", err.getvalue())
        self.assertIn("); refs/remotes/origin/dev is a remote-tracking ref of ",
                      err.getvalue())
        self.assertIn("then pass --base " + self.sha, err.getvalue())

    def test_a_ref_the_clone_already_has_gets_no_hint(self):
        _git(self.clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            review_mod._ensure_base_fresh(self.clone, "origin/dev", False)
        self.assertIn("pass --no-fetch to review against the local copy",
                      err.getvalue())
        self.assertNotIn("remote-tracking ref", err.getvalue())

    def test_an_unreadable_remote_url_gets_no_hint(self):
        _git(self.clone, "remote", "set-url", "origin", "file://[bad")
        self.assertIn("in this clone; branches: ", self._error("host/dev"))
