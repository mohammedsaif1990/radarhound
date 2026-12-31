"""``rh learn --from-github N`` (#9)."""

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

from radarhound import canary as canary_mod
from radarhound import feedback as feedback_mod
from radarhound import findings as findings_mod
from radarhound import github as github_mod
from radarhound import gitlab as gitlab_mod
from radarhound.cli import main
from radarhound.config import load as load_config
from radarhound.engines import EngineResult, register, unregister
from radarhound.engines.fake import FakeEngine

REPO = "acme/shop-app"
WALLET, CACHE = "a" * 16, "b" * 16
FINDINGS = [
    {"fp": WALLET, "severity": "Major", "file": "app/pay.py",
     "line_start": 42, "title": "Avoid double charging the `wallet`",
     "body": "The refund path charges twice."},
    {"fp": CACHE, "severity": "Minor", "file": "app/sync.py",
     "line_start": 7, "title": "Stale cache key",
     "body": "Not fixed by the retry."},
]
ANSWER = '{"cr":0,"rh":0}\n{"cr":1,"rh":null}\n{"cr":2,"rh":null}'


def _comment(number, body, login="reviewbot[bot]", who="NONE", start=None):
    return {"id": number, "body": body, "user": {"login": login},
            "author_association": who, "in_reply_to_id": start,
            "path": "app/pay.py", "line": None, "original_line": 42}


def _bot(number, title):
    return _comment(number, "_Potential issue_ | _Major_\r\n\r\n**%s**\r\n\r\n"
                            "It is wrong.\r\n" % title)


class FakeClient:
    """Canned ``gh api``: the pull request and its two comment lists."""

    def __init__(self, threads=(), talk=(), head_repo=REPO):
        self.lists = {"pulls": list(threads), "issues": list(talk)}
        self.head_repo = head_repo

    def api(self, path):
        if path == "repos/%s/pulls/12" % REPO:
            return {"head": {"sha": "c" * 40, "ref": "main",
                             "repo": {"full_name": self.head_repo}},
                    "base": {"repo": {"full_name": REPO}}}
        kind = path.split("/")[3]
        page = int(path.rsplit("=", 1)[1])
        return self.lists[kind][(page - 1) * 100:page * 100]


class GitHubLearnTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-ghlearn-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)],
                       check=True)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.repo)
        self.state = self.repo / ".radarhound"
        (self.state / "reviews").mkdir(parents=True)
        self.configure('["reviewbot"]')
        findings_mod.save_store(self.state / "findings.jsonl", {
            item["fp"]: dict(item, status="open", first_review="r1",
                             last_review="r1", anchor_text="x",
                             anchor_sha1="0" * 40, lessons=[], history=[])
            for item in FINDINGS})
        self.save_review("github:%s#12" % REPO)
        self.engine = FakeEngine(responses={"*": ANSWER})
        register("opencode", self.engine)
        self.addCleanup(unregister, "opencode")
        (self.state / "canary.json").write_text(json.dumps({"opencode": {
            "engine": "opencode", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [], "seconds": 0.1,
            "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")

    def configure(self, bots):
        (self.state / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "opencode"\n'
            'review_bot_users = %s\ngithub_repo = "%s"\n'
            'gitlab_project = "%s"\n' % (bots, REPO, REPO), encoding="utf-8")

    def save_review(self, branch, findings=FINDINGS, status="reviewed",
                    name="r1"):
        (self.state / "reviews" / (name + ".json")).write_text(json.dumps({
            "id": name, "branch": branch, "head_sha": "c" * 40,
            "status": status, "findings": findings}), encoding="utf-8")

    def learn(self, *args, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out):
            summary = github_mod.learn_from_github(
                self.repo, 12, load_config(self.repo),
                client=FakeClient(*args, **kwargs))
        return summary, out.getvalue()

    def statuses(self):
        store = findings_mod.load_store(self.state / "findings.jsonl")
        return store[WALLET]["status"], store[CACHE]["status"]

    def test_learns_from_the_bot_and_the_replies(self):
        threads = [_bot(1, "The wallet is charged twice"),
                   _bot(2, "The sync loop never ends"),
                   _bot(3, "Rename this helper for clarity"),
                   _comment(4, "By design.", "ann", "MEMBER", start=3)]
        summary, out = self.learn(threads)
        self.assertEqual(
            {key: summary[key] for key in (
                "mr", "accepted", "miss", "bot_declined")},
            {"mr": 12, "accepted": 1, "miss": 1, "bot_declined": 1})
        self.assertIn("learned from #12: 1 miss", out)
        self.assertEqual(self.statuses(), ("accepted", "open"))
        self.assertEqual(
            {item["kind"]: item["source"]
             for item in feedback_mod.load_feedback(self.repo)},
            {"miss": "app#12#n2", "bot_declined": "app#12#n3"})
        miss = [item for item in feedback_mod.load_feedback(self.repo)
                if item["kind"] == "miss"][0]
        self.assertEqual(miss["file"], "app/pay.py")
        self.assertEqual(gitlab_mod.load_learned(self.repo),
                         {"%s#12" % REPO: [1, 2, 3]})
        again, _out = self.learn(threads)
        self.assertEqual((again["miss"], again["bot_declined"]), (0, 0))

    def test_a_comment_without_an_answer_stays_unread(self):
        threads = [_bot(1, "The wallet is charged twice"),
                   _bot(2, "The sync loop never ends"),
                   _bot(3, "Rename this helper for clarity"),
                   _comment(4, "By design.", "ann", "MEMBER", start=3)]

        def fails(*_args, **_kwargs):
            return EngineResult(text=ANSWER, seconds=0.0, rc=3)

        def raises(*_args, **_kwargs):
            raise OSError("no such engine")

        for name, run, answer, why, read in (
                ("exit code", fails, "", "exit 3", []),
                ("raised", raises, "", "could not", []),
                ("empty", None, "", "empty answer", []),
                ("prose", None, "I found nothing.",
                 "no answer for 3 of 3 comments", []),
                ("cut off", None, '{"cr":1,"rh":null}\n{"cr":2,',
                 "no answer for 2 of 3 comments", [2])):
            with self.subTest(name):
                shutil.rmtree(self.state / "memory", ignore_errors=True)
                self.engine.responses = {"*": answer}
                with mock.patch.object(
                        self.engine, "run", run or self.engine.run):
                    summary, out = self.learn(threads)
                self.assertEqual(
                    [summary[key] for key in (
                        "matcher_failed", "miss", "bot_declined",
                        "accepted")], [1, len(read), 0, 0])
                self.assertIn("the matcher call failed (%s" % why, out)
                self.assertEqual(
                    gitlab_mod.load_learned(self.repo),
                    {"%s#12" % REPO: read} if read else {})
                # The next run asks again about the others.
                self.engine.responses = {"*": "\n".join(
                    ANSWER.splitlines()[:3 - len(read)])}
                summary, _out = self.learn(threads)
                self.assertEqual(gitlab_mod.load_learned(self.repo),
                                 {"%s#12" % REPO: [1, 2, 3]})
        log = (self.state / "calls.jsonl").read_text(encoding="utf-8")
        self.assertEqual(
            [(entry.get("error", "")[:6], entry.get("parsed"))
             for entry in map(json.loads, log.splitlines())
             if entry.get("review_id") == "learn"][::2],
            [("exit 3", None), ("could ", None), ("empty ", None),
             ("", False), ("", True)])

    def test_a_review_that_did_not_end_missed_nothing(self):
        bot = [_bot(1, "The sync loop never ends")]
        self.engine.responses = {"*": '{"cr":0,"rh":null}'}
        for findings, status, kind, calls in (
                ([], "reviewed", "miss", 0),
                ([], "incomplete", "bot_accepted", 0),
                ([], "skipped", "bot_accepted", 0),
                (FINDINGS, "incomplete", "bot_accepted", 1),
                # One review that came to its end is enough.
                ([], "incomplete and reviewed", "miss", 0)):
            with self.subTest(findings=len(findings), status=status):
                shutil.rmtree(self.state / "memory", ignore_errors=True)
                for number, part in enumerate(status.split(" and ")):
                    self.save_review("github:%s#12" % REPO, findings, part,
                                     "r%d" % (number + 1))
                del self.engine.calls[:]
                summary, out = self.learn(bot)
                self.assertEqual(
                    (summary[kind], summary["miss"] + summary["bot_accepted"],
                     summary["matcher_failed"]), (1, 1, 0))
                self.assertEqual(len(self.engine.calls), calls)
                self.assertEqual("no complete Radarhound review for pull "
                                 "request #12" in out, kind != "miss")

    def test_only_people_of_the_repository_are_heard(self):
        bot = _bot(1, "Rename this helper for clarity")
        self.engine.responses = {"*": '{"cr":0,"rh":null}'}
        for who, declined in (("OWNER", 1), ("COLLABORATOR", 1),
                              ("CONTRIBUTOR", 0), ("NONE", 0)):
            with self.subTest(who=who):
                shutil.rmtree(self.state / "memory", ignore_errors=True)
                summary, out = self.learn(
                    [bot, _comment(2, "Not a bug.", "ann", who, start=1)])
                self.assertEqual(summary["bot_declined"], declined)
                self.assertEqual("1 comment left out" in out, not declined)

    def test_an_answer_to_the_posted_review_is_a_verdict(self):
        posted = _comment(1, github_mod.comment_body(
            {"id": "r1", "findings": FINDINGS}), "me", "OWNER")
        wallet = "> ### Major: Avoid double charging the `wallet`\n"
        cache = "> Minor: Stale cache key\n> Not fixed by the retry.\n"
        both = wallet + "\nBy design.\n\n" + cache + "\nFixed in 1a2b"
        for name, talk, expected in (
                ("own answer", [posted, _comment(2, both, "me", "OWNER")],
                 ("declined", "accepted")),
                ("no answer", [posted, _comment(2, cache, "ann", "MEMBER")],
                 ("open", "open")),
                ("not fixed", [posted, _comment(
                    2, cache + "\nNot fixed yet.", "ann", "MEMBER")],
                 ("open", "open")),
                ("a quote in code", [posted, _comment(
                    2, "```\n%s```\nBy design." % cache, "ann", "MEMBER")],
                 ("open", "open")),
                ("code in the answer", [posted, _comment(
                    2, cache + "\n```\n> x\n```\nBy design.",
                    "ann", "MEMBER")], ("open", "declined")),
                ("code in a line", [posted, _comment(
                    2, wallet + "\nBy design.\n```foo()```\n" + cache
                    + "\nFixed in 1a2b", "ann", "MEMBER")],
                 ("declined", "accepted")),
                ("a fence in a longer fence", [posted, _comment(
                    2, "````\n```\n%s````\nBy design." % cache,
                    "ann", "MEMBER")], ("open", "open")),
                ("a language ends no code", [posted, _comment(
                    2, "```\n```js\n" + cache + "\nBy design.\n```",
                    "ann", "MEMBER")], ("open", "open")),
                ("a fence of the other kind", [posted, _comment(
                    2, "~~~\n```\n" + cache + "\nBy design.\n~~~",
                    "ann", "MEMBER")], ("open", "open")),
                ("no quote", [posted, _comment(
                    2, "By design.", "ann", "MEMBER")], ("open", "open")),
                ("two findings", [posted, _comment(
                    2, wallet + cache + "\nBy design.", "ann", "MEMBER")],
                 ("open", "open")),
                ("outsider", [posted, _comment(
                    2, wallet + "\nBy design.", "eve", "NONE")],
                 ("open", "open")),
                ("nothing posted", [_comment(
                    2, wallet + "\nBy design.", "ann", "MEMBER")],
                 ("open", "open"))):
            with self.subTest(name):
                store = findings_mod.load_store(self.state / "findings.jsonl")
                for record in store.values():
                    record["status"] = "open"
                findings_mod.save_store(self.state / "findings.jsonl", store)
                shutil.rmtree(self.state / "memory", ignore_errors=True)
                _summary, out = self.learn(talk=talk)
                self.assertEqual(self.statuses(), expected)
                self.assertEqual("1 comment left out" in out,
                                 name == "outsider")

    def test_a_title_inside_a_longer_title(self):
        reviews = [{"id": "r1", "findings": [
            {"fp": WALLET, "title": "Stale key"},
            {"fp": CACHE, "title": "Stale key in the cache"}]}]
        talk = [_comment(1, github_mod.COMMENT_MARKER, "me", "OWNER"),
                _comment(2, "> Stale key in the cache\n\nNoise.",
                         "me", "OWNER")]
        threads, _left = github_mod._posted_threads(talk, reviews)
        self.assertEqual([thread["notes"][0]["body"] for thread in threads],
                         ["<!-- radarhound fp=%s -->" % CACHE])

    def test_a_fork_with_our_branch_name_is_not_our_review(self):
        self.save_review("main")
        for head_repo, found in ((REPO, True), ("eve/shop-app", False)):
            with self.subTest(head_repo):
                shutil.rmtree(self.state / "memory", ignore_errors=True)
                _summary, out = self.learn(
                    [_bot(1, "The wallet is charged twice")],
                    head_repo=head_repo)
                self.assertEqual("no Radarhound review for pull request #12"
                                 in out, not found)

    def test_what_was_not_read_is_said(self):
        _summary, out = self.learn(
            [_comment(1, "Consider a constant here.")])
        self.assertIn("1 review bot comment left out: no severity", out)
        self.configure("[]")
        _summary, out = self.learn([_bot(1, "The wallet is charged twice")])
        self.assertIn("review_bot_users is empty", out)

    def test_the_bot_suffix_may_be_left_out_of_the_setting(self):
        for login, user, same in (("Rev[bot]", "rev", True),
                                  ("rev[bot]", "rev[bot]", True),
                                  ("rev", "rev[bot]", False),
                                  ("revbot", "rev", False)):
            with self.subTest(login=login, user=user):
                self.assertEqual(github_mod._bot_name(login, [user]),
                                 user if same else None)

    def test_a_bot_without_the_suffix_must_belong_to_the_repository(self):
        for login, who, counts in (("rev", "NONE", (0, 1)),
                                   ("rev", "CONTRIBUTOR", (0, 1)),
                                   ("rev", "COLLABORATOR", (1, 0)),
                                   ("rev", "MEMBER", (1, 0)),
                                   ("rev[bot]", "NONE", (1, 0))):
            with self.subTest(login=login, who=who):
                threads, left_out = github_mod._bot_threads(
                    [_comment(1, "x", login, who),
                     _comment(2, "y", "eve", "NONE")], ["rev"])
                self.assertEqual((len(threads), left_out), counts)

    def test_which_replies_say_fixed(self):
        for text, said in (("Fixed in 1a2b", True),
                           ("This is fixed now.", True),
                           ("I did not see that, fixed.", True),
                           ("Fixed in 1a2b, could you check?", True),
                           ("Fixed. Can you check?", True),
                           ("Not fixed yet, can you check?", False),
                           ("It isn't really fixed", False),
                           ("It isn\u2019t fixed", False),
                           ("This was never fixed", False),
                           ("Is this fixed?", False),
                           ("Is this fixed, or do you still see it?", False),
                           ("Were these fixed, or only one?", False),
                           ("Have they been fixed, or only one?", False),
                           ("Has it been fixed, or is it open?", False),
                           ("Fixed, or not?", False),
                           ("Did you get it fixed, or not?", False),
                           ("Did you get it fixed, or is it open?", False),
                           ("Fixed, whether it is used or not.", True),
                           ("Did that, fixed it, can you check?", True),
                           ("I have it, fixed in 1a2b, can you look?", True),
                           ("I did it and fixed it, can you look?", True),
                           ("We have it fixed in 1a2b, can you look?", True),
                           ("Have you got it fixed, or is it open?", False),
                           ("Do we have it fixed, or is it open?", False),
                           ("Did I get it fixed, or is it open?", False),
                           ("Does it count as fixed, or not yet?", False),
                           ("Have we fixed it, or is it open?", False),
                           ("We do that now, fixed, can you look?", True),
                           ("It does this now and is fixed, can you look?",
                            True),
                           ("They do it and it is fixed, can you check?", True),
                           ("The loop has it fixed now, can you look?", True),
                           ("Did that and fixed it, can you look?", True),
                           ("Hmm is it fixed, or still open?", False),
                           ("Fixed in 1a2b, or do you still see it?", False),
                           ("Fixed in 1a2b; does it still fire or not?", True),
                           ("Fixed, does it still fire or not?", True),
                           ("Fixed in 1a2b, or not?", False),
                           ("Still unfixed", False)):
            with self.subTest(text):
                self.assertEqual(gitlab_mod._says_fixed(text), said)

    def test_the_verb_of_a_question_starts_its_clause(self):
        for verb in ("Is this", "Are these", "Was that", "Were they",
                     "Has it been", "Have you got it", "Do we have it",
                     "Does it count as", "Did I get it"):
            for before in ("", "Thanks. ", "Thanks, ", "Thanks - ",
                           "One is left:\n", "@ann ", "And ", "But ", "So "):
                text = before + verb + " fixed, as I still see it?"
                with self.subTest(text):
                    self.assertFalse(gitlab_mod._says_fixed(text))

    def test_every_page_is_read(self):
        talk = [_comment(n, "hi", "ann") for n in range(100)]
        client = FakeClient(talk + [_bot(101, "The last comment")])
        self.assertEqual(len(github_mod._all_comments(
            client, "repos/%s/pulls/12/comments" % REPO)), 101)
        with mock.patch.object(client, "api", return_value=[{}] * 100):
            with self.assertRaises(github_mod.GhError):
                github_mod._all_comments(client, "x")

    def test_a_failed_call_is_one_line_and_exit_2(self):
        for option, client, error in (
                ("--from-github", github_mod.GhClient,
                 github_mod.GhError("gh api failed: 404")),
                ("--from-gitlab", gitlab_mod.GlabClient,
                 gitlab_mod.GlabError("glab api failed: 404"))):
            with self.subTest(option):
                err = io.StringIO()
                with mock.patch.object(client, "api", side_effect=error), \
                        redirect_stderr(err), redirect_stdout(io.StringIO()):
                    code = main(["learn", option, "12"])
                self.assertEqual(code, 2)
                self.assertEqual(err.getvalue(), "radarhound: %s\n" % error)


if __name__ == "__main__":
    unittest.main()
