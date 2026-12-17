"""B25: a run stops scheduling after N engine calls fail in a row.

``Budget`` gains ``fail_streak_limit``/``fail_streak``/``note_outcome``;
every pass-side finished call feeds the streak, and ``check()`` returns
"engine failing: ..." once the streak reaches the limit. Config gains
``engine_fail_streak = 6`` (0 = off).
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

from radarhound import budget as budget_mod
from radarhound import config as config_mod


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


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


class FailStreakTest(unittest.TestCase):
    def test_three_failures_hit_limit(self):
        budget = budget_mod.Budget(100, 60, fail_streak_limit=3)
        self.assertIsNone(budget.check())
        budget.note_outcome(1, 0)
        budget.note_outcome(1, 0)
        budget.note_outcome(1, 0)
        reason = budget.check()
        self.assertTrue(reason.startswith("engine failing: 3"))

    def test_success_resets_streak(self):
        budget = budget_mod.Budget(100, 60, fail_streak_limit=3)
        budget.note_outcome(1, 0)
        budget.note_outcome(1, 0)
        budget.note_outcome(0, 10)
        budget.note_outcome(1, 0)
        budget.note_outcome(1, 0)
        self.assertIsNone(budget.check())

    def test_empty_answer_counts_as_failed(self):
        budget = budget_mod.Budget(100, 60, fail_streak_limit=1)
        budget.note_outcome(0, 0)
        reason = budget.check()
        self.assertTrue(reason.startswith("engine failing"))

    def test_zero_limit_is_off(self):
        budget = budget_mod.Budget(100, 60, fail_streak_limit=0)
        for _ in range(10):
            budget.note_outcome(1, 0)
        self.assertIsNone(budget.check())


class ConfigB25Test(unittest.TestCase):
    def test_default_is_six(self):
        self.assertEqual(config_mod.default_config().engine_fail_streak, 6)

    def test_load_zero_from_toml(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b25-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, "engine_fail_streak = 0\n")
        self.assertEqual(config_mod.load(repo).engine_fail_streak, 0)

    def test_key_in_type_map_and_toml(self):
        import tomllib

        self.assertIn("engine_fail_streak", config_mod._KNOWN_TYPES)
        self.assertEqual(config_mod._KNOWN_TYPES["engine_fail_streak"], "int")
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["engine_fail_streak"], 6)


class FailStreakEndToEndTest(unittest.TestCase):
    N_FILES = 8

    def _repo(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b25-")).resolve()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        for idx in range(self.N_FILES):
            (repo / ("mod%d.py" % idx)).write_text(
                "VALUE = %d\nprint(VALUE)\nprint(VALUE + 1)\n" % idx,
                encoding="utf-8",
            )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "base")
        _git(repo, "checkout", "-b", "feat")
        for idx in range(self.N_FILES):
            (repo / ("mod%d.py" % idx)).write_text(
                "VALUE = %d\nprint(VALUE)\nprint(VALUE + 2)\n" % idx,
                encoding="utf-8",
            )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "head change")
        return repo

    def test_an_eval_review_stops_after_the_streak(self):
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        from radarhound.review import run_eval_review

        repo = self._repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        base = _git(repo, "rev-parse", "main").strip()
        head = _git(repo, "rev-parse", "feat").strip()
        fake = FakeEngine(responses={"*": ""})
        (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(fake)}}),
            encoding="utf-8")
        cfg = config_mod.default_config()
        cfg.hunt_engines = ["fake"]
        cfg.verify_engine = "fake"
        cfg.hunt_mode = "sweep"
        cfg.parallel = 1
        cfg.engine_fail_streak = 3
        cfg.chunk_diff_lines = 1
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                out = run_eval_review(str(repo), base, head, cfg,
                                      engines={"fake": fake},
                                      memory_lessons=[])
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(out["status"], "incomplete")

    def test_run_stops_scheduling_after_streak(self):
        from radarhound import canary as canary_mod
        from radarhound import engines as engines_mod
        from radarhound.cli import main as cli_main
        from radarhound.engines import EngineResult
        from radarhound.review import run_review

        class FailingStub:
            name = "stub"

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name=None):
                self.calls.append(task)
                return EngineResult(text="", seconds=0.0, rc=1)

        stub = FailingStub()
        repo = self._repo()
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertEqual(cli_main(["init"]), 0)
        _write_config(
            repo,
            'hunt_engines = ["stub"]\nverify_engine = "stub"\n'
            'hunt_mode = "sweep"\nparallel = 1\n'
            'engine_fail_streak = 3\nchunk_diff_lines = 1\n',
        )
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"stub": {
                "engine": "stub", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(stub)}}),
            encoding="utf-8")
        engines_mod.register("stub", stub)
        self.addCleanup(engines_mod.unregister, "stub")
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                info = run_review()
        # Eight sweep chunks is the full plan; the streak caps the stub at
        # 3 calls (plus slack for calls already in flight).
        self.assertLessEqual(len(stub.calls), 3 + 2)
        self.assertEqual(info["status"], "incomplete")
        self.assertTrue(
            (info["budget_hit"] or "").startswith("engine failing"))


if __name__ == "__main__":
    unittest.main()
