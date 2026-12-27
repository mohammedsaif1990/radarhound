"""#231/#235: a review clone with only remote branches and a stale base."""

import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _empty_engines, _git, _make_repo, _payload_of,
    _write_config_canary)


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

    def test_head_already_in_the_upstream_says_so(self):
        self._stale_main_and_feat()
        _git(self.repo, "push", "origin", "feat:main")
        err = self._refused(head="feat")
        self.assertIn("feat is already in origin/main (merged?)", err)
        self.assertIn("--base <commit before the work>", err)
        self.assertNotIn("git branch -f", err)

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

    def test_the_swaps_reach_the_report(self):
        # #237 review: a stderr line alone left the saved report silent.
        self._stale_main_and_feat()
        _git(self.repo, "push", "origin", "feat")
        _git(self.repo, "checkout", "-q", "--detach")
        _git(self.repo, "branch", "-D", "feat")
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        from radarhound.review import run_review
        with redirect_stderr(io.StringIO()):
            info = run_review(repo=self.repo, head="feat",
                              engines=_empty_engines())
        note = _payload_of(info)["scope_note"]
        self.assertIn("--head feat reviewed as origin/feat", note)
        self.assertIn("base main is behind origin/main", note)
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("reviewed against origin/main", md)

    def test_a_checked_out_stale_base_is_refused_not_emptied(self):
        # #237 review: HEAD inside the upstream gave an empty range.
        self._stale_main_and_feat()
        _git(self.repo, "checkout", "-q", "main")
        err = self._refused()
        self.assertIn("`git merge --ff-only origin/main`", err)

    def test_a_full_ref_base_gets_the_short_name_in_the_hint(self):
        from radarhound.review import _move_base_hint
        hint = _move_base_hint(self.repo, "refs/heads/main", "origin/main", 0)
        self.assertIn("`git merge --ff-only origin/main`", hint)
        _git(self.repo, "checkout", "-q", "-b", "other")
        hint = _move_base_hint(self.repo, "refs/heads/main", "origin/main", 0)
        self.assertIn("`git branch -f main origin/main`", hint)

    def test_an_unknown_ahead_count_offers_no_branch_force(self):
        from radarhound.review import _move_base_hint
        hint = _move_base_hint(self.repo, "main", "origin/main", None)
        self.assertNotIn("branch -f", hint)
        self.assertNotIn("--ff-only", hint)

    def test_unfetched_base_note_shapes(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        from radarhound.review import _unfetched_base_note
        self.assertIn(
            "base spare/main was not fetched: spare is not a configured remote",
            _unfetched_base_note(self.repo, "spare/main"))
        self.assertIsNone(_unfetched_base_note(self.repo, "origin/main"))
        self.assertIsNone(_unfetched_base_note(self.repo, "main"))
        self.assertIsNone(_unfetched_base_note(self.repo, "spare/nope"))
        self.assertIsNone(
            _unfetched_base_note(self.repo, "refs/remotes/spare/main"))

    def test_a_tag_or_local_branch_of_the_same_name_gives_no_note(self):
        # git reads the tag, then the local branch, before the copied ref.
        from radarhound.review import _unfetched_base_note
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        for kind in ("tags", "heads"):
            ref = "refs/%s/spare/main" % kind
            with self.subTest(kind=kind):
                _git(self.repo, "update-ref", ref, "HEAD")
                self.assertIsNone(
                    _unfetched_base_note(self.repo, "spare/main"))
                _git(self.repo, "update-ref", "-d", ref)
                self.assertIn(
                    "base spare/main was not fetched",
                    _unfetched_base_note(self.repo, "spare/main"))

    def test_no_fetch_leaves_the_note_out_of_the_report(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        from radarhound.review import run_review
        with redirect_stderr(io.StringIO()):
            info = run_review(repo=self.repo, base="spare/main", head="feat",
                              no_fetch=True, engines=_empty_engines())
        self.assertNotIn("was not fetched",
                         str(_payload_of(info).get("scope_note")))
        self.assertNotIn("was not fetched",
                         Path(info["md"]).read_text(encoding="utf-8"))

    def test_unfetched_base_is_named_on_stderr(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        info, err = self._run(base="spare/main", head="feat")
        self.assertEqual([item.path for item in info["scope"].files], ["f.py"])
        self.assertIn(
            "radarhound: base spare/main was not fetched: spare is not "
            "a configured remote", err)

    def test_no_fetch_and_a_real_remote_print_no_note(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _info, err = self._run(
            base="spare/main", head="feat", no_fetch=True)
        self.assertNotIn("was not fetched", err)
        _info, err = self._run(base="origin/main", head="feat")
        self.assertNotIn("was not fetched", err)

    def test_unfetched_base_reaches_the_report(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        from radarhound.review import run_review
        with redirect_stderr(io.StringIO()):
            info = run_review(repo=self.repo, base="spare/main", head="feat",
                              engines=_empty_engines())
        self.assertIn("base spare/main was not fetched",
                      str(_payload_of(info).get("scope_note")))

    def test_changelog_names_the_unfetched_base(self):
        _git(self.repo, "update-ref", "refs/remotes/spare/main", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(
            "is now named on stderr and in the report as possibly behind "
            "its source", " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
