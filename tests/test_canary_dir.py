"""#302: the refusal for a missing canary names the directory."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import config as config_mod
from radarhound import gitutil
from radarhound import review as review_mod
from tests.test_canary import _git, _make_repo, _write
from tests.test_resume import _payload, _question


class CanaryDirNoteTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.old_cwd = Path.cwd()
        # Cleanups run last to first: leave the folder, then remove it
        # (Windows keeps a folder that is some process's current one).
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(os.chdir, self.old_cwd)
        os.chdir(self.repo)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)
        _write(self.repo / ".radarhound" / "config.toml",
               'hunt_engines = ["fake"]\nverify_engine = "fake"\n')

    def _refusal(self, run=review_mod.run_review):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run()
        self.assertEqual(raised.exception.code, 3)
        return err.getvalue()

    def _sibling(self, canary):
        """Another worktree of the repo with this canary result."""
        parent = Path(tempfile.mkdtemp(prefix="rh-test-canary-dir-"))
        self.addCleanup(shutil.rmtree, str(parent), True)
        other = parent / "sibling-tree"
        _git(self.repo, "worktree", "add", "-b", "sibling", str(other))
        _write(other / ".radarhound" / "canary.json",
               json.dumps({"fake": canary}))
        return other

    def test_the_refusal_names_the_directory(self):
        text = self._refusal()
        self.assertIn("kept per directory", text)
        self.assertIn(".radarhound/canary.json", text)
        self.assertIn(self.repo.name, text)
        self.assertNotIn("has a passing one", text)
        self.assertIn("run `rh canary", text)

    def test_the_refusal_names_a_worktree_with_a_passing_canary(self):
        self._sibling({"find": True, "write_blocked": True,
                       "shell_blocked": True})
        text = self._refusal()
        self.assertIn("sibling-tree", text)
        self.assertIn("has a passing one", text)

    def test_a_worktree_with_a_failed_canary_is_not_named(self):
        self._sibling({"find": False, "write_blocked": True,
                       "shell_blocked": True})
        text = self._refusal()
        self.assertIn("kept per directory", text)
        self.assertNotIn("sibling-tree", text)
        self.assertNotIn("has a passing one", text)

    def test_the_directory_is_named_when_worktrees_cannot_be_listed(self):
        real_run = gitutil.run

        def run(args, *rest, **kwargs):
            if list(args[:2]) == ["worktree", "list"]:
                raise gitutil.GitError("no worktree list")
            return real_run(args, *rest, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            text = self._refusal()
        self.assertIn(self.repo.name, text)
        self.assertIn(".radarhound/canary.json); run `rh canary", text)

    def test_the_home_folder_is_masked_in_both_directories(self):
        other = self._sibling({"find": True, "write_blocked": True,
                               "shell_blocked": True})
        for home, shown in ((self.repo.parent, self.repo),
                            (other.parent.resolve(), other)):
            with self.subTest(shown=shown.name), mock.patch.object(
                    Path, "home", return_value=home):
                text = self._refusal()
                self.assertRegex(text, r"~[\\/]+" + shown.name)
                self.assertNotIn(str(home) + os.sep + shown.name, text)

    def test_a_resumed_review_names_the_directory(self):
        _write(self.repo / ".radarhound" / "config.toml",
               'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
               'hunt_mode = "questions"\n')
        head = _git(self.repo, "rev-parse", "HEAD").strip()
        base = _git(self.repo, "rev-parse", "main").strip()
        source = _payload(
            "20260102-000000-%s" % head[:7], head=head, range_from=base,
            base_sha=base, chunks=[{"files": ["code.py"], "diff_lines": 2}],
            questions=[_question(1, "failed")])
        _write(self.repo / ".radarhound" / "reviews"
               / (source["id"] + ".json"), json.dumps(source))
        text = self._refusal(
            lambda: review_mod.run_review(repo=self.repo, resume=True))
        self.assertIn("kept per directory", text)
        self.assertIn(self.repo.name, text)

    def test_an_eval_review_names_the_directory(self):
        head = _git(self.repo, "rev-parse", "HEAD").strip()
        base = _git(self.repo, "rev-parse", "main").strip()
        cfg = config_mod.load(self.repo)
        text = self._refusal(
            lambda: review_mod.run_eval_review(self.repo, base, head, cfg))
        self.assertIn("kept per directory", text)
        self.assertIn(self.repo.name, text)


if __name__ == "__main__":
    unittest.main()
