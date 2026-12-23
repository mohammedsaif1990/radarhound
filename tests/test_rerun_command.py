"""An incomplete review names the command that runs it again (#327).

The command is built from the values the review ran with, so it is right
for a review started from Python too. Fake engines and temp repos only.
"""

import io
import json
import shlex
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import cli
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout.strip()


def _cli(argv, info):
    """Run ``cli.main`` with a stub review; return its flags and stderr."""
    err = io.StringIO()
    with mock.patch.object(review_mod, "run_review",
                           return_value=info) as run, \
            redirect_stdout(io.StringIO()), redirect_stderr(err):
        cli.main(argv)
    return run.call_args.kwargs, err.getvalue()


class RerunCommandTest(unittest.TestCase):
    def test_only_the_given_flags_are_named(self):
        self.assertEqual(review_mod._rerun_command(), "rh review")
        self.assertEqual(
            review_mod._rerun_command(
                pr=12, base=None, full=True, again=False, no_fetch=True),
            "rh review --pr 12 --full --no-fetch")

    def test_the_default_memory_folder_is_not_named(self):
        flags, _ = _cli(["review"], {"status": "reviewed"})
        self.assertTrue(flags["memory_dir"])
        self.assertEqual(
            review_mod._rerun_command(memory_dir=flags["memory_dir"]),
            "rh review")
        self.assertEqual(review_mod._rerun_command(memory_dir="notes"),
                         "rh --memory-dir notes review")

    def test_a_blank_or_dashed_value_is_joined_to_its_flag(self):
        for title, word in (("", '--title=""'), ("-x", "--title=-x"),
                            ("- a b", '--title="- a b"'),
                            ("a -b", '--title "a -b"')):
            command = review_mod._rerun_command(title=title)
            self.assertEqual(command, "rh review " + word)
            flags, _ = _cli(shlex.split(command)[1:],
                            {"status": "reviewed"})
            self.assertEqual(flags["title"], title)

    def test_a_value_is_quoted_for_every_shell(self):
        for value, word in (("feat/x", "feat/x"), ("HEAD~1", '"HEAD~1"'),
                            ("two  words", '"two words"'), ("", '""'),
                            ("cost $5", "'cost $5'"),
                            ("C:\\my notes\\", "'C:\\my notes\\'")):
            self.assertEqual(review_mod._quote_arg(value), word)


class RerunLineTest(unittest.TestCase):
    RECORD = {"status": "incomplete", "command": "rh review --pr 12"}

    def test_the_line_is_for_an_incomplete_review_with_a_command(self):
        self.assertEqual(output_mod.rerun_line(self.RECORD),
                         "> Run it again with: `rh review --pr 12`")
        self.assertIsNone(
            output_mod.rerun_line(dict(self.RECORD, status="reviewed")))
        self.assertIsNone(output_mod.rerun_line({"status": "incomplete"}))

    def test_a_backtick_in_the_command_keeps_the_code_span(self):
        self.assertEqual(
            output_mod.rerun_line(dict(self.RECORD, command="rh 'a`b'")),
            "> Run it again with: ``rh 'a`b'``")

    def test_the_command_line_prints_it(self):
        _, err = _cli(["review"], dict(
            self.RECORD, verify_failures=[{"batch": 1}]))
        self.assertIn("> INCOMPLETE REVIEW: ", err)
        self.assertIn("\n> Run it again with: `rh review --pr 12`\n", err)


class ReportCommandTest(unittest.TestCase):
    def _repo(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-rerun-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        base = repo / ".radarhound"
        base.mkdir()
        (base / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n',
            encoding="utf-8")
        (base / "canary.json").write_text(json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [], "seconds": 0.1,
            "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        (repo / ".gitignore").write_text(".radarhound/\n", encoding="utf-8")
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-m", "base")
        _git(repo, "checkout", "-b", "feat")
        (repo / "code.py").write_text("print('hi')\n", encoding="utf-8")
        _git(repo, "add", "code.py")
        _git(repo, "commit", "-m", "change")
        return repo

    def _review(self, repo, answer="", **flags):
        """Review with one canned answer; "" makes every call fail."""
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=repo, engines={"fake": FakeEngine({"*": answer})},
                **flags)
        return info, Path(info["md"]).read_text(encoding="utf-8")

    def test_the_printed_command_gives_the_same_flags(self):
        flags = {"base": "main", "head": "feat", "branch": "my key",
                 "full": True, "again": True, "scope_choice": "mr",
                 "hunt_mode": "sweep", "report_mode": "scout",
                 "pre_existing": "off", "no_fetch": True, "force": True,
                 "title": "Fix it", "memory_dir": "notes dir"}
        repo = self._repo()
        info, text = self._review(repo, **flags)
        self.assertEqual(info["status"], "incomplete")
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("> INCOMPLETE REVIEW: "))
        self.assertEqual(lines[1], ">")
        self.assertEqual(lines[2],
                         "> Run it again with: `%s`" % info["command"])
        self.assertTrue(lines[3].startswith("# Radarhound review "))
        words = shlex.split(info["command"])
        self.assertEqual(words[0], "rh")
        again, _ = _cli(words[1:], {"status": "reviewed"})
        self.assertEqual({key: again[key] for key in flags}, flags)
        self.assertEqual(
            sorted(key for key, value in again.items() if value),
            sorted(flags))

    def test_a_complete_review_has_no_such_line(self):
        info, text = self._review(
            self._repo(), answer='{"done": true, "files_read": 1}')
        self.assertEqual(info["status"], "reviewed")
        self.assertNotIn("Run it again with", text)

    def test_a_resumed_review_names_the_resume(self):
        repo = self._repo()
        head = _git(repo, "rev-parse", "HEAD")
        base = _git(repo, "rev-parse", "main")
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        reviews = repo / ".radarhound" / "reviews"
        reviews.mkdir()
        source = {
            "id": "20260102-000000-%s" % head[:7], "status": "incomplete",
            "hunt_mode": "questions", "head_sha": head, "base_sha": base,
            "range": "%s..%s" % (base, head), "range_from": base,
            "scope_choice": "auto", "incremental": False, "files": [],
            "decision": {"depth": "deep", "reason": "test"},
            "chunks": [{"files": ["code.py"], "diff_lines": 1}],
            "command": "rh review", "findings": [],
            "questions": [{
                "q": "claim", "file": "code.py", "line": 1, "risk": 3,
                "lens": "", "look_at": [], "rule": "", "chunk": 1,
                "order": 0, "kept": True, "rank": 1, "dropped_reason": None,
                "probe_status": "failed", "probe_findings": 0,
                "no_defect_why": None, "source": "ask", "guard": None}]}
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        info, text = self._review(repo, resume=True)
        self.assertEqual(info["status"], "incomplete")
        self.assertEqual(info["command"], "rh review --resume")
        self.assertIn("\n> Run it again with: `rh review --resume`\n", text)


if __name__ == "__main__":
    unittest.main()
