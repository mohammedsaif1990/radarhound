"""Review-bot history import: split, filters, idempotency (B2)."""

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

from radarhound import botimport as botimport_mod
from radarhound import feedback as feedback_mod
from radarhound.cli import main
from tests.test_damaged_lines import NESTED, NOT_UTF8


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-import-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _finding(sev, title, human, resolved=False, body="", path="a.py"):
    return {
        "sev": sev, "file": path, "title": title, "human": human,
        "bot_replies": 0, "resolved": resolved, "body": body,
    }


def _entry(repo, mr, findings):
    return {
        "repo": repo, "mr": mr, "state": "merged",
        "created": "2026-01-01", "title": "MR %d" % mr, "desc": "",
        "files": [], "findings": findings,
    }


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        self.data = self.repo / "history.jsonl"
        self.data.write_text("\n".join([
            json.dumps(_entry("app", 301, [
                _finding("Major", "Double charge", "Declined: by design",
                         path="app/pay.py"),
                _finding("Major", "Missing flush",
                         "looks good, changed this line in version 2",
                         body="The flush is missing.",
                         path="app/sync.py"),
                _finding("Minor", "Typo here", "", path="app/ui.py"),
                _finding("Trivial", "Nit", "", path="app/ui.py"),
            ])),
            json.dumps(_entry("other", 302, [
                _finding("Major", "Other repo", "Declined: noise"),
            ])),
            json.dumps(_entry("app", 300, [
                _finding("Major", "Old one", "Declined: noise"),
            ])),
        ]) + "\n", encoding="utf-8")

    def _kinds(self):
        return sorted(
            item["kind"] for item in feedback_mod.load_feedback(self.repo))

    def test_an_import_that_runs_meanwhile_adds_nothing_twice(self):
        # #452: both read the store before either had written to it.
        real = botimport_mod._entry_head_sha
        ran = []

        def another(entry):
            if not ran:
                ran.append(True)
                botimport_mod.import_file(self.repo, str(self.data))
            return real(entry)

        with mock.patch.object(botimport_mod, "_entry_head_sha", another), \
                redirect_stdout(io.StringIO()):
            summary = botimport_mod.import_file(self.repo, str(self.data))
        sources = [item["source"]
                   for item in feedback_mod.load_feedback(self.repo)]
        self.assertTrue(sources)
        self.assertEqual(len(sources), len(set(sources)))
        self.assertEqual(summary["added"], 0)

    def test_the_duplicates_are_read_under_the_store_lock(self):
        # #452
        lock = self.repo / ".radarhound" / "memory" / "store.lock"
        real = feedback_mod.load_feedback
        held = []

        def watched(*args):
            held.append(lock.exists())
            return real(*args)

        with mock.patch.object(feedback_mod, "load_feedback", watched), \
                mock.patch.object(feedback_mod, "maybe_distill",
                                  return_value=False), \
                redirect_stdout(io.StringIO()):
            botimport_mod.import_file(self.repo, str(self.data))
        self.assertEqual(held, [False, True])

    def test_decline_split_and_reason_and_source(self):
        summary = botimport_mod.import_file(
            self.repo, str(self.data), repo="app", since=301)
        self.assertEqual(summary["added"], 2)
        self.assertEqual(summary["unconfirmed"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(self._kinds(), ["bot_accepted", "bot_declined"])
        items = {item["kind"]: item
                 for item in feedback_mod.load_feedback(self.repo)}
        declined = items["bot_declined"]
        self.assertEqual(declined["reason"], "Declined: by design")
        self.assertEqual(declined["source"], "app!301#0")
        accepted = items["bot_accepted"]
        self.assertEqual(accepted["source"], "app!301#1")
        self.assertEqual(accepted["body"], "The flush is missing.")
        self.assertEqual(accepted["reason"], "")

    def test_since_before_filters(self):
        summary = botimport_mod.import_file(
            self.repo, str(self.data), repo="app", since=301, before=302)
        self.assertEqual(summary["added"], 2)
        shutil.rmtree(str(self.repo / ".radarhound" / "memory"),
                      ignore_errors=True)
        (self.repo / ".radarhound" / "memory").mkdir(parents=True)
        summary = botimport_mod.import_file(
            self.repo, str(self.data), repo="app", since=302)
        self.assertEqual(summary["added"], 0)

    def test_second_import_adds_nothing(self):
        first = botimport_mod.import_file(
            self.repo, str(self.data), repo="app", since=301)
        second = botimport_mod.import_file(
            self.repo, str(self.data), repo="app", since=301)
        self.assertEqual(first["added"], 2)
        self.assertEqual(second["added"], 0)
        self.assertEqual(
            len(feedback_mod.load_feedback(self.repo)), 2)

    def test_a_damaged_line_does_not_end_the_import(self):
        good = self.data.read_bytes()
        memory = self.repo / ".radarhound" / "memory"
        for damaged in (NOT_UTF8, NESTED):
            # What the first line has imported is not added a second time.
            shutil.rmtree(str(memory), ignore_errors=True)
            memory.mkdir()
            with self.subTest(damaged=damaged[:9]), \
                    redirect_stderr(io.StringIO()) as err:
                self.data.write_bytes(damaged + b"\n" + good)
                summary = botimport_mod.import_file(
                    self.repo, str(self.data), repo="app", since=301)
                self.assertEqual(summary["added"], 2)
                self.assertIn("history.jsonl: left out 1 line(s)",
                              err.getvalue())

    def test_an_export_that_cannot_be_read_is_named(self):
        for name in ("missing.jsonl", "."):
            with self.subTest(name=name), \
                    redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["learn", "--import-history", name]), 2)
                self.assertIn("radarhound: cannot read %s (" % name,
                              err.getvalue())

    def test_cli_learn_import(self):
        self.assertEqual(
            main(["learn", "--import-history", str(self.data),
                  "--repo", "app", "--since", "301"]), 0)
        self.assertEqual(
            len(feedback_mod.load_feedback(self.repo)), 2)


if __name__ == "__main__":
    unittest.main()
