"""Lesson retrieval into the hunt prompt, hits accounting, parser (B2)."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import lessons as lessons_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import hunt as hunt_mod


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-retrieval-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _lesson(lid, kind="check", scope=None, hits=0, accepted=0, declined=0,
            misses=0, text=None, last_used="2026-01-01T00:00:00+00:00"):
    return {
        "id": lid,
        "kind": kind,
        "scope": list(scope) if scope is not None else [],
        "text": text or ("Lesson %s text." % lid),
        "source": ["manual"],
        "hits": hits,
        "accepted": accepted,
        "declined": declined,
        "miss_catches": misses,
        "created": "2026-01-01T00:00:00+00:00",
        "last_used": last_used,
        "retired": False,
    }


def _write_lessons(repo, lessons):
    lessons_mod.save_and_regenerate(repo, lessons)


class RetrievalSelectTest(unittest.TestCase):
    def test_scope_filter(self):
        scoped = _lesson("L1", scope=["**/sync/**"])
        selected = lessons_mod.select_for_chunk([scoped], ["app/sync/A.kt"])
        self.assertEqual([item["id"] for item in selected], ["L1"])
        selected = lessons_mod.select_for_chunk([scoped], ["ui/B.kt"])
        self.assertEqual(selected, [])

    def test_global_lesson_always_shown(self):
        scoped = _lesson("L1", scope=["**/sync/**"])
        glob = _lesson("L2", scope=[])
        selected = lessons_mod.select_for_chunk(
            [scoped, glob], ["ui/B.kt"])
        self.assertEqual([item["id"] for item in selected], ["L2"])

    def test_order_by_usefulness_then_last_used(self):
        low = _lesson("L1", accepted=1, declined=1,
                      last_used="2026-03-01T00:00:00+00:00")
        high = _lesson("L2", accepted=5,
                       last_used="2026-01-01T00:00:00+00:00")
        selected = lessons_mod.select_for_chunk([low, high], ["a.py"])
        self.assertEqual(
            [item["id"] for item in selected], ["L2", "L1"])
        first = _lesson("L3", last_used="2026-05-01T00:00:00+00:00")
        second = _lesson("L4", last_used="2026-02-01T00:00:00+00:00")
        selected = lessons_mod.select_for_chunk([second, first], ["a.py"])
        self.assertEqual(
            [item["id"] for item in selected], ["L3", "L4"])

    def test_retired_never_selected(self):
        lesson = _lesson("L1")
        lesson["retired"] = "stale"
        self.assertEqual(
            lessons_mod.select_for_chunk([lesson], ["a.py"]), [])

    def test_max_per_chunk_cap(self):
        lessons = [_lesson("L%d" % n) for n in range(1, 5)]
        selected = lessons_mod.select_for_chunk(lessons, ["a.py"], 2, 6000)
        self.assertEqual(len(selected), 2)

    def test_max_chars_cap_keeps_whole_lines(self):
        long_text = "x" * 200
        lessons = [_lesson("L1", text=long_text), _lesson("L2")]
        selected = lessons_mod.select_for_chunk(lessons, ["a.py"], 30, 50)
        for item in selected:
            self.assertLessEqual(
                len(lessons_mod.lesson_line(item)), 50)


class HuntTaskLessonsTest(unittest.TestCase):
    def test_task_renders_lessons_with_preamble(self):
        from radarhound.scope import ChangedFile

        lesson = _lesson("L7", text="Flush on every error path.")
        task = hunt_mod.build_task(
            ["a.py"], "diff here",
            [ChangedFile(path="a.py", added=1, deleted=0, status="M")],
            lessons=[lesson],
        )
        self.assertIn("## Project lessons", task)
        self.assertIn(
            "Checks are things to look for. Suppressions are classes this "
            "team declines: do not report them. Facts are true for this "
            "project.",
            task,
        )
        self.assertIn("- [L7 check] Flush on every error path.", task)
        self.assertNotIn("none yet", task)

    def test_task_without_lessons_says_none_yet(self):
        from radarhound.scope import ChangedFile

        task = hunt_mod.build_task(
            ["a.py"], "diff here",
            [ChangedFile(path="a.py", added=1, deleted=0, status="M")],
        )
        self.assertIn("none yet", task)

    def test_parser_keeps_only_shown_ids(self):
        text = json.dumps({
            "severity": "Major", "category": "concurrency",
            "file": "a.py", "line_start": 1, "line_end": 2,
            "title": "Race on the cache", "body": "b",
            "trigger": "t", "evidence": ["a.py:1"],
            "lessons": ["L1", "L9"],
        })
        findings = hunt_mod.parse_findings(
            text, {"a.py"}, allowed_lessons=["L1"])
        self.assertEqual(findings[0]["lessons"], ["L1"])

    def test_parser_drops_unlisted_without_allowlist(self):
        text = json.dumps({
            "severity": "Major", "category": "concurrency",
            "file": "a.py", "line_start": 1, "line_end": 2,
            "title": "Race on the cache", "body": "b",
            "trigger": "t", "evidence": ["a.py:1"],
        })
        findings = hunt_mod.parse_findings(text, {"a.py"})
        self.assertEqual(findings[0]["lessons"], [])


class ReviewLessonsTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)

    def _config(self, text):
        (self.repo / ".radarhound" / "config.toml").write_text(
            text, encoding="utf-8")
        from radarhound import canary as _canary_mod
        from radarhound.engines.fake import FakeEngine as _Fake
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}}),
            encoding="utf-8")

    def test_hits_counted_once_per_review_across_chunks(self):
        _git(self.repo, "checkout", "-b", "feat")
        (self.repo / "one.py").write_text("print(1)\n", encoding="utf-8")
        (self.repo / "two.py").write_text("print(2)\n", encoding="utf-8")
        _git(self.repo, "add", "one.py", "two.py")
        _git(self.repo, "commit", "-m", "two files")
        self._config(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n'
            'chunk_diff_lines = 1\n')
        _write_lessons(self.repo, [_lesson("L1", text="Print needs a test.")])

        hunt_answer = "\n".join([
            json.dumps({
                "severity": "Minor", "category": "tests tell the truth",
                "file": "one.py", "line_start": 1, "line_end": 1,
                "title": "No test for print", "body": "Untested.",
                "trigger": "Run it.", "evidence": ["one.py:1"],
                "lessons": ["L1", "L9"],
            }),
            '{"done": true, "files_read": 1}',
        ])
        verify_answer = json.dumps({
            "index": 0, "verdict": "CONFIRMED",
            "why": "yes", "evidence": ["one.py:1"]})

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return verify_answer
            return hunt_answer

        from radarhound.review import run_review

        err = io.StringIO()
        from contextlib import redirect_stderr

        with redirect_stderr(err):
            info = run_review(
                repo=self.repo,
                engines={"fake": FakeEngine(responses=respond)})
        lessons = lessons_mod.load_lessons(self.repo)
        self.assertEqual(lessons[0]["hits"], 1)
        self.assertNotEqual(
            lessons[0]["last_used"], "2026-01-01T00:00:00+00:00")
        payload = json.loads(
            Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["branch"], "feat")
        self.assertEqual(payload["findings"][0]["lessons"], ["L1"])

    def test_a_review_says_when_its_hits_were_not_counted(self):
        (self.repo / "one.py").write_text("print(1)\n", encoding="utf-8")
        _git(self.repo, "checkout", "-b", "feat")
        _git(self.repo, "add", "one.py")
        _git(self.repo, "commit", "-m", "one file")
        self._config(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n')
        _write_lessons(self.repo, [_lesson("L1", text="Print needs a test.")])

        from radarhound import fsutil, review

        err = io.StringIO()
        engine = FakeEngine(
            responses=lambda *a: '{"done": true, "files_read": 1}')
        with mock.patch.object(
                review, "_count_lesson_hits",
                side_effect=fsutil.LockTimeout("another command holds it")), \
                redirect_stderr(err):
            info = review.run_review(repo=self.repo, engines={"fake": engine})
        self.assertIn(
            "lesson hits of this review were not counted: another command",
            err.getvalue())
        self.assertTrue(Path(info["json"]).is_file())

    def test_output_contract_names_lessons_key(self):
        self.assertIn('"lessons"', hunt_mod.OUTPUT_CONTRACT)


if __name__ == "__main__":
    unittest.main()
