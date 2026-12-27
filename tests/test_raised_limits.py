"""#501: the report says when the question limits are set above default."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import canary as canary_mod
from radarhound import engines as engines_mod
from radarhound.cli import main as cli_main
from radarhound.engines.fake import FakeEngine

_LINE = "Question limits raised:"


class RaisedLimitsHeaderTest(unittest.TestCase):
    def _report(self, settings, hunt_mode="questions"):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-501-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)

        def git(*args):
            subprocess.run(["git", *args], cwd=str(repo), check=True,
                           capture_output=True)

        git("init", "-b", "main")
        git("config", "user.name", "RH Test")
        git("config", "user.email", "rh-test@example.com")
        (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
        git("add", "app.py")
        git("commit", "-m", "base")
        git("checkout", "-b", "feat")
        (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
        git("add", "app.py")
        git("commit", "-m", "head change")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(repo)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "%s"\ngroup_findings = false\n%s'
            % (hunt_mode, settings), encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        engines_mod.register(
            "fake", FakeEngine(responses={"*": "plain prose, no json"}))
        self.addCleanup(engines_mod.unregister, "fake")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli_main(["review", "--base", "main", "--wait"])
        reports = list((repo / ".radarhound" / "reviews").glob("*.md"))
        self.assertEqual(len(reports), 1)
        text = reports[0].read_text(encoding="utf-8")
        # A review that was skipped, or ran in the other mode, has no line
        # whatever the limits are.
        self.assertIn("\nReason: review:", text)
        self.assertEqual(" ask=" in text, hunt_mode == "questions")
        return [line for line in text.splitlines() if line.startswith(_LINE)]

    def test_both_raised_limits_are_named(self):
        lines = self._report(
            "questions_per_mr = 1000\nquestions_per_file = 1000\n")
        self.assertEqual(lines, [
            _LINE + " questions_per_mr 1000 (default 15), "
            "questions_per_file 1000 (default 3). Each kept question can "
            "cost an engine call."])

    def test_one_raised_limit_is_named_alone(self):
        lines = self._report("questions_per_file = 4\n")
        self.assertEqual(lines, [
            _LINE + " questions_per_file 4 (default 3). Each kept question "
            "can cost an engine call."])

    def test_default_and_lowered_limits_add_no_line(self):
        self.assertEqual(
            self._report("questions_per_mr = 15\nquestions_per_file = 1\n"),
            [])

    def test_sweep_mode_asks_no_questions_and_adds_no_line(self):
        self.assertEqual(
            self._report("questions_per_mr = 1000\n", hunt_mode="sweep"), [])


if __name__ == "__main__":
    unittest.main()
