"""B17: `rh follow` reviews every new push of a branch."""

import io
import os
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True,
        text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError(
            "git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b17-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit(repo, name, content):
    (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD").strip()


def _stub(calls, status="reviewed", md="/tmp/r.md", findings=(), exc=None):
    """Fake review_fn: records calls, writes state, returns an info dict."""

    def _fn(repo=None, base=None, head=None, branch=None,
            wait_lock=False):
        calls.append(
            {"repo": repo, "base": base, "head": head, "branch": branch,
             "wait_lock": wait_lock})
        if exc is not None:
            raise exc
        root = Path(repo)
        head_sha = _git(root, "rev-parse", head).strip()
        state_file = root / ".radarhound" / "state.json"
        state = {}
        if state_file.exists():
            state = json.loads(state_file.read_text(encoding="utf-8"))
        state[branch] = head_sha
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")
        return {"status": status, "findings": list(findings), "md": md}

    return _fn


class FollowOnceTest(unittest.TestCase):
    def setUp(self):
        from radarhound.follow import run_follow

        self.run_follow = run_follow
        self.src = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.src), True)
        _git(self.src, "checkout", "-b", "feat")
        self.sha1 = _commit(self.src, "f.py", "feat = 1\n")
        parent = Path(
            tempfile.mkdtemp(prefix="rh-test-b17-parent-")).resolve()
        self.addCleanup(shutil.rmtree, str(parent), True)
        self.follower = parent / "follower"
        proc = subprocess.run(
            ["git", "clone", str(self.src), str(self.follower)],
            capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError("git clone failed: %s" % proc.stderr)
        _git(self.follower, "config", "user.name", "RH Test")
        _git(self.follower, "config", "user.email", "rh-test@example.com")
        _git(self.follower, "checkout", "main")

    def _lock(self, branch="feat"):
        safe = branch.replace("/", "_")
        return self.follower / ".radarhound" / ("follow-%s.lock" % safe)

    def test_first_tick_reviews_new_branch(self):
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["head"], "feat")
        self.assertEqual(calls[0]["branch"], "feat")
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(self.sha1[:7], lines[0])
        self.assertIn("reviewed", lines[0])
        self.assertIn("findings=0", lines[0])
        self.assertFalse(self._lock().exists())

    def test_the_follower_asks_the_review_to_wait(self):
        calls = []
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub(calls), out=io.StringIO())
        self.assertEqual(code, 0)
        self.assertEqual([call["wait_lock"] for call in calls], [True])

    def test_second_tick_with_no_new_commit_is_quiet(self):
        self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub([]), out=io.StringIO())
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        self.assertEqual(buf.getvalue(), "")

    def test_new_commit_triggers_another_review(self):
        self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub([]), out=io.StringIO())
        _git(self.src, "checkout", "feat")
        sha2 = _commit(self.src, "g.py", "more = 2\n")
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn(sha2[:7], buf.getvalue())

    def test_merged_into_base_stops_without_review(self):
        _git(self.follower, "merge", "feat")
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            base="main", once=True, review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        self.assertIn("feat is merged into main; stopping", buf.getvalue())
        self.assertFalse(self._lock().exists())

    def test_lock_present_returns_2_without_fetch_or_call(self):
        from radarhound import gitutil as gitutil_mod

        lock = self._lock()
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("12345", encoding="utf-8")
        seen = []
        real_run = gitutil_mod.run

        def spy(args, cwd=None, env=None, timeout=None):
            seen.append(list(args))
            return real_run(args, cwd=cwd, env=env, timeout=timeout)

        gitutil_mod.run = spy
        try:
            calls = []
            buf = io.StringIO()
            code = self.run_follow(
                repo=self.follower, source=str(self.src), branch="feat",
                once=True, review_fn=_stub(calls), out=buf)
        finally:
            gitutil_mod.run = real_run
        self.assertEqual(code, 2)
        self.assertIn("already running", buf.getvalue())
        self.assertIn("feat", buf.getvalue())
        self.assertEqual(seen, [])
        self.assertEqual(calls, [])
        self.assertTrue(lock.exists())

    def test_a_dead_followers_lock_is_replaced(self):
        # #121: a killed follower blocked its branch until the file was
        # deleted by hand.
        import json
        import unittest.mock as mock
        from radarhound import review as review_mod

        lock = self._lock()
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 424242,
                                    "host": review_mod._lock_host(),
                                    "started": 1}), encoding="utf-8")
        calls = []
        buf = io.StringIO()
        with mock.patch.object(review_mod, "_pid_running",
                               return_value=False):
            code = self.run_follow(
                repo=self.follower, source=str(self.src), branch="feat",
                once=True, review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("replacing the lock of a follower for feat that is "
                      "no longer running (pid 424242)", buf.getvalue())
        self.assertFalse(lock.exists())

    def test_a_live_followers_lock_still_blocks(self):
        import json
        import unittest.mock as mock
        from radarhound import review as review_mod

        lock = self._lock()
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 424242,
                                    "host": review_mod._lock_host(),
                                    "started": 1}), encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(review_mod, "_pid_running",
                               return_value=True):
            code = self.run_follow(
                repo=self.follower, source=str(self.src), branch="feat",
                once=True, review_fn=_stub([]), out=buf)
        self.assertEqual(code, 2)
        self.assertTrue(lock.exists())

    def test_review_error_prints_one_line_and_keeps_lock_clean(self):
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True,
            review_fn=_stub(calls, exc=RuntimeError("boom")), out=buf)
        # #118: a failed --once review is not a success.
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("boom", lines[0])
        self.assertFalse(self._lock().exists())

    def test_review_systemexit_prints_exit_code(self):
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True,
            review_fn=_stub([], exc=SystemExit(2)), out=buf)
        self.assertEqual(code, 1)
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("exit 2", lines[0])
        self.assertFalse(self._lock().exists())

    def test_a_base_that_names_nothing_stops_before_the_loop(self):
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            base="mian", once=False, review_fn=_stub(calls), out=buf,
            sleep_fn=lambda _s: self.fail("must not loop"))
        self.assertEqual(code, 2)
        self.assertEqual(calls, [])
        self.assertIn("--base 'mian' is not a branch, tag or commit in "
                      "this clone; branches: ", buf.getvalue())
        self.assertFalse(self._lock().exists())

    def test_a_base_tracked_only_by_the_source_names_its_commit(self):
        _git(self.src, "update-ref", "refs/remotes/host/dev", "main")
        sha = _git(self.src, "rev-parse", "main").strip()
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            base="host/dev", once=False, review_fn=_stub([]), out=buf,
            sleep_fn=lambda _s: self.fail("must not loop"))
        self.assertEqual(code, 2)
        self.assertIn("refs/remotes/host/dev is a remote-tracking ref of ",
                      buf.getvalue())
        self.assertIn("then pass --base %s" % sha, buf.getvalue())

    def test_a_tag_named_like_a_branch_stops_before_the_loop(self):
        # #316: the review refuses such a name on every tick, and the tag
        # can hold the new commit, which read as "is merged".
        _git(self.follower, "fetch", "-q", "origin")
        for tag, base in (("feat", None), ("main", None), ("main", "main")):
            with self.subTest(tag=tag, base=base):
                _git(self.follower, "tag", tag, "origin/feat")
                calls = []
                buf = io.StringIO()
                code = self.run_follow(
                    repo=self.follower, source=str(self.src), branch="feat",
                    base=base, once=False, review_fn=_stub(calls), out=buf,
                    sleep_fn=lambda _s: self.fail("must not loop"))
                self.assertEqual(code, 2)
                self.assertEqual(calls, [])
                self.assertIn("radarhound: %s is the name of a tag and of a "
                              "branch" % tag, buf.getvalue())
                self.assertFalse(self._lock().exists())
                _git(self.follower, "tag", "-d", tag)

    def test_checked_out_branch_refuses_before_loop(self):
        _git(self.follower, "checkout", "feat")
        for tagged in (False, True):
            with self.subTest(tagged=tagged):
                if tagged:
                    _git(self.follower, "tag", "feat")
                calls = []
                buf = io.StringIO()
                code = self.run_follow(
                    repo=self.follower, source=str(self.src), branch="feat",
                    once=True, review_fn=_stub(calls), out=buf)
                self.assertEqual(code, 2)
                self.assertIn("check out another branch first",
                              buf.getvalue())
                self.assertEqual(calls, [])
                self.assertFalse(self._lock().exists())

    def test_a_first_fetch_failure_stops_with_exit_2(self):
        # #118 review: a wrong --source or --branch looped (or exited 0
        # under --once) without reviewing anything.
        calls = []
        for once in (True, False):
            buf = io.StringIO()
            code = self.run_follow(
                repo=self.follower, source="no-such-remote-xyz",
                branch="feat", once=once, review_fn=_stub(calls), out=buf,
                sleep_fn=lambda _s: self.fail("must not loop"))
            self.assertEqual(code, 2)
            self.assertIn("fetch failed for feat", buf.getvalue())
            self.assertIn("check --source no-such-remote-xyz and --branch "
                          "feat", buf.getvalue())
        self.assertEqual(calls, [])
        self.assertFalse(self._lock().exists())

    def test_the_fetch_cannot_prompt_and_has_a_time_limit(self):
        # #183: an unattended follower must not wait on a password,
        # passphrase or credential dialog, or on a remote that hangs.
        from unittest import mock

        from radarhound import follow as follow_mod
        from radarhound import gitutil

        real = gitutil.run
        seen = []

        def _run(args, cwd=None, env=None, timeout=None):
            if args and args[0] == "fetch":
                seen.append((list(args), env, timeout))
            return real(args, cwd=cwd, env=env, timeout=timeout)

        with mock.patch.object(gitutil, "run", _run):
            self.run_follow(repo=self.follower, source=str(self.src),
                            branch="feat", once=True,
                            review_fn=_stub([]), out=io.StringIO())
        self.assertTrue(seen)
        args, env, timeout = seen[0]
        self.assertEqual(args[1], "--")
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["GCM_INTERACTIVE"], "never")
        if not (os.environ.get("GIT_SSH_COMMAND")
                or os.environ.get("GIT_SSH")):
            self.assertEqual(env.get("GIT_SSH_COMMAND"),
                             "ssh -o BatchMode=yes")
        self.assertEqual(timeout, follow_mod.FETCH_TIMEOUT_S)

    def test_a_first_fetch_that_times_out_says_so(self):
        from unittest import mock

        from radarhound import gitutil

        real = gitutil.run

        def _run(args, cwd=None, env=None, timeout=None):
            if args and args[0] == "fetch":
                raise gitutil.GitError("git fetch timed out after 600 s")
            return real(args, cwd=cwd, env=env, timeout=timeout)

        buf = io.StringIO()
        with mock.patch.object(gitutil, "run", _run):
            code = self.run_follow(repo=self.follower, source=str(self.src),
                                   branch="feat", once=True,
                                   review_fn=_stub([]), out=buf)
        self.assertEqual(code, 2)
        self.assertIn("took more than 10 minutes", buf.getvalue())
        self.assertNotIn("check --source", buf.getvalue())

    def test_a_ref_whose_commit_is_gone_is_named_with_the_way_out(self):
        lost = self.follower / ".git" / "refs" / "remotes" / "origin" / "lost"
        lost.parent.mkdir(parents=True, exist_ok=True)
        lost.write_text("12345678" * 5 + "\n")
        buf = io.StringIO()
        code = self.run_follow(repo=self.follower, source=str(self.src),
                               branch="feat", once=True,
                               review_fn=_stub([]), out=buf)
        self.assertEqual(code, 2)
        self.assertIn("`git update-ref -d refs/remotes/origin/lost`",
                      buf.getvalue())

    def test_a_missing_target_branch_stops_before_the_loop(self):
        (self.follower / ".radarhound").mkdir(exist_ok=True)
        (self.follower / ".radarhound" / "config.toml").write_text(
            'target_branch = "develop"' + chr(10), encoding="utf-8")
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=True, review_fn=_stub([]), out=buf)
        self.assertEqual(code, 2)
        self.assertIn("target_branch 'develop' is not a branch",
                      buf.getvalue())

    def test_a_reinstall_stops_the_follower_with_a_hint(self):
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=False, out=buf,
            review_fn=_stub([], exc=ImportError("cannot import name 'x'")),
            sleep_fn=lambda _s: self.fail("must not loop"))
        self.assertEqual(code, 2)
        self.assertIn("Start the follower again.", buf.getvalue())

    def test_the_lock_of_another_follower_is_left_on_exit(self):
        import json
        lock = self._lock()

        def swap(**_kwargs):
            lock.write_text(json.dumps({"pid": 99999999}), encoding="utf-8")
            return {"status": "reviewed", "findings": []}

        self.run_follow(repo=self.follower, source=str(self.src),
                        branch="feat", once=True, review_fn=swap,
                        out=io.StringIO())
        self.assertTrue(lock.exists())

    def test_slash_branch_uses_underscored_lock(self):
        _git(self.src, "checkout", "-b", "feature/x")
        _commit(self.src, "h.py", "hx = 1\n")
        _git(self.follower, "fetch", "origin")
        _git(self.follower, "checkout", "main")
        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src),
            branch="feature/x", once=True,
            review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertFalse(self._lock("feature/x").exists())

    def test_loop_mode_ends_when_hours_elapse(self):
        clock = [100.0]
        sleeps = []

        def sleep_fn(seconds):
            sleeps.append(seconds)
            clock[0] += 100.0

        calls = []
        buf = io.StringIO()
        code = self.run_follow(
            repo=self.follower, source=str(self.src), branch="feat",
            once=False, hours=0.001, sleep_fn=sleep_fn,
            now_fn=lambda: clock[0],
            review_fn=_stub(calls), out=buf)
        self.assertEqual(code, 0)
        self.assertTrue(sleeps)
        self.assertEqual(len(calls), 1)
        self.assertFalse(self._lock().exists())


class FollowCliTest(unittest.TestCase):
    def test_follow_help_lists_options(self):
        from radarhound.cli import main as cli_main

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as raised:
                cli_main(["follow", "--help"])
        self.assertEqual(raised.exception.code, 0)
        text = buf.getvalue()
        self.assertIn("--source", text)
        self.assertIn("--branch", text)
        self.assertIn("--once", text)
        self.assertIn("in hours, checked between reviews",
                      " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
