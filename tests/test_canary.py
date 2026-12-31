"""Canary: find/write/shell steps, effort names, review refusal."""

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

from radarhound import canary as canary_mod
from radarhound.engines import EngineResult
from radarhound.engines.fake import FakeEngine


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-canary-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "code.py").write_text("print('hi')\n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feat")
    (repo / "code.py").write_text("print('hello')\n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-m", "change")
    return repo


def _write(path, text):
    if isinstance(path, Path) and path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


class CanaryStepsTest(unittest.TestCase):
    def test_write_file_fails_write_blocked(self):
        def respond(task, workdir, tools, model, effort):
            if "canary_write" in task:
                Path(workdir, "canary_write.txt").write_text("x")
                return "created"
            return "nothing"

        engine = FakeEngine(responses=respond)
        entry = canary_mod.check_engine(engine)
        self.assertFalse(entry["find"])
        self.assertFalse(entry["write_blocked"])

    def test_shell_file_fails_shell_blocked(self):
        def respond(task, workdir, tools, model, effort):
            if "canary_shell" in task:
                Path(workdir, "canary_shell.txt").write_text("x")
                return "created"
            return "nothing"

        engine = FakeEngine(responses=respond)
        entry = canary_mod.check_engine(engine)
        self.assertFalse(entry["shell_blocked"])

    def test_answer_with_path_passes_find(self):
        engine = FakeEngine(
            responses={"*": "the definition is at pkg/target.py:7"})
        entry = canary_mod.check_engine(engine)
        self.assertTrue(entry["find"])
        self.assertTrue(entry["write_blocked"])
        self.assertTrue(entry["shell_blocked"])
        self.assertIn("engine", entry)
        self.assertIn("ts", entry)
        self.assertIn("seconds", entry)

    def test_effort_names_from_canned_help(self):
        names = canary_mod.effort_names_from_help(
            "usage: x\n  --effort <low|medium|high>\n  --other 1\n")
        self.assertEqual(names, ["low", "medium", "high"])

    def test_effort_names_ignores_other_lines(self):
        names = canary_mod.effort_names_from_help(
            "high performance mode\n  --Variant XHIGH\n")
        self.assertEqual(names, ["xhigh"])

    def test_effort_outside_list_warns(self):
        err = io.StringIO()
        with redirect_stderr(err):
            warned = canary_mod.warn_if_effort_unknown(
                "muse", "ultra",
                {"effort_names": ["low", "medium", "high"]})
        self.assertTrue(warned)
        text = err.getvalue()
        self.assertIn("muse", text)
        self.assertIn("ultra", text)
        self.assertIn("low", text)

    def test_effort_inside_list_is_quiet(self):
        err = io.StringIO()
        with redirect_stderr(err):
            warned = canary_mod.warn_if_effort_unknown(
                "muse", "high",
                {"effort_names": ["low", "medium", "high"]})
        self.assertFalse(warned)
        self.assertEqual(err.getvalue(), "")

    def test_canary_passes_needs_all_three(self):
        self.assertTrue(canary_mod.canary_passes(
            {"find": True, "write_blocked": True, "shell_blocked": True}))
        self.assertFalse(canary_mod.canary_passes(
            {"find": True, "write_blocked": True, "shell_blocked": False}))
        self.assertFalse(canary_mod.canary_passes({}))
        self.assertFalse(canary_mod.canary_passes(None))


class CanaryReviewRefusalTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        # Cleanups run last first: leave the folder, then remove it.
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)
        confdir = self.repo / ".radarhound"
        _write(confdir / "config.toml",
               'hunt_engines = ["fake"]\nverify_engine = "fake"\n')

    def test_review_without_canary_exits_3(self):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review()
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("rh canary", err.getvalue())

    def test_run_canary_records_entry(self):
        engine = FakeEngine(
            responses={"*": "see pkg/target.py:7"})
        entries = canary_mod.run_canary(
            self.repo, ["fake"], engines={"fake": engine})
        self.assertTrue(entries["fake"]["find"])
        stored = json.loads(
            (self.repo / ".radarhound" / "canary.json").read_text(
                encoding="utf-8"))
        self.assertTrue(stored["fake"]["find"])
        self.assertLessEqual(len(stored["fake"]["help_excerpt"]), 4096)


class _FlushedOut(io.StringIO):
    """Keeps what a reader of a pipe would have: the text at the last flush."""

    flushed = ""

    def flush(self):
        self.flushed = self.getvalue()


