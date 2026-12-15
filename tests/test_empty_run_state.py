"""Empty-run state (round 262, member core): empty ranges store nothing.

T1-T3 cover D1/D2. T4 has no test: D3 is a CHANGELOG text line.
"""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


class EmptyRunStateTest(unittest.TestCase):
    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-empty-run-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        (repo / "README.md").write_text("hello\n", encoding="utf-8")
        self._git(repo, "add", "README.md")
        self._git(repo, "commit", "-m", "docs")
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main
            main(["init"])
        finally:
            os.chdir(old)
        return repo

    def _state(self, repo):
        state_path = repo / ".radarhound" / "state.json"
        if not state_path.is_file():
            return {}
        return json.loads(state_path.read_text(encoding="utf-8"))

    def _run(self, repo, base, head):
        from radarhound.review import run_review
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return run_review(repo=repo, base=base, head=head, no_fetch=True)

    def test_empty_range_is_not_stored(self):
        repo = self._make_repo()
        info = self._run(repo, "HEAD", "HEAD")
        self.assertIsNotNone(info["md"])
        self.assertEqual(self._state(repo), {})

    def test_retry_after_an_empty_run_is_not_refused(self):
        repo = self._make_repo()
        self._run(repo, "HEAD", "HEAD")
        try:
            self._run(repo, "HEAD~1", "HEAD")
        except SystemExit as exc:
            self.fail("retry after empty run was refused: %s" % (exc,))
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        self.assertIn(head_sha, self._state(repo).values())

    def test_skipped_run_with_files_still_records_the_head(self):
        repo = self._make_repo()
        self._run(repo, "HEAD~1", "HEAD")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        self.assertIn(head_sha, self._state(repo).values())


if __name__ == "__main__":
    unittest.main()
