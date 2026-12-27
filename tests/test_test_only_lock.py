"""B33: test-only ranges reviewed; one review at a time; no re-review.

T1-T4 cover the router change (test-only ranges reviewed in ``docs``
mode, skipped when ``review_test_only`` is false or the router is not
``docs``, deep when a test path matches ``high_risk``). T5-T7 and T14
cover the per-repo review lock. T8-T10b cover the already-reviewed
check. T11 covers ``--again``. T12 covers the follow-up print. T13
covers the config key and the slash hint.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import cli as cli_mod
from radarhound import config as config_mod
from radarhound import follow as follow_mod
from radarhound import router as router_mod
from radarhound import scope as scope_mod
from radarhound import slash as slash_mod
from radarhound.engines.fake import FakeEngine
from radarhound.scope import ChangedFile


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True,
        text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError(
            "git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b33-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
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


def _router_cfg(**overrides):
    cfg = config_mod.default_config()
    cfg.router = "docs"
    cfg.docs_globs = []
    cfg.history_globs = []
    cfg.test_globs = ["tests/test_x.py"]
    cfg.high_risk = []
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _test_only_scope():
    return scope_mod.Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path="tests/test_x.py", added=12,
                            deleted=3, status="M")],
        incremental=False)


class RouterTestOnlyTest(unittest.TestCase):
    def test_test_only_reviewed_light(self):
        decision = router_mod.decide(_test_only_scope(), _router_cfg())
        self.assertTrue(decision.review)
        self.assertEqual(decision.depth, "light")
        self.assertTrue(
            decision.reason.startswith(
                "review: 0 code lines; 1 test files (15 lines)"),
            decision.reason)

    def test_test_only_off_skipped(self):
        decision = router_mod.decide(
            _test_only_scope(), _router_cfg(review_test_only=False))
        self.assertFalse(decision.review)
        self.assertTrue(
            decision.reason.startswith("skipped: 0 code lines"),
            decision.reason)

    def test_test_only_router_a_skipped(self):
        decision = router_mod.decide(_test_only_scope(),
                                     _router_cfg(router="a"))
        self.assertFalse(decision.review)

    def test_test_only_high_risk_deep(self):
        decision = router_mod.decide(
            _test_only_scope(),
            _router_cfg(high_risk=["tests/test_x.py"]))
        self.assertTrue(decision.review)
        self.assertEqual(decision.depth, "deep")


def _repo_with_commit(body="print('a')\n"):
    repo = _make_repo()
    _chdir_init(repo)
    _write_config_canary(repo)
    _git(repo, "checkout", "-b", "feat")
    _commit(repo, "a.py", body)
    return repo


def _write_lock(repo, payload):
    lock = repo / ".radarhound" / "review.lock"
    lock.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return lock


class LockBusyTest(unittest.TestCase):
    def setUp(self):
        self.repo = _repo_with_commit()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_fresh_lock_exits_3_untouched(self):
        from radarhound.review import run_review
        lock = _write_lock(self.repo, {"pid": 999999999,
                                       "started": time.time(),
                                       "argv": ["review"]})
        before = lock.read_bytes()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        self.assertEqual(raised.exception.code, 3)
        self.assertEqual(lock.read_bytes(), before)

    def test_busy_message_has_local_time_age_and_holder(self):
        # #51: local clock, how long ago, and what the holder reviews.
        from datetime import datetime
        from radarhound.review import run_review
        started = time.time() - 5 * 60
        _write_lock(self.repo, {"pid": 999999999, "started": started,
                                "argv": [], "target": "--pr 76"})
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit):
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        hhmm = datetime.fromtimestamp(started).strftime("%H:%M")
        self.assertIn("(pid 999999999, started %s, 5 minutes ago; "
                      "review --pr 76)" % hhmm, err.getvalue())

    def test_busy_message_without_target_or_argv(self):
        from radarhound.review import run_review
        _write_lock(self.repo, {"pid": 7, "started": time.time(),
                                "argv": []})
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit):
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        self.assertIn("under a minute ago; no arguments recorded",
                      err.getvalue())

    def test_lock_records_the_target(self):
        import unittest.mock as mock
        from radarhound import review as review_mod
        seen = {}

        def fake_impl(**kwargs):
            lock = self.repo / ".radarhound" / "review.lock"
            seen.update(json.loads(lock.read_text(encoding="utf-8")))
            return {"id": "x"}

        with mock.patch.object(review_mod, "_run_review_impl",
                               side_effect=fake_impl):
            review_mod.run_review(repo=str(self.repo), base="main",
                                  head="feat", scope_choice="latest",
                                  no_fetch=True, engines=_empty_engines())
        self.assertEqual(seen["target"],
                         "--base main --head feat --scope latest")

    def test_lock_age_wording(self):
        from radarhound import review as review_mod
        self.assertEqual(review_mod._review_lock_age(1000, now=1030),
                         "under a minute ago")
        self.assertEqual(review_mod._review_lock_age(1000, now=1060),
                         "1 minute ago")
        self.assertEqual(review_mod._review_lock_age(0, now=1060), "?")
        self.assertEqual(review_mod._review_lock_age(1000, now=1000 + 3 * 3600),
                         "3 hours ago")
        self.assertEqual(review_mod._review_lock_age(0.5, now=0.5 + 119 * 60),
                         "119 minutes ago")
        self.assertEqual(review_mod._review_lock_age(0.5, now=0.5 + 120 * 60),
                         "2 hours ago")
        self.assertEqual(review_mod._review_lock_age(2000, now=1000), "?")
        self.assertEqual(review_mod._review_lock_age(float("nan")), "?")
        self.assertEqual(review_mod._review_lock_age(float("-inf")), "?")
        self.assertEqual(review_mod._review_lock_age("x"), "?")

    def test_lock_target_flags(self):
        from radarhound import review as review_mod
        self.assertEqual(review_mod._review_lock_target(pr=5, mr=None),
                         "--pr 5")
        self.assertEqual(review_mod._review_lock_target(mr=7, full=True),
                         "--mr 7 --full")
        self.assertEqual(review_mod._review_lock_target(), "")

    def test_command_line_wins_over_target(self):
        from radarhound import review as review_mod
        self.assertEqual(review_mod._review_lock_holder(
            {"argv": ["review", "--pr", "76", "--post"],
             "target": "--pr 76"}), "review --pr 76 --post")
        self.assertEqual(review_mod._review_lock_holder(
            {"argv": [], "target": "--pr 76"}), "review --pr 76")
        self.assertEqual(review_mod._review_lock_holder({}),
                         "no arguments recorded")

    def test_busy_message_for_an_unreadable_fresh_lock(self):
        from radarhound.review import run_review
        (self.repo / ".radarhound" / "review.lock").write_bytes(b"{{{")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit):
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        self.assertIn("(pid ?, started ?; lock file unreadable)",
                      err.getvalue())

    def test_busy_message_survives_a_nan_start(self):
        from radarhound.review import run_review
        (self.repo / ".radarhound" / "review.lock").write_text(
            '{"pid": 7, "started": NaN, "argv": []}\n', encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        self.assertEqual(raised.exception.code, 3)
        # The lock file's own time stands in for the unusable start (#316).
        self.assertRegex(
            err.getvalue(),
            r"\(pid 7, started \d\d:\d\d, (under a minute|\d+ minutes?) ago; "
            r"no arguments recorded\)")

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_lock_time_is_local_not_utc(self):
        from radarhound import review as review_mod
        old = os.environ.get("TZ")

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

        self.addCleanup(restore)
        os.environ["TZ"] = "EST+5"
        time.tzset()
        # 12:00 UTC is 07:00 five hours west.
        self.assertEqual(review_mod._review_lock_hhmm(12 * 3600), "07:00")

    def test_stale_lock_replaced_and_run_continues(self):
        from radarhound.review import run_review
        cfg = config_mod.load(self.repo)
        limit = (cfg.max_minutes_ceiling + 10) * 60.0
        lock = _write_lock(self.repo, {
            "pid": 999999999,
            "started": time.time() - limit - 60.0, "argv": ["review"]})
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", no_fetch=True,
                              engines=_empty_engines())
        self.assertIn("replacing a stale review lock", err.getvalue())
        self.assertIsNotNone(info.get("id"))
        self.assertFalse(lock.exists())

    def test_a_dead_holder_on_this_machine_is_replaced_at_once(self):
        # #106: a killed run's lock blocked reviews until the age limit.
        import unittest.mock as mock
        from radarhound import review as review_mod
        lock = _write_lock(self.repo, {
            "pid": 424242, "host": review_mod._lock_host(),
            "started": time.time() - 60, "argv": ["review"]})
        err = io.StringIO()
        with mock.patch.object(review_mod, "_pid_running",
                               return_value=False):
            with redirect_stderr(err):
                info = review_mod.run_review(
                    repo=str(self.repo), base="main", head="feat",
                    no_fetch=True, engines=_empty_engines())
        self.assertIn("replacing a stale review lock (pid 424242, started ",
                      err.getvalue())
        self.assertIn("; that process is no longer running)", err.getvalue())
        self.assertIsNotNone(info.get("id"))
        self.assertFalse(lock.exists())

    def test_a_live_or_foreign_holder_still_blocks(self):
        import unittest.mock as mock
        from radarhound import review as review_mod
        cases = [(review_mod._lock_host(), True),
                 (review_mod._lock_host(), None),
                 ("another-machine", False)]
        for host, running in cases:
            with self.subTest(host=host, running=running):
                lock = _write_lock(self.repo, {
                    "pid": 424242, "host": host,
                    "started": time.time(), "argv": []})
                with mock.patch.object(review_mod, "_pid_running",
                                       return_value=running):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit) as raised:
                            review_mod.run_review(
                                repo=str(self.repo), base="main",
                                head="feat", no_fetch=True,
                                engines=_empty_engines())
                self.assertEqual(raised.exception.code, 3)
                self.assertTrue(lock.exists())

    def test_pid_running(self):
        import subprocess
        import sys
        from radarhound import review as review_mod
        self.assertTrue(review_mod._pid_running(os.getpid()))
        live = subprocess.Popen([sys.executable, "-c",
                                 "import time; time.sleep(30)"])
        self.addCleanup(live.wait)
        self.addCleanup(live.kill)
        self.assertTrue(review_mod._pid_running(live.pid))
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        self.assertFalse(review_mod._pid_running(proc.pid))
        for odd in ("x", 0, float("inf"), float("nan"), 5000000000, None):
            self.assertIsNone(review_mod._pid_running(odd), odd)

    def test_a_lock_from_another_pid_space_keeps_the_age_rule(self):
        # WSL and some containers share the host name, not the pids.
        import unittest.mock as mock
        from radarhound import review as review_mod
        here = review_mod._lock_host()
        self.assertIn("|%s" % os.name, here)
        name = here.split("|", 1)[0]
        with mock.patch.object(review_mod, "_pid_running",
                               return_value=False):
            self.assertTrue(review_mod._lock_holder_dead(
                {"pid": 5, "host": here}))
            for other in (name, name + "|other-os", ""):
                self.assertFalse(review_mod._lock_holder_dead(
                    {"pid": 5, "host": other}), other)

    def test_a_lock_replaced_meanwhile_is_not_removed(self):
        import unittest.mock as mock
        from radarhound import review as review_mod
        lock = _write_lock(self.repo, {
            "pid": 424242, "host": review_mod._lock_host(),
            "started": time.time(), "argv": []})
        real = review_mod._read_review_lock_info
        calls = []

        def reader(path):
            calls.append(path)
            data, ok = real(path)
            if len(calls) == 2:   # another run swapped it in between
                data = dict(data, pid=777)
            return data, ok

        with mock.patch.object(review_mod, "_pid_running",
                               return_value=False),                 mock.patch.object(review_mod, "_read_review_lock_info",
                                  side_effect=reader):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    review_mod.run_review(
                        repo=str(self.repo), base="main", head="feat",
                        no_fetch=True, engines=_empty_engines())
        self.assertEqual(raised.exception.code, 3)
        self.assertTrue(lock.exists())

    def test_unreadable_stale_lock_replaced(self):
        from radarhound.review import run_review
        cfg = config_mod.load(self.repo)
        limit = (cfg.max_minutes_ceiling + 10) * 60.0
        lock = self.repo / ".radarhound" / "review.lock"
        lock.write_bytes(b"not-json{{{")
        old = time.time() - limit - 60.0
        os.utime(str(lock), (old, old))
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", no_fetch=True,
                              engines=_empty_engines())
        self.assertIn("replacing a stale review lock", err.getvalue())
        self.assertIn("pid ?", err.getvalue())
        self.assertIsNotNone(info.get("id"))
        self.assertFalse(lock.exists())

    def test_lock_released_when_impl_raises(self):
        import unittest.mock as mock
        from radarhound import review as review_mod
        lock = self.repo / ".radarhound" / "review.lock"
        with mock.patch("radarhound.scope.resolve",
                        side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                review_mod.run_review(
                    repo=str(self.repo), base="main", head="feat",
                    no_fetch=True, engines=_empty_engines())
        self.assertFalse(lock.exists())

    def test_empty_fresh_lock_is_busy(self):
        from radarhound.review import run_review
        lock = self.repo / ".radarhound" / "review.lock"
        lock.write_bytes(b"")
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=str(self.repo), base="main", head="feat",
                           no_fetch=True, engines=_empty_engines())
        self.assertEqual(raised.exception.code, 3)
        self.assertTrue(lock.exists())
        self.assertEqual(lock.read_bytes(), b"")


def _two_commit_repo(fname="a.py", body="print('a')\n"):
    repo = _make_repo()
    _chdir_init(repo)
    _write_config_canary(repo)
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-b", "feat")
    head = _commit(repo, fname, body)
    return repo, base, head


def _plant_review(repo, rid, rng, scope_choice="auto",
                  status="reviewed"):
    reviews = repo / ".radarhound" / "reviews"
    reviews.mkdir(parents=True, exist_ok=True)
    payload = {"id": rid, "range": rng, "status": status,
               "scope_choice": scope_choice, "head_sha": "x",
               "branch": "feat"}
    (reviews / (rid + ".json")).write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (reviews / (rid + ".md")).write_text("# review %s\n" % rid,
                                         encoding="utf-8")
    return reviews / (rid + ".json")


def _write_state(repo, mapping):
    (repo / ".radarhound" / "state.json").write_text(
        json.dumps(mapping, indent=2) + "\n", encoding="utf-8")


class DuplicateTest(unittest.TestCase):
    def setUp(self):
        self.repo, self.base, self.head = _two_commit_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.rng = "%s..%s" % (self.base, self.head)
        self.rid = "20261129-135258-deadbee"

    def _review_files(self):
        reviews = self.repo / ".radarhound" / "reviews"
        if not reviews.is_dir():
            return []
        return sorted(item.name for item in reviews.glob("*.json"))

    def test_duplicate_returns_match_without_work(self):
        from radarhound.review import run_review
        _plant_review(self.repo, self.rid, self.rng)
        _write_state(self.repo, {"feat": self.head})
        before_files = self._review_files()
        before_state = (
            self.repo / ".radarhound" / "state.json").read_bytes()
        engines = _empty_engines()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), redirect_stderr(err):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", full=True, no_fetch=True,
                              engines=engines)
        self.assertTrue(info.get("already_reviewed"))
        self.assertEqual(info.get("id"), self.rid)
        self.assertEqual(info.get("status"), "reviewed")
        self.assertEqual(info.get("failed_calls"), 0)
        self.assertEqual(engines["fake"].calls, [])
        self.assertEqual(self._review_files(), before_files)
        self.assertEqual(
            (self.repo / ".radarhound" / "state.json").read_bytes(),
            before_state)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("already reviewed in", lines[0])
        self.assertIn("--again", lines[0])
        # #134: when the saved review ran, and that no new one was run.
        self.assertIn("in %s (ran 2026-11-29 13:52); no new review was run"
                      % self.rid, lines[0])
        self.assertTrue(lines[1].endswith(".md"))

    def test_duplicate_names_the_version_and_finding_count(self):
        # #144 review: the rh version and finding count of the saved run.
        from radarhound.review import run_review
        path = _plant_review(self.repo, self.rid, self.rng)
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(rh_version="0.1.8", findings=[{"fp": "a"}, {"fp": "b"}])
        path.write_text(json.dumps(data), encoding="utf-8")
        _write_state(self.repo, {"feat": self.head})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_review(repo=str(self.repo), base="main", head="feat",
                       full=True, no_fetch=True, engines=_empty_engines())
        self.assertIn("in %s (ran 2026-11-29 13:52, rh 0.1.8, 2 findings); "
                      "no new review was run" % self.rid, out.getvalue())

    def test_duplicate_with_old_state_updates_state(self):
        from radarhound.review import run_review
        _plant_review(self.repo, self.rid, self.rng)
        _write_state(self.repo, {"feat": self.base})
        engines = _empty_engines()
        with contextlib.redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", full=True, no_fetch=True,
                              engines=engines)
        self.assertTrue(info.get("already_reviewed"))
        self.assertEqual(info.get("id"), self.rid)
        self.assertEqual(engines["fake"].calls, [])
        self.assertEqual(self._review_files(), [self.rid + ".json"])
        state = json.loads(
            (self.repo / ".radarhound" / "state.json").read_text(
                encoding="utf-8"))
        self.assertEqual(state.get("feat"), self.head)

    def test_incomplete_status_reviews_normally(self):
        from radarhound.review import run_review
        _plant_review(self.repo, self.rid, self.rng,
                      status="incomplete")
        with contextlib.redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", full=True, no_fetch=True,
                              engines=_empty_engines())
        self.assertFalse(info.get("already_reviewed"))
        self.assertEqual(len(self._review_files()), 2)

    def test_again_reviews_normally(self):
        from radarhound.review import run_review
        _plant_review(self.repo, self.rid, self.rng)
        _write_state(self.repo, {"feat": self.head})
        with contextlib.redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            info = run_review(repo=str(self.repo), base="main",
                              head="feat", full=True, no_fetch=True,
                              engines=_empty_engines(), again=True)
        self.assertFalse(info.get("already_reviewed"))
        self.assertEqual(len(self._review_files()), 2)


class FakeGlab:
    def __init__(self, mr_data):
        self.mr_data = dict(mr_data)
        self.posted = []

    def api(self, path, method="GET", fields=None):
        if path == "user":
            return {"username": "reviewer"}
        if method == "POST":
            self.posted.append(fields["body"])
            return {"id": 1}
        return [] if "/notes" in path else dict(self.mr_data)


class DuplicatePostTest(unittest.TestCase):
    def test_post_duplicate_posts_the_saved_review(self):
        from radarhound.review import run_review
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _chdir_init(repo)
        _write_config_canary(repo, 'gitlab_project = "g/p"\n')
        base = _git(repo, "rev-parse", "HEAD").strip()
        _git(repo, "checkout", "-b", "feat")
        head = _commit(repo, "a.py", "print('a')\n")
        rng = "%s..%s" % (base, head)
        rid = "20261129-135258-post01"
        _plant_review(repo, rid, rng, scope_choice="mr")
        mr_data = {"source_branch": "feat", "title": "t",
                   "description": "d",
                   "diff_refs": {"base_sha": base, "start_sha": base,
                                 "head_sha": head}}
        client = FakeGlab(mr_data)
        engines = _empty_engines()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), redirect_stderr(err):
            info = run_review(repo=str(repo), mr=7, post=True,
                              client=client, scope_choice="mr",
                              engines=engines)
        self.assertTrue(info.get("already_reviewed"))
        self.assertEqual(info.get("id"), rid)
        self.assertEqual(info.get("status"), "reviewed")
        self.assertEqual(info.get("failed_calls"), 0)
        self.assertIn("posted the review comment on merge request !7",
                      err.getvalue())
        self.assertEqual(len(client.posted), 1)
        self.assertIn("review %s" % rid, client.posted[0])
        self.assertEqual(engines["fake"].calls, [])
        reviews = repo / ".radarhound" / "reviews"
        self.assertEqual(
            sorted(item.name for item in reviews.glob("*.json")),
            [rid + ".json"])


class CliAgainTest(unittest.TestCase):
    def test_again_parses_and_reaches_run_review(self):
        import radarhound.review as review_mod
        args = cli_mod.build_parser().parse_args(["review"])
        self.assertFalse(args.again)
        args = cli_mod.build_parser().parse_args(["review", "--again"])
        self.assertTrue(args.again)
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            raise SystemExit(0)

        real = review_mod.run_review
        review_mod.run_review = fake
        try:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    redirect_stderr(err):
                with self.assertRaises(SystemExit) as raised:
                    cli_mod.main(["review", "--again", "--dry-run",
                                  "--no-fetch"])
        finally:
            review_mod.run_review = real
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(seen.get("again"))


class FollowAlreadyReviewedTest(unittest.TestCase):
    def test_follow_prints_already_reviewed(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _chdir_init(repo)
        _git(repo, "checkout", "-b", "feat")
        head = _commit(repo, "a.py", "print('a')\n")
        _git(repo, "checkout", "main")

        def fake_review(**kwargs):
            return {"already_reviewed": True, "id": "r-1",
                    "md": "reviews/r-1.md", "status": "reviewed",
                    "findings": [{"kind": "code"}]}

        out = io.StringIO()
        code = follow_mod.run_follow(
            repo=str(repo), source=str(repo), branch="feat", once=True,
            review_fn=fake_review, sleep_fn=lambda seconds: None,
            out=out)
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("already reviewed in", text)
        self.assertIn("r-1", text)
        self.assertNotIn("findings=", text)


class ConfigHintTest(unittest.TestCase):
    def test_review_test_only_key_and_hint(self):
        import tomllib
        text = config_mod.DEFAULT_TOML
        data = tomllib.loads(text)
        self.assertIn("review_test_only", data)
        self.assertTrue(data["review_test_only"])
        for line in text.splitlines():
            if line.strip().startswith("review_test_only"):
                self.assertIn("#", line)
                break
        else:
            self.fail("review_test_only missing from default TOML")
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b33-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        conf_dir = tmp / ".radarhound"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "config.toml").write_text(
            "review_test_only = false\n", encoding="utf-8")
        self.assertFalse(config_mod.load(tmp).review_test_only)
        defs = slash_mod._definitions(config_mod.default_config(),
                                      "root", "exe", "pkg")
        hint = [item for item in defs if item["name"] == "review"][0]
        self.assertIn("[--again]", hint["hint"])


if __name__ == "__main__":
    unittest.main()

