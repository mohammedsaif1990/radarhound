"""Scope: merge-base range, incremental range, --full, renames."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import scope


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-scope-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit(repo, name, content):
    (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD").strip()


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_merge_base_range(self):
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "b.txt", "b\n")
        result = scope.resolve(self.repo, "main", "feat", False, {})
        self.assertFalse(result.incremental)
        expect_base = _git(self.repo, "merge-base", "main", "feat").strip()
        self.assertEqual(result.base_sha, expect_base)
        self.assertEqual(result.range_from, expect_base)
        self.assertEqual([item.path for item in result.files], ["b.txt"])

    def test_a_missing_target_branch_is_named_not_exit_128(self):
        # #88: the review failed with git's raw "merge-base ... exit 128".
        from radarhound import config, gitutil

        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "b.txt", "b\n")
        (self.repo / ".radarhound").mkdir()
        (self.repo / ".radarhound" / "config.toml").write_text(
            'target_branch = "develop"\n', encoding="utf-8")
        config._WARNED.clear()
        config._CHECKED_TARGETS.clear()
        self.addCleanup(config._WARNED.clear)
        self.addCleanup(config._CHECKED_TARGETS.clear)
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(gitutil.GitError) as raised:
                scope.resolve(self.repo, None, "feat", False, {})
        text = str(raised.exception)
        self.assertIn("target_branch 'develop' is not a branch, tag or "
                      "commit in this clone; branches: feat, main", text)
        self.assertIn("rh config set target_branch", text)
        with self.assertRaises(gitutil.GitError) as raised:
            scope.resolve(self.repo, "nope", "feat", False, {})
        self.assertIn("--base 'nope' is not", str(raised.exception))

    def _no_merge_base(self, shallow):
        """The error of a head that shares no commit with main."""
        from radarhound import gitutil

        _git(self.repo, "checkout", "--orphan", "orphan")
        head = _commit(self.repo, "z.txt", "z\n")
        if shallow:
            (self.repo / ".git" / "shallow").write_bytes(
                (head + "\n").encode("ascii"))
        with self.assertRaises(gitutil.GitError) as raised:
            scope.resolve(self.repo, "main", "orphan", False, {})
        text = str(raised.exception)
        self.assertIn("no merge base of --base 'main' and the head orphan "
                      "(%s)" % head[:7], text)
        return text

    def test_unrelated_histories_are_named(self):
        text = self._no_merge_base(shallow=False)
        self.assertIn("may share no history", text)
        self.assertNotIn("--unshallow", text)

    def test_no_merge_base_in_a_shallow_clone_names_the_fix(self):
        self.assertIn("git fetch --unshallow",
                      self._no_merge_base(shallow=True))

    def test_another_merge_base_failure_keeps_git_s_own_error(self):
        from radarhound import gitutil

        real = gitutil.run

        def run(args, **kwargs):
            if args[0] == "merge-base":
                raise gitutil.GitError("boom", returncode=128)
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            with self.assertRaises(gitutil.GitError) as raised:
                scope.resolve(self.repo, "main", "HEAD", False, {})
        self.assertEqual(str(raised.exception), "boom")

    def test_incremental_range_and_full_flag(self):
        _git(self.repo, "checkout", "-b", "feat")
        first = _commit(self.repo, "b.txt", "b\n")
        _commit(self.repo, "c.txt", "c\n")
        inc = scope.resolve(self.repo, "main", "feat", False, {"feat": first})
        self.assertTrue(inc.incremental)
        self.assertEqual(inc.range_from, first)
        self.assertEqual([item.path for item in inc.files], ["c.txt"])
        full = scope.resolve(self.repo, "main", "feat", True, {"feat": first})
        self.assertFalse(full.incremental)
        paths = sorted(item.path for item in full.files)
        self.assertEqual(paths, ["b.txt", "c.txt"])

    def test_non_ancestor_state_falls_back_to_merge_base(self):
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "b.txt", "b\n")
        _git(self.repo, "checkout", "main")
        _git(self.repo, "checkout", "-b", "other")
        other_sha = _commit(self.repo, "o.txt", "o\n")
        result = scope.resolve(
            self.repo, "main", "feat", False, {"feat": other_sha}
        )
        self.assertFalse(result.incremental)
        expect_base = _git(self.repo, "merge-base", "main", "feat").strip()
        self.assertEqual(result.range_from, expect_base)
        self.assertEqual([item.path for item in result.files], ["b.txt"])

    def test_rename_counted_once(self):
        _git(self.repo, "checkout", "-b", "feat")
        _git(self.repo, "mv", "a.txt", "renamed.txt")
        _git(self.repo, "commit", "-m", "rename")
        result = scope.resolve(self.repo, "main", "feat", False, {})
        self.assertEqual(len(result.files), 1)
        item = result.files[0]
        self.assertEqual(item.path, "renamed.txt")
        self.assertEqual(item.old_path, "a.txt")
        self.assertEqual(item.status, "R")

    def test_parse_numstat_rename_empty_path_field(self):
        raw = "0\t0\t\0a.txt\0r.txt\0" + "1\t2\tpath\0" + "-\t-\tbin.png\0"
        result = scope._parse_numstat(raw)
        self.assertEqual(
            result,
            {
                "r.txt": (0, 0, "a.txt"),
                "path": (1, 2, None),
                "bin.png": (0, 0, None),
            },
        )


if __name__ == "__main__":
    unittest.main()
