"""B20: report modes — ``hound`` (everything real) and ``scout`` (material only)."""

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

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.chunking import Chunk
from radarhound.router import Decision
from radarhound.scope import ChangedFile, Scope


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b20-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feat")
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "head change")
    return repo


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


def _scope(n_files=2):
    files = [
        ChangedFile(path="f%d.py" % i, added=5, deleted=0, status="M")
        for i in range(n_files)
    ]
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=files,
    )


def _decision():
    return Decision(review=True, depth="deep", reason="review: x; depth deep")


def _finding(title, severity="Minor", kind="code", verdict="CONFIRMED",
             stakes="money", **extra):
    finding = {
        "title": title,
        "severity": severity,
        "kind": kind,
        "verdict": verdict,
        "stakes": stakes,
        "file": "a.py",
        "line_start": 1,
        "line_end": 2,
        "body": "body",
        "trigger": "trigger",
        "evidence": [],
    }
    finding.update(extra)
    return finding


def _payload(findings=(), report_mode="hound", mode_hidden=()):
    scope = _scope()
    chunks = [Chunk(files=["f0.py"], diff_lines=12),
              Chunk(files=["f1.py"], diff_lines=1)]
    return output_mod.build_payload(
        "r1", scope, _decision(), chunks, list(findings), [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 2.5,
        report_mode=report_mode, mode_hidden=list(mode_hidden),
    ), chunks, scope


class ModeFilterHoundTest(unittest.TestCase):
    def test_hound_shows_everything_hides_nothing(self):
        findings = [
            _finding("critical code", severity="Critical"),
            _finding("major test", severity="Major", kind="test"),
            _finding("minor doc", kind="doc"),
            _finding("unsure minor", verdict="UNSURE"),
            _finding("no stakes", stakes="none"),
        ]
        shown, hidden = review_mod.mode_filter(findings, "hound")
        self.assertEqual(shown, findings)
        self.assertEqual(hidden, [])


class ModeFilterScoutTest(unittest.TestCase):
    def test_major_test_finding_shown(self):
        shown, hidden = review_mod.mode_filter(
            [_finding("major test", severity="Major", kind="test")], "scout")
        self.assertEqual(len(shown), 1)
        self.assertEqual(hidden, [])

    def test_minor_code_confirmed_money_shown(self):
        shown, hidden = review_mod.mode_filter(
            [_finding("minor money", stakes="money")], "scout")
        self.assertEqual(len(shown), 1)
        self.assertEqual(hidden, [])

    def test_minor_code_confirmed_users_shown(self):
        finding = _finding("minor users", stakes="users")
        shown, hidden = review_mod.mode_filter([finding], "scout")
        self.assertEqual(shown, [finding])
        self.assertEqual(hidden, [])

    def test_minor_code_confirmed_unknown_stakes_shown(self):
        finding = _finding("unknown stakes", stakes=None)
        shown, hidden = review_mod.mode_filter([finding], "scout")
        self.assertEqual(shown, [finding])
        self.assertEqual(hidden, [])

    def test_minor_code_confirmed_no_stakes_hidden(self):
        finding = _finding("no stakes", stakes="none")
        shown, hidden = review_mod.mode_filter([finding], "scout")
        self.assertEqual(shown, [])
        self.assertEqual(hidden, [finding])

    def test_unsure_minor_hidden(self):
        finding = _finding("unsure", verdict="UNSURE", stakes="money")
        shown, hidden = review_mod.mode_filter([finding], "scout")
        self.assertEqual(shown, [])
        self.assertEqual(hidden, [finding])

    def test_minor_doc_hidden(self):
        finding = _finding("doc note", kind="doc", stakes="money")
        shown, hidden = review_mod.mode_filter([finding], "scout")
        self.assertEqual(shown, [])
        self.assertEqual(hidden, [finding])

    def test_hidden_head_hides_its_member(self):
        head = _finding("head doc", kind="doc", stakes="money",
                        group=1, group_head=True)
        member = _finding("member money", stakes="money",
                          group=1, group_head=False)
        shown, hidden = review_mod.mode_filter([head, member], "scout")
        self.assertEqual(shown, [])
        self.assertEqual(hidden, [head, member])

    def test_shown_head_shows_its_member(self):
        head = _finding("head major", severity="Major",
                        group=2, group_head=True)
        member = _finding("member doc", kind="doc",
                          group=2, group_head=False)
        shown, hidden = review_mod.mode_filter([head, member], "scout")
        self.assertEqual(shown, [head, member])
        self.assertEqual(hidden, [])


class ConfigReportModeTest(unittest.TestCase):
    def test_defaults_to_hound(self):
        self.assertEqual(config_mod.default_config().report_mode, "hound")

    def test_scout_parses(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b20-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, 'report_mode = "scout"\n')
        self.assertEqual(config_mod.load(repo).report_mode, "scout")

    def test_loud_is_refused(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b20-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, 'report_mode = "loud"\n')
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                config_mod.load(repo)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("report_mode", err.getvalue())


class CliModeFlagTest(unittest.TestCase):
    def test_review_help_lists_mode(self):
        from radarhound.cli import build_parser

        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["review", "--help"])
        self.assertIn("--mode", out.getvalue())

    def test_follow_help_lists_mode(self):
        from radarhound.cli import build_parser

        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["follow", "--help"])
        self.assertIn("--mode", out.getvalue())


