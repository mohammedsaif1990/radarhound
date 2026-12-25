"""Round 1: rh review --wait waits behind the running review."""

import inspect
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import review as review_mod


class ReviewLockWaitTest(unittest.TestCase):
    def test_no_lock_returns_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            calls = []
            err = io.StringIO()
            review_mod._wait_for_review_lock(
                lock_path, 600,
                sleep=lambda s: calls.append(s),
                clock=lambda: 0.0,
                err=err)
            self.assertEqual(calls, [])
            self.assertEqual(err.getvalue(), "")

    def test_waits_until_the_lock_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "started": time.time(),
                            "argv": [], "target": "--pr 76"}) + "\n",
                encoding="utf-8")
            calls = []
            err = io.StringIO()

            def sleep(s):
                calls.append(s)
                if len(calls) == 2:
                    lock_path.unlink()

            review_mod._wait_for_review_lock(
                lock_path, 600, sleep=sleep,
                clock=lambda: 0.0, err=err)
            self.assertEqual(len(calls), 2)
            self.assertFalse(lock_path.exists())
            lines = err.getvalue().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn(
                "radarhound: waiting for the review running in this repo "
                "(pid 999999999; review --pr 76)",
                lines[0])

    def test_gives_up_after_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "started": time.time(),
                            "argv": ["review"]}) + "\n",
                encoding="utf-8")
            values = iter([0.0, 5.0, 11.0, 11.0])
            calls = []
            err = io.StringIO()
            review_mod._wait_for_review_lock(
                lock_path, 10,
                sleep=lambda s: calls.append(s),
                clock=lambda: next(values),
                err=err)
            self.assertEqual(len(calls), 1)
            self.assertTrue(lock_path.exists())

    def test_dead_holder_stops_the_wait(self):
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999,
                            "host": review_mod._lock_host(),
                            "started": time.time(),
                            "argv": []}) + "\n",
                encoding="utf-8")
            calls = []
            err = io.StringIO()
            with mock.patch.object(review_mod, "_pid_running",
                                   return_value=False):
                review_mod._wait_for_review_lock(
                    lock_path, 600,
                    sleep=lambda s: calls.append(s),
                    clock=lambda: 0.0,
                    err=err)
            self.assertEqual(calls, [])

    def test_cli_wait_flag_reaches_run_review_and_message_names_it(self):
        review_text = Path(review_mod.__file__).read_text(encoding="utf-8")
        self.assertIn('"--wait to start when it ends"', review_text)
        cli_text = (Path(review_mod.__file__).parent / "cli.py").read_text(
            encoding="utf-8")
        self.assertIn('wait_lock=getattr(args, "wait", False),', cli_text)
        params = inspect.signature(review_mod.run_review).parameters
        self.assertIn("wait_lock", params)
        self.assertEqual(params["wait_lock"].default, False)

    def test_docs_name_the_flag(self):
        root = Path(__file__).resolve().parent.parent
        readme = (root / "README.md").read_text(encoding="utf-8")
        changes = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("`--wait` waits for it instead", readme)
        self.assertIn("(#280)", changes)
        self.assertIn("when the lock outlasts the stale-lock age it exits 3 after one full wait", changes)

    def test_an_old_lock_ends_the_wait_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "started": 1000.0,
                            "argv": []}) + "\n",
                encoding="utf-8")
            calls = []

            def sleep(s):
                calls.append(s)
                if len(calls) == 3:
                    raise AssertionError("slept")

            review_mod._wait_for_review_lock(
                lock_path, 600, sleep=sleep,
                clock=lambda: 5000.0, err=io.StringIO())
            self.assertEqual(len(calls), 0)
            self.assertTrue(lock_path.exists())

    def test_a_lock_without_started_still_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "argv": []}) + "\n",
                encoding="utf-8")
            values = iter([0.0, 0.0, 11.0, 11.0])
            calls = []
            review_mod._wait_for_review_lock(
                lock_path, 10,
                sleep=lambda s: calls.append(s),
                clock=lambda: next(values),
                err=io.StringIO())
            self.assertEqual(len(calls), 1)

    def test_an_old_lock_without_a_usable_start_ends_the_wait(self):
        for text in ('{"pid": 999999999}', '{"pid": 999999999, "started": NaN}',
                     '{"pid": 999999999, "started": Infinity}',
                     '{"pid": 999999999, "started": "soon"}', "not json"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                lock_path = Path(tmp) / "review.lock"
                lock_path.write_text(text, encoding="utf-8")
                os.utime(str(lock_path), (1000.0, 1000.0))
                calls = []
                result = review_mod._wait_for_review_lock(
                    lock_path, 600, sleep=calls.append,
                    clock=iter([5000.0, 5000.0, 9000.0]).__next__,
                    err=io.StringIO())
                self.assertIsNone(result)
                self.assertEqual(calls, [])

    def test_a_start_in_the_future_is_not_believed(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text("{}", encoding="utf-8")
            os.utime(str(lock_path), (5000.0, 5000.0))
            # 6000.0 is now; a start after the file's time is believed, and
            # so is one up to a minute ahead (another machine's clock).
            for started, since in ((5000.0 * 1000, 5000.0), (4000.0, 4000.0),
                                   (5500.0, 5500.0), (6060.0, 6060.0),
                                   (6061.0, 5000.0), (-1.0, 5000.0),
                                   (None, 5000.0)):
                with self.subTest(started=started):
                    self.assertEqual(review_mod._review_lock_since(
                        lock_path, {"started": started}, 6000.0), since)
            lock_path.unlink()
            self.assertEqual(review_mod._review_lock_since(
                lock_path, {"started": 4000.0}, 6000.0), 4000.0)
            # No file to ask: a future start is all there is.
            self.assertEqual(review_mod._review_lock_since(
                lock_path, {"started": 9000.0}, 6000.0), 9000.0)
            self.assertEqual(
                review_mod._review_lock_since(lock_path, {}, 6000.0), 0.0)

    def test_a_live_lock_with_an_old_file_time_is_waited_for(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "started": 20000.0}) + "\n",
                encoding="utf-8")
            # A share whose clock is five hours slow.
            os.utime(str(lock_path), (2000.0, 2000.0))
            calls = []
            result = review_mod._wait_for_review_lock(
                lock_path, 600, sleep=calls.append,
                clock=iter([20010.0, 20010.0, 20700.0]).__next__,
                err=io.StringIO())
            self.assertEqual(len(calls), 1)
            self.assertIsNone(result)

    def test_a_recent_start_with_an_old_file_time_is_not_replaced(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        # The holder's clock is 20 seconds ahead, the share's a month behind.
        text = json.dumps({"pid": 999999999, "started": time.time() + 20})
        lock_path.write_text(text, encoding="utf-8")
        old = time.time() - 30 * 86400
        os.utime(str(lock_path), (old, old))
        err = io.StringIO()
        with mock.patch.object(review_mod, "_preload_modules", lambda: None), \
                mock.patch.object(review_mod, "_run_review_impl",
                                  return_value={"id": "x"}), \
                mock.patch("radarhound.project.find_root",
                           return_value=root), redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod.run_review(repo=tmp, base="main", head="feat",
                                      no_fetch=True)
        self.assertEqual(ctx.exception.code, 3)
        self.assertNotIn("replacing a stale review lock", err.getvalue())
        self.assertEqual(lock_path.read_text(encoding="utf-8"), text)

    def test_the_refusal_dates_a_lock_without_a_start_by_its_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        lock_path.write_text('{"pid": %d}' % os.getpid(), encoding="utf-8")
        taken = time.time() - 250
        os.utime(str(lock_path), (taken, taken))
        err = io.StringIO()
        with mock.patch.object(review_mod, "_preload_modules", lambda: None), \
                mock.patch("radarhound.project.find_root",
                           return_value=root), redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod.run_review(repo=tmp, base="main", head="feat",
                                      no_fetch=True)
        self.assertEqual(ctx.exception.code, 3)
        self.assertIn("started %s, 4 minutes ago;"
                      % review_mod._review_lock_hhmm(taken), err.getvalue())

    def test_an_old_lock_without_a_start_is_replaced(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        lock_path.write_text('{"pid": 999999999, "started": NaN}', encoding="utf-8")
        taken = time.time() - 30 * 86400
        os.utime(str(lock_path), (taken, taken))
        err = io.StringIO()
        with mock.patch.object(review_mod, "_preload_modules", lambda: None), mock.patch.object(review_mod, "_run_review_impl", return_value={"id": "x"}), mock.patch("radarhound.project.find_root", return_value=root), redirect_stderr(err):
            info = review_mod.run_review(repo=tmp, base="main", head="feat", no_fetch=True)
        self.assertEqual(info, {"id": "x"})
        self.assertIn("replacing a stale review lock (pid 999999999, started %s)" % review_mod._review_lock_hhmm(taken), err.getvalue())

    def test_a_full_wait_returns_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "review.lock"
            lock_path.write_text(
                json.dumps({"pid": 999999999, "argv": ["review"]}) + "\n",
                encoding="utf-8")
            values = iter([0.0, 5.0, 11.0, 11.0])
            result = review_mod._wait_for_review_lock(
                lock_path, 10, sleep=lambda s: None,
                clock=lambda: next(values), err=io.StringIO())
            self.assertEqual(result, "limit")
            self.assertTrue(lock_path.exists())

    def test_a_lock_that_outlasts_the_wait_exits_3(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        lock_path.write_text(
            json.dumps({"pid": os.getpid(),
                        "host": review_mod._lock_host(),
                        "started": time.time(), "argv": []}) + "\n",
            encoding="utf-8")
        waits = []

        def fake_wait(path, limit_s):
            waits.append(path)
            if len(waits) > 2:
                raise RuntimeError("waited again")
            return "limit"

        with mock.patch.object(review_mod, "_preload_modules",
                               lambda: None):
            with mock.patch.object(review_mod, "_wait_for_review_lock",
                                   side_effect=fake_wait):
                with mock.patch.object(review_mod, "_run_review_impl",
                                       return_value={"id": "x"}):
                    with mock.patch("radarhound.project.find_root",
                                     return_value=root):
                        err = io.StringIO()
                        with redirect_stderr(err):
                            with self.assertRaises(SystemExit) as ctx:
                                review_mod.run_review(
                                    repo=tmp, base="main", head="feat",
                                    no_fetch=True, wait_lock=True)
        self.assertEqual(ctx.exception.code, 3)
        self.assertEqual(len(waits), 1)
        self.assertIn("another review is running in this repo",
                      err.getvalue())

    def test_a_lost_race_waits_again(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        lock_path.write_text(
            json.dumps({"pid": os.getpid(),
                        "host": review_mod._lock_host(),
                        "started": time.time(), "argv": []}) + "\n",
            encoding="utf-8")
        waits = []

        def fake_wait(path, limit_s):
            waits.append(path)
            if len(waits) == 2:
                path.unlink()

        with mock.patch.object(review_mod, "_preload_modules",
                               lambda: None):
            with mock.patch.object(review_mod, "_wait_for_review_lock",
                                   side_effect=fake_wait):
                with mock.patch.object(review_mod, "_run_review_impl",
                                       return_value={"id": "x"}) as review:
                    with mock.patch("radarhound.project.find_root",
                                     return_value=root):
                        with redirect_stderr(io.StringIO()) as err:
                            info = review_mod.run_review(
                                repo=tmp, base="main", head="feat",
                                no_fetch=True, wait_lock=True,
                                fail_on="major")
        self.assertEqual(info, {"id": "x"})
        self.assertEqual(review.call_args.kwargs["fail_on"], "major")
        self.assertEqual(len(waits), 2)
        self.assertNotIn("another review is running in this repo",
                         err.getvalue())

    def test_without_wait_a_held_lock_still_exits_3(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = Path(tmp)
        (root / ".radarhound").mkdir()
        lock_path = root / ".radarhound" / "review.lock"
        lock_path.write_text(
            json.dumps({"pid": os.getpid(),
                        "host": review_mod._lock_host(),
                        "started": time.time(), "argv": []}) + "\n",
            encoding="utf-8")
        with mock.patch.object(review_mod, "_preload_modules",
                               lambda: None):
            with mock.patch.object(review_mod, "_run_review_impl",
                                   return_value={"id": "x"}):
                with mock.patch("radarhound.project.find_root",
                                 return_value=root):
                    err = io.StringIO()
                    with redirect_stderr(err):
                        with self.assertRaises(SystemExit) as ctx:
                            review_mod.run_review(
                                repo=tmp, base="main", head="feat",
                                no_fetch=True)
        self.assertEqual(ctx.exception.code, 3)
        self.assertIn("rerun with --wait", err.getvalue())


if __name__ == "__main__":
    unittest.main()
