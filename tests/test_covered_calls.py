"""#383: a failed call that another engine made up for does not fail the
review, and a complete review that exits 1 says which step failed."""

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

from radarhound import budget as budget_mod
from radarhound import canary as canary_mod
from radarhound import config as config_mod
from radarhound import engines as engines_mod
from radarhound.chunking import Chunk
from radarhound.cli import main
from radarhound.engines import EngineResult
from radarhound.passes import hunt as hunt_mod
from radarhound.scope import ChangedFile, Scope

DONE = '{"done": true, "files_read": 1}'
CLAIMS = "\n".join(
    [json.dumps({"q": "claim %d" % line, "file": "a.py", "line": line,
                 "risk": 5, "lens": "", "look_at": []})
     for line in (1, 2)] + [DONE])


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s"
                             % (" ".join(args), proc.stderr))


def _step(task):
    for words, step in (("## Claims to triage", "triage"),
                        ("## Findings under review", "verify"),
                        ("The claim to check", "probe"),
                        ("checkable claim", "ask")):
        if words in task:
            return step
    return "hunt"


class _Engine:
    """Answers every step, but fails the steps named in ``fails``."""

    def __init__(self, name, fails=()):
        self.name = name
        self.spec = {"model": "m-" + name}
        self.fails = fails
        self.steps = []

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        step = _step(task)
        self.steps.append(step)
        if step in self.fails:
            return EngineResult(text="", seconds=0.01, rc=1,
                                stderr_tail="boom")
        return EngineResult(text=CLAIMS if step == "ask" else DONE,
                            seconds=0.01, rc=0, stderr_tail="")


class CoveredCallsTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(
            tempfile.mkdtemp(prefix="rh-test-covered-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        self._commit("a = 1\n")
        _git(self.repo, "checkout", "-b", "feat")
        self._commit("a = 2\nb = 3\n")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.repo)

    def _commit(self, text):
        (self.repo / "a.py").write_text(text, encoding="utf-8")
        _git(self.repo, "add", "a.py")
        _git(self.repo, "commit", "-m", "change")

    def _review(self, mode, first, second, triage=""):
        entries = {}
        for engine in (first, second):
            engines_mod.register(engine.name, engine)
            self.addCleanup(engines_mod.unregister, engine.name)
            entries[engine.name] = {
                "engine": engine.name, "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [], "seconds": 0.1,
                "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(engine)}
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            main(["init"])
            folder = self.repo / ".radarhound"
            (folder / "config.toml").write_text(
                'hunt_engines = ["a", "b"]\nverify_engine = "b"\n'
                'ask_engine = ""\nquestions_per_mr = 1\n'
                'hunt_mode = "%s"\ntriage_engine = "%s"\n'
                % (mode, triage), encoding="utf-8")
            (folder / "canary.json").write_text(json.dumps(entries),
                                                encoding="utf-8")
            code = main(["review"])
        return code, err.getvalue()

    def test_a_covered_call_does_not_fail_the_review(self):
        for mode, step in (("questions", "ask"), ("sweep", "hunt")):
            with self.subTest(mode=mode):
                shutil.rmtree(self.repo / ".radarhound", True)
                first = _Engine("a", (step,))
                second = _Engine("b")
                code, err = self._review(mode, first, second)
                self.assertIn(step, first.steps)
                self.assertIn(step, second.steps)
                self.assertNotRegex(err, r"\d calls failed")
                self.assertNotIn("exit code is 1", err)
                self.assertEqual(code, 0, err)

    def test_a_call_that_no_engine_answers_fails_the_review(self):
        code, err = self._review("sweep", _Engine("a", ("hunt",)),
                                 _Engine("b", ("hunt",)))
        self.assertEqual(code, 1)
        self.assertRegex(err, r"\d calls failed")
        self.assertNotIn("the review is complete", err)

    def test_a_failed_optional_step_is_named(self):
        code, err = self._review("questions", _Engine("a", ("triage",)),
                                 _Engine("b"), triage="a")
        self.assertEqual(code, 1, err)
        self.assertIn("radarhound: the review is complete, but the exit code "
                      "is 1 because of failed calls (triage)", err)

    def test_a_failed_call_is_named_by_its_stage_or_its_pass(self):
        info = {"status": "reviewed", "failed_calls": 3, "calls": [
            {"failed": True, "pass": "verify"}, {"failed": True}, "damaged",
            {"failed": True, "pass": "hunt", "stage": "group"},
            {"failed": False, "pass": "hunt"}]}
        for calls, named in ((info["calls"], "group, other, verify"),
                             (None, "other")):
            err = io.StringIO()
            with self.subTest(named=named), mock.patch(
                    "radarhound.review.run_review",
                    return_value=dict(info, calls=calls)), \
                    redirect_stderr(err):
                self.assertEqual(main(["review"]), 1)
                self.assertIn("because of failed calls (%s)\n" % named,
                              err.getvalue())


class RetryRecordTest(unittest.TestCase):
    def _records(self, answer, rc):
        folder = Path(tempfile.mkdtemp(prefix="rh-test-covered-"))
        self.addCleanup(shutil.rmtree, str(folder), True)
        cfg = config_mod.default_config()
        cfg.parallel = 1
        cfg.related_code = False
        scope = Scope(base_sha="b" * 40, head_sha="h" * 40,
                      range_from="b" * 40,
                      files=[ChangedFile(path="a.py", added=5, deleted=0,
                                         status="M")])
        second = _Engine("b")
        second.run = lambda *args, **kw: EngineResult(
            text=answer, seconds=0.01, rc=rc, stderr_tail="")
        _found, records = hunt_mod.run_hunt(
            [Chunk(files=["a.py"], diff_lines=5)], {"a.py": "diff"}, scope,
            _Engine("a", ("hunt",)), "a", cfg, folder,
            budget_mod.Budget(40, 30), folder / "calls.jsonl", "r1",
            fallback_engines=[("b", second)])
        return [(bool(item.get("failed")), bool(item.get("recovered")))
                for item in records]

    def test_only_an_answer_covers_the_failed_call(self):
        self.assertEqual(self._records(DONE, 0),
                         [(False, True), (False, False)])
        self.assertEqual(self._records("", 1), [(True, False), (True, False)])
        self.assertEqual(self._records("no json here", 0)[0], (True, False))


if __name__ == "__main__":
    unittest.main()
