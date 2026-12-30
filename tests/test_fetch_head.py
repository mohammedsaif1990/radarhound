"""#161: --head <remote>/<branch> is fetched; an empty head is refused."""

import io
import shutil
import unittest
from contextlib import redirect_stderr
from unittest import mock
from pathlib import Path

from radarhound import github as github_mod
from radarhound import gitlab as gitlab_mod
from radarhound import gitutil
from radarhound import review as review_mod
from tests.test_fetch_scope_timing import _commit, _git, _make_repo


class GitNotStartedTest(unittest.TestCase):
    def test_a_git_that_cannot_be_started_is_a_git_error(self):
        denied = PermissionError(13, "Access is denied")
        with mock.patch.object(gitutil.subprocess, "run",
                               side_effect=denied), \
                self.assertRaisesRegex(gitutil.GitError,
                                       "git could not be started"):
            gitutil.run(["status"])


class TagNamedLikeABranchTest(unittest.TestCase):
    """#316: git takes the tag for a short name that a branch has too."""

    def setUp(self):
        self.upstream = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.upstream), True)
        self.clone = Path(str(self.upstream) + "-clone")
        _git(self.upstream.parent, "clone", "-q", str(self.upstream),
             str(self.clone))
        self.addCleanup(shutil.rmtree, str(self.clone), True)

    def _refused(self, **kwargs):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod.run_review(repo=self.clone, dry_run=True, **kwargs)
        self.assertEqual(ctx.exception.code, 2)
        return err.getvalue()

    def test_a_base_or_head_that_is_also_a_tag_is_refused(self):
        _git(self.clone, "branch", "20240101")
        _git(self.clone, "tag", "20240101")
        _git(self.clone, "tag", "main")
        _git(self.clone, "tag", "origin/main")
        # Not fetched yet, so only the tag has these names here.
        for name in ("new", "newer"):
            _git(self.upstream, "branch", name)
            _git(self.clone, "tag", "origin/" + name)
        for kwargs, name, full in (
                ({"base": "main"}, "main", "refs/heads/main"),
                ({"base": "origin/main"}, "origin/main",
                 "refs/remotes/origin/main"),
                ({"base": "HEAD", "head": "origin/new"}, "origin/new",
                 "refs/remotes/origin/new"),
                ({"base": "origin/newer"}, "origin/newer",
                 "refs/remotes/origin/newer"),
                ({"base": "20240101"}, "20240101", "refs/heads/20240101"),
                ({"base": "main", "no_fetch": True}, "main",
                 "refs/heads/main")):
            with self.subTest(**kwargs):
                text = self._refused(**kwargs)
                self.assertIn("radarhound: %s is the name of a tag and of "
                              "a branch" % name, text)
                self.assertIn("pass refs/tags/%s or %s" % (name, full), text)
                _git(self.clone, "rev-parse", "--verify", full)

    def test_other_names_pass(self):
        for tag in ("main", "v1", "release/1", "origin/1.2.0"):
            _git(self.clone, "tag", tag)
        for name in (None, "", "HEAD", "v1", "release/1", "origin/main",
                     "origin/1.2.0",
                     "refs/heads/main", "refs/tags/main", "1234567890ab"):
            with self.subTest(name=name):
                review_mod._refuse_tag_named_like_branch(self.clone, name)

    def test_a_tag_named_like_the_upstream_is_refused(self):
        _git(self.clone, "tag", "origin/main")
        _commit(self.upstream, "c.txt", "c\n")
        self.assertIn("origin/main is the name of a tag",
                      self._refused(base="main"))

    def test_a_tag_does_not_hide_a_newer_other_remote(self):
        hosting = Path(str(self.upstream) + "-hosting")
        _git(self.upstream.parent, "clone", "-q", str(self.upstream),
             str(hosting))
        self.addCleanup(shutil.rmtree, str(hosting), True)
        _git(hosting, "config", "user.name", "RH Test")
        _git(hosting, "config", "user.email", "rh-test@example.com")
        _git(self.clone, "remote", "add", "hosting", str(hosting))
        _git(self.clone, "fetch", "-q", "hosting")
        _git(self.clone, "tag", "hosting/main")
        _commit(hosting, "c.txt", "c\n")
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            review_mod._refuse_if_behind_other_remote(
                self.clone, "origin/main", "origin", "main",
                ["origin", "hosting"])
        self.assertIn("origin/main is 1 commits behind hosting/main",
                      err.getvalue())


