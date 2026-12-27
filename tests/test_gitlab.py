"""GitLab learning: parse, matcher, misses, idempotency (B2)."""

import io
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import feedback as feedback_mod
from radarhound import findings as findings_mod
from radarhound import gitlab as gitlab_mod
from radarhound import lessons as lessons_mod
from radarhound.cli import main
from radarhound.engines import register, unregister
from radarhound.engines.fake import FakeEngine


PROJECT = "acme/shop-app"

FP_PAIRED = "a" * 16
FP_MARKER = "b" * 16


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-gitlab-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _bot_note(note_id, body, path="app/pay.py", line=42,
             user="reviewbot"):
    return {
        "id": note_id, "type": "DiffNote", "body": body,
        "author": _user(user), "system": False,
        "position": {"new_path": path, "new_line": line},
    }


USERS = ("reviewbot", "dev-alice", "bot", "teammate", "dev-bob",
         "guest-gil", "outsider")
#: Who belongs to the fake project, with GitLab's access levels.
ACCESS = {"reviewbot": 30, "dev-alice": 30, "bot": 20, "teammate": 30, "dev-bob": 40,
          "guest-gil": 10}


def _user(name):
    return {"username": name,
            "id": USERS.index(name) + 1 if name in USERS else 900}


def _members(path):
    asked = [int(one) for one in re.findall(r"user_ids%5B%5D=(\d+)", path)]
    return [{"id": USERS.index(name) + 1, "access_level": level}
            for name, level in ACCESS.items()
            if USERS.index(name) + 1 in asked]


def _reply(note_id, body, user="dev-alice", system=False):
    return {
        "id": note_id, "type": None, "body": body,
        "author": _user(user), "system": system,
    }


class FakeClient:
    """Canned GlabClient: MR + two discussion pages."""

    def __init__(self, discussions_page2):
        self.discussions_page2 = discussions_page2
        self.paths = []

    def api(self, path):
        self.paths.append(path)
        if "/members/all" in path:
            return _members(path)
        if "merge_requests/10" in path and "discussions" not in path:
            return {"source_branch": "feat-x"}
        if "discussions" in path:
            match = re.search(r"[?&]page=(\d+)", path)
            if match is not None and int(match.group(1)) == 1:
                return [_human_note(n) for n in range(100)]
            return self.discussions_page2
        raise AssertionError("unexpected path: %s" % path)


def _human_note(n):
    return {
        "id": 1000 + n,
        "notes": [{
            "id": 2000 + n, "type": None, "body": "LGTM %d" % n,
            "author": {"username": "human%d" % n}, "system": False,
        }],
    }


def _page2():
    matched_body = (
        "**Avoid double charging the wallet**\n\n"
        "Major: the refund path charges the wallet twice.\n\n"
        "See the ledger code for the second write."
    )
    unmatched_body = (
        "**Stale cache key reused in sync**\n\n"
        "Minor: the sync loop reuses a stale cache key.\n\n"
        "Open the caller to confirm."
    )
    declined_body = (
        "**Rename this helper for clarity**\n\n"
        "Major: this name is confusing.\n\n<details>\nHidden\n</details>"
    )
    return [
        {"id": "d1", "notes": [_bot_note(11, matched_body)]},
        {"id": "d2", "notes": [_bot_note(12, unmatched_body,
                                        path="app/sync.py", line=7)]},
        {"id": "d3", "notes": [
            _bot_note(13, declined_body, path="app/ui.py", line=3),
            _reply(14, "Declined: by design, we keep the name."),
        ]},
        {"id": "d4", "notes": [
            {"id": 20, "type": "DiffNote",
             "body": "Radarhound note <!-- radarhound fp=%s -->"
                     % FP_MARKER,
             "author": _user("bot"), "system": False,
             "position": {"new_path": "app/x.py", "new_line": 1}},
            _reply(21, "Declined: not a bug in this flow."),
        ]},
        {"id": "d5", "notes": [{
            "id": 30, "type": None, "body": "Nice work, shipping it.",
            "author": {"username": "teammate"}, "system": False,
        }]},
    ]


class GitLabLearnTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "opencode"\n'
            'review_bot_users = ["reviewbot"]\n'
            'gitlab_project = "%s"\n' % PROJECT,
            encoding="utf-8")
        lessons_mod.add_lesson(
            self.repo, "check", [], "First lesson text here.")
        lessons_mod.add_lesson(
            self.repo, "check", [], "Second lesson text here.")
        findings_mod.save_store(
            self.repo / ".radarhound" / "findings.jsonl", {
                FP_PAIRED: {
                    "fp": FP_PAIRED, "status": "open",
                    "first_review": "r1", "last_review": "r1",
                    "severity": "Major", "file": "app/pay.py",
                    "line_start": 42,
                    "title": "Avoid double charging the wallet",
                    "body": "Refund path charges twice.",
                    "anchor_text": "charge(wallet)", "anchor_sha1": "0" * 40,
                    "lessons": ["L2"],
                    "history": [{"review": "r1", "event": "raised"}],
                },
                FP_MARKER: {
                    "fp": FP_MARKER, "status": "open",
                    "first_review": "r1", "last_review": "r1",
                    "severity": "Major", "file": "app/x.py",
                    "line_start": 1, "title": "Marker finding",
                    "body": "Something.",
                    "anchor_text": "x = 1", "anchor_sha1": "0" * 40,
                    "lessons": ["L1"],
                    "history": [{"review": "r1", "event": "raised"}],
                },
            })
        (self.repo / ".radarhound" / "reviews").mkdir(
            parents=True, exist_ok=True)
        (self.repo / ".radarhound" / "reviews" / "r1.json").write_text(
            json.dumps({
                "id": "r1", "branch": "feat-x", "head_sha": "abc123",
                "findings": [{
                    "fp": FP_PAIRED, "severity": "Major",
                    "file": "app/pay.py", "line_start": 42,
                    "line_end": 45,
                    "title": "Avoid double charging the wallet",
                    "body": "Refund path charges twice.",
                    "lessons": ["L2"],
                }],
            }), encoding="utf-8")
        matcher_answer = "\n".join([
            json.dumps({"cr": 0, "rh": 0}),
            json.dumps({"cr": 1, "rh": None}),
            json.dumps({"cr": 2, "rh": None}),
        ])
        self.engine = FakeEngine(responses={"*": matcher_answer})
        register("opencode", self.engine)
        self.addCleanup(unregister, "opencode")
        self.client = FakeClient(_page2())
        from radarhound import canary as _canary_mod
        from radarhound.engines.fake import FakeEngine as _Fake
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"opencode": {
                "engine": "opencode", "find": True,
                "write_blocked": True, "shell_blocked": True,
                "effort_names": [], "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}}),
            encoding="utf-8")

    def test_an_accepted_finding_is_not_credited_again(self):
        # #74: accepted with rh feedback, then paired with a bot comment.
        from radarhound.config import load as load_config

        store_path = self.repo / ".radarhound" / "findings.jsonl"
        store = findings_mod.load_store(store_path)
        store[FP_PAIRED]["status"] = "accepted"
        findings_mod.save_store(store_path, store)
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, load_config(self.repo), client=self.client)
        self.assertEqual(summary["accepted"], 0)
        lessons = {item["id"]: item
                   for item in lessons_mod.load_lessons(self.repo)}
        self.assertEqual(lessons["L2"].get("accepted", 0), 0)
        events = [event.get("event") for event in findings_mod.load_store(
            store_path)[FP_PAIRED]["history"]]
        self.assertIn("bot_paired", events)

    def test_a_declined_finding_stays_declined(self):
        # #403: nobody answered the bot's comment on the same problem.
        from radarhound.config import load as load_config

        feedback_mod.apply_verdict(self.repo, FP_PAIRED, "decline", "No.")
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, load_config(self.repo), client=self.client)
        self.assertEqual(summary["accepted"], 0)
        record = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")[FP_PAIRED]
        self.assertEqual(record["status"], "declined")
        self.assertEqual(record["history"][-1]["event"], "bot_paired")

    def test_an_accept_verdict_in_feedback_is_not_credited_again(self):
        from radarhound.config import load as load_config

        feedback_mod.append_feedback(self.repo, {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "accepted",
            "fp": FP_PAIRED, "file": "app/pay.py", "title": "t"})
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, load_config(self.repo), client=self.client)
        self.assertEqual(summary["accepted"], 0)

    def _on_the_marker(self, *replies):
        """Learn from the RH note on FP_MARKER with ``replies``."""
        from radarhound.config import load as load_config

        discussion = [item for item in _page2() if item["id"] == "d4"][0]
        first = discussion["notes"][0]
        self.client = FakeClient(
            [{"id": "d4", "notes": [first] + list(replies)}])
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, load_config(self.repo), client=self.client)
        record = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")[FP_MARKER]
        return summary, record["status"]

    def test_the_host_s_note_does_not_replace_a_decline(self):
        # #456: the decline and the later push are read in one run.
        summary, status = self._on_the_marker(
            _reply(21, "Declined: not a bug in this flow."),
            _reply(22, "changed this line in version 2 of the diff",
                   system=True))
        self.assertEqual(status, "declined")
        self.assertEqual(summary["accepted"], 0)

    def test_the_host_s_note_leaves_a_verdict_given_before(self):
        # A new note id each time: a note is read once.
        for number, verb, status in ((31, "decline", "declined"),
                                     (32, "fixed", "fixed")):
            feedback_mod.apply_verdict(self.repo, FP_MARKER, verb, "said")
            summary, found = self._on_the_marker(
                _reply(number, "changed this line in version 3 of the diff",
                       system=True))
            self.assertEqual(found, status)
            self.assertEqual(summary["accepted"], 0)

    def test_the_host_s_note_accepts_an_open_finding(self):
        summary, status = self._on_the_marker(
            _reply(22, "changed this line in version 2 of the diff",
                   system=True))
        self.assertEqual(status, "accepted")
        self.assertEqual(summary["accepted"], 1)

    def test_a_person_s_fixed_reply_still_replaces_a_decline(self):
        feedback_mod.apply_verdict(self.repo, FP_MARKER, "decline", "said")
        summary, status = self._on_the_marker(
            _reply(41, "fixed in abc1234"))
        self.assertEqual(status, "accepted")
        self.assertEqual(summary["accepted"], 1)

    def test_a_standing_decline_item_is_a_verdict(self):
        # A later review opened the finding again; the decline still stands.
        feedback_mod.append_feedback(self.repo, {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "declined",
            "fp": FP_MARKER, "file": "app/x.py", "title": "t"})
        summary, status = self._on_the_marker(
            _reply(22, "changed this line in version 2 of the diff",
                   system=True))
        self.assertEqual(status, "open")
        self.assertEqual(summary["accepted"], 0)

    def test_a_bot_accept_holds_both_locks_from_the_check(self):
        # #456: a review writes "fixed" under the findings lock only.
        import threading

        from radarhound import fsutil

        store_path = self.repo / ".radarhound" / "findings.jsonl"
        free = []
        real = gitlab_mod._has_verdict

        def check(*args):
            def review():
                try:
                    with findings_mod.store_lock(store_path, 0):
                        free.append(True)
                except fsutil.LockTimeout:
                    free.append(False)

            other = threading.Thread(target=review)
            other.start()
            other.join()
            return real(*args)

        with mock.patch.object(gitlab_mod, "_has_verdict", check):
            self.assertTrue(
                gitlab_mod._accept_finding(self.repo, FP_PAIRED))
        self.assertEqual(free, [False])

    def test_a_reply_to_the_posted_review_declines_no_finding(self):
        # The note of --post lists every finding; the first one is not
        # what a reply is about.
        from radarhound import github as github_mod
        from radarhound.config import load as load_config

        posted = github_mod.comment_body({"id": "r1", "findings": [
            {"fp": FP_MARKER, "severity": "Major", "title": "t"}]})
        self.assertIn("<!-- radarhound fp=%s -->" % FP_MARKER, posted)
        self.client = FakeClient([{"id": "d9", "notes": [
            {"id": 40, "type": None, "body": posted, "system": False,
             "author": _user("bot")},
            _reply(41, "Declined: we ship this as it is.")]}])
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, load_config(self.repo), client=self.client)
        self.assertEqual(summary["declined"], 0)
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual(store[FP_MARKER]["status"], "open")

    def _learn_one_thread(self, notes):
        from radarhound.config import load as load_config

        self.client = FakeClient([{"id": "d9", "notes": notes}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary = gitlab_mod.learn_from_gitlab(
                self.repo, 10, load_config(self.repo), client=self.client)
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        return summary, store[FP_MARKER]["status"], out.getvalue()

    def test_a_reply_from_outside_the_project_teaches_nothing(self):
        marker = "x <!-- radarhound fp=%s -->" % FP_MARKER
        for who in ("outsider", "guest-gil"):
            with self.subTest(who=who):
                summary, status, out = self._learn_one_thread([
                    _reply(50, marker, user="bot"),
                    _reply(51, "Declined: not a bug.", user=who),
                    _reply(52, "Fixed.", user=who)])
                self.assertEqual(
                    (summary["declined"], summary["accepted"], status),
                    (0, 0, "open"))
                self.assertIn("2 comments left out", out)

    def test_a_bot_name_outside_the_project_teaches_nothing(self):
        """A name in ``review_bot_users`` does not stand for membership."""
        marker = "x <!-- radarhound fp=%s -->" % FP_MARKER
        with mock.patch.dict(ACCESS):
            del ACCESS["reviewbot"]
            summary, status, out = self._learn_one_thread([
                _reply(59, marker, user="bot"),
                _reply(60, "Declined: not a bug.", user="reviewbot")])
        self.assertEqual((summary["declined"], status), (0, "open"))
        self.assertIn("1 comment left out", out)

    def test_a_marker_from_outside_the_project_names_no_finding(self):
        marker = "x <!-- radarhound fp=%s -->" % FP_MARKER
        summary, status, _out = self._learn_one_thread([
            _reply(53, marker, user="outsider"),
            _reply(54, "Declined: not a bug.", user="dev-alice")])
        self.assertEqual((summary["declined"], status), (0, "open"))

    def test_an_outsiders_marker_does_not_hide_the_real_one(self):
        summary, status, _out = self._learn_one_thread([
            _reply(55, "<!-- radarhound fp=%s -->" % ("0" * 16),
                   user="outsider"),
            _reply(56, "x <!-- radarhound fp=%s -->" % FP_MARKER, user="bot"),
            _reply(57, "Declined: not a bug.", user="dev-bob")])
        self.assertEqual((summary["declined"], status), (1, "declined"))

    def test_members_are_asked_for_by_id_and_only_when_needed(self):
        self._learn_one_thread([
            _reply(58, "Nice work.", user="outsider")])
        self.assertFalse(
            [path for path in self.client.paths if "/members/" in path])

    def test_learn_splits_kinds_and_updates(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        summary = gitlab_mod.learn_from_gitlab(
            self.repo, 10, cfg, client=self.client)
        self.assertEqual(summary["miss"], 1)
        self.assertEqual(summary["bot_declined"], 1)
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(summary["declined"], 1)
        kinds = sorted(
            item["kind"] for item in feedback_mod.load_feedback(self.repo))
        self.assertEqual(
            kinds, ["bot_declined", "declined", "miss"])
        store = findings_mod.load_store(
            self.repo / ".radarhound" / "findings.jsonl")
        self.assertEqual(store[FP_PAIRED]["status"], "accepted")
        self.assertEqual(store[FP_MARKER]["status"], "declined")
        lessons = {item["id"]: item
                   for item in lessons_mod.load_lessons(self.repo)}
        self.assertEqual(lessons["L2"]["accepted"], 1)
        self.assertEqual(lessons["L1"]["declined"], 1)
        miss = [item for item in feedback_mod.load_feedback(self.repo)
                if item["kind"] == "miss"][0]
        self.assertEqual(miss["source"], "app!10#n12")
        declined = [item for item in feedback_mod.load_feedback(self.repo)
                    if item["kind"] == "bot_declined"][0]
        self.assertEqual(declined["source"], "app!10#n13")
        learned = gitlab_mod.load_learned(self.repo)
        self.assertEqual(
            learned["%s!10" % PROJECT], [11, 12, 13, 21])
        self.assertTrue(
            any("page=2" in path for path in self.client.paths))

    def test_an_agreement_whose_save_failed_counts_once(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        store_path = self.repo / ".radarhound" / "findings.jsonl"
        save = lessons_mod.save_lessons

        def full(root, lessons, *rest):
            if lessons_mod.get_lesson(lessons, "L2")["accepted"]:
                raise OSError("full")
            return save(root, lessons, *rest)

        for module, name, broken in (
                (lessons_mod, "save_lessons", full),
                (feedback_mod, "mark_finding",
                 mock.Mock(side_effect=OSError("full")))):
            with self.subTest(broken=name):
                with mock.patch.object(module, name, broken):
                    with self.assertRaises(OSError):
                        gitlab_mod.learn_from_gitlab(
                            self.repo, 10, cfg, client=self.client)
                store = findings_mod.load_store(store_path)
                self.assertEqual(store[FP_PAIRED]["status"], "open")
        gitlab_mod.learn_from_gitlab(self.repo, 10, cfg, client=self.client)
        store = findings_mod.load_store(store_path)
        self.assertEqual(store[FP_PAIRED]["status"], "accepted")
        lesson = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L2")
        self.assertEqual(lesson["accepted"], 1)

    def test_a_run_that_fails_part_way_records_no_item_twice(self):
        from radarhound import fsutil
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        record = feedback_mod.record_imported
        calls = []

        def held(root, item, memory_dir=None):
            calls.append(item["source"])
            if len(calls) == 2:
                raise fsutil.LockTimeout("held")
            return record(root, item, memory_dir=memory_dir)

        with mock.patch.object(feedback_mod, "record_imported", held):
            with self.assertRaises(fsutil.LockTimeout):
                gitlab_mod.learn_from_gitlab(
                    self.repo, 10, cfg, client=self.client)
        self.assertEqual(
            gitlab_mod.load_learned(self.repo).get("%s!10" % PROJECT),
            [11, 12, 21])
        gitlab_mod.learn_from_gitlab(self.repo, 10, cfg, client=self.client)
        sources = [item["source"]
                   for item in feedback_mod.load_feedback(self.repo)]
        self.assertEqual(sources.count("app!10#n12"), 1)

    def test_a_second_run_of_the_same_request_waits_for_the_first(self):
        # #459: both read the learned notes before either marked one.
        import threading

        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        record = feedback_mod.record_imported
        second = []

        def start_another(root, item, memory_dir=None):
            if not second:
                second.append(threading.Thread(
                    target=gitlab_mod.learn_from_gitlab,
                    args=(self.repo, 10, cfg),
                    kwargs={"client": FakeClient(_page2())}))
                second[0].start()
                second[0].join(2)
            return record(root, item, memory_dir=memory_dir)

        with mock.patch.object(
                feedback_mod, "record_imported", start_another):
            gitlab_mod.learn_from_gitlab(
                self.repo, 10, cfg, client=self.client)
            second[0].join(60)
        self.assertFalse(second[0].is_alive())
        sources = [item["source"]
                   for item in feedback_mod.load_feedback(self.repo)]
        self.assertEqual(sorted(sources), sorted(set(sources)))

    def test_a_record_and_its_mark_are_written_under_one_lock(self):
        # #459: a wait that timed out between them left the note to be
        # recorded again.
        import threading

        from radarhound import fsutil
        from radarhound.config import load as load_config

        record = feedback_mod.record_imported
        free = []

        def take():
            try:
                with feedback_mod.store_lock(self.repo, None, 0):
                    free.append(True)
            except fsutil.LockTimeout:
                free.append(False)

        def watched(root, item, memory_dir=None):
            out = record(root, item, memory_dir=memory_dir)
            other = threading.Thread(target=take)
            other.start()
            other.join()
            return out

        with mock.patch.object(feedback_mod, "record_imported", watched):
            gitlab_mod.learn_from_gitlab(
                self.repo, 10, load_config(self.repo), client=self.client)
        self.assertTrue(free and not any(free), free)

    def test_a_run_keeps_what_another_run_learned_meanwhile(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        record = feedback_mod.record_imported
        save = gitlab_mod.save_learned
        lock = self.repo / ".radarhound" / "memory" / "store.lock"
        locked = []

        def other_run(root, item, memory_dir=None):
            learned = gitlab_mod.load_learned(root, memory_dir)
            learned["other!11"] = [99]
            save(root, learned, memory_dir)
            return record(root, item, memory_dir=memory_dir)

        def watched(root, learned, memory_dir=None):
            locked.append(lock.exists())
            save(root, learned, memory_dir)

        with mock.patch.object(feedback_mod, "record_imported", other_run), \
                mock.patch.object(gitlab_mod, "save_learned", watched):
            gitlab_mod.learn_from_gitlab(
                self.repo, 10, cfg, client=self.client)
        learned = gitlab_mod.load_learned(self.repo)
        self.assertEqual(learned.get("other!11"), [99])
        self.assertEqual(learned["%s!10" % PROJECT], [11, 12, 13, 21])
        self.assertTrue(locked and all(locked), locked)

    def test_second_run_adds_nothing(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        gitlab_mod.learn_from_gitlab(self.repo, 10, cfg, client=self.client)
        before = feedback_mod.load_feedback(self.repo)
        out = io.StringIO()
        from contextlib import redirect_stdout

        with redirect_stdout(out):
            summary = gitlab_mod.learn_from_gitlab(
                self.repo, 10, cfg, client=FakeClient(_page2()))
        self.assertEqual(summary["miss"], 0)
        self.assertEqual(summary["bot_declined"], 0)
        after = feedback_mod.load_feedback(self.repo)
        self.assertEqual(len(before), len(after))

    def test_empty_gitlab_project_exits_2(self):
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n',
            encoding="utf-8")
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        err = io.StringIO()
        from contextlib import redirect_stderr

        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                gitlab_mod.learn_from_gitlab(
                    self.repo, 10, cfg, client=self.client)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("gitlab_project", err.getvalue())

    def test_no_review_means_bot_accepted_not_miss(self):
        for path in (self.repo / ".radarhound" / "reviews").glob("*.json"):
            path.unlink()
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        out = io.StringIO()
        with redirect_stdout(out):
            summary = gitlab_mod.learn_from_gitlab(
                self.repo, 10, cfg, client=self.client)
        self.assertEqual(summary["miss"], 0)
        self.assertEqual(summary["bot_accepted"], 2)
        self.assertIn("no Radarhound review", out.getvalue())

    def test_title_regex_ignores_category_line(self):
        body = ("**Functional Correctness** | **Major** | something\n\n"
                "**Real title for this finding here**\n\nMajor detail.")
        parsed = gitlab_mod.parse_bot_note(body, {"new_path": "a.py"})
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "Real title for this finding here")
        self.assertEqual(parsed["severity"], "Major")

    def test_paged_cap_raises_after_50_pages(self):
        class AlwaysFull:
            def __init__(self):
                self.calls = 0

            def api(self, path):
                self.calls += 1
                return [{}] * 100

        client = AlwaysFull()
        with self.assertRaises(gitlab_mod.GlabError):
            gitlab_mod._paged(
                client, "projects/x/merge_requests/1/discussions")
        self.assertEqual(client.calls, 50)


if __name__ == "__main__":
    unittest.main()
