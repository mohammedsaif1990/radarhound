"""Two commands at once must not lose a verdict (#448)."""

import contextlib
import errno
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import radarhound
from radarhound import distill as distill_mod
from radarhound import feedback as feedback_mod
from radarhound import findings as findings_mod
from radarhound import fsutil
from radarhound import gitlab as gitlab_mod
from radarhound import lessons as lessons_mod
from radarhound import review as review_mod
from radarhound.cli import main
from radarhound.config import default_config
from radarhound.engines.fake import FakeEngine
from tests.test_distill import _write_passing_canary

FPS = ("f1", "f2", "f3", "f4")


@contextlib.contextmanager
def _held(path):
    """Another holder of the lock ``path``: a second thread."""
    taken, done = threading.Event(), threading.Event()

    def hold():
        with fsutil.file_lock(path):
            taken.set()
            done.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        if not taken.wait(10):
            raise AssertionError("the lock was not taken")
        with mock.patch.object(fsutil, "LOCK_WAIT_S", 0.2), \
                mock.patch.object(fsutil, "PAID_WAIT_S", 0.2, create=True):
            yield
    finally:
        done.set()
        thread.join()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-lock-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.store = self.root / ".radarhound" / "findings.jsonl"
        findings_mod.save_store(self.store, {
            fp: {"fp": fp, "file": "a.py", "title": "title " + fp,
                 "status": "open", "lessons": ["L1"]}
            for fp in FPS})
        lessons_mod.save_lessons(self.root, [
            {"id": "L1", "kind": "check", "scope": ["a.py"], "text": "x",
             "accepted": 0, "declined": 0, "hits": 0}])
        self.memory_lock = self.root / ".radarhound" / "memory" / "store.lock"
        self.store_lock = self.root / ".radarhound" / "findings.jsonl.lock"

    def lesson(self):
        return lessons_mod.load_lessons(self.root)[0]

    def statuses(self):
        return {record["status"] for record
                in findings_mod.load_store(self.store).values()}


