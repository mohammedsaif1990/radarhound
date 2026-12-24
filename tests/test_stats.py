"""Stats: canned files, rounds_avoided, trend delta, usage (B3)."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import lessons as lessons_mod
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


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-stats-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _review_payload(rid, status="reviewed", incremental=False,
                    minutes=2.0, calls=3, branch="feat"):
    return {
        "id": rid, "status": status, "head_sha": "h" * 40,
        "base_sha": "b" * 40, "range": "b..h", "range_from": "b" * 40,
        "incremental": incremental, "branch": branch,
        "scope": {}, "decision": {"review": status != "skipped",
                                  "depth": "light", "reason": "x"},
        "files": [], "chunks": [], "findings": [],
        "refuted": [], "suppressed": [], "still_open": [],
        "calls": {"count": calls, "seconds": 1.0},
        "engines": {}, "minutes": minutes, "budget_hit": None,
    }


def _finding_record(fp, status, review, paired=False):
    history = [{"review": review, "event": "raised"}]
    if paired:
        history.append({"review": "learn", "event": "bot_paired"})
    return {
        "fp": fp, "status": status, "first_review": review,
        "last_review": review, "severity": "Major", "file": "a.py",
        "line_start": 1, "title": "T", "body": "B",
        "anchor_text": "x", "anchor_sha1": "0" * 40,
        "lessons": [], "history": history,
    }


class StatsTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        base = self.repo / ".radarhound"
        (base / "config.toml").write_text(
            'router = "a"\nreview_round_minutes = 15\n'
            'paid_reviewer_monthly_usd = 60\npaid_reviewer_target_usd = 30\n'
            'replace_gate = 0.8\n',
            encoding="utf-8")
        (base / "reviews").mkdir(parents=True, exist_ok=True)
        (base / "reviews" / "20260101-000000-abc.json").write_text(
            json.dumps(_review_payload(
                "20260101-000000-abc", status="reviewed",
                minutes=2.0, calls=4)), encoding="utf-8")
        (base / "reviews" / "20260102-000000-def.json").write_text(
            json.dumps(_review_payload(
                "20260102-000000-def", status="skipped",
                incremental=True, minutes=0.0, calls=0)),
            encoding="utf-8")
        (base / "calls.jsonl").write_text(
            "\n".join([
                json.dumps({"ts": "2026-01-01T00:00:00+00:00",
                            "engine": "muse", "task_chars": 100,
                            "answer_chars": 50, "review_id": "r1",
                            "pass": "hunt"}),
                json.dumps({"ts": "2026-01-02T00:00:00+00:00",
                            "engine": "muse", "task_chars": 200,
                            "answer_chars": 100, "review_id": "r2",
                            "pass": "hunt"}),
            ]) + "\n", encoding="utf-8")
        from radarhound import findings as findings_mod

        findings_mod.save_store(base / "findings.jsonl", {
            "a" * 16: _finding_record("a" * 16, "accepted", "r1",
                                      paired=False),
            "b" * 16: _finding_record("b" * 16, "accepted", "r2",
                                      paired=True),
            "c" * 16: _finding_record("c" * 16, "open", "r1"),
        })
        lessons_mod.add_lesson(self.repo, "check", [], "Check rule.")
        lessons_mod.add_lesson(self.repo, "suppress", [], "Suppress rule.")
        lessons = lessons_mod.load_lessons(self.repo)
        lessons[1]["retired"] = "stale"
        lessons_mod.save_and_regenerate(self.repo, lessons)
        (base / "eval.jsonl").write_text(
            "\n".join([
                json.dumps({"ts": "2026-02-01T10:00:00+00:00",
                            "run_id": "r-old", "key": "k.json",
                            "mrs": ["1"], "memory": True,
                            "memory_dir": ".radarhound/memory",
                            "lessons_active": 1, "repeat": 1,
                            "per_mr": {}, "total_real": 10,
                            "total_score": 5.0, "recall": 0.5,
                            "minutes": 1.0, "calls": 2}),
                json.dumps({"ts": "2026-03-01T10:00:00+00:00",
                            "run_id": "r-new", "key": "k.json",
                            "mrs": ["1"], "memory": True,
                            "memory_dir": ".radarhound/memory",
                            "lessons_active": 2, "repeat": 1,
                            "per_mr": {}, "total_real": 10,
                            "total_score": 9.0, "recall": 0.9,
                            "minutes": 1.0, "calls": 2}),
            ]) + "\n", encoding="utf-8")

    def _run(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["stats"] + argv)
        return code, out.getvalue()

    def test_canned_counts(self):
        code, text = self._run([])
        self.assertEqual(code, 0)
        self.assertIn("reviews: 2", text)
        self.assertIn("skipped 1 by router a", text)
        self.assertIn("incremental reviews: 1", text)
        self.assertIn("calls avoided by skips", text)
        self.assertIn("estimate", text)
        self.assertIn("findings raised: 3", text)
        self.assertIn("findings accepted: 2", text)
        self.assertIn("findings open: 1", text)
        self.assertIn("lessons active:", text)
        self.assertIn("lessons retired:", text)
        self.assertIn("rounds avoided: 1", text)
        self.assertIn("minutes saved:", text)
        self.assertIn(
            "while the paid reviewer still runs, a finding it later also "
            "raised does not count", text)
        self.assertIn("pays off when recall >=", text)
        self.assertIn("met", text)
        self.assertIn("extra model cost: 0", text)

    def test_rounds_avoided_excludes_bot_paired(self):
        _code, text = self._run([])
        # Only r1 counts: r2's accepted finding has a bot_paired event.
        self.assertIn("rounds avoided: 1", text)

    def test_a_run_with_other_engines_is_left_out(self):
        line = {"ts": "2026-03-01T00:00:00", "run_id": "a", "key": "k",
                "recall": 0.5, "engines": {}}
        trial = dict(line, ts="2026-03-02T00:00:00", run_id="b", recall=1.0,
                     engines={"verify": "codex"})
        (self.repo / ".radarhound" / "eval.jsonl").write_text(
            "%s\n%s\n" % (json.dumps(line), json.dumps(trial)),
            encoding="utf-8")
        _code, text = self._run(["--trend"])
        self.assertIn("eval key k newest mean recall: 0.500", text)
        self.assertNotIn("trend 2026-03-02", text)

    def test_trend_delta(self):
        base = self.repo / ".radarhound"
        with open(base / "eval.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(
                {"ts": "2026-03-01T11:00:00+00:00", "run_id": "r-new2",
                 "key": "k.json", "mrs": ["1"], "memory": False,
                 "memory_dir": ".radarhound/memory",
                 "lessons_active": 0, "repeat": 1, "per_mr": {},
                 "total_real": 10, "total_score": 4.0, "recall": 0.4,
                 "minutes": 1.0, "calls": 2}) + "\n")
        _code, text = self._run(["--trend"])
        self.assertIn("trend 2026-03-01", text)
        self.assertIn("memory on", text)
        self.assertIn("memory off", text)
        self.assertIn("trend delta 2026-03-01", text)

    def test_usage_both_missing_prints_not_installed_twice(self):
        with mock.patch("shutil.which", return_value=None):
            _code, text = self._run(["--usage"])
        self.assertEqual(text.count("not installed"), 2)


if __name__ == "__main__":
    unittest.main()
