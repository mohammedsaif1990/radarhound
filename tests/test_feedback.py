"""Feedback: accept/decline/miss, counters, unknown fp, distill trigger (B2)."""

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

from radarhound import feedback as feedback_mod
from radarhound import findings as findings_mod
from radarhound import lessons as lessons_mod
from radarhound.cli import main
from radarhound.engines import fake as fake_mod
from radarhound.engines import register, unregister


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-feedback-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _finding_record(fp, lessons):
    return {
        "fp": fp,
        "status": "open",
        "first_review": "r1",
        "last_review": "r1",
        "severity": "Major",
        "file": "a.py",
        "line_start": 2,
        "title": "Stale cache key reused",
        "body": "The key is not invalidated.",
        "anchor_text": "x = 1",
        "anchor_sha1": "0" * 40,
        "lessons": list(lessons),
        "history": [{"review": "r1", "event": "raised"}],
    }


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        lessons_mod.add_lesson(
            self.repo, "check", [], "Invalidate the cache key.")

    def _store(self, fp, lessons):
        findings_mod.save_store(
            self.repo / ".radarhound" / "findings.jsonl",
            {fp: _finding_record(fp, lessons)})

    def _stores(self):
        return (findings_mod.load_store(
                    self.repo / ".radarhound" / "findings.jsonl"),
                feedback_mod.load_feedback(self.repo),
                lessons_mod.load_lessons(self.repo))

    def test_accept_updates_status_history_and_lesson(self):
        self._store("a" * 16, ["L1"])
        item = feedback_mod.record_feedback(
            self.repo, "a" * 16, "accept", "looks right")
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual(store["a" * 16]["status"], "accepted")
        self.assertEqual(
            store["a" * 16]["history"][-1],
            {"review": "feedback", "event": "accepted"})
        self.assertEqual(item["kind"], "accepted")
        self.assertEqual(item["source"], "fp:%s" % ("a" * 16))
        self.assertEqual(item["lessons"], ["L1"])
        self.assertFalse(item["distilled"])
        lesson = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(lesson["accepted"], 1)

    def test_fixed_sets_fixed_status_but_accepted_kind(self):
        self._store("b" * 16, ["L1"])
        item = feedback_mod.record_feedback(self.repo, "b" * 16, "fixed")
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual(store["b" * 16]["status"], "fixed")
        self.assertEqual(item["kind"], "accepted")

    def test_decline_updates_declined_counter(self):
        self._store("c" * 16, ["L1"])
        item = feedback_mod.record_feedback(
            self.repo, "c" * 16, "decline", "by design")
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual(store["c" * 16]["status"], "declined")
        self.assertEqual(item["reason"], "by design")
        lesson = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(lesson["declined"], 1)

    def test_a_verdict_whose_save_failed_counts_once_when_repeated(self):
        fp = "e" * 16
        for first, broken in (
                (None, (feedback_mod, "append_feedback")),
                ("accept", (feedback_mod, "save_feedback")),
                (None, (lessons_mod, "save_lessons")),
                ("accept", (lessons_mod, "save_lessons")),
                (None, (lessons_mod, "regenerate_md")),
                ("accept", (lessons_mod, "regenerate_md")),
                (None, (findings_mod, "save_store")),
                ("accept", (findings_mod, "save_store"))):
            with self.subTest(first=first, broken=broken[1]):
                self._store(fp, ["L1"])
                lessons = lessons_mod.load_lessons(self.repo)
                lessons[0].update(accepted=5, declined=5)
                lessons_mod.save_lessons(self.repo, lessons)
                feedback_mod.save_feedback(self.repo, [])
                if first:
                    feedback_mod.apply_verdict(self.repo, fp, first)
                before = self._stores()
                with mock.patch.object(*broken, side_effect=OSError("full")):
                    with self.assertRaises(OSError):
                        feedback_mod.apply_verdict(self.repo, fp, "decline")
                after = self._stores()
                # The finding is marked last, when its verdict is saved.
                self.assertEqual(after[0], before[0])
                if broken[1] not in ("regenerate_md", "save_store"):
                    self.assertEqual(after, before)
                feedback_mod.apply_verdict(self.repo, fp, "decline")
                self.assertEqual(self._stores()[0][fp]["status"], "declined")
                lesson = lessons_mod.load_lessons(self.repo)[0]
                self.assertEqual((lesson["accepted"], lesson["declined"]),
                                 (5, 6))
                self.assertEqual(
                    [item["kind"] for item in
                     feedback_mod.load_feedback(self.repo)
                     if not item.get("superseded")], ["declined"])

    def test_a_verdict_without_lessons_is_stored(self):
        self._store("f" * 16, [])
        feedback_mod.apply_verdict(self.repo, "f" * 16, "decline")
        store, items, _lessons = self._stores()
        self.assertEqual(store["f" * 16]["status"], "declined")
        self.assertEqual([item["kind"] for item in items], ["declined"])

    def test_a_lesson_that_never_helped_retires(self):
        lessons = lessons_mod.load_lessons(self.repo)
        lessons[0]["hits"] = 10
        lessons_mod.save_lessons(self.repo, lessons)
        self._store("f" * 16, ["L1"])
        feedback_mod.apply_verdict(self.repo, "f" * 16, "decline")
        self.assertTrue(lessons_mod.load_lessons(self.repo)[0]["retired"])

    def test_unknown_fp_exits_2_naming_it(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                feedback_mod.record_feedback(
                    self.repo, "d" * 16, "accept")
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("d" * 16, err.getvalue())

    def test_miss_item_appended(self):
        item = feedback_mod.record_miss(
            self.repo, "a.py", "Lost update here", "body text", "Major")
        self.assertEqual(item["kind"], "miss")
        self.assertIsNone(item["fp"])
        items = feedback_mod.load_feedback(self.repo)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0]["distilled"])

    def test_cli_feedback_and_miss(self):
        self._store("e" * 16, ["L1"])
        self.assertEqual(
            main(["feedback", "e" * 16, "accept",
                  "--reason", "yes"]), 0)
        items = feedback_mod.load_feedback(self.repo)
        self.assertEqual(items[0]["kind"], "accepted")
        self.assertEqual(
            main(["feedback", "--miss", "--file", "a.py",
                  "--title", "Lost update"]), 0)
        self.assertEqual(feedback_mod.load_feedback(self.repo)[1]["kind"],
                         "miss")

    def test_cli_miss_needs_file_and_title(self):
        self.assertEqual(main(["feedback", "--miss", "--file", "a.py"]), 2)

    def test_cli_fp_and_verb_required_without_miss(self):
        self.assertEqual(main(["feedback", "abc"]), 2)
        self.assertEqual(
            main(["feedback", "--miss", "--file", "a.py", "--title", "t",
                  "abc", "accept"]), 2)

    def test_distillation_triggered_at_fifth_undistilled(self):
        engine = fake_mod.FakeEngine(responses={
            "Feedback items": (
                '{"op":"skip","items":[0,1,2,3,4]}\n{"done": true}\n'),
        })
        register("opencode", engine)
        self.addCleanup(unregister, "opencode")
        import json as _json
        _canary = self.repo / ".radarhound" / "canary.json"
        from radarhound import canary as _canary_mod
        from radarhound.engines.fake import FakeEngine as _Fake
        _canary.write_text(_json.dumps({"opencode": {
            "engine": "opencode", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [],
            "seconds": 0.1, "help_excerpt": "",
            "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}}),
            encoding="utf-8")
        _cfg_path = self.repo / ".radarhound" / "config.toml"
        _cfg_text = _cfg_path.read_text(encoding="utf-8")
        self.assertIn('distill_engine = "claude"', _cfg_text)
        _cfg_text = _cfg_text.replace(
            'distill_engine = "claude"', 'distill_engine = "opencode"')
        self.assertIn('distill_engine = "opencode"', _cfg_text)
        _cfg_path.write_text(_cfg_text, encoding="utf-8")
        for number in range(4):
            feedback_mod.record_miss(
                self.repo, "a.py", "Miss %d" % number)
        self.assertEqual(len(engine.calls), 0)
        feedback_mod.record_miss(self.repo, "a.py", "Miss 4")
        self.assertEqual(len(engine.calls), 1)
        self.assertTrue(all(
            item["distilled"]
            for item in feedback_mod.load_feedback(self.repo)))


if __name__ == "__main__":
    unittest.main()
