"""Missing --head commit ids are refused plainly (#283)."""

import io
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import gitutil
from radarhound import review as review_mod
from tests.test_fetch_scope_timing import _git, _make_repo


class MissingCommitTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_an_unknown_commit_is_refused_plainly(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod._refuse_missing_commit(self.repo, "1234567890ab")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(
            "commit 1234567890ab is not in this clone", err.getvalue())

    def test_run_review_refuses_before_git_s_raw_error(self):
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            review_mod.run_review(
                repo=self.repo, base=base, head="1234567890ab",
                no_fetch=True, dry_run=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("is not in this clone", err.getvalue())
        self.assertNotIn("ambiguous argument", err.getvalue())

    def test_an_unknown_commit_is_refused_before_any_fetch(self):
        with mock.patch.object(review_mod, "_ensure_head_fresh") as head, \
                mock.patch.object(review_mod, "_ensure_base_fresh") as base:
            with redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as ctx:
                review_mod.run_review(repo=self.repo, base="main",
                                      head="1234567890ab", dry_run=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("is not in this clone", err.getvalue())
        head.assert_not_called()
        base.assert_not_called()

    def test_known_commits_names_and_none_pass(self):
        sha = _git(self.repo, "rev-parse", "HEAD").strip()
        self.assertIsNone(
            review_mod._refuse_missing_commit(self.repo, sha))
        self.assertIsNone(
            review_mod._refuse_missing_commit(self.repo, sha[:12]))
        self.assertIsNone(
            review_mod._refuse_missing_commit(self.repo, "main"))
        self.assertIsNone(
            review_mod._refuse_missing_commit(self.repo, None))

    def test_an_ambiguous_commit_id_is_named_as_such(self):
        real = gitutil.run
        commit, tag, blob = ("1234567" + c * 33 for c in "abc")

        def fake(args, **kwargs):
            if args[:3] == ["rev-parse", "--verify", "-q"]:
                if args[3] in (commit + "^{commit}", tag + "^{commit}"):
                    return commit + "\n"
                raise gitutil.GitError("no commit")
            if args == ["rev-parse", "--disambiguate=1234567"]:
                return "\n".join((commit, blob, tag)) + "\n"
            return real(args, **kwargs)

        err = io.StringIO()
        with mock.patch("radarhound.gitutil.run", side_effect=fake):
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                review_mod._refuse_missing_commit(self.repo, "1234567")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("commit 1234567 is ambiguous; 2 commits or tags in this clone start with it", err.getvalue())
        self.assertNotIn("is not in this clone", err.getvalue())

    def test_git_reads_an_annotated_tag_id_as_its_commit(self):
        # Why a tag counts as a match for a short commit id.
        _git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
             "tag", "-a", "v1", "-m", "v1")
        tag = _git(self.repo, "rev-parse", "refs/tags/v1").strip()
        head = _git(self.repo, "rev-parse", "v1^{commit}").strip()
        self.assertNotEqual(tag, head)
        self.assertIsNone(review_mod._refuse_missing_commit(self.repo, tag))

    def test_changelog_names_the_missing_commit_message(self):
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("says the commit is not in this clone",
                      " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
