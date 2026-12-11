"""A latest-push review whose post failed is posted on the next --post run (#27)."""

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import github as github_mod
from radarhound import review as review_mod


class _Client:
    def __init__(self, fail=0):
        self.fail = fail
        self.posts = []

    def api(self, path, method="GET", fields=None):
        if method == "POST":
            if self.fail:
                self.fail -= 1
                raise github_mod.GhError("HTTP 502")
            self.posts.append(fields["body"])
            return {"html_url": "https://example.invalid/c/%d" % len(self.posts)}
        raise AssertionError("unexpected call: %s %s" % (method, path))


def _payload(rid, head):
    return {"id": rid, "head_sha": head, "scope_choice": "latest",
            "incremental": True, "status": "reviewed",
            "findings": [{"severity": "major", "file": "a.py", "line": 3,
                          "title": "bug %s" % rid, "body": "x",
                          "introduced": True}]}


class PostPendingTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-pending-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.reviews = self.root / ".radarhound" / "reviews"
        self.reviews.mkdir(parents=True)

    def _save(self, rid, head):
        path = self.reviews / ("%s.json" % rid)
        path.write_text(json.dumps(_payload(rid, head)), encoding="utf-8")
        return path

    def _pending(self):
        path = self.root / ".radarhound" / "post-pending.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _retry(self, client):
        with redirect_stderr(io.StringIO()) as err:
            n = review_mod._retry_pending_posts(
                self.root, client, "acme/widget", 7)
        return n, err.getvalue()

    def _mark(self, path):
        with redirect_stderr(io.StringIO()):
            review_mod._mark_post_pending(self.root, "acme/widget", 7, path)

    def test_nothing_pending_posts_nothing(self):
        client = _Client()
        self.assertEqual(self._retry(client)[0], 0)
        self.assertEqual(client.posts, [])

    def test_a_failed_post_is_posted_by_the_next_run_once(self):
        self._mark(self._save("r1", "a" * 40))
        self._mark(self._save("r1", "a" * 40))  # marked twice: kept once
        self.assertEqual(self._pending(), {"acme/widget#7": ["r1.json"]})
        client = _Client()
        n, err = self._retry(client)
        self.assertEqual(n, 0)
        self.assertEqual(len(client.posts), 1)
        self.assertIn("r1", err)
        self.assertIsNone(self._pending())
        self.assertEqual(self._retry(client)[0], 0)
        self.assertEqual(len(client.posts), 1)

    def test_oldest_first_and_a_new_failure_keeps_the_rest(self):
        self._mark(self._save("r1", "a" * 40))
        self._mark(self._save("r2", "b" * 40))
        client = _Client(fail=1)
        self.assertEqual(self._retry(client)[0], 2)
        self.assertEqual(self._pending(),
                         {"acme/widget#7": ["r1.json", "r2.json"]})
        n, _ = self._retry(client)
        self.assertEqual(n, 0)
        self.assertEqual(len(client.posts), 2)
        self.assertIn("bug r1", client.posts[0])
        self.assertIn("bug r2", client.posts[1])
        self.assertIsNone(self._pending())

    def test_a_deleted_review_is_dropped(self):
        path = self._save("r1", "a" * 40)
        self._mark(path)
        path.unlink()
        client = _Client()
        self.assertEqual(self._retry(client)[0], 0)
        self.assertIsNone(self._pending())

    def test_another_pull_request_is_left_alone(self):
        self._mark(self._save("r1", "a" * 40))
        with redirect_stderr(io.StringIO()):
            n = review_mod._retry_pending_posts(
                self.root, _Client(), "acme/widget", 8)
        self.assertEqual(n, 0)
        self.assertEqual(self._pending(), {"acme/widget#7": ["r1.json"]})

    def test_bad_names_and_values_are_dropped(self):
        self._save("r1", "a" * 40)
        (self.root / ".radarhound" / "post-pending.json").write_text(
            json.dumps({"acme/widget#7": ["../../x.json", "r1.json", 5],
                        "acme/widget#8": "r1.json"}), encoding="utf-8")
        client = _Client()
        self.assertEqual(self._retry(client)[0], 0)
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(self._pending(), {"acme/widget#8": "r1.json"})
        with redirect_stderr(io.StringIO()):
            left = review_mod._retry_pending_posts(
                self.root, client, "acme/widget", 8)
        self.assertEqual(left, 0)
        self.assertEqual(len(client.posts), 1)
        self.assertIsNone(self._pending())

    def test_the_key_ignores_the_repo_case(self):
        self._save("r1", "a" * 40)
        with redirect_stderr(io.StringIO()):
            review_mod._mark_post_pending(
                self.root, "Acme/Widget", 7, self.reviews / "r1.json")
        client = _Client()
        self._retry(client)
        self.assertEqual(len(client.posts), 1)

    def test_a_broken_pending_file_reads_as_empty(self):
        (self.root / ".radarhound" / "post-pending.json").write_text(
            "{not json", encoding="utf-8")
        self.assertEqual(self._retry(_Client())[0], 0)


if __name__ == "__main__":
    unittest.main()
