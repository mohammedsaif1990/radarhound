"""#302: the refusal for a missing canary names the directory."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import config as config_mod
from radarhound import gitutil
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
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
        self.assertIn("same engine command, for 30 days, and when git does "
                      "not track that file)", text)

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


class AdoptCanaryTest(unittest.TestCase):
    """#329: a passing result of another worktree counts here too."""

    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.cfg = config_mod.load(self.repo)
        self.cfg.hunt_engines = ["claude"]
        self.cfg.verify_engine = self.cfg.classifier_engine = "claude"
        self.cfg.ask_engine = self.cfg.triage_engine = "claude"
        self.cfg.distill_engine = "claude"

    def _entry(self, days=1, **changes):
        when = datetime.now(timezone.utc) - timedelta(days=days)
        entry = {"engine": "claude", "find": True, "write_blocked": True,
                 "shell_blocked": True, "ts": when.isoformat(),
                 "cmd_hash": canary_mod.current_cmd_hash(
                     "claude", cfg=self.cfg)}
        entry.update(changes)
        return entry

    def _save(self, folder, entry):
        _write(folder / ".radarhound" / "canary.json",
               json.dumps({"claude": entry}))

    def _sibling(self, name, entry):
        parent = Path(tempfile.mkdtemp(prefix="rh-test-canary-dir-"))
        self.addCleanup(shutil.rmtree, str(parent), True)
        other = parent / name
        _git(self.repo, "worktree", "add", "-b", name, str(other))
        self._save(other, entry)
        return other

    def _adopt(self):
        err = io.StringIO()
        with redirect_stderr(err):
            review_mod._adopt_canary(self.repo, self.cfg)
        return err.getvalue(), canary_mod.read_canary(self.repo)

    def test_the_newest_passing_result_is_taken_over(self):
        self._sibling("older-tree", self._entry(days=9))
        newest = self._entry(days=2)
        self._sibling("newer-tree", newest)
        self._sibling("oldest-tree", self._entry(days=20))
        text, own = self._adopt()
        self.assertEqual(text.count("claude passed its canary in "), 1)
        self.assertIn("newer-tree", text)
        self.assertEqual(own["claude"]["ts"], newest["ts"])
        self.assertIn("newer-tree", own["claude"]["worktree"])
        self.assertEqual(
            review_mod._engines_without_canary(self.cfg, own), [])
        self.assertEqual(self._adopt(), ("", own))

    def test_a_result_that_does_not_count_is_left(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        other = self._sibling("sibling-tree", self._entry())
        for changes in ({"cmd_hash": "other command"}, {"cmd_hash": None},
                        {"find": False}, {"write_blocked": False},
                        {"shell_blocked": False}, {"ts": None},
                        {"ts": "yesterday"}, {"ts": "2026-12-01T10:00:00"},
                        {"ts": future.isoformat()},
                        {"days": canary_mod.ADOPT_MAX_DAYS + 1}):
            with self.subTest(changes=changes):
                self._save(other, self._entry(**changes))
                self.assertEqual(self._adopt(), ("", {}))
        for content in ("[]", "{", '{"claude": 1}'):
            with self.subTest(content=content):
                _write(other / ".radarhound" / "canary.json", content)
                self.assertEqual(self._adopt(), ("", {}))

    def test_a_result_that_git_tracks_is_left(self):
        other = self._sibling("sibling-tree", self._entry())
        _git(other, "add", "-f", ".radarhound/canary.json")
        self.assertEqual(self._adopt(), ("", {}))

    def _track(self, folder, mode, path):
        """Put ``path`` into the index of ``folder``, not on the disk."""
        kind = "HEAD" if mode == "160000" else "HEAD:code.py"
        sha = _git(folder, "rev-parse", kind).strip()
        _git(folder, "update-index", "--add", "--cacheinfo",
             "%s,%s,%s" % (mode, sha, path))

    def test_a_tracked_way_to_the_result_is_left(self):
        # What a branch can bring without the plain file name: a link or a
        # submodule named .radarhound, or the folder in another case.
        other = self._sibling("sibling-tree", self._entry())
        own = self.repo / ".radarhound" / "canary.json"
        for mode, path in (("120000", ".radarhound"),
                           ("160000", ".radarhound"),
                           ("120000", ".RadarHound"),
                           ("100644", ".RadarHound/canary.json"),
                           ("100644", ".radarhound/CANARY.json")):
            with self.subTest(mode=mode, path=path):
                own.unlink(missing_ok=True)
                _git(other, "read-tree", "HEAD")
                self._track(other, mode, path)
                self.assertEqual(self._adopt(), ("", {}))

    def test_another_tracked_file_there_does_not_matter(self):
        other = self._sibling("sibling-tree", self._entry())
        self._track(other, "100644", ".radarhound/config.toml")
        self._track(other, "100644", ".radarhound-notes")
        self._track(other, "100644", "docs/.radarhound/canary.json")
        text, own = self._adopt()
        self.assertIn("sibling-tree", text)
        self.assertTrue(own["claude"]["find"])

    def test_a_failed_result_of_this_directory_stays(self):
        self._sibling("sibling-tree", self._entry())
        for changes in ({"write_blocked": False},
                        {"find": False, "cmd_hash": None}):
            with self.subTest(changes=changes):
                failed = self._entry(**changes)
                self._save(self.repo, failed)
                self.assertEqual(self._adopt(), ("", {"claude": failed}))
        # The command changed since: that result says nothing any more.
        self._save(self.repo, self._entry(cmd_hash="old", find=False))
        text, own = self._adopt()
        self.assertIn("sibling-tree", text)
        self.assertTrue(own["claude"]["find"])

    def test_config_set_takes_it_over_too(self):
        from radarhound import cli

        self._sibling("sibling-tree", self._entry())
        err = io.StringIO()
        with redirect_stderr(err):
            cli._warn_engine_without_canary(
                self.repo, "hunt_engines", ["claude"])
        self.assertEqual(err.getvalue(), "")
        self.assertIn("claude", canary_mod.read_canary(self.repo))

    def test_a_review_in_a_new_worktree_runs(self):
        other = self._sibling("sibling-tree", self._entry())
        old_cwd = Path.cwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.repo)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)
        config = self.repo / ".radarhound" / "config.toml"
        _write(config, "".join(
            '%s = "claude"\n' % key for key in (
                "verify_engine", "classifier_engine", "ask_engine",
                "triage_engine", "distill_engine"))
            + 'hunt_engines = ["claude"]\n')
        self.cfg = config_mod.load(self.repo)
        self._save(other, self._entry())
        err = io.StringIO()
        engine = FakeEngine(responses=lambda *_args: "[]")
        engine.spec = self.cfg.engines["claude"]
        with redirect_stderr(err):
            info = review_mod.run_review(
                repo=self.repo, engines={"claude": engine})
        self.assertIn("claude passed its canary in ", err.getvalue())
        self.assertTrue(info["json"])


if __name__ == "__main__":
    unittest.main()
