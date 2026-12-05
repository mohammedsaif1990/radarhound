"""Config: defaults, TOML overrides, wrong types (exit 2), unknown keys."""

import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import config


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-config-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_defaults_without_file(self):
        cfg = config.load(self.repo)
        self.assertEqual(cfg.target_branch, "main")
        self.assertEqual(cfg.router, "docs")
        self.assertEqual(cfg.high_risk, [])
        self.assertEqual(cfg.code_lines_deep, 300)
        self.assertIn("**/*.md", cfg.docs_globs)
        self.assertIn("**/*Test.*", cfg.test_globs)
        self.assertFalse(cfg.review_agent_docs)
        self.assertEqual(cfg.chunk_diff_lines, 1200)
        self.assertEqual(cfg.parallel, 3)
        self.assertEqual(cfg.max_calls_per_review, 40)
        self.assertEqual(cfg.max_minutes, 30)

    def test_override_from_toml(self):
        _write_config(
            self.repo,
            'router = "a"\ncode_lines_deep = 10\nhigh_risk = ["**/sync/**"]\n',
        )
        cfg = config.load(self.repo)
        self.assertEqual(cfg.router, "a")
        self.assertEqual(cfg.code_lines_deep, 10)
        self.assertEqual(cfg.high_risk, ["**/sync/**"])
        # Untouched defaults survive the merge.
        self.assertEqual(cfg.target_branch, "main")
        self.assertEqual(cfg.chunk_diff_lines, 1200)

    def test_missing_target_branch_warns_once_and_lists_available_branches(self):
        _git(self.repo, "branch", "release/current")
        _git(self.repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        _git(self.repo, "tag", "retired-base")
        _write_config(self.repo, 'target_branch = "retired-base"\n')

        err = io.StringIO()
        with redirect_stderr(err):
            cfg = config.load(self.repo)
            config.describe(self.repo)

        self.assertEqual(cfg.target_branch, "retired-base")
        warning = err.getvalue()
        self.assertEqual(warning.count("warning:"), 1)
        for expected in ("target_branch", "retired-base", "main",
                         "release/current", "origin/trunk"):
            self.assertIn(expected, warning)

    def test_local_and_remote_target_branches_do_not_warn(self):
        _git(self.repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        for branch in ("main", "origin/trunk", "refs/remotes/origin/trunk"):
            with self.subTest(branch=branch):
                _write_config(self.repo, 'target_branch = "%s"\n' % branch)
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(config.load(self.repo).target_branch, branch)
                self.assertEqual(err.getvalue(), "")

    def test_wrong_type_exits_2_naming_key(self):
        _write_config(self.repo, 'code_lines_deep = "lots"\n')
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                config.load(self.repo)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("code_lines_deep", err.getvalue())

    def test_wrong_bool_type_exits_2(self):
        _write_config(self.repo, 'review_agent_docs = "yes"\n')
        with self.assertRaises(SystemExit) as raised:
            config.load(self.repo)
        self.assertEqual(raised.exception.code, 2)

    def test_unknown_key_warns_and_is_ignored(self):
        _write_config(self.repo, 'router = "docs"\nno_such_key = 1\n')
        err = io.StringIO()
        with redirect_stderr(err):
            cfg = config.load(self.repo)
        self.assertEqual(cfg.router, "docs")
        self.assertIn("warning", err.getvalue())
        self.assertIn("no_such_key", err.getvalue())


if __name__ == "__main__":
    unittest.main()
