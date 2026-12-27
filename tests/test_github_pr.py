"""GitHub pull requests: rh review --pr N, and --post as one comment."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import config as config_mod
from radarhound import github as github_mod
from radarhound.engines.fake import FakeEngine


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _engines(with_finding):
    hunt = "\n".join([
        json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": "app.py", "line_start": 1, "line_end": 1,
            "title": "Leak on error", "body": "Body of the leak.",
            "trigger": "Run it.", "evidence": ["app.py:1"]}),
        '{"done": true, "files_read": 1}'])
    verify = json.dumps({"index": 0, "verdict": "CONFIRMED", "why": "real",
                         "evidence": ["app.py:1"]})

    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            return verify if with_finding else ""
        return hunt if with_finding else '{"done": true, "files_read": 0}\n'
    return {"fake": FakeEngine(responses=respond)}


class FakeGh:
    def __init__(self, pr_data):
        self.pr_data = pr_data
        self.comments = []
        self.calls = []

    def api(self, path, method="GET", fields=None):
        self.calls.append((method, path, fields))
        if method == "GET" and path == "user":
            return {"login": "Reviewer"}
        if method == "GET" and path == "repos/acme/widget/pulls/7":
            return dict(self.pr_data)
        if method == "GET" and path.startswith("repos/acme/widget/issues/7/comments"):
            return [dict(c) for c in self.comments]
        if method == "POST" and path == "repos/acme/widget/issues/7/comments":
            comment = {"id": 100 + len(self.comments), "body": fields["body"],
                       "user": {"login": "reviewer"},
                       "html_url": "https://github.com/acme/widget/pull/7#c%d"
                       % (100 + len(self.comments))}
            self.comments.append(comment)
            return comment
        if method == "PATCH" and path.startswith("repos/acme/widget/issues/comments/"):
            cid = int(path.rsplit("/", 1)[1])
            for comment in self.comments:
                if comment["id"] == cid:
                    comment["body"] = fields["body"]
                    return comment
        raise AssertionError("unexpected call: %s %s" % (method, path))


class PullRequestReviewTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-pr-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        (self.repo / "app.py").write_text("print(1)\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "commit", "-m", "base")
        self.fork_point = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "-b", "feat-pr")
        (self.repo / "app.py").write_text("print(2)\n", encoding="utf-8")
        _git(self.repo, "commit", "-am", "feat change")
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()
        # main moves on after the branch was cut; it must not enter the range.
        _git(self.repo, "checkout", "main")
        (self.repo / "other.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.repo, "add", "other.py")
        _git(self.repo, "commit", "-m", "later on main")
        self.base_tip = _git(self.repo, "rev-parse", "HEAD").strip()

        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main as _main
        with redirect_stdout(io.StringIO()):
            self.assertEqual(_main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\ngithub_repo = "acme/widget"\n',
            encoding="utf-8")
        from radarhound import canary as canary_mod
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [], "seconds": 0.1,
                 "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")

    def _pr(self):
        return {"number": 7, "title": "Make it two", "body": "Prints 2.",
                "head": {"sha": self.head, "ref": "feat-pr"},
                "base": {"sha": self.base_tip, "ref": "main"}}

    def _review(self, client, **kwargs):
        from radarhound.review import run_review

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(repo=self.repo, pr=7, client=client,
                              engines=_engines(kwargs.pop("finding", True)),
                              **kwargs)
        return info, err.getvalue()

    def test_range_is_merge_base_to_head_keyed_by_the_pr(self):
        client = FakeGh(self._pr())
        info, _err = self._review(client)
        self.assertEqual(info["scope"].range_from, self.fork_point)
        self.assertEqual(info["scope"].head_sha, self.head)
        self.assertEqual([f.path for f in info["scope"].files], ["app.py"])
        self.assertEqual(info["pr"], 7)
        self.assertEqual(info["context"]["title"], "Make it two")
        state = json.loads((self.repo / ".radarhound" / "state.json")
                           .read_text(encoding="utf-8"))
        # Keyed by the PR, never by the head branch name (a fork's "main"
        # would share the key with a local review of main).
        self.assertEqual(state.get("github:acme/widget#7"), self.head)
        self.assertNotIn("feat-pr", state)
        self.assertFalse(client.comments, "no --post, nothing posted")

    def test_post_creates_one_comment_then_edits_it(self):
        client = FakeGh(self._pr())
        info, err = self._review(client, post=True)
        self.assertEqual(len(client.comments), 1)
        body = client.comments[0]["body"]
        self.assertIn(github_mod.COMMENT_MARKER, body)
        self.assertIn("Leak on error", body)
        self.assertIn("https://github.com/acme/widget/blob/%s/app.py#L1"
                      % self.head, body)
        self.assertIn("posted the review comment", err)
        self.assertEqual(info["posted_url"], client.comments[0]["html_url"])

        info, err = self._review(client, post=True, again=True, finding=False,
                                 scope_choice="mr")
        self.assertEqual(len(client.comments), 1)
        self.assertIn("No findings", client.comments[0]["body"])
        self.assertIn("updated the review comment", err)

    def test_post_on_a_docs_only_pr_says_nothing_was_reviewed(self):
        _git(self.repo, "checkout", "-b", "docs-pr", self.fork_point)
        (self.repo / "NOTES.md").write_text("# Notes\n\nText.\n",
                                            encoding="utf-8")
        _git(self.repo, "add", "NOTES.md")
        _git(self.repo, "commit", "-m", "notes")
        pr = self._pr()
        pr["head"] = {"sha": _git(self.repo, "rev-parse", "HEAD").strip(),
                      "ref": "docs-pr"}
        client = FakeGh(pr)
        info, err = self._review(client, post=True)
        self.assertEqual(len(client.comments), 1)
        body = client.comments[0]["body"]
        self.assertIn("Nothing to review in `%s..%s`: 0 code lines (1 docs "
                      "files, 0 test files)." % (self.fork_point[:7],
                                                  pr["head"]["sha"][:7]), body)
        # Text directly above "---" would render as a heading.
        self.assertIn(".\n\n---\n", body)
        self.assertNotIn("No findings", body)
        self.assertNotIn("incomplete", body)
        self.assertIn("posted the review comment", err)
        self.assertEqual(info["posted_url"], client.comments[0]["html_url"])
        self.assertEqual(info["pr"], 7)
        # A second --post edits the same comment.
        self._review(client, post=True)
        self.assertEqual(len(client.comments), 1)

    def test_post_after_a_new_push_covers_the_whole_pr(self):
        client = FakeGh(self._pr())
        self._review(client, post=True)
        _git(self.repo, "checkout", "feat-pr")
        (self.repo / "more.py").write_text("y = 2\n", encoding="utf-8")
        _git(self.repo, "add", "more.py")
        _git(self.repo, "commit", "-m", "second push")
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "main")
        client.pr_data = self._pr()
        info, _err = self._review(client, post=True)
        self.assertEqual(info["scope"].range_from, self.fork_point)
        self.assertEqual(sorted(f.path for f in info["scope"].files),
                         ["app.py", "more.py"])
        self.assertEqual(len(client.comments), 1)
        self.assertIn("Leak on error", client.comments[0]["body"])

    def _push(self, name, text):
        _git(self.repo, "checkout", "feat-pr")
        (self.repo / name).write_text(text, encoding="utf-8")
        _git(self.repo, "add", name)
        _git(self.repo, "commit", "-m", "push " + name)
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "main")

    def test_a_latest_push_with_nothing_to_review_posts_nothing(self):
        # The first review posted findings that still apply; a later look
        # at only the newest commits must never replace them.
        client = FakeGh(self._pr())
        self._review(client, post=True)
        first = client.comments[0]["body"]
        self._push("NOTES.md", "# Notes")
        client.pr_data = self._pr()
        info, err = self._review(client, post=True, scope_choice="latest")
        self.assertEqual([c["body"] for c in client.comments], [first])
        self.assertIn("nothing was posted on pull request #7", err)
        self.assertIsNone(info["posted_url"])
        self.assertIsNone(info["post_error"])

    def test_a_clean_latest_push_says_so_in_its_own_comment(self):
        # #101: a code push that is reviewed and clean gets a short comment
        # of its own, so the PR shows the push was checked; the findings
        # of the earlier comment are never wiped.
        client = FakeGh(self._pr())
        self._review(client, post=True)
        first = client.comments[0]["body"]
        self._push("more.py", "y = 2")
        client.pr_data = self._pr()
        info, err = self._review(client, post=True, scope_choice="latest",
                                 finding=False)
        self.assertTrue(info["scope"].incremental)
        self.assertEqual(len(client.comments), 2)
        self.assertEqual(client.comments[0]["body"], first)
        second = client.comments[1]["body"]
        self.assertIn(github_mod.LATEST_MARKER, second)
        self.assertIn("No findings in", second)
        self.assertIn("posted the review comment", err)

    def test_post_quiet_reviews_off_posts_nothing_and_says_why(self):
        config_mod.set_value(self.repo, "post_quiet_reviews", False)
        client = FakeGh(self._pr())
        self._review(client, post=True)
        first = client.comments[0]["body"]
        self._push("more.py", "y = 2")
        client.pr_data = self._pr()
        _info, err = self._review(client, post=True, scope_choice="latest",
                                  finding=False)
        self.assertEqual([c["body"] for c in client.comments], [first])
        self.assertIn("the latest commits have no new findings; nothing was "
                      "posted on pull request #7 (post_quiet_reviews is off)",
                      err)
        self.assertNotIn("nothing new in the latest commits", err)

    def test_a_latest_push_with_findings_gets_its_own_comment(self):
        client = FakeGh(self._pr())
        self._review(client, post=True)
        first = client.comments[0]["body"]
        self._push("more.py", "y = 2")
        client.pr_data = self._pr()
        info, err = self._review(client, post=True, scope_choice="latest")
        self.assertEqual(len(client.comments), 2)
        self.assertEqual(client.comments[0]["body"], first)
        second = client.comments[1]["body"]
        self.assertIn(github_mod.LATEST_MARKER, second)
        self.assertNotIn(github_mod.COMMENT_MARKER, second)
        self.assertIn("## Radarhound review of the latest push", second)
        self.assertIn("Only the commits since the last review were checked",
                      second)
        self.assertIn("posted the review comment", err)
        # Running it again finds no newer commits: no third comment.
        _info2, err2 = self._review(client, post=True, scope_choice="latest")
        self.assertEqual(len(client.comments), 2)
        self.assertIn("nothing was posted on pull request #7", err2)
        # A whole-PR post still edits the first comment, not the second.
        self._review(client, post=True, again=True, finding=False,
                     scope_choice="mr")
        self.assertEqual(len(client.comments), 2)
        self.assertIn("No findings", client.comments[0]["body"])
        self.assertEqual(client.comments[1]["body"], second)

    def test_a_failed_latest_push_post_is_posted_by_the_next_run(self):
        # #27: the state moved on, so the next run has nothing new; it
        # posts the pending review all the same.
        class Flaky(FakeGh):
            down = False

            def api(self, path, method="GET", fields=None):
                if method != "GET" and self.down:
                    raise github_mod.GhError("HTTP 502")
                return super().api(path, method, fields)

        client = Flaky(self._pr())
        self._review(client, post=True)
        self._push("more.py", "y = 2")
        client.pr_data = self._pr()
        client.down = True
        info, _err = self._review(client, post=True, scope_choice="latest")
        self.assertIn("HTTP 502", info["post_error"])
        pending = self.repo / ".radarhound" / "post-pending.json"
        self.assertEqual(json.loads(pending.read_text(encoding="utf-8")),
                         {"acme/widget#7": [Path(info["json"]).name]})
        self.assertEqual(len(client.comments), 1)
        client.down = False
        _info, err = self._review(client, post=True, scope_choice="latest")
        self.assertEqual(len(client.comments), 2)
        self.assertIn("whose post failed before", err)
        self.assertFalse(pending.exists())

    def test_a_dry_run_does_not_post_pending_reviews(self):
        client = FakeGh(self._pr())
        self._review(client, post=True)
        (self.repo / ".radarhound" / "post-pending.json").write_text(
            json.dumps({"acme/widget#7": ["nope.json"]}), encoding="utf-8")
        self._review(client, post=True, dry_run=True)
        self.assertTrue(
            (self.repo / ".radarhound" / "post-pending.json").exists())

    def test_a_saved_latest_push_review_is_not_posted_twice(self):
        # If the state write after the post is lost, the next run finds
        # the same range already reviewed. It must not add a copy.
        client = FakeGh(self._pr())
        self._review(client, post=True)
        state_file = self.repo / ".radarhound" / "state.json"
        before = state_file.read_text(encoding="utf-8")
        self._push("more.py", "y = 2")
        client.pr_data = self._pr()
        self._review(client, post=True, scope_choice="latest")
        self.assertEqual(len(client.comments), 2)
        state_file.write_text(before, encoding="utf-8")
        info, err = self._review(client, post=True, scope_choice="latest")
        self.assertTrue(info.get("already_reviewed"))
        self.assertEqual(len(client.comments), 2)
        self.assertIn("it is not posted again", err)
        self.assertIsNone(info["posted_url"])
        self.assertIsNone(info["post_error"])

    def test_post_of_an_already_reviewed_range_posts_that_review(self):
        client = FakeGh(self._pr())
        self._review(client, scope_choice="mr")
        self.assertFalse(client.comments)
        info, err = self._review(client, post=True, scope_choice="mr")
        self.assertTrue(info.get("already_reviewed"))
        self.assertEqual(len(client.comments), 1)
        self.assertIn("Leak on error", client.comments[0]["body"])
        self.assertIn("posted the review comment", err)

    def test_a_marker_comment_by_someone_else_is_never_edited(self):
        client = FakeGh(self._pr())
        client.comments.append({"id": 50, "user": {"login": "someone"},
                                "body": "quoting " + github_mod.COMMENT_MARKER,
                                "html_url": "u50"})
        self._review(client, post=True)
        self.assertEqual(len(client.comments), 2)
        self.assertTrue(client.comments[0]["body"].startswith("quoting"))
        self.assertFalse([c for c in client.calls if c[0] == "PATCH"])

    def test_no_fetch_with_a_missing_head_exits_2_without_fetching(self):
        pr = self._pr()
        pr["head"] = {"sha": "1" * 40, "ref": "gone"}
        err = io.StringIO()
        from radarhound.review import run_review
        with redirect_stderr(err), redirect_stdout(io.StringIO()),                 self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, pr=7, client=FakeGh(pr),
                       engines=_engines(False), no_fetch=True)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("fetching is off", err.getvalue())

    def test_failed_post_on_an_already_reviewed_range_is_reported(self):
        class Failing(FakeGh):
            def api(self, path, method="GET", fields=None):
                if method != "GET":
                    raise github_mod.GhError("HTTP 403")
                return super().api(path, method, fields)

        client = Failing(self._pr())
        self._review(client, scope_choice="mr")
        info, _err = self._review(client, post=True, scope_choice="mr")
        self.assertTrue(info.get("already_reviewed"))
        self.assertIn("HTTP 403", info["post_error"])

    def test_cli_exits_1_when_the_post_failed(self):
        from radarhound import cli
        from unittest import mock

        with mock.patch("radarhound.review.run_review",
                        return_value={"status": "reviewed", "failed_calls": 0,
                                      "post_error": "HTTP 403"}):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["review", "--pr", "7", "--post"]), 1)

    def test_post_failure_keeps_the_review(self):
        class Failing(FakeGh):
            def api(self, path, method="GET", fields=None):
                if method != "GET":
                    raise github_mod.GhError("HTTP 403")
                return super().api(path, method, fields)

        info, err = self._review(Failing(self._pr()), post=True)
        self.assertTrue(Path(info["json"]).is_file())
        self.assertIn("HTTP 403", info["post_error"])
        self.assertIn("the review is saved", err)

    def _no_merge_base(self, shallow):
        """The message of a review whose head shares no history."""
        _git(self.repo, "checkout", "-q", "--orphan", "alone")
        _git(self.repo, "commit", "-q", "-m", "shares no history")
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()
        if shallow:
            (self.repo / ".git" / "shallow").write_bytes(
                (self.head + "\n").encode("ascii"))
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            github_mod.resolve_pr(
                self.repo, FakeGh(self._pr()), "acme/widget", 7)
        self.assertEqual(raised.exception.code, 2)
        for text in ("no merge base for pull request #7", self.base_tip[:7],
                     self.head[:7]):
            self.assertIn(text, err.getvalue())
        return err.getvalue()

    def test_no_merge_base_in_a_full_clone_says_the_histories_differ(self):
        text = self._no_merge_base(shallow=False)
        self.assertIn("may share no history", text)
        self.assertNotIn("--unshallow", text)

    def test_no_merge_base_in_a_shallow_clone_names_the_fix(self):
        self.assertIn("git fetch --unshallow",
                      self._no_merge_base(shallow=True))

    def test_pr_and_mr_together_or_post_alone_exit_2(self):
        from radarhound.review import run_review

        for kwargs in ({"pr": 7, "mr": 7}, {"post": True},
                       {"pr": 7, "base": "main"}):
            with redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, client=FakeGh(self._pr()),
                           engines=_engines(False), **kwargs)
            self.assertEqual(raised.exception.code, 2, kwargs)

    def test_nothing_new_on_a_pr_says_the_host_may_lag(self):
        from radarhound.review import run_review

        client = FakeGh(self._pr())
        self._review(client)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, pr=7, client=client,
                       engines=_engines(True))
        self.assertEqual(raised.exception.code, 4)
        self.assertIn("no new commits since the last review",
                      err.getvalue())
        self.assertIn("%s is the head GitHub reported for the pull request"
                      % self.head[:7], err.getvalue())
        self.assertIn("if you pushed just now, GitHub may not show the push "
                      "yet", err.getvalue())

    def test_changelog_names_the_lag_hint(self):
        text = (Path(__file__).resolve().parent.parent / "CHANGELOG.md"
                ).read_text(encoding="utf-8")
        self.assertIn("names the head GitHub reported and says a push made "
                      "just now may not show yet", " ".join(text.split()))


class RepoAndFetchTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-prf-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt")
        _git(self.repo, "commit", "-m", "base")

    def test_repo_from_origin_or_config(self):
        class Cfg:
            github_repo = ""

        _git(self.repo, "remote", "add", "origin",
             "git@github.com:acme/widget.git")
        self.assertEqual(github_mod.repo_or_exit(self.repo, Cfg()), "acme/widget")
        Cfg.github_repo = "other/name"
        self.assertEqual(github_mod.repo_or_exit(self.repo, Cfg()), "other/name")
        Cfg.github_repo = ""
        _git(self.repo, "remote", "set-url", "origin",
             "https://gitlab.com/acme/widget.git")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            github_mod.repo_or_exit(self.repo, Cfg())

    def test_fetch_source_is_the_api_repo_not_a_fork_origin(self):
        _git(self.repo, "remote", "add", "origin",
             "https://github.com/me/widget.git")
        self.assertEqual(github_mod._fetch_source(self.repo, "me/widget"),
                         "origin")
        self.assertEqual(github_mod._fetch_source(self.repo, "acme/widget"),
                         "https://github.com/acme/widget.git")

    def test_missing_head_is_fetched_as_pull_ref(self):
        bare = Path(tempfile.mkdtemp(prefix="rh-test-prb-")).resolve()
        self.addCleanup(shutil.rmtree, str(bare), True)
        _git(bare, "init", "--bare", "-b", "main")
        _git(self.repo, "remote", "add", "origin", str(bare))
        _git(self.repo, "push", "-q", "origin", "main")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "-b", "contrib")
        _git(self.repo, "commit", "--allow-empty", "-m", "from a fork")
        head = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "push", "-q", "origin", "HEAD:refs/pull/7/head")
        _git(self.repo, "checkout", "main")
        _git(self.repo, "branch", "-D", "contrib")
        _git(self.repo, "reflog", "expire", "--expire=now", "--all")
        _git(self.repo, "gc", "-q", "--prune=now")
        self.assertFalse(github_mod._has_commit(self.repo, head))
        github_mod.ensure_commits(self.repo, 7, base, head, repo=None)
        self.assertTrue(github_mod._has_commit(self.repo, head))


class MentionTest(unittest.TestCase):
    def test_an_at_word_in_a_finding_notifies_nobody(self):
        body = github_mod.comment_body({"id": "r1", "findings": [{
            "fp": "a" * 16, "severity": "Major", "file": "a.py",
            "line_start": 1, "title": "@cached hides the error",
            "body": "Ask @acme/core.", "trigger": "Call (@retry)."}]},
            "acme/widget", "b" * 40)
        self.assertIn("### Major: @\u200bcached hides", body)
        self.assertIn("Ask @\u200bacme/core.", body)
        self.assertIn("Call (@\u200bretry).", body)

    def test_code_and_addresses_stay_as_they_are(self):
        for text in ("Use `@cached` here", "``a ` @b``", "mail a@b.example",
                     "[x](https://h.example/@types/a.ts#L1)",
                     "see https://h.example/@types/a.ts", "a @ b",
                     "```py\n@cached\ndef f():\n```\nend",
                     "```\n@a\n```py\n@b\n```", "~~~\n@cached\n",
                     "   ```\r\n@a\r\n   ```", "````\n```\n@a\n````"):
            with self.subTest(text):
                self.assertEqual(github_mod._no_mentions(text), text)

    def test_a_backtick_that_opens_no_code_hides_no_mention(self):
        for text in ("a ` b @ann", "a ` b\n\n@ann ` c", "\\` @ann `",
                     "`` a ` @ann", "```x``` @ann", "```py\nx\n```\n@ann",
                     "(https://h.example/a)@ann", "<https://h.example>@ann",
                     "```\r\nx\r\n```\r\n@ann", "```\nx\n```` \n@ann",
                     "```\r\nx\r\n``` \r\n@ann",
                     "```\r\nx\r\n````\r\n@ann",
                     "    ```\n@ann"):
            with self.subTest(text):
                self.assertEqual(github_mod._no_mentions(text),
                                 text.replace("@", "@\u200b"))


class KeyTest(unittest.TestCase):
    WORD = "abcd" + "1234efgh"

    def test_a_posted_review_shows_no_key(self):
        body = github_mod.comment_body({"id": "r1", "findings": [{
            "fp": "a" * 16, "severity": "Major", "file": "a.py",
            "line_start": 1, "title": "glpat-%s is in the code" % self.WORD,
            "body": "Line 1 sets password = '%s'." % self.WORD,
            "trigger": "Send Bearer %s." % self.WORD, "verdict": "UNSURE",
            "unsure_why": "sk-%s may be a test key" % self.WORD}]},
            "acme/widget", "b" * 40)
        for part in ("### Major: *** is in the code",
                     "Line 1 sets password = '***'.", "Send Bearer ***.",
                     "**Not confirmed:** *** may be a test key"):
            self.assertIn(part, body)
        self.assertIn("/blob/%s/a.py" % ("b" * 40), body)

    def test_words_about_keys_and_code_stay_as_they_are(self):
        from radarhound.engines import mask_private

        for text in ("the key is read once", "key: str, token: Optional",
                     "the bearer\nhandler2024 reads it",
                     "cache_key = build_key_v2(order)", "token=request2.token",
                     "password=None", "sort(key=len)", "pk_orders_2024",
                     "test_a_token_that_is_too_long_gets_cut_at_2000",
                     "app/src2/main/java/com/Token.java:120",
                     "fixed in %s" % ("0a1b2c3d" * 5)):
            with self.subTest(text):
                self.assertEqual(mask_private(text), text)

    def test_the_known_shapes_of_keys_are_masked(self):
        from radarhound.engines import mask_private

        for start in ("sk-ant-", "sk_live_", "ghp_", "github_pat_", "xoxb-"):
            with self.subTest(start):
                self.assertEqual(mask_private(start + "abcd1234"), "***")
        name = "SECRET_KEY: "
        bearer = "Bearer \t"
        for text, shown in (
                (bearer + self.WORD, bearer + "***"),
                ("AKIA" + "ABCD1234" * 2, "***"),
                (".".join(["eyJ" + "abc123"] * 3), "***"),
                (name + "ab/cd+" + "12345==", name + "***"),
                ('"token": "abcd1234"', '"token": "***"')):
            with self.subTest(text):
                self.assertEqual(mask_private(text), shown)


class CommentBodyTest(unittest.TestCase):
    def test_incomplete_and_long_reviews(self):
        payload = {"id": "r1", "range": "a..b", "status": "incomplete",
                   "findings": [{"severity": "Minor", "title": "T%d" % i,
                                 "file": "f.py", "line_start": i,
                                 "line_end": i, "body": "x" * 2000,
                                 "fp": "%016x" % i} for i in range(1, 60)]}
        body = github_mod.comment_body(payload)
        self.assertIn("59 findings in `a..b`: 59 Minor.", body)
        self.assertIn("This review is incomplete", body)
        self.assertLessEqual(len(body), github_mod._MAX_COMMENT_CHARS)
        self.assertIn("did not fit in a GitHub comment", body)
        # Whole findings only: every heading shown keeps its fp marker.
        self.assertEqual(body.count("\n### "), body.count("<!-- radarhound fp="))

    def test_a_latest_review_of_the_whole_range_says_why(self):
        # #186 review: the comment says --scope latest took everything.
        payload = {"id": "r1", "range": "a..b", "findings": [],
                   "scope_choice": "latest", "incremental": False,
                   "scope_note": "no earlier review, so the whole range"}
        body = github_mod.comment_body(payload)
        self.assertIn("`--scope latest` was asked for, but the whole range "
                      "was checked (no earlier review).", body)
        payload["scope_note"] = ""
        self.assertNotIn("--scope latest", github_mod.comment_body(payload))

    def test_a_heading_inside_a_body_does_not_move_the_cut(self):
        finding = {"severity": "Minor", "title": "T", "file": "f.py",
                   "line_start": 1, "line_end": 1, "fp": "0" * 16,
                   "body": ("y" * 1000 + "\n### Suggested fix\n") * 20}
        payload = {"id": "r1", "range": "a..b", "findings": [finding] * 5}
        body = github_mod.comment_body(payload)
        self.assertEqual(body.count("### Minor: T"),
                         body.count("<!-- radarhound fp="))

    def test_group_heads_only_and_pre_existing_counted_not_listed(self):
        def finding(title, severity, **extra):
            item = {"severity": severity, "title": title, "file": "f.py",
                    "line_start": 1, "line_end": 1, "body": "Body.",
                    "fp": title, "origin": "introduced"}
            item.update(extra)
            return item

        payload = {"id": "r1", "range": "a..b", "status": "reviewed",
                   "findings": [
                       finding("Small thing", "Minor"),
                       finding("Leak", "Major", group=1, group_head=True,
                               group_severity="Major",
                               also=[{"title": "Leak again",
                                      "origin": "introduced"}]),
                       finding("Leak again", "Major", group=1),
                       finding("Old bug", "Critical", origin="pre-existing"),
                       finding("Old test bug", "Major", kind="test",
                               origin="pre-existing"),
                   ]}
        body = github_mod.comment_body(payload)
        self.assertIn("2 findings in `a..b`: 1 Major, 1 Minor.", body)
        self.assertIn("2 problems that were there before this change are "
                      "not listed here", body)
        self.assertNotIn("Old bug", body)
        self.assertNotIn("Old test bug", body)
        self.assertNotIn("### Major: Leak again", body)
        self.assertIn("`f.py:1` (+1 similar)", body)
        # Most severe first, so a cut drops the least severe.
        self.assertLess(body.index("### Major: Leak"),
                        body.index("### Minor: Small thing"))

    def test_an_unsure_finding_says_so_and_why(self):
        # #408: it looked like a confirmed one.
        def finding(title, **extra):
            return dict({"severity": "Major", "title": title,
                         "file": "f.py", "line_start": 1, "line_end": 1,
                         "body": "Body.", "fp": title}, **extra)

        body = github_mod.comment_body({
            "id": "r1", "range": "a..b", "findings": [
                finding("Real", verdict="CONFIRMED"),
                finding("Doubt", verdict="UNSURE", unsure=True,
                        unsure_why="the caller\nis not here"),
                finding("Weak test", verdict="UNSURE", kind="test")]})
        self.assertIn("3 findings in `a..b`: 3 Major (2 unsure).", body)
        self.assertIn("### Major: Real\n", body)
        self.assertIn("### Major: Doubt (unsure)\n", body)
        self.assertIn("**Not confirmed:** the caller is not here\n", body)
        self.assertIn("### Major: Weak test (tests) (unsure)\n", body)
        self.assertIn("**Not confirmed:** it needs a human look\n", body)
        self.assertEqual(body.count("**Not confirmed:**"), 2)

    def test_the_home_folder_of_the_reviewer_is_not_posted(self):
        # #408 review: the comment is public, the report is not.
        from unittest import mock

        home = "\\".join(["C:", "Users", "me"])
        with mock.patch.object(Path, "home", return_value=home):
            body = github_mod.comment_body({
                "id": "r1", "range": "a..b", "findings": [{
                    "severity": "Major", "file": "f.py", "line_start": 1,
                    "title": "Reads %s" % home,
                    "body": "See `%s\\a.py`." % home,
                    "trigger": "opens C:/Users/me/b.py",
                    "verdict": "UNSURE",
                    "unsure_why": "no right to read %s\\c.py" % home}]})
        self.assertIn("### Major: Reads ~ (unsure)\n", body)
        self.assertIn("See `~\\a.py`.", body)
        self.assertIn("**Trigger:** opens ~/b.py\n", body)
        self.assertIn("**Not confirmed:** no right to read ~\\c.py\n", body)
        self.assertNotIn("Users", body)

    def test_an_incomplete_review_says_why_and_names_a_sleep(self):
        payload = {"id": "r1", "range": "a..b", "status": "incomplete",
                   "hunt_mode": "sweep", "hunt_failures": [{"chunk": 1}],
                   "chunks": [1, 2], "slept_seconds": 900, "findings": []}
        body = github_mod.comment_body(payload)
        self.assertIn("**This review is incomplete; some code was not "
                      "checked.** 1 of 2 hunt chunks not answered", body)
        self.assertIn("The computer slept for about 15 minutes during this "
                      "review; run the review again.", body)
        self.assertNotIn("(incomplete)", body)
        self.assertNotIn("> INCOMPLETE", body)

    def test_only_pre_existing_findings_reads_as_no_findings(self):
        payload = {"id": "r1", "range": "a..b", "status": "reviewed",
                   "findings": [{"severity": "Major", "title": "Old bug",
                                 "file": "f.py", "line_start": 1,
                                 "body": "Body.", "fp": "x",
                                 "origin": "pre-existing"}]}
        body = github_mod.comment_body(payload)
        self.assertIn("No findings in `a..b`.", body)
        self.assertIn("1 problem that was there before this change is not "
                      "listed here", body)
        self.assertNotIn("###", body)


if __name__ == "__main__":
    unittest.main()

