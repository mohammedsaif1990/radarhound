"""A review says when the computer slept while it ran."""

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

from radarhound import output as output_mod
from radarhound import sleepwatch
from radarhound.engines.fake import FakeEngine


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SleepWatchTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.watch = sleepwatch.SleepWatch(
            interval=5, threshold=30, clock=self.clock)
        self.watch.tick()

    def _tick_after(self, seconds):
        self.clock.now += seconds
        self.watch.tick()

    def test_regular_ticks_count_nothing(self):
        for _ in range(10):
            self._tick_after(5)
        self.assertEqual(self.watch.slept_seconds(), 0)

    def test_a_late_wake_up_under_load_is_not_a_sleep(self):
        self._tick_after(5 + 25)
        self.assertEqual(self.watch.slept_seconds(), 0)

    def test_gaps_are_added_up(self):
        self._tick_after(5 + 600)
        self._tick_after(5)
        self._tick_after(5 + 120)
        self.assertEqual(self.watch.slept_seconds(), 720)

    def test_last_wake_is_the_clock_reading_at_the_last_gap(self):
        self.assertIsNone(self.watch.last_wake())
        self._tick_after(5 + 600)
        woke = self.clock.now
        self._tick_after(5)
        self.assertEqual(self.watch.last_wake(), woke)

    def test_a_gap_the_thread_has_not_seen_yet_is_counted(self):
        # The review can ask right after wake-up, before the thread ticks.
        self.clock.now += 5 + 900
        self.assertEqual(self.watch.slept_seconds(), 900)
        # ... and the thread's own tick does not count it a second time.
        self._tick_after(5)
        self.assertEqual(self.watch.slept_seconds(), 900)

    def test_an_older_reading_never_moves_the_last_one_back(self):
        # Only the wall-clock fallback can go backwards. If the last
        # reading moved back with it, the next tick would count a gap
        # that never happened.
        self.clock.now -= 600
        self.watch.tick()
        self.clock.now += 600 + 5
        self.watch.tick()
        self.assertEqual(self.watch.slept_seconds(), 0)

    def test_the_default_clock_counts_up(self):
        clock = sleepwatch.steady_clock()
        first = clock()
        self.assertIsInstance(first, float)
        self.assertGreaterEqual(clock(), first)

    def test_the_default_clock_is_not_moved_by_a_time_change(self):
        # A forward correction of the system time must not read as sleep.
        with mock.patch.object(sleepwatch.time, "time",
                               side_effect=AssertionError("wall clock read")):
            clock = sleepwatch.steady_clock()
            if clock is sleepwatch.time.time:
                self.skipTest("no steady clock that counts sleep here")
            clock()

    def test_the_thread_starts_and_stops(self):
        with sleepwatch.SleepWatch(interval=0.01) as watch:
            thread = watch._thread
            self.assertTrue(thread.is_alive())
        self.assertFalse(thread.is_alive())
        self.assertEqual(watch.slept_seconds(), 0)

    def test_minutes_text(self):
        self.assertIsNone(sleepwatch.minutes_text(0))
        self.assertIsNone(sleepwatch.minutes_text(20))
        self.assertIsNone(sleepwatch.minutes_text(None))
        self.assertEqual(sleepwatch.minutes_text(60), "about 1 minute")
        self.assertEqual(sleepwatch.minutes_text(725), "about 12 minutes")


class SleptWarningTest(unittest.TestCase):
    def test_incomplete_warning_names_the_sleep(self):
        record = {"status": "incomplete", "hunt_mode": "sweep",
                  "hunt_failures": [{"chunk": 1}], "hunt_skipped": [],
                  "chunks": [1, 2], "slept_seconds": 8760}
        self.assertEqual(
            output_mod.incomplete_warning(record),
            "> INCOMPLETE REVIEW: 1 of 2 hunt chunks not answered (engine "
            "failures). This is not a clean result. The computer slept for "
            "about 146 minutes during this review; run the review again.")

    def test_no_sleep_no_extra_sentence(self):
        record = {"status": "incomplete", "hunt_mode": "sweep",
                  "hunt_failures": [{"chunk": 1}], "chunks": [1, 2]}
        self.assertNotIn("slept", output_mod.incomplete_warning(record))


class StageEnginesTest(unittest.TestCase):
    def test_engines_that_answered_a_stage_in_order(self):
        from radarhound import review as review_mod

        folder = Path(tempfile.mkdtemp(prefix="rh-test-stage-")).resolve()
        self.addCleanup(shutil.rmtree, str(folder), True)
        calls = folder / "calls.jsonl"
        rows = [
            {"review_id": "r1", "stage": "ask", "engine": "opus", "rc": 1},
            {"review_id": "r1", "stage": "ask", "engine": "sonnet", "rc": 0},
            {"review_id": "r1", "stage": "ask", "engine": "opus", "rc": 0},
            {"review_id": "r1", "stage": "ask", "engine": "sonnet", "rc": 0},
            {"review_id": "r1", "stage": "probe", "engine": "haiku", "rc": 0},
            # Exit code 0 with an empty answer is a failed call.
            {"review_id": "r1", "stage": "ask", "engine": "silent", "rc": 0,
             "answer_chars": 0},
            {"review_id": "r1", "stage": "ask", "engine": "opus", "rc": 0,
             "answer_chars": 120},
            {"review_id": "r2", "stage": "ask", "engine": "other", "rc": 0},
            # Exit code 0 with text that could not be read is not used.
            {"review_id": "r1", "stage": "ask", "engine": "garbled", "rc": 0,
             "answer_chars": 50, "parsed": False},
        ]
        calls.write_text(
            "".join(json.dumps(row) + "\n" for row in rows) + "not json\n",
            encoding="utf-8")
        self.assertEqual(review_mod._stage_engines(calls, "r1", "ask"),
                         ["sonnet", "opus"])
        self.assertEqual(review_mod._stage_engines(calls, "r3", "ask"), [])
        self.assertEqual(
            review_mod._stage_engines(folder / "missing", "r1", "ask"), [])


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


class StubWatch:
    """Stands in for SleepWatch: no thread, a fixed slept time."""

    seconds = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def slept_seconds(self):
        return self.seconds


class ReviewSleptTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-slept-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        (self.repo / "app.py").write_text("print(1)\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "commit", "-m", "base")
        _git(self.repo, "checkout", "-b", "feat")
        (self.repo / "app.py").write_text("print(2)\n", encoding="utf-8")
        _git(self.repo, "commit", "-am", "change")
        old = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)
        from radarhound.cli import main as _main
        with redirect_stdout(io.StringIO()):
            self.assertEqual(_main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [], "seconds": 0.1,
                 "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")

    def _review(self, slept):
        from radarhound.review import run_review

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            return '{"done": true, "files_read": 0}\n'

        stub = type("Stub", (StubWatch,), {"seconds": slept})
        err = io.StringIO()
        with mock.patch.object(sleepwatch, "SleepWatch", stub), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines={"fake": FakeEngine(responses=respond)})
        return info, err.getvalue()

    def test_a_review_that_slept_says_so(self):
        info, err = self._review(900)
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Slept: the computer slept for about 15 minutes "
                      "during this review", md)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["slept_seconds"], 900)
        self.assertEqual(info["slept_seconds"], 900)
        self.assertIn("the computer slept for about 15 minutes", err)

    def test_a_review_that_did_not_sleep_says_nothing(self):
        info, err = self._review(12)
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertNotIn("Slept:", md)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertNotIn("slept_seconds", payload)
        self.assertNotIn("slept", err)


if __name__ == "__main__":
    unittest.main()
