"""B11: fetch base, --scope mr|latest + --branch, time by pass."""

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

from radarhound.engines.fake import FakeEngine


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True,
        text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError(
            "git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b11-")).resolve()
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


def _chdir_init(repo):
    from radarhound.cli import main as _main
    old = Path.cwd()
    os.chdir(repo)
    try:
        _main(["init"])
    finally:
        os.chdir(old)


def _write_config_canary(repo, extra=""):
    (repo / ".radarhound" / "config.toml").write_text(
        'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
        'hunt_mode = "sweep"\n' + extra, encoding="utf-8")
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    entry = {"engine": "fake", "find": True, "write_blocked": True,
             "shell_blocked": True, "effort_names": [],
             "seconds": 0.1, "help_excerpt": "",
             "ts": "2026-01-01T00:00:00+00:00",
             "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"fake": entry}), encoding="utf-8")


def _empty_engines():
    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            return ""
        return '{"done": true, "files_read": 0}\n'
    return {"fake": FakeEngine(responses=respond)}


def _finding_engines(title="Leak on error", fname="a.py"):
    hunt = "\n".join([
        json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": fname, "line_start": 1, "line_end": 1,
            "title": title, "body": "Body of %s." % title,
            "trigger": "Run it.", "evidence": ["%s:1" % fname]}),
        '{"done": true, "files_read": 1}'])
    verify = json.dumps(
        {"index": 0, "verdict": "CONFIRMED", "why": "real",
         "evidence": ["%s:1" % fname]})

    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            return verify
        return hunt
    return {"fake": FakeEngine(responses=respond)}


def _read_state(repo):
    path = repo / ".radarhound" / "state.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _payload_of(info):
    return json.loads(Path(info["json"]).read_text(encoding="utf-8"))


class FakeGlab:
    def __init__(self, mr_data):
        self.mr_data = mr_data
        self.paths = []

    def api(self, path):
        self.paths.append(path)
        if isinstance(path, (list, tuple)):
            raise AssertionError("no posts in tests")
        if "merge_requests/10" in path:
            return dict(self.mr_data)
        raise AssertionError("unexpected path: %s" % path)


class FetchBaseTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def _make_bare(self):
        bare = Path(tempfile.mkdtemp(prefix="rh-b11-bare-")).resolve()
        self.addCleanup(shutil.rmtree, str(bare), True)
        proc = subprocess.run(
            ["git", "init", "--bare", str(bare)],
            capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git init --bare failed: %s" % proc.stderr)
        return bare

    def test_remote_tracking_advances_and_merged_out_of_range(self):
        bare = self._make_bare()
        _git(self.repo, "remote", "add", "origin", str(bare))
        _git(self.repo, "push", "-u", "origin", "main")
        m0 = _git(self.repo, "rev-parse", "HEAD").strip()
        _commit(self.repo, "m.py", "merged = 1\n")
        m1 = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "push", "origin", "main")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", m0)
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "feat = 1\n")
        from radarhound.review import run_review
        info = run_review(
            repo=self.repo, base="origin/main", head="feat", dry_run=True)
        tracking = _git(self.repo, "rev-parse", "origin/main").strip()
        self.assertEqual(tracking, m1)
        paths = [item.path for item in info["scope"].files]
        self.assertIn("f.py", paths)
        self.assertNotIn("m.py", paths)

    def test_local_branch_behind_upstream_exits_2(self):
        bare = self._make_bare()
        _git(self.repo, "remote", "add", "origin", str(bare))
        _git(self.repo, "push", "-u", "origin", "main")
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "one\n")
        _commit(self.repo, "g.py", "two\n")
        _git(self.repo, "push", "-u", "origin", "feat")
        _git(self.repo, "reset", "--hard", "HEAD~1")
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, base="feat", dry_run=True)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "local feat is 1 commits behind origin/feat", err.getvalue())

    def test_unreachable_remote_exits_2_and_no_fetch_proceeds(self):
        missing = self.repo / "no-such-remote-xyz.git"
        _git(self.repo, "remote", "add", "origin", str(missing))
        main_sha = _git(self.repo, "rev-parse", "main").strip()
        _git(self.repo, "update-ref", "refs/remotes/origin/main", main_sha)
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "f.py", "x\n")
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, base="origin/main",
                           head="feat", dry_run=True)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("could not fetch origin/main", err.getvalue())
        self.assertIn("--no-fetch", err.getvalue())
        info = run_review(repo=self.repo, base="origin/main",
                          head="feat", dry_run=True, no_fetch=True)
        self.assertIsNotNone(info["scope"])

    def test_origin_feature_slash_splits_at_first_slash(self):
        from radarhound import review as review_mod
        self.assertTrue(hasattr(review_mod, "_ensure_base_fresh"))
        bare = self._make_bare()
        _git(self.repo, "remote", "add", "origin", str(bare))
        _git(self.repo, "push", "-u", "origin", "main")
        _git(self.repo, "checkout", "-b", "feature/x")
        _commit(self.repo, "f.py", "x\n")
        _git(self.repo, "push", "-u", "origin", "feature/x")
        base0 = _git(
            self.repo, "rev-parse", "origin/feature/x").strip()
        _commit(self.repo, "f2.py", "y\n")
        _git(self.repo, "push", "origin", "feature/x")
        remote_head = _git(
            self.repo, "rev-parse", "origin/feature/x").strip()
        self.assertNotEqual(base0, remote_head)
        _git(self.repo, "update-ref",
              "refs/remotes/origin/feature/x", base0)
        from radarhound.review import run_review
        run_review(repo=self.repo, base="origin/feature/x",
                   head="feature/x", dry_run=True)
        tracking = _git(
            self.repo, "rev-parse", "origin/feature/x").strip()
        self.assertEqual(tracking, remote_head)


class FetchGuardTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_sha_base_runs_no_fetch(self):
        from radarhound import gitutil as gitutil_mod
        sha = _git(self.repo, "rev-parse", "HEAD").strip()
        seen = []
        real_run = gitutil_mod.run

        def spy(args, cwd=None, env=None, timeout=None):
            seen.append(list(args))
            return real_run(args, cwd=cwd, env=env, timeout=timeout)

        gitutil_mod.run = spy
        try:
            from radarhound.review import run_review
            run_review(repo=self.repo, base=sha, dry_run=True)
        finally:
            gitutil_mod.run = real_run
        for argv in seen:
            self.assertNotIn("fetch", argv)


class ScopeBranchTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def _two_commits_detached(self):
        _git(self.repo, "checkout", "-q", "-b", "feat-x")
        _commit(self.repo, "a.py", "print('a')\n")
        sha_a = _git(self.repo, "rev-parse", "HEAD").strip()
        _commit(self.repo, "b.py", "print('b')\n")
        sha_b = _git(self.repo, "rev-parse", "HEAD").strip()
        return sha_a, sha_b

    def test_detached_latest_without_branch_exits_2(self):
        from radarhound.review import run_review
        sha_a, _sha_b = self._two_commits_detached()
        _git(self.repo, "checkout", "--detach", sha_a)
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, base="main", head="HEAD",
                       scope_choice="latest", engines=_empty_engines())
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("HEAD is detached; pass --branch <name>",
                      err.getvalue())

    def test_detached_latest_continues_under_branch(self):
        from radarhound.review import run_review
        sha_a, sha_b = self._two_commits_detached()
        _git(self.repo, "checkout", "--detach", sha_a)
        info1 = run_review(repo=self.repo, base="main", head="HEAD",
                           branch="feat-x", engines=_empty_engines())
        self.assertEqual(_read_state(self.repo).get("feat-x"), sha_a)
        _git(self.repo, "checkout", "--detach", sha_b)
        info2 = run_review(repo=self.repo, base="main", head="HEAD",
                           branch="feat-x", scope_choice="latest",
                           engines=_empty_engines())
        self.assertEqual(info2["scope"].range_from, sha_a)
        self.assertEqual(info2["scope"].head_sha, sha_b)
        self.assertTrue(info2["scope"].incremental)
        payload = _payload_of(info2)
        self.assertEqual(payload["scope_choice"], "latest")
        md = Path(info2["md"]).read_text(encoding="utf-8")
        self.assertIn("Scope: latest (incremental)", md)

    def test_latest_without_state_reviews_the_whole_range(self):
        # #179: a pipeline that always passes --scope latest works on
        # the first push too.
        from radarhound.review import run_review
        _commit(self.repo, "a.py", "print('a')\n")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="HEAD",
                              branch="feat-new", scope_choice="latest",
                              engines=_empty_engines())
        self.assertIn("no earlier review under 'feat-new', so --scope "
                      "latest takes the whole range", err.getvalue())
        self.assertFalse(info["scope"].incremental)
        self.assertEqual(info["scope"].range_from,
                         _git(self.repo, "rev-parse", "main").strip())
        payload = _payload_of(info)
        self.assertEqual(payload["scope_note"],
                         "no earlier review, so the whole range")
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Scope: latest (merge-base; no earlier review, so "
                      "the whole range)", md)

    def test_latest_after_a_rebase_reviews_the_whole_range(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-q", "-b", "feat-rb")
        _commit(self.repo, "a.py", "print('a')\n")
        with redirect_stderr(io.StringIO()):
            run_review(repo=self.repo, base="main", head="HEAD",
                       branch="feat-rb", engines=_empty_engines())
        _git(self.repo, "commit", "--amend", "-q", "-m", "rewritten")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="HEAD",
                              branch="feat-rb", scope_choice="latest",
                              engines=_empty_engines(), again=True)
        self.assertIn("is not in this branch (was it rebased?)",
                      err.getvalue())
        self.assertFalse(info["scope"].incremental)

    def test_latest_with_the_last_commit_gone_says_fetch_it(self):
        from radarhound import review as review_mod
        err = io.StringIO()
        with redirect_stderr(err):
            note = review_mod._latest_whole("feat", "f" * 40, self.repo)
        self.assertEqual(note, "last reviewed commit not in this clone, "
                               "so the whole range")
        self.assertIn("fetch it to continue from it", err.getvalue())

    def test_latest_with_branch_set_to_the_head_sha_is_not_refused(self):
        from radarhound.review import run_review
        sha = _commit(self.repo, "a.py", "print('a')\n")
        with redirect_stderr(io.StringIO()):
            info = run_review(repo=self.repo, base="main", head="HEAD",
                              branch=sha, scope_choice="latest",
                              engines=_empty_engines())
        self.assertFalse(info["scope"].incremental)

    def test_scope_mr_ignores_state(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "a.py", "print('a')\n")
        first = run_review(repo=self.repo, base="main", head="feat",
                           engines=_empty_engines())
        self.assertTrue(first["scope"].files)
        _commit(self.repo, "b.py", "print('b')\n")
        info = run_review(repo=self.repo, base="main", head="feat",
                          scope_choice="mr", engines=_empty_engines())
        self.assertFalse(info["scope"].incremental)
        payload = _payload_of(info)
        self.assertEqual(payload["scope_choice"], "mr")
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Scope: mr (merge-base)", md)

    def test_latest_full_contradiction_exits_2(self):
        from radarhound.review import run_review
        _commit(self.repo, "a.py", "print('a')\n")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, base="main", full=True,
                           scope_choice="latest",
                           engines=_empty_engines())
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--full contradicts --scope latest", err.getvalue())


class ScopeCarryTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def test_mr_and_auto_have_no_carried_mark(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "a.py", "print('a')\n")
        run_review(repo=self.repo, base="main", head="feat",
                   branch="feat-x",
                   engines=_finding_engines("Old bug"))
        _commit(self.repo, "b.py", "print('b')\n")
        info = run_review(repo=self.repo, base="main", head="feat",
                          branch="feat-x", engines=_empty_engines())
        payload = _payload_of(info)
        self.assertIn("carried", payload)
        self.assertEqual(payload["carried"], [])
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertNotIn("carried from", md)

    def test_auto_guard_keeps_today_ranges_and_key(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "a.py", "print('a')\n")
        info = run_review(repo=self.repo, base="main", head="feat",
                          engines=_empty_engines())
        payload = _payload_of(info)
        self.assertFalse(payload["incremental"])
        self.assertEqual(payload.get("scope_choice", "auto"), "auto")
        self.assertEqual(payload["branch"], "feat")
        head_sha = _git(self.repo, "rev-parse", "feat").strip()
        self.assertEqual(_read_state(self.repo).get("feat"), head_sha)

    def test_latest_carries_earlier_open_finding(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "work")
        _commit(self.repo, "a.py", "print('a')\n")
        sha_a = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "--detach", sha_a)
        run_review(repo=self.repo, base="main", head="HEAD",
                   branch="feat-x",
                   engines=_finding_engines("Leak on error", "a.py"))
        _git(self.repo, "checkout", "work")
        _commit(self.repo, "b.py", "print('b')\n")
        sha_b = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "--detach", sha_b)
        info2 = run_review(repo=self.repo, base=sha_a, head="HEAD",
                           branch="feat-x", scope_choice="latest",
                           engines=_empty_engines())
        payload = _payload_of(info2)
        titles = [item.get("title") for item in payload["carried"]]
        self.assertIn("Leak on error", titles)
        md = Path(info2["md"]).read_text(encoding="utf-8")
        self.assertIn("Leak on error", md)
        self.assertRegex(
            md, r"Leak on error \(a\.py:\d+\) \(carried from review "
                r"\S+; not re-checked in this range\)")
        self.assertFalse(payload["carried"][0]["touched"])

    def _review_after_a_fix(self, answer, engines=None):
        """A review that raises "Leak on error" in a.py, a commit that
        changes a.py, and a review of that commit whose verifier gives
        ``answer``: ``(payload, report, tasks of the second review)``."""
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "work")
        _commit(self.repo, "a.py", "print('a')\n")
        sha_a = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "--detach", sha_a)
        run_review(repo=self.repo, base="main", head="HEAD",
                   branch="feat-x",
                   engines=_finding_engines("Leak on error", "a.py"))
        _git(self.repo, "checkout", "work")
        _commit(self.repo, "a.py", "print('a')\nprint('more')\n")
        sha_b = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "--detach", sha_b)
        engines = engines or _empty_engines()
        plain = engines["fake"].responses
        engines["fake"].responses = lambda task, *rest: (
            answer if task.startswith("## Findings under review")
            else plain(task, *rest))
        info2 = run_review(repo=self.repo, base=sha_a, head="HEAD",
                           branch="feat-x", scope_choice="latest",
                           engines=engines)
        return (_payload_of(info2),
                Path(info2["md"]).read_text(encoding="utf-8"),
                [call["task"] for call in engines["fake"].calls])

    def test_an_earlier_finding_that_is_gone_is_marked_fixed(self):
        from radarhound import findings as findings_mod
        payload, md, tasks = self._review_after_a_fix(json.dumps(
            {"index": 0, "verdict": "REFUTED",
             "why": "a.py:2 closes it now", "evidence": ["a.py:2"]}))
        self.assertEqual(payload["carried"], [])
        self.assertEqual([item["title"] for item in payload["carried_gone"]],
                         ["Leak on error"])
        self.assertIn("Earlier findings in files this range changed: 1. No "
                      "longer in the code: 1, still there: 0, not settled: "
                      "0.", md)
        self.assertRegex(md, r"- No longer in the code: Leak on error "
                             r"\(a\.py:\d+\): a\.py:2 closes it now")
        record = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")[
                payload["carried_gone"][0]["fp"]]
        self.assertEqual(record["status"], "fixed")
        self.assertEqual(record["history"][-1], {
            "review": payload["id"], "event": "fixed",
            "why": "a.py:2 closes it now"})
        checks = [task for task in tasks
                  if "come from an earlier review of this branch" in task]
        self.assertEqual(len(checks), 1)
        self.assertIn("Leak on error", checks[0])
        self.assertIn("recheck",
                      [row["pass"] for row in payload["time_by_pass"]])

    def test_a_review_that_is_not_saved_leaves_the_finding_open(self):
        from radarhound import findings as findings_mod
        from radarhound import output as output_mod
        save = output_mod.write_review
        gone = []

        def full(_folder, _review_id, payload, *_rest):
            gone.extend(item["title"] for item in payload["carried_gone"])
            raise OSError("disk full")

        steps = [save, full]
        with mock.patch.object(
                output_mod, "write_review",
                side_effect=lambda *args: steps.pop(0)(*args)):
            with self.assertRaisesRegex(OSError, "disk full"):
                self._review_after_a_fix(json.dumps(
                    {"index": 0, "verdict": "REFUTED", "why": "closed now",
                     "evidence": ["a.py:2"]}))
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual([(item["title"], item["status"])
                          for item in store.values()],
                         [("Leak on error", "open")])
        self.assertEqual(gone, ["Leak on error"])

    def test_the_new_findings_are_grouped_before_the_earlier_are_checked(
            self):
        from radarhound.passes import group as group_mod
        engines = _finding_engines("First new defect", "a.py")
        one = engines["fake"].responses
        engines["fake"].responses = lambda task, *rest: (
            one(task, *rest) + one(task, *rest).replace(
                "First new defect", "Another thing entirely"))
        _payload, _md, tasks = self._review_after_a_fix("", engines)
        grouped = [index for index, task in enumerate(tasks)
                   if task.startswith(group_mod.load_group_prefix().rstrip())]
        checked = [index for index, task in enumerate(tasks)
                   if "come from an earlier review of this branch" in task]
        self.assertEqual(len(grouped), 1)
        self.assertTrue(checked)
        self.assertLess(grouped[0], checked[0])

    def test_an_earlier_finding_that_is_still_there_stays_open(self):
        payload, md, _tasks = self._review_after_a_fix(json.dumps(
            {"index": 0, "verdict": "CONFIRMED", "why": "same as before",
             "evidence": ["a.py:1"]}))
        self.assertEqual(payload["carried"][0]["recheck"], "there")
        self.assertEqual(payload["carried_gone"], [])
        self.assertIn("still there: 1, not settled: 0.", md)
        self.assertRegex(md, r"Leak on error \(a\.py:\d+\) \(carried from "
                             r"review \S+; checked again: still there\)")

    def test_an_earlier_finding_without_a_verdict_stays_open(self):
        payload, md, _tasks = self._review_after_a_fix("")
        self.assertEqual(payload["carried"][0]["recheck"], "unsettled")
        self.assertIn("still there: 0, not settled: 1.", md)
        self.assertIn("; checked again, but not settled (verify failed", md)
        # The review of the new commits is complete all the same.
        self.assertEqual(payload["status"], "reviewed")
        self.assertEqual(payload["verify_failures"], [])

    def test_carried_note_names_a_pre_existing_finding(self):
        # Through the store, not a hand-built record: the keys and the
        # origin value are the ones apply_review writes.
        import tempfile
        from radarhound import findings as findings_mod
        from radarhound import output as output_mod
        from radarhound.passes import verify as verify_mod

        self.assertIn("pre-existing", verify_mod.ORIGINS)
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-carry-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        (tmp / "snap").mkdir()
        (tmp / "snap" / "old.py").write_text("x = 1" + chr(10),
                                             encoding="utf-8")
        store = tmp / "findings.jsonl"
        findings_mod.apply_review(
            store, "r1", [{"file": "old.py", "line_start": 1,
                           "title": "Old leak", "severity": "Minor",
                           "origin": "pre-existing"}],
            ["new.py"], str(tmp / "snap"))
        folded = findings_mod.apply_review(
            store, "r2", [], ["new.py"], str(tmp / "snap"),
            carry_from={"r1"})
        self.assertEqual(len(folded["carried"]), 1)
        self.assertEqual(
            output_mod.carried_note(folded["carried"][0]),
            "carried from review r1; pre-existing, outside this change; "
            "not re-checked in this range")

    def test_other_branch_finding_not_carried(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "feat-y")
        _commit(self.repo, "a.py", "print('a')\n")
        run_review(repo=self.repo, base="main", head="feat-y",
                   engines=_finding_engines("Other bug", "a.py"))
        _git(self.repo, "checkout", "main")
        _git(self.repo, "checkout", "-b", "feat-x")
        _commit(self.repo, "b.py", "print('b')\n")
        info = run_review(repo=self.repo, base="main", head="feat-x",
                          engines=_empty_engines())
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertNotIn("carried from", md)


class MrScopeTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main as _main
        self.assertEqual(_main(["init"]), 0)
        _write_config_canary(self.repo)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n'
            'gitlab_project = "group/sub"\n', encoding="utf-8")
        (self.repo / "app.py").write_text("print(1)\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "commit", "-m", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "-b", "feat-mr")
        (self.repo / "app.py").write_text("print(2)\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "commit", "-m", "feat change")
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()

    def _mr(self, head=None):
        return {"source_branch": "feat-mr",
                "diff_refs": {"base_sha": self.base,
                              "start_sha": self.base,
                              "head_sha": head or self.head}}

    def test_mr_latest_incremental_with_state(self):
        from radarhound.review import run_review
        state_path = self.repo / ".radarhound" / "state.json"
        state_path.write_text(
            json.dumps({"feat-mr": self.base}), encoding="utf-8")
        info = run_review(repo=self.repo, mr=10,
                          client=FakeGlab(self._mr()),
                          engines=_empty_engines(),
                          scope_choice="latest")
        self.assertTrue(info["scope"].incremental)
        self.assertEqual(info["scope"].range_from, self.base)
        payload = _payload_of(info)
        self.assertEqual(payload["scope_choice"], "latest")

    def test_mr_resume_reads_the_commit_not_the_branch_name(self):
        # #316: the branch is missing here, or a tag has its name.
        from radarhound.review import run_review
        source = {
            "id": "20260102-000000-%s" % self.head[:7],
            "status": "incomplete", "hunt_mode": "questions",
            "head_sha": self.head, "base_sha": self.base,
            "range": "%s..%s" % (self.base, self.head),
            "range_from": self.base, "scope_choice": "auto",
            "chunks": [{"files": ["app.py"], "diff_lines": 2}],
            "questions": [{"q": "claim", "file": "app.py", "line": 1,
                           "risk": 3, "kept": True, "rank": 1, "chunk": 1,
                           "order": 0, "probe_status": "failed"}]}
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        _git(self.repo, "checkout", "-q", "--detach", self.head)
        _git(self.repo, "branch", "-D", "feat-mr")
        for tagged in (False, True):
            with self.subTest(tagged=tagged):
                if tagged:
                    _git(self.repo, "tag", "feat-mr", self.base)
                out = io.StringIO()
                with redirect_stdout(out):
                    run_review(repo=self.repo, mr=10, dry_run=True,
                               client=FakeGlab(self._mr()), resume=True,
                               engines=_empty_engines())
                self.assertIn("would resume %s" % source["id"],
                              out.getvalue())

    def test_mr_latest_without_source_branch_exits_2(self):
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, mr=10,
                       client=FakeGlab(dict(self._mr(), source_branch="")),
                       engines=_empty_engines(), scope_choice="latest")
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("needs the merge request's source branch",
                      err.getvalue())

    def test_mr_latest_without_state_reviews_the_whole_mr(self):
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, mr=10,
                              client=FakeGlab(self._mr()),
                              engines=_empty_engines(),
                              scope_choice="latest")
        self.assertIn(
            "no earlier review under 'feat-mr'", err.getvalue())
        self.assertFalse(info["scope"].incremental)


class TimeByPassTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def test_time_rows_group_stage_and_filter_review_id(self):
        from radarhound import review as review_mod
        entries = [
            {"review_id": "r1", "pass": "hunt", "stage": "probe",
             "seconds": 60.0},
            {"review_id": "r1", "pass": "hunt", "stage": "probe",
             "seconds": 60.0},
            {"review_id": "r1", "pass": "verify", "seconds": 30.0},
            {"review_id": "router", "pass": "router", "seconds": 999.0}]
        path = self.repo / "calls.jsonl"
        with open(path, "w", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")
        rows = review_mod._time_by_pass_rows(str(path), "r1")
        by_pass = {row["pass"]: row for row in rows}
        self.assertEqual(by_pass["probe"]["calls"], 2)
        self.assertEqual(by_pass["verify"]["calls"], 1)
        self.assertNotIn("router", by_pass)
        self.assertAlmostEqual(by_pass["probe"]["minutes"], 2.0)
        self.assertAlmostEqual(by_pass["verify"]["minutes"], 0.5)
        self.assertEqual(rows[0]["pass"], "probe")

    def test_time_by_pass_section_in_payload_and_md(self):
        from radarhound import output as output_mod
        from radarhound import scope as scope_mod
        scope = scope_mod.Scope(
            base_sha="b", head_sha="h", range_from="b",
            files=[], incremental=False)

        class _Decision:
            review = True
            depth = "quick"
            reason = "r"

        payload = output_mod.build_payload(
            "r1", scope, _Decision(), [], [], [], [], [], [], None,
            {"hunt": "fake", "verify": "fake"}, 1.5,
            time_by_pass=[
                {"pass": "probe", "calls": 2, "minutes": 2.0,
                 "seconds": 120.0},
                {"pass": "verify", "calls": 1, "minutes": 0.5,
                 "seconds": 30.0}])
        self.assertIn("time_by_pass", payload)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn("## Time by pass", md)
        self.assertIn("| probe | 2 | 2.0 |", md)
        self.assertIn("| verify | 1 | 0.5 |", md)
        self.assertIn("Wall minutes:", md)

    def test_missing_calls_file_means_no_section(self):
        from radarhound import output as output_mod
        from radarhound import scope as scope_mod
        scope = scope_mod.Scope(
            base_sha="b", head_sha="h", range_from="b",
            files=[], incremental=False)

        class _Decision:
            review = True
            depth = "quick"
            reason = "r"

        payload = output_mod.build_payload(
            "r9", scope, _Decision(), [], [], [], [], [], [], None,
            {"hunt": "fake", "verify": "fake"}, 0.5)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertNotIn("## Time by pass", md)


class CliFlagsTest(unittest.TestCase):
    def test_parser_has_b11_flags(self):
        from radarhound.cli import build_parser
        parser = build_parser()
        args = parser.parse_args(
            ["review", "--no-fetch", "--branch", "feat-x",
             "--scope", "latest"])
        self.assertTrue(args.no_fetch)
        self.assertEqual(args.branch, "feat-x")
        self.assertEqual(args.scope, "latest")


if __name__ == "__main__":
    unittest.main()