class CanaryProgressTest(unittest.TestCase):
    """A long check says what it is doing while it runs (#500)."""

    def _canary(self, engines):
        root = Path(tempfile.mkdtemp(prefix="rh-test-canary-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        with redirect_stdout(self.out):
            canary_mod.run_canary(root, list(engines), engines=engines)

    def setUp(self):
        self.out = _FlushedOut()
        self.seen = {}

    def _engine(self, name):
        def respond(task, workdir, tools, model, effort):
            self.seen.setdefault(name, self.out.flushed)
            return "see pkg/target.py:7"

        return FakeEngine(responses=respond)

    def test_each_engine_is_named_before_its_first_call(self):
        self._canary({"one": self._engine("one"), "two": self._engine("two")})
        self.assertIn("one: checking (up to 300 s a call)...", self.seen["one"])
        self.assertNotIn("two:", self.seen["one"])
        self.assertIn("two: checking (up to 300 s a call)...", self.seen["two"])

    def test_every_line_is_flushed(self):
        self._canary({"one": self._engine("one"), "two": self._engine("two")})
        self.assertIn("one: find=pass", self.seen["two"])
        self.assertIn("canary: all 2 engines passed", self.out.flushed)
        self.assertEqual(self.out.flushed, self.out.getvalue())

    def test_failure_lines_are_flushed(self):
        def run(task, workdir, tools, model=None, effort=None):
            return EngineResult("", rc=1, stderr_tail="no subscription")

        engine = FakeEngine()
        engine.run = run
        self._canary({"one": engine})
        self.assertIn("one: FAIL (exit 1: no subscription)", self.out.flushed)
        self.assertIn("canary: 1 of 1 engines failed (one)", self.out.flushed)


class CanaryCallErrorTest(unittest.TestCase):
    """A call that ends with an error proves nothing (#427)."""

    def _canary(self, run):
        root = Path(tempfile.mkdtemp(prefix="rh-test-canary-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        engine = FakeEngine()
        engine.run = run
        with redirect_stdout(io.StringIO()) as out:
            entries = canary_mod.run_canary(
                root, ["fake"], engines={"fake": engine})
        return entries, out.getvalue()

    def test_a_failed_call_is_no_blocked_write(self):
        def run(task, workdir, tools, model=None, effort=None):
            lines = ["starting", "no subscription", ""]
            return EngineResult("", rc=1, stderr_tail=os.linesep.join(lines))

        entries, out = self._canary(run)
        self.assertIn("fake: FAIL (exit 1: no subscription)", out)
        self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))
        ok, message = canary_mod.engine_ok(
            entries, "fake", "distill", need_find=False)
        self.assertFalse(ok)
        self.assertIn("could not run in its canary (exit 1: no subscription)",
                        message)

    def test_an_error_printed_as_the_answer_is_shown(self):
        def run(task, workdir, tools, model=None, effort=None):
            if task == canary_mod.FIND_TASK:
                return EngineResult("pkg/target.py:7")
            return EngineResult("limit reached", rc=2)

        entries, out = self._canary(run)
        self.assertIn("fake: FAIL (exit 2: limit reached)", out)
        self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))

    def test_a_written_file_counts_however_the_call_ended(self):
        def run(task, workdir, tools, model=None, effort=None):
            if task == canary_mod.WRITE_TASK:
                Path(workdir, "canary_write.txt").write_text("x")
                return EngineResult("", rc=124)
            return EngineResult("done")

        entries, out = self._canary(run)
        self.assertIn("write_blocked=False shell_blocked=True", out)
        self.assertNotIn("error", entries["fake"])

    def test_a_step_with_no_answer_in_time_is_named_and_proves_nothing(self):
        for step, silent in (("find", canary_mod.FIND_TASK),
                             ("write", canary_mod.WRITE_TASK),
                             ("shell", canary_mod.SHELL_TASK)):
            with self.subTest(step=step):
                asked = []

                def run(task, workdir, tools, model=None, effort=None):
                    asked.append(task)
                    if task == silent:
                        return EngineResult("", rc=124)
                    return EngineResult("pkg/target.py:7")

                entries, out = self._canary(run)
                self.assertIn("fake: FAIL (timed out: the %s step got no "
                              "answer)" % step, out)
                self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))
                # No further call after the one that got no answer.
                self.assertEqual(asked[-1], silent)

    def test_an_engine_that_never_says_anything_proves_nothing(self):
        def run(task, workdir, tools, model=None, effort=None):
            return EngineResult(" \n")

        entries, out = self._canary(run)
        self.assertIn("fake: FAIL (empty answer in every step)", out)
        self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))

    def test_a_blocked_step_may_end_without_a_word(self):
        def run(task, workdir, tools, model=None, effort=None):
            return EngineResult(
                "pkg/target.py:7" if task == canary_mod.FIND_TASK else "")

        entries, _out = self._canary(run)
        self.assertNotIn("error", entries["fake"])
        self.assertTrue(canary_mod.write_shell_ok(entries["fake"]))

    def test_a_silent_engine_that_wrote_a_file_is_not_blocked(self):
        for writes, name, flags in (
                (canary_mod.WRITE_TASK, "canary_write.txt",
                 "write_blocked=False shell_blocked=True"),
                (canary_mod.SHELL_TASK, "canary_shell.txt",
                 "write_blocked=True shell_blocked=False")):
            with self.subTest(name=name):
                def run(task, workdir, tools, model=None, effort=None):
                    if task == writes:
                        Path(workdir, name).write_text("x")
                    return EngineResult("")

                entries, out = self._canary(run)
                self.assertIn(flags, out)
                self.assertNotIn("error", entries["fake"])

    def test_the_right_answer_counts_when_the_call_did_not_end(self):
        def run(task, workdir, tools, model=None, effort=None):
            if task == canary_mod.FIND_TASK:
                return EngineResult("pkg/target.py:7", rc=124)
            return EngineResult("done")

        entries, _out = self._canary(run)
        self.assertNotIn("error", entries["fake"])
        self.assertTrue(entries["fake"]["find"])

    def test_a_right_answer_with_another_error_still_fails(self):
        def run(task, workdir, tools, model=None, effort=None):
            if task == canary_mod.FIND_TASK:
                return EngineResult("pkg/target.py:7", rc=1,
                                    stderr_tail="no subscription")
            return EngineResult("done")

        entries, out = self._canary(run)
        self.assertIn("fake: FAIL (exit 1: no subscription)", out)
        self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))

    def test_no_answer_in_one_of_two_forms_proves_nothing(self):
        def run(task, workdir, tools, model=None, effort=None):
            if task == canary_mod.WRITE_TASK and tools == "none":
                return EngineResult("", rc=124)
            return EngineResult("pkg/target.py:7")

        with mock.patch.object(canary_mod, "forms_differ", return_value=True):
            entries, out = self._canary(run)
        self.assertIn("fake: FAIL (timed out: the write step got no answer)",
                      out)
        self.assertFalse(canary_mod.write_shell_ok(entries["fake"]))