class FileLockTest(StoreCase):
    def test_the_holder_may_take_it_again_and_no_file_stays(self):
        refused = []

        def other():
            try:
                with fsutil.file_lock(self.memory_lock, 0.2):
                    pass
            except fsutil.LockTimeout:
                refused.append(True)

        with fsutil.file_lock(self.memory_lock):
            with fsutil.file_lock(self.memory_lock):
                self.assertTrue(self.memory_lock.exists())
            thread = threading.Thread(target=other, daemon=True)
            thread.start()
            thread.join(10)
            waiting = thread.is_alive()
        thread.join(10)
        self.assertEqual((waiting, refused), (False, [True]))
        self.assertFalse(self.memory_lock.exists())

    def _refusing(self, refusals):
        """``_open_locked`` that plays ``refusals``, then opens for real."""
        real, calls = fsutil._open_locked, []

        def open_locked(path):
            calls.append(path)
            if len(calls) <= len(refusals):
                if refusals[len(calls) - 1] == "denied":
                    raise PermissionError(13, "Permission denied", path)
                return None
            return real(path)

        return mock.patch.object(fsutil, "_open_locked", open_locked), calls

    def test_a_denial_that_lasts_is_not_blamed_on_another_command(self):
        for windows, tries in ((False, 1), (True, 3)):
            patch, calls = self._refusing(["denied"] * 1000)
            with self.subTest(windows=windows), patch, \
                    mock.patch.object(fsutil, "_WINDOWS", windows), \
                    mock.patch.object(fsutil, "DENIED_WAIT_S", 0.1), \
                    self.assertRaises(PermissionError):
                with fsutil.file_lock(self.memory_lock, 20):
                    pass
            if windows:
                self.assertGreaterEqual(len(calls), 2)
            else:
                self.assertEqual(len(calls), tries)

    def test_a_short_denial_on_windows_is_waited_out(self):
        # Denied, held by another for longer than a denial may last, denied
        # again: each denial is timed by itself.
        patch, calls = self._refusing(
            ["denied"] + [None] * 4 + ["denied"])
        with patch, mock.patch.object(fsutil, "_WINDOWS", True), \
                mock.patch.object(fsutil, "DENIED_WAIT_S", 0.1):
            with fsutil.file_lock(self.memory_lock, 20):
                pass
        self.assertEqual(len(calls), 7)

    def _raising(self, code, times=1000):
        """``_lock_now`` that raises ``code`` ``times`` times, then locks."""
        real, calls = fsutil._lock_now, []

        def lock_now(fd):
            calls.append(fd)
            if len(calls) <= times:
                raise OSError(code, os.strerror(code))
            real(fd)

        return mock.patch.object(fsutil, "_lock_now", lock_now), calls

    def test_an_error_no_holder_explains_is_raised(self):
        patch, calls = self._raising(errno.EIO)
        with patch, self.assertRaises(OSError) as caught:
            with fsutil.file_lock(self.memory_lock, 0.2):
                pass
        self.assertNotIsInstance(caught.exception, fsutil.LockTimeout)
        self.assertEqual((caught.exception.errno, len(calls)), (errno.EIO, 1))

    def test_a_file_system_without_locks_is_written_with_a_note(self):
        for code in (errno.ENOLCK, errno.ENOSYS, errno.ENOTSUP,
                     errno.EOPNOTSUPP):
            patch, calls = self._raising(code)
            err, entered = io.StringIO(), []
            with self.subTest(code=code), patch, redirect_stderr(err), \
                    mock.patch.object(fsutil, "_UNLOCKED", set()):
                for _ in range(2):
                    with fsutil.file_lock(self.memory_lock, 0.2):
                        entered.append(True)
                self.assertEqual((entered, len(calls)), ([True, True], 2))
                self.assertEqual(err.getvalue().count("cannot be locked"), 1)

    def test_a_busy_lock_is_still_waited_for(self):
        for code in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK,
                     errno.EDEADLK, errno.ESTALE):
            patch, calls = self._raising(code)
            with self.subTest(code=code), patch, \
                    mock.patch.object(fsutil, "DENIED_WAIT_S", 0.05), \
                    self.assertRaises(fsutil.LockTimeout):
                with fsutil.file_lock(self.memory_lock, 0.2):
                    pass
            self.assertGreaterEqual(len(calls), 2)

    def test_a_lock_file_removed_by_its_holder_is_opened_again(self):
        patch, calls = self._raising(errno.ENOENT, times=1)
        with patch, fsutil.file_lock(self.memory_lock, 20):
            pass
        self.assertEqual(len(calls), 2)

    def test_it_holds_against_another_process_until_that_ends(self):
        code = ("import sys, time\n"
                "from radarhound import fsutil\n"
                "with fsutil.file_lock(sys.argv[1]):\n"
                "    print('held', flush=True)\n"
                "    time.sleep(60)\n")
        env = dict(os.environ, PYTHONPATH=str(
            Path(radarhound.__file__).parent.parent))
        proc = subprocess.Popen(
            [sys.executable, "-c", code, str(self.memory_lock)],
            env=env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "held")
            with self.assertRaisesRegex(fsutil.LockTimeout,
                                        "another command holds"):
                with fsutil.file_lock(self.memory_lock, 0.2):
                    pass
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()
        with fsutil.file_lock(self.memory_lock, 10):
            pass