class FetchHeadTest(unittest.TestCase):
    def setUp(self):
        # upstream: the hosting remote; clone: the review clone, fetched
        # once; a branch is pushed to upstream after that fetch.
        self.upstream = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.upstream), True)
        self.clone = Path(str(self.upstream) + "-clone")
        _git(self.upstream.parent, "clone", "-q", str(self.upstream),
             str(self.clone))
        self.addCleanup(shutil.rmtree, str(self.clone), True)
        _git(self.clone, "config", "user.name", "RH Test")
        _git(self.clone, "config", "user.email", "rh-test@example.com")
        _git(self.upstream, "checkout", "-q", "-b", "feature")
        self.head_sha = _commit(self.upstream, "b.txt", "b\n")
        _git(self.upstream, "checkout", "-q", "main")

    def _rev(self, ref):
        return _git(self.clone, "rev-parse", "--verify", "-q", ref).strip()

    def test_a_remote_head_is_fetched(self):
        with self.assertRaises(AssertionError):
            self._rev("origin/feature")
        self.assertTrue(
            review_mod._ensure_head_fresh(self.clone, "origin/feature"))
        self.assertEqual(self._rev("origin/feature"), self.head_sha)

    def test_a_stale_remote_head_is_brought_up_to_date(self):
        review_mod._ensure_head_fresh(self.clone, "origin/feature")
        _git(self.upstream, "checkout", "-q", "feature")
        newer = _commit(self.upstream, "c.txt", "c\n")
        _git(self.upstream, "checkout", "-q", "main")
        review_mod._ensure_head_fresh(self.clone, "origin/feature")
        self.assertEqual(self._rev("origin/feature"), newer)

    def test_local_refs_and_unknown_remotes_are_not_fetched(self):
        for head in (None, "HEAD", "main", "nowhere/feature",
                     self._rev("HEAD")):
            self.assertFalse(review_mod._ensure_head_fresh(self.clone, head))
        with self.assertRaises(AssertionError):
            self._rev("origin/feature")

    def test_a_missing_remote_branch_exits_2(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod._ensure_head_fresh(self.clone, "origin/no-such")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("could not fetch origin/no-such", err.getvalue())

    def test_a_ref_whose_commit_is_gone_is_named_with_the_way_out(self):
        newer = _commit(self.upstream, "c.txt", "c\n")
        lost = self.clone / ".git" / "refs" / "remotes" / "origin" / "lo;st"
        lost.write_text("12345678" * 5 + "\n")
        # A fetch that fails keeps the commits it got, so each has its own.
        _git(self.upstream, "update-ref", "refs/pull/7/head", self.head_sha)
        _git(self.upstream, "update-ref", "refs/merge-requests/7/head", newer)
        base = self._rev("HEAD")
        for what, fetch in (
                ("pull request #7", lambda: github_mod.ensure_commits(
                    self.clone, 7, base, self.head_sha)),
                ("MR !7", lambda: gitlab_mod.ensure_mr_commits(
                    self.clone, "", 7, base, newer)),
                ("origin/feature", lambda: review_mod._ensure_head_fresh(
                    self.clone, "origin/feature")),
                ("origin/main", lambda: review_mod._ensure_base_fresh(
                    self.clone, "origin/main", False)),
                ("origin/main", lambda: review_mod._ensure_base_fresh(
                    self.clone, "main", False))):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                fetch()
            self.assertIn("could not fetch %s" % what, err.getvalue())
            self.assertIn("`git update-ref -d "
                          "\"refs/remotes/origin/lo;st\"`", err.getvalue())
        _git(self.clone, "update-ref", "-d", "refs/remotes/origin/lo;st")
        self.assertTrue(
            review_mod._ensure_head_fresh(self.clone, "origin/feature"))

    def test_another_failed_fetch_of_a_request_keeps_the_words_of_git(self):
        base = self._rev("HEAD")
        for fetch in (
                lambda: github_mod.ensure_commits(
                    self.clone, 8, base, self.head_sha),
                lambda: gitlab_mod.ensure_mr_commits(
                    self.clone, "", 8, base, self.head_sha)):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                fetch()
            self.assertRegex(err.getvalue(), "find remote ref .*/8/head")

    def test_a_head_with_nothing_beyond_the_base_is_refused(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod._refuse_empty_head(self.clone, "origin/main",
                                          "origin/main")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("has no commits that are not in origin/main",
                      err.getvalue())
        review_mod._ensure_head_fresh(self.clone, "origin/feature")
        review_mod._refuse_empty_head(self.clone, "origin/main",
                                      "origin/feature")
        review_mod._refuse_empty_head(self.clone, "origin/main", None)

    def test_run_review_fetches_the_head_before_it_reads_it(self):
        calls = []
        real = review_mod._ensure_head_fresh
        self.addCleanup(setattr, review_mod, "_ensure_head_fresh", real)

        def spy(root, head):
            calls.append(head)
            return real(root, head)
        review_mod._ensure_head_fresh = spy
        try:
            review_mod.run_review(repo=self.clone, base="origin/main",
                                  head="origin/feature", dry_run=True)
        except SystemExit:
            pass
        self.assertEqual(calls, ["origin/feature"])
        self.assertEqual(self._rev("origin/feature"), self.head_sha)

    def test_run_review_refuses_a_pushed_head_equal_to_the_base(self):
        # A branch pushed with no commits of its own: the fetched head is
        # the base, and the review says so instead of a clean report.
        _git(self.upstream, "branch", "-q", "empty", "main")
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod.run_review(repo=self.clone, base="origin/main",
                                  head="origin/empty", dry_run=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("origin/empty has no commits", err.getvalue())

    def test_a_local_head_equal_to_the_base_is_still_reviewed(self):
        review_mod._ensure_head_fresh(self.clone, "main")
        review_mod.run_review(repo=self.clone, base="main", head="HEAD",
                              dry_run=True)

    def test_option_like_branch_names_are_never_fetched(self):
        # #167 review: "--upload-pack=..." must not reach git as an option.
        marker = Path(str(self.clone) + "-pwned")
        self.addCleanup(lambda: marker.exists() and marker.unlink())
        evil = "--upload-pack=touch " + marker.as_posix()
        for call in (
                lambda: review_mod._ensure_head_fresh(
                    self.clone, "origin/" + evil),
                lambda: review_mod._ensure_base_fresh(
                    self.clone, "origin/" + evil, False)):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                call()
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("does not name a branch git can fetch",
                          err.getvalue())
        self.assertFalse(marker.exists())
        self.assertIsNone(review_mod._fetch_args(self.clone, "-x", "main"))
        self.assertEqual(
            review_mod._fetch_args(self.clone, "origin", "feature"),
            ["fetch", "-q", "--", "origin",
             "+refs/heads/feature:refs/remotes/origin/feature"])

    def test_a_narrow_refspec_clone_still_gets_the_tracking_ref(self):
        _git(self.clone, "config", "remote.origin.fetch",
             "+refs/heads/main:refs/remotes/origin/main")
        review_mod._ensure_head_fresh(self.clone, "origin/feature")
        self.assertEqual(self._rev("origin/feature"), self.head_sha)

    def test_no_fetch_leaves_a_remote_head_alone(self):
        calls = []
        real = review_mod._ensure_head_fresh
        self.addCleanup(setattr, review_mod, "_ensure_head_fresh", real)
        review_mod._ensure_head_fresh = (
            lambda root, head: calls.append(head) or real(root, head))
        try:
            review_mod.run_review(repo=self.clone, base="origin/main",
                                  head="origin/main", dry_run=True,
                                  no_fetch=True)
        except SystemExit:
            pass
        self.assertEqual(calls, [])
        with self.assertRaises(AssertionError):
            self._rev("origin/feature")



class BranchKeyTest(unittest.TestCase):
    """#227: --branch names the state key, not the head."""

    setUp = FetchHeadTest.setUp

    def _refuse(self, branch, head):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod._refuse_branch_not_checked_out(
                self.clone, branch, head)
        self.assertEqual(ctx.exception.code, 2)
        return err.getvalue()

    def test_a_branch_other_than_the_checkout_is_refused(self):
        msg = self._refuse("feature", None)
        self.assertIn("--branch feature only names the state key", msg)
        self.assertIn("the checkout is main", msg)
        self.assertIn("--head origin/feature", msg)

    def test_the_checked_out_branch_an_explicit_head_or_none_pass(self):
        for branch, head in (("main", None), ("feature", "HEAD"),
                             ("feature", "origin/feature"), (None, None)):
            review_mod._refuse_branch_not_checked_out(
                self.clone, branch, head)

    def test_a_detached_checkout_keeps_the_key(self):
        _git(self.clone, "checkout", "-q", "--detach")
        review_mod._refuse_branch_not_checked_out(self.clone, "feature", None)

    def test_a_detached_checkout_refuses_a_known_branch_at_another_commit(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach")
        msg = self._refuse("feature", None)
        self.assertIn("the checkout is detached at %s"
                      % _git(self.clone, "rev-parse", "HEAD").strip()[:7], msg)
        self.assertIn("not at feature", msg)
        self.assertIn("--head origin/feature", msg)

    def test_a_detached_checkout_at_the_branch_tip_keeps_the_key(self):
        _git(self.clone, "checkout", "-q", "--detach")
        review_mod._refuse_branch_not_checked_out(self.clone, "main", None)
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "origin/feature")
        review_mod._refuse_branch_not_checked_out(self.clone, "feature", None)

    def test_run_review_refuses_a_detached_known_branch(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach")
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod.run_review(repo=self.clone, branch="feature",
                                  dry_run=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("only names the state key", err.getvalue())

    def test_changelog_names_the_detached_refusal(self):
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(
            "In a detached checkout, review --branch X without --head "
            "is refused",
            " ".join(text.split()))
        self.assertIn("a CI merge checkout of X",
                      " ".join(text.split()))

    def test_run_review_refuses_before_any_engine_call(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod.run_review(repo=self.clone, branch="feature",
                                  dry_run=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("only names the state key", err.getvalue())

    def test_qualified_names_of_the_checkout_pass(self):
        for branch in ("refs/heads/main", "origin/main"):
            review_mod._refuse_branch_not_checked_out(self.clone, branch, None)

    def test_a_remote_qualified_name_is_suggested_once(self):
        msg = self._refuse("origin/feature", None)
        self.assertIn("--head origin/feature (fetched", msg)
        self.assertNotIn("origin/origin", msg)

    def test_a_blank_branch_is_refused_as_blank(self):
        self.assertIn("--branch is blank", self._refuse("  ", None))

    def test_the_hint_names_the_remote_that_has_the_branch(self):
        # "fork" sorts first, but only origin has a copy of the branch.
        _git(self.clone, "remote", "add", "aaa-fork", str(self.upstream))
        _git(self.clone, "fetch", "-q", "origin", "feature")
        self.assertIn("--head origin/feature", self._refuse("feature", None))

    def test_the_hint_prefers_the_configured_upstream_remote(self):
        _git(self.clone, "remote", "add", "fork", str(self.upstream))
        _git(self.clone, "config", "branch.feature.remote", "fork")
        self.assertIn("--head fork/feature", self._refuse("feature", None))

    def test_no_remote_gives_a_placeholder(self):
        _git(self.clone, "remote", "remove", "origin")
        self.assertIn("--head <remote>/feature", self._refuse("feature", None))

    def test_a_failing_git_remote_gives_a_placeholder(self):
        from radarhound import gitutil

        real = gitutil.run

        def run(args, *a, **k):
            if args[:1] == ["remote"]:
                raise gitutil.GitError("no")
            return real(args, *a, **k)

        with mock.patch.object(gitutil, "run", run):
            msg = self._refuse("feature", None)
        self.assertIn("--head <remote>/feature", msg)

    def test_a_tag_named_like_the_branch_changes_nothing(self):
        _git(self.clone, "tag", "main")
        self.assertEqual(gitutil.checked_out_branch(self.clone), "main")
        for name in ("main", "refs/heads/main", "origin/main"):
            review_mod._refuse_branch_not_checked_out(self.clone, name, None)
        self.assertEqual(
            review_mod._move_base_hint(self.clone, "main", "origin/main", 0),
            "move it with `git merge --ff-only origin/main`")
        self.assertEqual(
            review_mod._update_hint(self.clone, "main", "origin", "main"),
            "run `git pull --ff-only` in that checkout")

    def test_a_detached_checkout_has_no_branch_name(self):
        _git(self.clone, "checkout", "-q", "--detach")
        with self.assertRaises(gitutil.GitError):
            gitutil.checked_out_branch(self.clone)

    def test_an_unreadable_checkout_passes(self):
        from radarhound import gitutil

        real = gitutil.run

        def run(args, *a, **k):
            if args[:1] == ["symbolic-ref"]:
                raise gitutil.GitError("no")
            return real(args, *a, **k)

        with mock.patch.object(gitutil, "run", run):
            review_mod._refuse_branch_not_checked_out(
                self.clone, "feature", None)

    def test_a_stale_local_branch_does_not_refuse_its_remote_copy(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "branch", "feature", "main")
        _git(self.clone, "checkout", "-q", "--detach", "origin/feature")
        review_mod._refuse_branch_not_checked_out(
            self.clone, "origin/feature", None)
        review_mod._refuse_branch_not_checked_out(
            self.clone, "feature", None)

    def test_a_ci_merge_checkout_of_the_branch_keeps_the_key(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _git(self.clone, "merge", "-q", "--no-ff", "--no-edit",
             "origin/feature")
        review_mod._refuse_branch_not_checked_out(
            self.clone, "feature", None)

    def test_a_merge_of_another_branch_is_still_refused(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _git(self.clone, "checkout", "-q", "-b", "other")
        _commit(self.clone, "c.txt", "c\n")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _git(self.clone, "merge", "-q", "--no-ff", "--no-edit", "other")
        msg = self._refuse("feature", None)
        self.assertIn("the checkout is detached at %s"
                      % _git(self.clone, "rev-parse", "HEAD").strip()[:7], msg)

    def test_a_shallow_ci_merge_checkout_keeps_the_key(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _git(self.clone, "merge", "-q", "--no-ff", "--no-edit",
             "origin/feature")
        merge = _git(self.clone, "rev-parse", "HEAD").strip()
        (Path(self.clone) / ".git" / "shallow").write_bytes(
            (merge + "\n").encode("ascii"))
        self.assertEqual(
            _git(self.clone, "rev-parse",
                 "--is-shallow-repository").strip(), "true")
        self.assertEqual(
            _git(self.clone, "rev-list", "--parents", "-n", "1",
                 merge).split(), [merge])
        review_mod._refuse_branch_not_checked_out(
            self.clone, "feature", None)

    def test_a_shallow_checkout_of_an_unrelated_commit_passes(self):
        # Its parents are hidden, so it cannot be told from a CI merge of
        # the branch; the same commit in a full clone is refused.
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _commit(self.clone, "d.txt", "d\n")
        sha = _git(self.clone, "rev-parse", "HEAD").strip()
        self.assertIn("the checkout is detached at %s" % sha[:7],
                      self._refuse("feature", None))
        (Path(self.clone) / ".git" / "shallow").write_bytes(
            (sha + "\n").encode("ascii"))
        review_mod._refuse_branch_not_checked_out(
            self.clone, "feature", None)

    def test_a_full_clone_plain_commit_is_still_refused_when_not_shallow(self):
        _git(self.clone, "fetch", "-q", "origin")
        _git(self.clone, "checkout", "-q", "--detach", "main")
        _commit(self.clone, "d.txt", "d\n")
        self.assertEqual(
            _git(self.clone, "rev-parse",
                 "--is-shallow-repository").strip(), "false")
        msg = self._refuse("feature", None)
        self.assertIn("the checkout is detached at %s"
                      % _git(self.clone, "rev-parse", "HEAD").strip()[:7], msg)

    def test_changelog_names_the_shallow_checkout(self):
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(
            "or a shallow checkout whose parents git cannot show, "
            "still keeps the key (#298)",
            " ".join(text.split()))


class CheckoutBehindTest(unittest.TestCase):
    setUp = FetchHeadTest.setUp

    def test_a_checkout_behind_its_upstream_is_named(self):
        _commit(self.upstream, "c.txt", "c\n")
        err = io.StringIO()
        with redirect_stderr(err):
            note = review_mod._warn_if_checkout_behind(self.clone)
        self.assertEqual(note, "the checkout main is 1 commit behind origin/main; reviewed the checkout as it is (run git pull, or pass --head refs/remotes/origin/main)")
        self.assertIn("radarhound: %s\n" % note, err.getvalue())

    def test_a_tag_named_like_the_branch_does_not_hide_the_note(self):
        _git(self.clone, "tag", "main")
        _commit(self.upstream, "c.txt", "c\n")
        with redirect_stderr(io.StringIO()):
            note = review_mod._warn_if_checkout_behind(self.clone)
        self.assertIn("the checkout main is 1 commit behind origin/main;", note)

    def test_the_upstream_fetch_is_quiet_and_bounded(self):
        _commit(self.upstream, "c.txt", "c\n")
        with mock.patch("radarhound.gitutil.run", wraps=gitutil.run) as run:
            with redirect_stderr(io.StringIO()):
                note = review_mod._warn_if_checkout_behind(self.clone)
        fetches = [c for c in run.call_args_list if c.args and c.args[0] and c.args[0][0] == "fetch"]
        self.assertEqual(len(fetches), 1)
        self.assertEqual(fetches[0].kwargs.get("timeout"), 60)
        self.assertEqual(fetches[0].kwargs.get("env", {}).get("GIT_TERMINAL_PROMPT"), "0")
        self.assertIn("1 commit behind origin/main", note)

    def test_a_local_branch_named_like_the_upstream_does_not_hide_the_note(self):
        _git(self.clone, "branch", "origin/main")
        _commit(self.upstream, "c.txt", "c\n")
        with redirect_stderr(io.StringIO()):
            note = review_mod._warn_if_checkout_behind(self.clone)
        self.assertEqual(note, "the checkout main is 1 commit behind origin/main; reviewed the checkout as it is (run git pull, or pass --head refs/remotes/origin/main)")

    def test_the_advised_head_names_the_upstream_not_a_local_branch(self):
        _git(self.clone, "branch", "origin/main")
        _commit(self.upstream, "c.txt", "c\n")
        with redirect_stderr(io.StringIO()):
            note = review_mod._warn_if_checkout_behind(self.clone)
        advised = note.rsplit("--head ", 1)[1].rstrip(")")
        tip = _git(self.upstream, "rev-parse", "HEAD").strip()
        got = _git(self.clone, "rev-parse", "--verify", advised + "^{commit}")
        self.assertEqual(got.strip(), tip)

    def test_a_non_heads_or_local_upstream_gives_no_fetch_and_no_note(self):
        _commit(self.upstream, "c.txt", "c\n")
        _git(self.clone, "config", "branch.main.merge", "refs/tags/xmain")
        self.assertIsNone(review_mod._warn_if_checkout_behind(self.clone))
        _git(self.clone, "config", "branch.main.merge", "refs/heads/main")
        _git(self.clone, "config", "branch.main.remote", ".")
        with mock.patch("radarhound.gitutil.run", wraps=gitutil.run) as run:
            note = review_mod._warn_if_checkout_behind(self.clone)
        self.assertIsNone(note)
        fetches = [c for c in run.call_args_list
                   if c.args and c.args[0] and c.args[0][0] == "fetch"]
        self.assertEqual(fetches, [])

    def test_an_up_to_date_or_detached_checkout_gives_no_note(self):
        self.assertIsNone(review_mod._warn_if_checkout_behind(self.clone))
        _commit(self.upstream, "c.txt", "c\n")
        _git(self.clone, "checkout", "-q", "--detach")
        self.assertIsNone(review_mod._warn_if_checkout_behind(self.clone))

    def test_a_failing_count_after_the_fetch_gives_no_note(self):
        _commit(self.upstream, "c.txt", "c\n")
        real = gitutil.run
        counts = []

        def fake(args, **kwargs):
            if args[:2] == ["rev-list", "--count"]:
                counts.append(args)
                raise gitutil.GitError("bad revision")
            return real(args, **kwargs)

        err = io.StringIO()
        with mock.patch("radarhound.gitutil.run", side_effect=fake), redirect_stderr(err):
            self.assertIsNone(review_mod._warn_if_checkout_behind(self.clone))
        self.assertEqual(len(counts), 1)
        self.assertEqual(err.getvalue(), "")

    def test_two_commits_behind_is_plural(self):
        _commit(self.upstream, "c.txt", "c\n")
        _commit(self.upstream, "d.txt", "d\n")
        err = io.StringIO()
        with redirect_stderr(err):
            note = review_mod._warn_if_checkout_behind(self.clone)
        self.assertIn("is 2 commits behind origin/main", note)

    def test_run_review_warns_when_the_checkout_is_behind(self):
        _commit(self.upstream, "c.txt", "c\n")
        err = io.StringIO()
        with redirect_stderr(err):
            try:
                review_mod.run_review(repo=self.clone, base="origin/main", dry_run=True)
            except SystemExit:
                pass
        self.assertIn("radarhound: the checkout main is 1 commit behind origin/main", err.getvalue())

    def test_no_fetch_and_an_explicit_head_skip_the_check(self):
        real = getattr(review_mod, "_warn_if_checkout_behind", None)
        self.addCleanup(setattr, review_mod, "_warn_if_checkout_behind", real)
        calls = []

        def spy(root):
            calls.append(root)
            if real is None:
                return None
            return real(root)

        review_mod._warn_if_checkout_behind = spy
        err = io.StringIO()
        with redirect_stderr(err):
            try:
                review_mod.run_review(repo=self.clone, base="origin/main", dry_run=True, no_fetch=True)
            except SystemExit:
                pass
        with redirect_stderr(err):
            try:
                review_mod.run_review(repo=self.clone, base="origin/main", head="HEAD", dry_run=True)
            except SystemExit:
                pass
        self.assertEqual(calls, [])

    def test_changelog_names_the_behind_warning(self):
        text = (Path(__file__).resolve().parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("A review of a checkout that is behind its upstream branch fetches the upstream", " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()