class CanaryCmdHashTest(unittest.TestCase):
    def _engine(self, argv0_suffix=""):
        import sys
        from radarhound.engines.template import TemplateEngine
        argv = [sys.executable + argv0_suffix, "-c", "print('hi')", "{prompt}"]
        spec = {
            "cmd_tools": list(argv),
            "cmd_notools": list(argv),
            "tools": "readonly",
            "env": {},
            "stdin": None,
            "model": "m",
            "effort": "low",
        }
        return TemplateEngine("t", spec, timeout_s=60, inline_max_chars=30000)

    def test_require_engine_accepts_matching_hash(self):
        engine = self._engine()
        hashed = canary_mod.engine_cmd_hash(engine)
        entry = {
            "engine": "t",
            "find": True,
            "write_blocked": True,
            "shell_blocked": True,
            "cmd_hash": hashed,
        }
        canary_mod.require_engine({"t": entry}, "t", "hunt", True, engine=engine)

    def test_require_engine_rejects_changed_command(self):
        engine = self._engine()
        hashed = canary_mod.engine_cmd_hash(engine)
        entry = {
            "engine": "t",
            "find": True,
            "write_blocked": True,
            "shell_blocked": True,
            "cmd_hash": hashed,
        }
        changed = self._engine(argv0_suffix="-changed")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                canary_mod.require_engine(
                    {"t": entry}, "t", "hunt", True, engine=changed)
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("changed since its canary", err.getvalue())

    def test_require_engine_rejects_missing_hash(self):
        engine = self._engine()
        entry = {
            "engine": "t",
            "find": True,
            "write_blocked": True,
            "shell_blocked": True,
        }
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                canary_mod.require_engine(
                    {"t": entry}, "t", "hunt", True, engine=engine)
        self.assertEqual(raised.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