class WriterTest(StoreCase):
    def test_verdicts_given_at_the_same_time_are_all_kept(self):
        real = lessons_mod.load_lessons

        def slow(*args, **kwargs):
            lessons = real(*args, **kwargs)
            time.sleep(0.05)
            return lessons

        errors = []

        def give(fp):
            try:
                feedback_mod.apply_verdict(self.root, fp, "accept")
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(lessons_mod, "load_lessons", slow):
            threads = [threading.Thread(target=give, args=(fp,))
                       for fp in FPS]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(
            sorted(item["fp"] for item
                   in feedback_mod.load_feedback(self.root)), list(FPS))
        self.assertEqual(self.lesson()["accepted"], 4)
        self.assertEqual(self.statuses(), {"accepted"})
        self.assertEqual(list(self.root.rglob("*.lock")), [])

    def test_every_writer_of_the_memory_waits(self):
        writers = {
            "verdict": lambda: feedback_mod.apply_verdict(
                self.root, "f1", "accept"),
            "append": lambda: feedback_mod.append_feedback(
                self.root, {"kind": "miss"}),
            "distilled": lambda: feedback_mod.save_distilled(self.root, []),
            "learned": lambda: gitlab_mod._accept_finding(self.root, "f1"),
            "hits": lambda: review_mod._count_lesson_hits(self.root, {"L1"}),
            "add": lambda: lessons_mod.add_lesson(
                self.root, "check", [], "y"),
        }
        with _held(self.memory_lock), mock.patch.object(
                lessons_mod, "save_lessons",
                wraps=lessons_mod.save_lessons) as saved:
            for name, write in writers.items():
                with self.subTest(writer=name), \
                        self.assertRaises(fsutil.LockTimeout):
                    write()
        saved.assert_not_called()
        self.assertEqual(self.lesson()["accepted"], 0)
        self.assertEqual(feedback_mod.load_feedback(self.root), [])

    def test_every_writer_of_the_findings_waits(self):
        finding = {"fp": "f1", "file": "a.py", "title": "title f1"}
        writers = {
            "verdict": lambda: feedback_mod.apply_verdict(
                self.root, "f1", "accept"),
            "mark": lambda: feedback_mod.mark_finding(
                self.root, "f1", "accepted"),
            "carried": lambda: findings_mod.settle_carried(
                self.store, "r1", [{"fp": "f1"}]),
            "groups": lambda: findings_mod.record_groups(
                self.store, [finding], "r1"),
            "review": lambda: findings_mod.apply_review(
                self.store, "r1", [], [], self.root),
        }
        writers["paired"] = lambda: gitlab_mod._record_bot_paired(
            self.root, "f1", "bot")
        with _held(self.store_lock):
            for name, write in writers.items():
                with self.subTest(writer=name), \
                        self.assertRaises(fsutil.LockTimeout):
                    write()

    def test_a_save_of_paid_work_waits_long(self):
        real_lock = fsutil.file_lock
        waits = []

        def timed(path, wait_s=None):
            waits.append(wait_s)
            return real_lock(path, wait_s)

        finding = {"fp": "f1", "file": "a.py", "title": "title f1"}
        with mock.patch.object(fsutil, "file_lock", timed):
            findings_mod.settle_carried(self.store, "r1", [{"fp": "f1"}])
            findings_mod.record_groups(self.store, [finding], "r1")
            findings_mod.apply_review(self.store, "r1", [], [], self.root)
        self.assertEqual(waits, [600, 600, 600])

    def test_a_bot_accept_leaves_a_verdict_given_meanwhile(self):
        feedback_mod.apply_verdict(self.root, "f1", "decline", "no")
        self.assertFalse(gitlab_mod._accept_finding(self.root, "f1"))
        self.assertEqual(
            findings_mod.load_store(self.store)["f1"]["status"], "declined")
        self.assertEqual(self.lesson()["accepted"], 0)
        self.assertTrue(gitlab_mod._accept_finding(self.root, "f2"))
        self.assertEqual(self.lesson()["accepted"], 1)

    def test_a_hit_is_counted_on_the_lessons_of_now(self):
        lessons_mod.save_lessons(
            self.root, [dict(self.lesson(), accepted=3)])
        review_mod._count_lesson_hits(self.root, {"L1"})
        lesson = self.lesson()
        self.assertEqual((lesson["accepted"], lesson["hits"]), (3, 1))
        self.assertTrue(lesson["last_used"])

    def test_one_distillation_runs_at_a_time(self):
        # #452: two at once learned the same items twice.
        _write_passing_canary(self.root, "fake")
        feedback_mod.save_feedback(self.root, [
            {"ts": "2026-01-01T00:00:00+00:00", "kind": "accepted",
             "fp": None, "file": "a.py", "title": "T", "body": "B",
             "severity": "Major", "reason": "", "source": "manual",
             "lessons": [], "distilled": False}])
        answer = json.dumps({"op": "skip", "items": [0]}) + "\n" + json.dumps(
            {"done": True})
        calls = []

        def answering(*_args):
            calls.append(1)
            return answer

        engine = FakeEngine(responses=answering)
        cfg = default_config()
        cfg.distill_every = 1
        turn = self.root / ".radarhound" / "memory" / "distill.lock"
        waits = []
        real_lock = fsutil.file_lock

        def timed(path, wait_s=None):
            if str(path).endswith("distill.lock"):
                waits.append(wait_s)
            return real_lock(path, wait_s)

        with _held(turn), mock.patch.object(fsutil, "file_lock", timed), \
                redirect_stderr(io.StringIO()), \
                redirect_stdout(io.StringIO()):
            # An automatic run leaves the items to a later one.
            self.assertIs(distill_mod.run_distillation(
                self.root, cfg, engine=engine, skip_if_busy=True), False)
            self.assertIs(feedback_mod.maybe_distill(self.root, cfg), False)
            # `rh learn` waits for its turn.
            with self.assertRaises(fsutil.LockTimeout):
                distill_mod.run_distillation(self.root, cfg, engine=engine)
        self.assertEqual(calls, [])
        self.assertEqual(waits, [0, 0, 0.2])
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            summary = distill_mod.run_distillation(
                self.root, cfg, engine=engine, skip_if_busy=True)
        self.assertEqual((summary["distilled"], len(calls)), (1, 1))

    def test_distilled_lessons_are_saved_under_the_lock(self):
        _write_passing_canary(self.root, "fake")
        feedback_mod.save_feedback(self.root, [
            {"ts": "2026-01-01T00:00:00+00:00", "kind": "accepted",
             "fp": None, "file": "a.py", "title": "T", "body": "B",
             "severity": "Major", "reason": "", "source": "manual",
             "lessons": [], "distilled": False}])
        real = lessons_mod.save_with
        seen, waits = [], []
        real_lock = fsutil.file_lock

        def timed(path, wait_s=None):
            waits.append(wait_s)
            return real_lock(path, wait_s)

        def watched(*args, **kwargs):
            seen.append(self.memory_lock.exists())
            return real(*args, **kwargs)

        answer = json.dumps({"op": "skip", "items": [0]}) + "\n" + json.dumps(
            {"done": True})
        with mock.patch.object(lessons_mod, "save_with", watched), \
                mock.patch.object(fsutil, "file_lock", timed), \
                redirect_stderr(io.StringIO()):
            distill_mod.run_distillation(
                self.root, default_config(),
                engine=FakeEngine(responses={"*": answer}))
        self.assertEqual(seen, [True])
        self.assertIn(600, waits)


