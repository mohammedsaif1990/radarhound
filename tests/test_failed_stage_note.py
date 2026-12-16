"""askfail-263 round 1: _stage_failure_text and _failed_stage_note."""

import json
import tempfile
import unittest
from pathlib import Path

from radarhound import review as review_mod


def _write_calls(path, rows):
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class StageFailureTextTest(unittest.TestCase):

    def test_two_failed_calls_with_last_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 120, "answer_chars": 0,
                 "error": "timed out after 120s"},
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60},
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 0, "seconds": 5, "answer_chars": 10},
                {"review_id": "r2", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 999, "error": "other review"},
                {"review_id": "r1", "stage": "ask", "engine": "e2",
                 "rc": 1, "seconds": 999, "error": "other engine"},
            ])
            self.assertEqual(
                review_mod._stage_failure_text(path, "r1", "ask", "e1"),
                "2 failed calls, 3.0 min, "
                "last error: timed out after 120s; a retry may help")

    def test_auth_error_suggests_fix_before_retrying(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60,
                 "error": "401 Unauthorized: please login"},
            ])
            text = review_mod._stage_failure_text(path, "r1", "ask", "e1")
            self.assertTrue(text.endswith("; fix that before retrying"))

    def test_missing_file_gives_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "missing.jsonl"
            self.assertEqual(
                review_mod._stage_failure_text(path, "r1", "ask", "e1"), "")

    def test_engine_with_no_failed_call_gives_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 0, "seconds": 5, "answer_chars": 10},
            ])
            self.assertEqual(
                review_mod._stage_failure_text(path, "r1", "ask", "e1"), "")

    def test_one_failed_call_is_singular(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60},
            ])
            text = review_mod._stage_failure_text(path, "r1", "ask", "e1")
            self.assertIn("1 failed call, ", text)
            self.assertNotIn("1 failed calls", text)

    def test_nan_seconds_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": float("nan")},
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60},
            ])
            text = review_mod._stage_failure_text(path, "r1", "ask", "e1")
            self.assertTrue(text.startswith("2 failed calls, 1.0 min"))
            self.assertNotIn("nan", text)

    def test_author_mismatch_gets_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60,
                 "error": "author mismatch in creditor lookup"},
            ])
            text = review_mod._stage_failure_text(path, "r1", "ask", "e1")
            self.assertTrue(text.endswith("; a retry may help"))

    def test_forbidden_gets_fix_hint(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calls.jsonl"
            _write_calls(path, [
                {"review_id": "r1", "stage": "ask", "engine": "e1",
                 "rc": 1, "seconds": 60,
                 "error": "403 Forbidden"},
            ])
            text = review_mod._stage_failure_text(path, "r1", "ask", "e1")
            self.assertTrue(text.endswith("; fix that before retrying"))

    def test_sign_in_hint_variants_get_fix_hint(self):
        errors = [
            "OAuth token has expired",
            "authentication_error",
            "insufficient_quota",
            "Insufficient credits",
            "429 quotas exceeded",
            "Error: not authenticated",
            "authorization failed",
            "not authorized",
        ]
        for error in errors:
            with self.subTest(error=error):
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "calls.jsonl"
                    _write_calls(path, [
                        {"review_id": "r1", "stage": "ask", "engine": "e1",
                         "rc": 1, "seconds": 60,
                         "error": error},
                    ])
                    text = review_mod._stage_failure_text(
                        path, "r1", "ask", "e1")
                    self.assertTrue(
                        text.endswith("; fix that before retrying"))

    def test_near_miss_errors_get_retry(self):
        for error in ["author mismatch", "creditor lookup failed"]:
            with self.subTest(error=error):
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "calls.jsonl"
                    _write_calls(path, [
                        {"review_id": "r1", "stage": "ask", "engine": "e1",
                         "rc": 1, "seconds": 60,
                         "error": error},
                    ])
                    text = review_mod._stage_failure_text(
                        path, "r1", "ask", "e1")
                    self.assertTrue(text.endswith("; a retry may help"))


class NoteTest(unittest.TestCase):

    def test_note_with_failure(self):
        self.assertEqual(
            review_mod._failed_stage_note(
                "ask", "a", "2 failed calls, 3.0 min; a retry may help",
                "b wrote those questions"),
            "ask calls failed on a "
            "(2 failed calls, 3.0 min; a retry may help); "
            "b wrote those questions")

    def test_note_without_failure(self):
        self.assertEqual(
            review_mod._failed_stage_note(
                "ask", "a", "", "b wrote those questions"),
            "ask calls failed on a; b wrote those questions")


if __name__ == "__main__":
    unittest.main()
