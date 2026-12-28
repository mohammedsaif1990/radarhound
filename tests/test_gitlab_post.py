"""GitLab merge requests: rh review --mr N --post as one note (#10)."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import github as github_mod
from radarhound import gitlab as gitlab_mod
from radarhound.engines.fake import FakeEngine

WEB = "https://gitlab.example.com/group/sub/-/merge_requests/7"
NOTES = "projects/group%2Fsub/merge_requests/7/notes"


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _engines(body):
    """Engines that find one defect with this body, or none for None."""
    hunt = '{"done": true, "files_read": 1}'
    if body is not None:
        hunt = json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": "app.py", "line_start": 1, "line_end": 2,
            "title": "Leak on error", "body": body, "trigger": "Run it.",
            "evidence": ["app.py:1"]}) + "\n" + hunt
    verify = json.dumps({"index": 0, "verdict": "CONFIRMED", "why": "real",
                         "evidence": ["app.py:1"]})

    def respond(task, workdir, tools, model, effort):
        return verify if task.startswith("## Findings under review") else hunt

    return {"fake": FakeEngine(responses=respond)}


class FakeGlab:
    """One merge request with its notes; ``down`` makes every write fail,
    ``unreadable`` makes every write work without an answer."""

    down = unreadable = False

    def __init__(self, mr_data):
        self.mr_data = mr_data
        self.user = {"username": "reviewer"}
        self.notes = []
        self.writes = []

    def api(self, path, method="GET", fields=None):
        if method == "GET":
            if path == "user":
                return self.user
            if path.startswith(NOTES + "?"):
                return [dict(note) for note in self.notes]
            if path == "projects/group%2Fsub/merge_requests/7":
                return dict(self.mr_data)
            raise AssertionError("unexpected read: %s" % path)
        if self.down:
            raise gitlab_mod.GlabError("glab api failed: HTTP 502")
        self.writes.append((method, path))
        if method == "POST" and path == NOTES:
            note = {"id": 100 + len(self.notes), "body": fields["body"],
                    "author": {"username": "Reviewer"}, "system": False}
            self.notes.append(note)
            return None if self.unreadable else note
        for note in self.notes:
            if method == "PUT" and path == "%s/%d" % (NOTES, note["id"]):
                note["body"] = fields["body"]
                return None if self.unreadable else note
        raise AssertionError("unexpected write: %s %s" % (method, path))


class ClientWriteTest(unittest.TestCase):
    def _run(self, returncode, stdout="", stderr=""):
        return mock.patch.object(
            gitlab_mod.subprocess, "run", return_value=SimpleNamespace(
                returncode=returncode, stdout=stdout, stderr=stderr))

    def test_a_write_sends_its_fields_as_json(self):
        with self._run(0, '{"id": 5}') as run:
            note = gitlab_mod.GlabClient().api(
                NOTES, method="POST", fields={"body": "one\ntwo"})
        self.assertEqual(note, {"id": 5})
        self.assertEqual(run.call_args.args[0], [
            "glab", "api", NOTES, "-X", "POST",
            "-H", "Content-Type: application/json", "--input", "-"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]),
                         {"body": "one\ntwo"})

    def test_a_failed_write_is_not_sent_twice(self):
        # The note may be there although the answer was an error.
        with self._run(1, stderr="HTTP 502") as run, \
                mock.patch.object(gitlab_mod.time, "sleep"), \
                self.assertRaisesRegex(gitlab_mod.GlabError, "HTTP 502"):
            gitlab_mod.GlabClient().api(
                NOTES, method="POST", fields={"body": "x"})
        self.assertEqual(run.call_count, 1)

    def test_a_glab_that_cannot_be_started_is_a_glab_error(self):
        denied = PermissionError(13, "Access is denied")
        with mock.patch.object(gitlab_mod.subprocess, "run",
                               side_effect=denied) as run, \
                self.assertRaisesRegex(gitlab_mod.GlabError,
                                       "glab could not be started"):
            gitlab_mod.GlabClient().api(NOTES)
        self.assertEqual(run.call_count, 1)

    def test_a_write_with_an_unreadable_answer_is_done(self):
        # Told as a failure, a review of the latest push is posted twice.
        for module, client in ((gitlab_mod, gitlab_mod.GlabClient()),
                               (github_mod, github_mod.GhClient())):
            with self.subTest(module.__name__), self._run(0, "<html>") as run:
                self.assertIsNone(client.api("x", method="POST", fields={}))
                self.assertEqual(run.call_count, 1)
                with self.assertRaisesRegex(Exception, "bad JSON"):
                    client.api("x")


class QuickActionTest(unittest.TestCase):
    def test_only_a_line_that_is_a_quick_action_is_escaped(self):
        for text, expected in (
                ("/merge", "\\/merge"),
                ("one\n/close now\ntwo", "one\n\\/close now\ntwo"),
                ("one\r\n/merge", "one\n\\/merge"),
                ("one\r/merge", "one\n\\/merge"),
                ("run /merge", "run /merge"),
                ("/usr/bin/x", "/usr/bin/x"),
                ("/etc.conf", "/etc.conf")):
            with self.subTest(text):
                self.assertEqual(gitlab_mod._no_quick_actions(text), expected)


class LinkTest(unittest.TestCase):
    def test_a_link_from_an_older_gitlab_address(self):
        # GitLab before 13 has no "/-/" in the address of a merge request.
        for web in (WEB, WEB.replace("/-/", "/")):
            with self.subTest(web):
                target = gitlab_mod.PostTarget(None, "group/sub", 7, web)
                link = target._link("abc")
                self.assertIsNotNone(link)
                self.assertEqual(
                    link("app.py", 1, 2), "https://gitlab.example.com"
                    "/group/sub/-/blob/abc/app.py#L1-2")


class MergeRequestPostTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-glpost-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        self.base = self._commit("app.py", "print(1)\nprint(1)\n")
        _git(self.repo, "checkout", "-b", "feat-mr")
        self.head = self._commit("app.py", "print(2)\nprint(2)\n")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.repo)
        from radarhound.cli import main
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["init"]), 0)
        self._config("sweep")
        from radarhound import canary as canary_mod
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [], "seconds": 0.1,
                 "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        self.client = FakeGlab(self._mr())

    def _config(self, hunt_mode):
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "%s"\ngitlab_project = "group/sub"\n' % hunt_mode,
            encoding="utf-8")

    def _commit(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")
        _git(self.repo, "add", name)
        _git(self.repo, "commit", "-m", "change " + name)
        return _git(self.repo, "rev-parse", "HEAD").strip()

    def _mr(self):
        return {"source_branch": "feat-mr", "title": "Make it two",
                "description": "Prints 2.", "web_url": WEB,
                "diff_refs": {"base_sha": self.base, "start_sha": self.base,
                              "head_sha": self.head}}

    def _push(self, name, text):
        self.head = self._commit(name, text)
        self.client.mr_data = self._mr()

    def _review(self, body="Body of the leak.", **kwargs):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(
                repo=self.repo, mr=7, client=self.client,
                engines=kwargs.pop("engines", None) or _engines(body),
                **kwargs)
        return info, err.getvalue()

    def _bodies(self):
        return [note["body"] for note in self.client.notes]

    def test_post_creates_one_note_then_edits_it(self):
        info, err = self._review(post=True)
        self.assertEqual(len(self.client.notes), 1)
        body = self._bodies()[0]
        self.assertTrue(body.startswith(github_mod.COMMENT_MARKER))
        self.assertIn("Leak on error", body)
        self.assertIn("[`app.py:1-2`](https://gitlab.example.com/group/sub"
                      "/-/blob/%s/app.py#L1-2)" % self.head, body)
        self.assertEqual(info["posted_url"], WEB + "#note_100")
        self.assertIsNone(info["post_error"])
        self.assertIn("posted the review comment on merge request !7", err)
        _info, err = self._review(None, post=True, again=True)
        self.assertEqual(self.client.writes,
                         [("POST", NOTES), ("PUT", NOTES + "/100")])
        self.assertIn("No findings", self._bodies()[0])
        self.assertIn("updated the review comment on merge request !7", err)

    def test_without_post_and_on_a_dry_run_nothing_is_written(self):
        self._review()
        self._review(post=True, dry_run=True, again=True)
        self.assertEqual(self.client.writes, [])

    def test_a_quick_action_in_a_finding_is_posted_as_text(self):
        self._review("Drops the lock.\n\n/merge\n/approve", post=True)
        lines = self._bodies()[0].splitlines()
        self.assertIn("\\/merge", lines)
        self.assertIn("\\/approve", lines)
        self.assertNotIn("/merge", lines)

    def test_only_the_own_review_note_is_edited(self):
        marker = github_mod.COMMENT_MARKER
        self.client.notes = [
            {"id": 1, "body": marker + " x", "author": {"username": "other"}},
            {"id": 2, "body": "quoting " + marker,
             "author": {"username": "reviewer"}},
            {"id": 3, "body": marker, "author": {"username": "reviewer"},
             "system": True}]
        self._review(post=True)
        self.assertEqual(self.client.writes, [("POST", NOTES)])
        self.assertEqual(len(self.client.notes), 4)

    def test_an_unknown_user_posts_nothing(self):
        self.client.user = {}
        info, _err = self._review(post=True)
        self.assertIn("signed-in GitLab user", info["post_error"])
        self.assertEqual(self.client.writes, [])

    def test_a_latest_push_gets_a_note_of_its_own(self):
        self._review(post=True)
        first = self._bodies()[0]
        self._push("more.py", "y = 2\n")
        self._review(None, post=True, scope_choice="latest")
        self.assertEqual(len(self.client.notes), 2)
        self.assertEqual(self._bodies()[0], first)
        self.assertTrue(
            self._bodies()[1].startswith(github_mod.LATEST_MARKER))

    def test_a_post_after_a_new_push_covers_the_whole_merge_request(self):
        self._review(post=True)
        self._push("more.py", "y = 2\n")
        info, _err = self._review(post=True)
        self.assertEqual(info["scope"].range_from, self.base)
        self.assertEqual(len(self.client.notes), 1)

    def test_a_failed_latest_push_post_is_posted_by_the_next_run(self):
        self._review(post=True)
        self._push("more.py", "y = 2\n")
        self.client.down = True
        info, err = self._review(post=True, scope_choice="latest")
        self.assertIn("HTTP 502", info["post_error"])
        self.assertIn("the next --post run for merge request !7 posts it",
                      err)
        pending = self.repo / ".radarhound" / "post-pending.json"
        self.assertEqual(list(json.loads(pending.read_text(
            encoding="utf-8"))), ["group/sub!7"])
        self.client.down = False
        self._review(post=True, scope_choice="latest")
        self.assertEqual(len(self.client.notes), 2)
        self.assertFalse(pending.exists())

    def test_a_post_without_a_readable_answer_is_not_posted_again(self):
        self.client.unreadable = True
        self._review(post=True)
        self._push("more.py", "y = 2\n")
        for _run in range(2):
            info, _err = self._review(post=True, scope_choice="latest",
                                      again=True)
            self.assertIsNone(info["post_error"])
            self.assertIsNone(info["posted_url"])
            self.assertEqual(len(self.client.notes), 2)
        self.assertEqual([method for method, _path in self.client.writes],
                         ["POST", "POST"])
        self.assertFalse((self.repo / ".radarhound"
                          / "post-pending.json").exists())

    def test_a_failed_post_keeps_the_review(self):
        self.client.down = True
        info, err = self._review(post=True)
        self.assertTrue(Path(info["json"]).is_file())
        self.assertIn("HTTP 502", info["post_error"])
        self.assertIn("the review is saved, but posting it to merge request "
                      "!7 failed", err)

    def test_a_merge_request_that_cannot_be_read_exits_2(self):
        def broken(path, method="GET", fields=None):
            raise gitlab_mod.GlabError("glab api failed: HTTP 404")

        self.client.api = broken
        err = io.StringIO()
        from radarhound.review import run_review
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, mr=7, client=self.client,
                       engines=_engines(None))
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("radarhound: glab api failed: HTTP 404", err.getvalue())

    def test_a_resumed_review_still_incomplete_posts_nothing(self):
        self._config("questions")
        rid = "20260102-000000-%s" % self.head[:7]
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (rid + ".json")).write_text(json.dumps({
            "id": rid, "status": "incomplete", "hunt_mode": "questions",
            "head_sha": self.head, "base_sha": self.base,
            "range": "%s..%s" % (self.base, self.head),
            "range_from": self.base, "scope_choice": "auto",
            "incremental": False, "files": [], "findings": [],
            "decision": {"depth": "deep", "reason": "test"},
            "calls": {"count": 0},
            "chunks": [{"files": ["app.py"], "diff_lines": 2}],
            "questions": [{
                "q": "claim", "file": "app.py", "line": 1, "risk": 3,
                "kept": True, "rank": 1, "chunk": 1, "order": 0,
                "probe_status": "failed"}]}), encoding="utf-8")
        info, err = self._review(
            post=True, resume=True,
            engines={"fake": FakeEngine(responses={"*": ""})})
        self.assertEqual(info["status"], "incomplete")
        self.assertIn("the resumed review is still incomplete; nothing was "
                      "posted on merge request !7", err)
        self.assertEqual(self.client.writes, [])


if __name__ == "__main__":
    unittest.main()