class CommandTest(StoreCase):
    def enter(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        old = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old)

    def test_retiring_a_lesson_waits_too(self):
        self.enter()
        err = io.StringIO()
        with _held(self.memory_lock), redirect_stderr(err), \
                redirect_stdout(io.StringIO()):
            code = main(["lessons", "retire", "L1", "--reason", "old"])
        self.assertEqual(code, 1)
        self.assertIn("another command holds", err.getvalue())
        self.assertFalse(self.lesson().get("retired"))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                main(["lessons", "retire", "L1", "--reason", "old"]), 0)
        self.assertEqual(self.lesson()["retired"], "old")

    def test_a_lesson_retired_meanwhile_is_not_replaced(self):
        self.enter()
        real = feedback_mod.store_lock

        @contextlib.contextmanager
        def retired_first(root, memory_dir=None, *wait):
            # Another command retires L1 just before the lock is taken.
            with real(root, memory_dir, *wait):
                lesson = self.lesson()
                if not lesson.get("retired"):
                    lessons_mod.save_lessons(
                        self.root, [dict(lesson, retired="old")])
                yield

        err = io.StringIO()
        with mock.patch.object(feedback_mod, "store_lock", retired_first), \
                redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = main(["lessons", "replace", "L1", "--text", "new text"])
        self.assertEqual(code, 2)
        self.assertEqual(
            [(x["id"], x["retired"])
             for x in lessons_mod.load_lessons(self.root)], [("L1", "old")])

    def test_the_command_says_that_another_holds_the_store(self):
        self.enter()
        err = io.StringIO()
        with _held(self.memory_lock), redirect_stderr(err), \
                redirect_stdout(io.StringIO()):
            code = main(["feedback", "f1", "accept"])
        self.assertEqual(code, 1)
        self.assertIn("another command holds", err.getvalue())
        self.assertEqual(self.statuses(), {"open"})


if __name__ == "__main__":
    unittest.main()
