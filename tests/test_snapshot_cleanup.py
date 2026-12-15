"""Snapshot cleanup (B1b carry-over): a failed __enter__ leaks no dirs."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import gitutil
from radarhound.snapshot import Snapshot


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-snapclean-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "file.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-m", "v1")
    return repo


def _temp_leftovers():
    base = Path(tempfile.gettempdir())
    return {
        path.name
        for path in base.iterdir()
        if path.name.startswith(("rh-snap-", "rh-idx-"))
    }


class SnapshotCleanupTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_failed_enter_leaves_no_temp_dirs(self):
        root = tempfile.mkdtemp(prefix="rh-test-snapclean-root-")
        self.addCleanup(shutil.rmtree, root, True)
        with mock.patch.object(tempfile, "tempdir", root):
            before = _temp_leftovers()
            with self.assertRaises(gitutil.GitError):
                with Snapshot(self.repo, head="nonexistent-ref-xyz"):
                    pass
            after = _temp_leftovers()
            self.assertEqual(before, after)
            self.assertEqual(before, set())


if __name__ == "__main__":
    unittest.main()
