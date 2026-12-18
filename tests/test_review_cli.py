"""rh review (B1b): dry-run writes nothing, full run writes review files."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import gitutil
from radarhound.cli import main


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


def _make_repo_with_change():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-review-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feat")
    (repo / "code.py").write_text("print('hi')\n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-m", "add code")
    return repo


def _passing_canary():
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    return {
        "engine": "fake",
        "find": True,
        "write_blocked": True,
        "shell_blocked": True,
        "effort_names": [],
        "seconds": 0.1,
        "help_excerpt": "",
        "ts": "2026-01-01T00:00:00+00:00",
        "cmd_hash": _canary_mod.engine_cmd_hash(_Fake()),
    }


class ReviewCliTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo_with_change()
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.assertEqual(main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n',
            encoding="utf-8",
        )
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _passing_canary()}), encoding="utf-8")
        from radarhound import engines as engines_mod
        from radarhound.engines.fake import FakeEngine

        engines_mod.register("fake", FakeEngine(responses={
            "*": '{"done": true, "files_read": 1}\n'}))
        self.addCleanup(engines_mod.unregister, "fake")

    def _reviews(self):
        return sorted(
            p for p in
            (self.repo / ".radarhound" / "reviews").iterdir()
            if p.is_file())

    def test_dry_run_writes_nothing(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["review", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("chunks", out.getvalue())
        self.assertEqual(self._reviews(), [])
        state = json.loads(
            (self.repo / ".radarhound" / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state, {})

    def test_full_run_writes_review_and_state_then_rerun_skips(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["review"])
        self.assertEqual(code, 0)
        written = self._reviews()
        names = sorted(path.name for path in written)
        self.assertEqual(len(names), 2)
        stem = names[0][: -len(".json")]
        self.assertEqual(names, [stem + ".json", stem + ".md"])
        raw_dir = self.repo / ".radarhound" / "reviews" / (stem + ".raw")
        self.assertTrue(raw_dir.is_dir())
        self.assertTrue((raw_dir / "hunt-1.txt").is_file())
        payload = json.loads((self.repo / ".radarhound" / "reviews" / names[0]).read_text())
        self.assertEqual(payload["status"], "reviewed")
        self.assertEqual(payload["findings"], [])
        self.assertTrue(payload["decision"]["review"])
        self.assertTrue(payload["chunks"])
        self.assertIn("calls", payload)
        self.assertIn("budget_hit", payload)
        md_text = (self.repo / ".radarhound" / "reviews" / names[1]).read_text()
        self.assertIn("Radarhound review", md_text)
        self.assertIn("Walk-through", md_text)
        self.assertIn(str(self.repo / ".radarhound" / "reviews"), out.getvalue())

        head_sha = _git(self.repo, "rev-parse", "HEAD").strip()
        state = json.loads(
            (self.repo / ".radarhound" / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state.get("feat"), head_sha)

        calls = (self.repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertTrue(calls)
        self.assertEqual(json.loads(calls[0])["pass"], "hunt")

        # Second run with no new commits: nothing to review, exit 4
        # (#203), not a clean pass.
        err2 = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err2), \
                self.assertRaises(SystemExit) as raised:
            main(["review"])
        self.assertEqual(raised.exception.code, 4)
        self.assertIn("no new commits since the last review", err2.getvalue())

    def test_review_with_default_engines_and_no_canary_exits_3(self):
        other = Path(tempfile.mkdtemp(prefix="rh-test-review-nocan-")).resolve()
        self.addCleanup(shutil.rmtree, str(other), True)
        _git(other, "init", "-b", "main")
        _git(other, "config", "user.name", "RH Test")
        _git(other, "config", "user.email", "rh-test@example.com")
        (other / "base.txt").write_text("base\n", encoding="utf-8")
        _git(other, "add", "base.txt")
        _git(other, "commit", "-m", "base")
        _git(other, "checkout", "-b", "feat")
        (other / "code.py").write_text("print('hi')\n", encoding="utf-8")
        _git(other, "add", "code.py")
        _git(other, "commit", "-m", "add code")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                from radarhound.review import run_review

                run_review(repo=other)
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("rh canary", err.getvalue())

    def test_a_refused_review_says_no_report_was_written(self):
        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
            "radarhound.review.run_review", side_effect=SystemExit(2)
        ):
            with self.assertRaises(SystemExit) as raised:
                main(["review"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "radarhound: no report was written by this run", err.getvalue()
        )

    def test_a_git_error_also_says_no_report_was_written(self):
        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
            "radarhound.review.run_review",
            side_effect=gitutil.GitError("boom"),
        ):
            code = main(["review"])
        self.assertEqual(code, 2)
        self.assertEqual(
            err.getvalue(),
            "radarhound: git error: boom\n"
            "radarhound: no report was written by this run\n")

    def test_a_zero_system_exit_adds_no_line(self):
        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
            "radarhound.review.run_review", side_effect=SystemExit(0)
        ):
            with self.assertRaises(SystemExit) as raised:
                main(["review"])
        self.assertEqual(raised.exception.code, 0)
        self.assertNotIn("no report was written", err.getvalue())

    def test_a_system_exit_without_a_code_adds_no_line(self):
        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
            "radarhound.review.run_review", side_effect=SystemExit(None)
        ):
            with self.assertRaises(SystemExit) as raised:
                main(["review"])
        self.assertIsNone(raised.exception.code)
        self.assertNotIn("no report was written", err.getvalue())

    def test_changelog_names_the_no_report_line(self):
        text = (
            Path(__file__).resolve().parent.parent / "CHANGELOG.md"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "A refused review, for example one whose local base is behind, "
            "now says that no report was written",
            " ".join(text.split()),
        )


if __name__ == "__main__":
    unittest.main()

