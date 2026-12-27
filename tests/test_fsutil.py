"""#333: one replace-with-retry for every state writer."""

import io
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import (canary, cli, feedback, findings, fsutil, gitlab,
                        lessons, page, review)

PACKAGE = Path(__file__).resolve().parent.parent / "radarhound"


class ReplaceRetryTest(unittest.TestCase):
    def test_retries_permission_error_then_succeeds(self):
        with mock.patch.object(
                fsutil.os, "replace",
                side_effect=[PermissionError(), None]) as replace_mock:
            with mock.patch.object(fsutil.time, "sleep") as sleep_mock:
                fsutil.replace_retry("a", "b")
        self.assertEqual(replace_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)

    def test_the_last_permission_error_propagates(self):
        with mock.patch.object(
                fsutil.os, "replace",
                side_effect=PermissionError("locked")) as replace_mock:
            with mock.patch.object(fsutil.time, "sleep"):
                with self.assertRaises(PermissionError):
                    fsutil.replace_retry("a", "b", attempts=3)
        self.assertEqual(replace_mock.call_count, 3)

    def test_the_last_permission_error_is_a_lock_only_on_windows(self):
        for windows in (True, False):
            with self.subTest(windows=windows):
                error = PermissionError(13, "no", "a.tmp", None, "a.json")
                with mock.patch.object(fsutil, "_WINDOWS", windows), \
                        mock.patch.object(fsutil.os, "replace",
                                          side_effect=error), \
                        mock.patch.object(fsutil.time, "sleep"):
                    with self.assertRaises(PermissionError) as caught:
                        fsutil.replace_retry("a.tmp", "a.json", attempts=2)
                self.assertIs(caught.exception, error)
                self.assertEqual(fsutil.is_lock_error(error), windows)

    def test_another_error_is_not_retried(self):
        with mock.patch.object(
                fsutil.os, "replace",
                side_effect=FileNotFoundError("gone")) as replace_mock:
            with self.assertRaises(FileNotFoundError):
                fsutil.replace_retry("a", "b", attempts=3)
        self.assertEqual(replace_mock.call_count, 1)

    def test_the_config_helper_is_this_one(self):
        from radarhound import config as config_mod

        self.assertIs(config_mod._replace_retry, fsutil.replace_retry)


class WritersTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rh-test-fsutil-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)

    def test_every_state_writer_retries_a_locked_file(self):
        root = self.dir
        writers = {
            "feedback": lambda: feedback.save_feedback(
                root, [{"fingerprint": "x"}]),
            "findings": lambda: findings.save_store(
                root / "findings.jsonl", {"x": {"fingerprint": "x"}}),
            "lessons": lambda: lessons.save_lessons(
                root, [{"id": "L1"}]),
            "gitlab": lambda: gitlab.save_learned(root, {"1": 2}),
            "canary": lambda: canary.write_canary(
                root, {"engine": {"ok": True}}),
            "review": lambda: review._write_state(
                root / "state.json", {"a": 1}),
            "page": lambda: page.write_page(root),
            "pending": lambda: review._write_pending(
                root, {"https://example.test/pr/1": ["a.json"]}),
        }
        (root / ".radarhound").mkdir(exist_ok=True)
        real = os.replace
        for name, write in writers.items():
            with self.subTest(writer=name):
                calls = []

                def flaky(src, dst):
                    calls.append(dst)
                    if len(calls) == 1:
                        raise PermissionError(13, "locked", str(src))
                    real(src, dst)

                with mock.patch.object(fsutil.os, "replace", flaky), \
                        mock.patch.object(fsutil.time, "sleep"):
                    write()
                self.assertEqual(len(calls), 2)

    def test_no_module_calls_os_replace_directly(self):
        direct = re.compile(r"\bos\.replace\(")
        offenders = []
        for path in sorted(PACKAGE.rglob("*.py")):
            if path.name in ("fsutil.py", "project.py"):
                continue
            if direct.search(path.read_text(encoding="utf-8")):
                offenders.append(path.name)
        self.assertEqual(offenders, [])


class MainPermissionTest(unittest.TestCase):
    def _message(self, err):
        buffer = io.StringIO()
        with mock.patch.object(cli, "_main", side_effect=err), \
                redirect_stderr(buffer):
            code = cli.main(["status"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", buffer.getvalue())
        return buffer.getvalue()

    def test_a_locked_file_names_both_paths_and_blames_a_program(self):
        err = PermissionError(13, "Access is denied", "state.tmp", None,
                              "state.json")
        err.rh_locked = True
        text = self._message(err)
        self.assertIn("permission denied for state.tmp and state.json", text)
        self.assertIn("another program may hold one of them open", text)
        self.assertIn("run the command again", text)

    def test_a_sharing_violation_blames_a_program(self):
        for code in (32, 33):
            with self.subTest(winerror=code):
                err = PermissionError(13, "in use", "state.json.tmp")
                err.winerror = code
                text = self._message(err)
                self.assertIn("permission denied for state.json.tmp", text)
                self.assertIn("another program may hold it open", text)

    def test_another_permission_error_does_not_blame_a_program(self):
        err = PermissionError(13, "Permission denied", "/usr/bin/engine")
        text = self._message(err)
        self.assertIn("permission denied for /usr/bin/engine", text)
        self.assertNotIn("another program", text)
        self.assertIn("check that you may read, write or run it", text)

    def test_only_windows_adds_that_a_program_may_hold_the_file(self):
        hint = " and that no other program holds it open"
        for windows in (True, False):
            with self.subTest(windows=windows), \
                    mock.patch.object(fsutil, "_WINDOWS", windows):
                text = self._message(
                    PermissionError(13, "Permission denied", "state.json"))
                self.assertTrue(text.endswith(
                    "read, write or run it%s\n" % (hint if windows else "")),
                    text)


class StoreWriteTest(unittest.TestCase):
    def test_a_write_that_fails_leaves_no_temporary_file(self):
        folder = Path(tempfile.mkdtemp(prefix="rh-test-write-"))
        self.addCleanup(shutil.rmtree, str(folder), True)
        store = folder / "findings.jsonl"
        fsutil.write_json_lines(store, [{"fp": "f1"}])
        with mock.patch.object(
                fsutil, "replace_retry", side_effect=PermissionError("held")):
            with self.assertRaises(PermissionError):
                fsutil.write_json_lines(store, [{"fp": "f2"}])
        with self.assertRaises(TypeError):
            fsutil.write_json_lines(store, [{"fp": object()}])
        self.assertEqual(os.listdir(folder), ["findings.jsonl"])
        self.assertEqual(fsutil.read_json_lines(store)[0], [{"fp": "f1"}])


if __name__ == "__main__":
    unittest.main()
