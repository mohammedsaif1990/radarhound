"""#415: a damaged line in a stored file ends nothing and is not lost."""

import codecs
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import feedback, findings, fsutil, lessons
from radarhound.cli import main
from tests.test_fetch_scope_timing import (_chdir_init, _commit,
                                           _empty_engines, _git, _make_repo,
                                           _write_config_canary)

MARKER = b"<" * 7 + b" HEAD"
CUT = b'"b2", "sta'
NOT_UTF8 = b'{"fp": "c3", "title": "' + bytes([0xFF]) + b'"}'
NO_NAME = b'{"fp": 5, "id": 5}'


class DamagedStoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-damaged-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.path = self.root / "findings.jsonl"

    def test_the_readable_records_are_loaded(self):
        self.path.write_bytes(b"\n".join(
            [MARKER, b'{"fp": "a1"}', CUT, NOT_UTF8, b"[1]", b"",
             NO_NAME, b'{"title": "t"}', b'{"fp": ""}', b'{"fp": "d4"}']))
        with redirect_stderr(io.StringIO()) as err:
            store = findings.load_store(self.path)
            findings.load_store(self.path)
        self.assertEqual(sorted(store), ["a1", "d4"])
        self.assertEqual(
            err.getvalue().count("skipped 7 damaged line(s)"), 1)

    def test_the_later_of_two_equal_lines_counts(self):
        for status in ("open", "declined"):
            with self.subTest(status):
                self.path.write_text("".join(
                    json.dumps({"fp": "a1", "status": status, "title": title})
                    + "\n" for title in ("first", "second")),
                    encoding="utf-8")
                store = findings.load_store(self.path)
                self.assertEqual(store["a1"]["title"], "second")

    def test_an_open_line_never_replaces_a_verdict(self):
        verdict = b'{"fp": "a1", "status": "declined"}'
        still_open = b'{"fp": "a1", "status": "open"}'
        for lines in ([verdict, still_open], [still_open, verdict]):
            with self.subTest(first=lines[0]):
                self.path.write_bytes(b"\n".join(lines))
                store = findings.load_store(self.path)
                self.assertEqual(store["a1"]["status"], "declined")

    def test_a_save_waits_for_a_file_that_is_locked(self):
        busy = PermissionError(13, "in use")
        with mock.patch.object(Path, "read_bytes",
                               side_effect=[busy, MARKER]), \
                mock.patch.object(fsutil.time, "sleep"):
            findings.save_store(self.path, {})
        self.assertEqual(self.path.read_bytes().splitlines(), [MARKER])

    def test_a_save_keeps_the_damaged_lines(self):
        writers = {
            "findings.jsonl": lambda path: findings.save_store(
                path, {"a1": {"fp": "a1"}}),
            "lessons.jsonl": lambda path: lessons.save_lessons(
                path, [{"id": "L1"}]),
            "feedback.jsonl": lambda path: feedback.save_feedback(
                path, [{"fp": "a1"}]),
        }
        for name, save in writers.items():
            with self.subTest(store=name):
                path = self.root / name
                path.write_bytes(b"\n".join([MARKER, NO_NAME, NOT_UTF8]))
                save(path)
                save(path)
                lines = path.read_bytes().splitlines()
                self.assertIsInstance(json.loads(lines[0]), dict)
                # An item of the feedback store needs no name.
                kept = ([MARKER, NOT_UTF8] if name == "feedback.jsonl"
                        else [MARKER, NO_NAME, NOT_UTF8])
                self.assertEqual(lines[1:], kept)

    def test_a_byte_order_mark_damages_nothing(self):
        self.path.write_bytes(codecs.BOM_UTF8 + b'{"fp": "a1"}')
        self.assertEqual(fsutil.read_json_lines(self.path),
                         ([{"fp": "a1"}], []))


class DamagedStoreReviewTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        with redirect_stdout(io.StringIO()):
            _chdir_init(self.repo)
        _write_config_canary(self.repo)
        self.store = self.repo / ".radarhound" / "findings.jsonl"
        self.store.write_bytes(b"\n".join(
            [MARKER, b'{"fp": "a1", "status": "open", "file": "f.py"}']))

    def _main(self, *args):
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out, \
                    redirect_stderr(io.StringIO()):
                return main(list(args)), out.getvalue()
        finally:
            os.chdir(cwd)

    def test_the_review_ends_with_a_report(self):
        from radarhound.review import run_review

        with redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines())
        self.assertEqual(info["status"], "reviewed")
        self.assertIn("skipped 1 damaged line(s)", err.getvalue())
        lines = self.store.read_bytes().splitlines()
        self.assertEqual(json.loads(lines[0])["fp"], "a1")
        self.assertEqual(lines[-1], MARKER)

    def test_a_verdict_is_recorded(self):
        code, _out = self._main("feedback", "a1", "accept", "--reason", "r")
        self.assertEqual(code, 0)
        lines = self.store.read_bytes().splitlines()
        self.assertEqual(json.loads(lines[0])["status"], "accepted")
        self.assertEqual(lines[-1], MARKER)

    def test_stats_reads_past_a_byte_that_is_not_utf8(self):
        base = self.repo / ".radarhound"
        for name in ("calls.jsonl", "memory/lessons.jsonl"):
            (base / name).write_bytes(NOT_UTF8 + b"\n")
        code, out = self._main("stats")
        self.assertEqual(code, 0)
        self.assertIn("reviews: 0", out)


if __name__ == "__main__":
    unittest.main()
