"""rh init: files created, .gitignore lines added once, re-run keeps edits."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from radarhound.cli import main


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-init-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


class InitTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_init_creates_everything(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        base = self.repo / ".radarhound"
        self.assertTrue((base / "config.toml").is_file())
        self.assertIn('target_branch = "main"', (base / "config.toml").read_text())
        self.assertTrue((base / "memory").is_dir())
        self.assertTrue((base / "memory" / "lessons.jsonl").is_file())
        self.assertEqual((base / "memory" / "lessons.jsonl").read_text(), "")
        self.assertTrue((base / "findings.jsonl").is_file())
        self.assertEqual(json.loads((base / "state.json").read_text()), {})
        self.assertTrue((base / "reviews").is_dir())
        lines = (self.repo / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".radarhound/reviews/", lines)
        self.assertIn(".radarhound/calls.jsonl", lines)

    def test_init_idempotent_and_keeps_edits(self):
        self.assertEqual(main(["init"]), 0)
        config = self.repo / ".radarhound" / "config.toml"
        text = config.read_text(encoding="utf-8")
        config.write_text(
            text.replace('target_branch = "main"', 'target_branch = "develop"'),
            encoding="utf-8",
        )
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertIn("untouched", out.getvalue())
        self.assertIn(
            'target_branch = "develop"', config.read_text(encoding="utf-8")
        )
        lines = (self.repo / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines.count(".radarhound/reviews/"), 1)
        self.assertEqual(lines.count(".radarhound/calls.jsonl"), 1)

    def test_a_gitignore_in_another_encoding_keeps_its_bytes(self):
        gitignore = self.repo / ".gitignore"
        gitignore.write_bytes(b"caf\xe9/")
        self.assertEqual(main(["init"]), 0)
        self.assertEqual(
            gitignore.read_bytes().splitlines(),
            [b"caf\xe9/", b".radarhound/reviews/", b".radarhound/calls.jsonl"])

    def test_only_the_exclude_line_of_setup_replaces_the_gitignore_lines(self):
        # The ignore file of the user is no reason: teammates lack it.
        own = self.repo / "own-ignore"
        own.write_text(".radarhound/\n", encoding="utf-8")
        subprocess.run(["git", "config", "core.excludesFile", str(own)],
                       cwd=str(self.repo), check=True)
        self.assertEqual(main(["init"]), 0)
        gitignore = self.repo / ".gitignore"
        self.assertEqual(gitignore.read_text(encoding="utf-8"),
                         ".radarhound/reviews/\n.radarhound/calls.jsonl\n")
        gitignore.unlink()
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(".radarhound/\n", encoding="utf-8")
        self.assertEqual(main(["init", "--no-engine", "--refresh"]), 0)
        self.assertFalse(gitignore.exists())

    def test_init_config_has_no_engine_overrides(self):
        from radarhound import config as config_mod
        from radarhound.engines.template import SHIPPED_ENGINES
        self.assertEqual(main(["init"]), 0)
        cfg = config_mod.load(self.repo)
        self.assertEqual(cfg.engines, SHIPPED_ENGINES)
        text = (self.repo / ".radarhound" / "config.toml").read_text(
            encoding="utf-8")
        for line in text.splitlines():
            if line.strip().startswith("[engines."):
                self.fail("uncommented engine table found: %r" % line)

    def test_override_warned_when_the_engine_is_built_not_on_dry_run(self):
        from contextlib import redirect_stderr
        self.assertEqual(main(["init"]), 0)
        conf = self.repo / ".radarhound" / "config.toml"
        text = conf.read_text(encoding="utf-8")
        conf.write_text(
            text + '\n[engines.muse]\ncmd_tools = ["muse", "exec", "{prompt}"]\n',
            encoding="utf-8",
        )
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out):
            with redirect_stderr(err):
                code = main(["review", "--dry-run"])
        self.assertEqual(code, 0)
        # #49: muse is overridden but no step of this run uses it.
        self.assertNotIn("engines.muse.cmd_tools", err.getvalue())
        # Building the engine, as a step that calls it does, warns once.
        from radarhound import config as config_mod
        from radarhound import engines as engines_mod
        config_mod._WARNED_OVERRIDES.clear()
        self.addCleanup(config_mod._WARNED_OVERRIDES.clear)
        cfg = config_mod.load(self.repo)
        err = io.StringIO()
        with redirect_stderr(err):
            engines_mod.get_engine("muse", cfg)
            engines_mod.get_engine("muse", cfg)
        self.assertEqual(
            err.getvalue().count("engines.muse.cmd_tools overrides"), 1)


if __name__ == "__main__":
    unittest.main()
