"""#302: the refusal for a missing canary names the directory."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from tests.test_canary import _git, _make_repo, _write


class CanaryDirNoteTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)
        _write(self.repo / ".radarhound" / "config.toml",
               'hunt_engines = ["fake"]\nverify_engine = "fake"\n')

    def _refusal(self):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review()
        self.assertEqual(raised.exception.code, 3)
        return err.getvalue()

    def test_the_refusal_names_the_directory(self):
        text = self._refusal()
        self.assertIn("kept per directory", text)
        self.assertIn(".radarhound/canary.json", text)
        self.assertIn(self.repo.name, text)
        self.assertNotIn("has a passing one", text)
        self.assertIn("run `rh canary", text)

    def test_the_refusal_names_a_worktree_with_a_passing_canary(self):
        parent = Path(tempfile.mkdtemp(prefix="rh-test-canary-dir-"))
        self.addCleanup(shutil.rmtree, str(parent), True)
        other = parent / "sibling-tree"
        _git(self.repo, "worktree", "add", "-b", "sibling", str(other))
        (other / ".radarhound").mkdir(exist_ok=True)
        (other / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "find": True, "write_blocked": True,
                "shell_blocked": True}}), encoding="utf-8")
        text = self._refusal()
        self.assertIn("sibling-tree", text)
        self.assertIn("has a passing one", text)


if __name__ == "__main__":
    unittest.main()