class MarkdownModeTest(unittest.TestCase):
    def test_scout_mode_line_counts_hidden(self):
        hidden = [
            _finding("doc note", kind="doc", stakes="money"),
            _finding("no stakes", stakes="none"),
            _finding("unsure", verdict="UNSURE", stakes="money"),
        ]
        payload, chunks, scope = _payload(
            findings=[_finding("major", severity="Major")],
            report_mode="scout", mode_hidden=hidden)
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Mode: scout (3 hidden: 1 test/doc, "
            "1 minor without stakes, 1 unsure)",
            text.splitlines(),
        )

    def test_hound_mode_line(self):
        payload, chunks, scope = _payload(report_mode="hound")
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Mode: hound", text.splitlines())

    def test_hound_unsure_heading_ends_with_unsure(self):
        finding = _finding("wobbly", verdict="UNSURE", stakes="money")
        finding["unsure"] = True
        payload, chunks, scope = _payload(
            findings=[finding], report_mode="hound")
        text = output_mod.render_markdown(payload, chunks, scope)
        headings = [line for line in text.splitlines()
                    if line.startswith("### ")]
        self.assertTrue(headings)
        self.assertTrue(
            any(heading.endswith("(unsure)") for heading in headings),
            headings,
        )


class RunReviewScoutTest(unittest.TestCase):
    def _scout_repo(self):
        from radarhound.cli import main as cli_main
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine

        repo = _make_repo()
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertEqual(cli_main(["init"]), 0)
        _write_config(
            repo,
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\ngroup_findings = false\n',
        )
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        from radarhound import engines as engines_mod

        engines_mod.register(
            "fake", FakeEngine(responses={"*": "plain prose, no json"}))
        self.addCleanup(engines_mod.unregister, "fake")
        return repo

    def test_scout_run_shows_major_hides_stakes_none_minor(self):
        from radarhound.review import run_review

        self._scout_repo()
        minor = _finding("nit", severity="Minor", kind="code",
                         verdict="CONFIRMED", stakes="none")
        major = _finding("big", severity="Major", kind="code",
                         verdict="CONFIRMED", stakes="money")
        with mock.patch("radarhound.passes.verify.run_verify",
                        return_value=([minor, major], [], [])):
            with redirect_stdout(io.StringIO()):
                with redirect_stderr(io.StringIO()):
                    info = run_review(report_mode="scout")
        self.assertEqual([item["title"] for item in info["findings"]],
                         ["big"])
        self.assertEqual([item["title"] for item in info["mode_hidden"]],
                         ["nit"])
        self.assertEqual(info["report_mode"], "scout")


class FollowReportModeTest(unittest.TestCase):
    def test_follow_passes_report_mode_to_review_fn(self):
        from radarhound.follow import run_follow

        src = _make_repo()
        self.addCleanup(shutil.rmtree, str(src), True)
        parent = Path(
            tempfile.mkdtemp(prefix="rh-test-b20-follow-")).resolve()
        self.addCleanup(shutil.rmtree, str(parent), True)
        follower = parent / "follower"
        proc = subprocess.run(
            ["git", "clone", str(src), str(follower)],
            capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError("git clone failed: %s" % proc.stderr)
        _git(follower, "config", "user.name", "RH Test")
        _git(follower, "config", "user.email", "rh-test@example.com")
        _git(follower, "checkout", "main")
        seen = {}

        def _stub(repo=None, base=None, head=None, branch=None,
                  report_mode=None, wait_lock=False):
            seen["report_mode"] = report_mode
            return {"status": "reviewed", "findings": [], "md": "-"}

        code = run_follow(
            repo=follower, source=str(src), branch="feat",
            once=True, review_fn=_stub, report_mode="scout",
            out=io.StringIO())
        self.assertEqual(code, 0)
        self.assertEqual(seen.get("report_mode"), "scout")


if __name__ == "__main__":
    unittest.main()
