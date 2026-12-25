"""rh setup, the banner, and rh with no command."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import banner
from radarhound import cli
from radarhound import gitutil
from radarhound import setup as setup_mod


def _repo():
    root = Path(tempfile.mkdtemp(prefix="rh-test-setup-")).resolve()
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(root)], check=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                    "user.email=t@example.com", "commit", "-q", "-m", "init"],
                   check=True)
    return root


class _Stream(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return False


class BannerTest(unittest.TestCase):
    def test_plain_banner_has_no_escapes_and_names_the_version(self):
        text = banner.render(colour=False, block=False)
        self.assertNotIn("\033[", text)
        self.assertNotIn("█", text)
        self.assertIn("v%s" % banner.__version__, text)
        self.assertEqual(len([l for l in text.splitlines() if "#" in l]), 5)

    def test_colour_banner_paints_every_letter(self):
        text = banner.render(colour=True, block=True)
        self.assertIn("█", text)
        self.assertEqual(text.count("\033[1;38;5;"), 5 * len(banner.WORD))

    def test_wide_banner_fits_its_stated_width(self):
        text = banner.render(colour=False, block=True, wide=True)
        width = max(len(line) for line in text.splitlines()[:5])
        self.assertLessEqual(width, banner.WIDE_COLUMNS)
        self.assertGreater(width, 100)

    def test_no_colour_off_a_terminal_or_with_no_color(self):
        self.assertFalse(banner.use_colour(_Stream()))
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            tty = _Stream()
            tty.isatty = lambda: True
            self.assertFalse(banner.use_colour(tty))

    def test_falls_back_to_ascii_when_the_stream_cannot_encode(self):
        class Narrow(_Stream):
            encoding = "cp1252"

        stream = Narrow()
        banner.show(stream)
        self.assertNotIn("█", stream.getvalue())
        self.assertIn("#####", stream.getvalue())


class NoCommandTest(unittest.TestCase):
    def test_rh_alone_shows_the_banner_and_points_to_setup(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([])
        self.assertEqual(code, 0)
        self.assertIn("rh setup", out.getvalue())


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.root = _repo()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.cwd = os.getcwd()
        os.chdir(str(self.root))
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, claude=True, **kwargs):
        real_which = shutil.which

        def which(name, *args, **kw):
            if name == "claude":
                return "/usr/bin/claude" if claude else None
            return real_which(name, *args, **kw)

        stream = _Stream()
        with contextlib.redirect_stdout(io.StringIO()),                 mock.patch("radarhound.setup.shutil.which", side_effect=which):
            code = setup_mod.run(stream=stream, cwd=str(self.root), **kwargs)
        return code, stream.getvalue()

    def test_the_default_branch_is_found_beside_a_tag_of_its_name(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root)] + list(args),
                           check=True)

        git("tag", "trunk")
        self.assertEqual(setup_mod.default_branch(self.root), "trunk")
        git("update-ref", "refs/remotes/origin/dev", "HEAD")
        git("symbolic-ref", "refs/remotes/origin/HEAD",
            "refs/remotes/origin/dev")
        git("tag", "origin/dev")
        self.assertEqual(setup_mod.default_branch(self.root), "dev")

    def test_without_claude_code_it_says_not_ready(self):
        code, out = self._run(claude=False, agent="claude-code", yes=True, canary=False)
        self.assertEqual(code, 1)
        self.assertIn("is not on PATH", out)
        self.assertIn("Not ready yet", out)
        self.assertNotIn("Ready. Next", out)

    def test_claude_code_setup_without_model_calls(self):
        code, out = self._run(agent="claude-code", yes=True, canary=False)
        self.assertEqual(code, 0, out)
        self.assertTrue((self.root / ".radarhound" / "config.toml").is_file())
        self.assertIn('target_branch = "trunk"',
                      (self.root / ".radarhound" / "config.toml").read_text(encoding="utf-8"))
        skill = self.root / ".claude" / "skills" / "radarhound" / "SKILL.md"
        self.assertTrue(skill.is_file())
        text = skill.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: radarhound\n"))
        self.assertNotIn("{rh}", text)
        self.assertNotIn("{max_minutes}", text)
        self.assertTrue((self.root / ".claude" / "commands" / "rh-review.md").is_file())
        exclude = (self.root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn(".radarhound/", exclude)
        self.assertIn(".claude/commands/rh-*.md", exclude)
        self.assertIn("Engine check skipped", out)
        self.assertIn("rh-review", out)

    def test_a_tracked_gitignore_stays_as_it_is(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root)] + list(args),
                                  check=True, capture_output=True).stdout

        (self.root / ".gitignore").write_bytes(b"build/\n")
        git("add", ".gitignore")
        passed = {"find": True, "write_blocked": True, "shell_blocked": True}
        # No canary.json is written, so the profile step skips its model call.
        with mock.patch("radarhound.canary.run_canary",
                        lambda root, names, cfg=None: dict.fromkeys(names, passed)):
            for canary in (False, True):
                code, out = self._run(agent="none", yes=True, canary=canary)
                self.assertEqual(code, 0, out)
        self.assertIn("Project profile: skipped", out)
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"build/\n")
        self.assertEqual(git("ls-files", "--others", "--exclude-standard"), b"")

    def test_gitignore_is_used_when_the_exclude_file_cannot_be(self):
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_bytes(b"caf\xe9/\n")  # not UTF-8
        code, out = self._run(agent="none", yes=True, canary=False)
        self.assertEqual(code, 0, out)
        self.assertIn("Cannot use .git/info/exclude", out)
        self.assertNotIn("already kept out", out)
        self.assertEqual(exclude.read_bytes(), b"caf\xe9/\n")
        self.assertIn(".radarhound/reviews/", (self.root / ".gitignore")
                      .read_text(encoding="utf-8").splitlines())

    def test_a_linked_exclude_file_stays_a_link(self):
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.unlink(missing_ok=True)
        shared = self.root / "shared.txt"
        shared.write_bytes(b"notes/\n")
        try:
            exclude.symlink_to(shared)
        except OSError:
            self.skipTest("no right to make a link here")
        self.assertEqual(setup_mod.exclude_paths(self.root, ["x/"]), ["x/"])
        self.assertTrue(exclude.is_symlink())
        self.assertEqual(shared.read_text(encoding="utf-8"), "notes/\nx/\n")

    def test_a_failed_write_keeps_the_exclude_file(self):
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_bytes(b"notes/\n.radarhound/\n")
        real = Path.write_text

        def full_disk(path, text, **options):
            if path.name.startswith("exclude"):
                path.write_bytes(b"")
                raise OSError(28, "No space left on device")
            return real(path, text, **options)

        with mock.patch.object(Path, "write_text", full_disk):
            code, out = self._run(agent="claude-code", yes=True, canary=False)
        self.assertEqual(code, 0, out)
        self.assertEqual(exclude.read_bytes(), b"notes/\n.radarhound/\n")
        self.assertEqual(list(exclude.parent.glob("exclude?*")), [])
        self.assertIn("Cannot write .git/info/exclude\n", out)
        self.assertIn(".claude/commands/rh-*.md may show up in git status",
                      out)
        self.assertFalse((self.root / ".gitignore").exists())

    def test_an_exclude_file_that_cannot_be_written_gives_none(self):
        failures = {
            "git": mock.patch.object(
                gitutil, "run", side_effect=gitutil.GitError("no git")),
            "folder": mock.patch.object(
                Path, "mkdir", side_effect=PermissionError("locked")),
            "file": mock.patch.object(
                Path, "write_text", side_effect=OSError("disk full")),
        }
        for name, failure in failures.items():
            with self.subTest(name), failure:
                self.assertIsNone(
                    setup_mod.exclude_paths(self.root, ["mine/"]))
        self.assertEqual(setup_mod.exclude_paths(self.root, ["mine/"]),
                         ["mine/"])

    def test_a_config_that_cannot_be_written_is_named(self):
        # The branch name comes from the repository: it is not put into a
        # command to paste.
        with mock.patch("radarhound.setup.default_branch",
                        return_value="x;touch"), \
             mock.patch("radarhound.config.set_value",
                        side_effect=PermissionError("locked")):
            code, out = self._run(agent="claude-code", yes=True, canary=False)
        self.assertEqual(code, 0, out)
        self.assertIn(".radarhound/config.toml cannot be written", out)
        self.assertIn("correct its permissions, then run rh setup again", out)
        self.assertNotIn("x;touch", out)
        self.assertTrue((self.root / ".claude" / "skills" / "radarhound"
                         / "SKILL.md").is_file())

    def _run_with_canary(self, hunt_engines, failing):
        code, _out = self._run(agent="claude-code", yes=True, canary=False)
        self.assertEqual(code, 0)
        config = self.root / ".radarhound" / "config.toml"
        text = config.read_text(encoding="utf-8")
        lines = [line for line in text.splitlines()
                 if not line.startswith("hunt_engines")]
        lines.append("hunt_engines = %s" % json.dumps(hunt_engines))
        config.write_text("\n".join(lines) + "\n", encoding="utf-8")
        seen = []

        def _canary(root, names, cfg=None):
            seen.extend(names)
            return {name: {"find": name not in failing,
                           "write_blocked": True, "shell_blocked": True}
                    for name in names}

        from radarhound import project as project_mod

        real_init = project_mod.init

        def _init(*args, **kwargs):
            # The profile step makes a model call; the rest is local.
            if kwargs.get("refresh"):
                return None
            return real_init(*args, **kwargs)

        with mock.patch("radarhound.canary.run_canary", _canary), \
                mock.patch("radarhound.project.init", _init):
            code, out = self._run(agent="claude-code", yes=True)
        return code, out, seen

    def test_setup_checks_every_configured_engine(self):
        code, out, seen = self._run_with_canary(["claude", "codex"], {"codex"})
        self.assertEqual(seen, ["claude", "claude-opus", "codex"])
        # Another hunt engine passed, so a failing codex only warns.
        self.assertEqual(code, 0, out)
        self.assertIn("Engine check failed for codex", out)
        self.assertIn("rh canary codex", out)

    def test_setup_blocks_when_no_hunt_engine_passes(self):
        code, out, _seen = self._run_with_canary(["codex"], {"codex"})
        self.assertEqual(code, 1, out)
        self.assertIn("Not ready yet", out)
        self.assertNotIn("reviews use another engine", out)

    def test_codex_and_opencode_get_their_own_skill_folders(self):
        code, _out = self._run(agent="codex", yes=True, canary=False)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / ".agents" / "skills" / "radarhound" / "SKILL.md").is_file())
        self.assertFalse((self.root / ".claude").exists())
        code, _out = self._run(agent="opencode", yes=True, canary=False)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / ".opencode" / "skills" / "radarhound" / "SKILL.md").is_file())

    def test_codex_and_opencode_get_their_own_commands(self):
        # #13: only Claude Code had the shortcuts.
        exclude = self.root / ".git" / "info" / "exclude"
        for agent, typed, first, pattern in (
                ("codex", "$rh-review", ".agents/skills/rh-review/SKILL.md",
                 ".agents/skills/rh-*/"),
                ("opencode", "/rh-review", ".opencode/commands/rh-review.md",
                 ".opencode/commands/rh-*.md")):
            with self.subTest(agent=agent):
                code, out = self._run(agent=agent, yes=True, canary=False)
                self.assertEqual(code, 0, out)
                self.assertTrue((self.root / first).is_file())
                self.assertIn(pattern,
                              exclude.read_text(encoding="utf-8").splitlines())
                self.assertIn("Commands: 9 in", out)
                self.assertIn("or type %s." % typed, out)

    def test_setup_keeps_a_codex_command_the_user_wrote(self):
        own = self.root / ".agents" / "skills" / "rh-mode" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text("my own skill\n", encoding="utf-8")
        code, out = self._run(agent="codex", yes=True, canary=False)
        self.assertEqual(code, 0, out)
        self.assertEqual(own.read_text(encoding="utf-8"), "my own skill\n")
        self.assertIn("Commands: 8 in", out)
        self.assertIn("Left your own rh-mode untouched", out)

    def test_rerun_is_safe_and_keeps_a_skill_the_user_wrote(self):
        own = self.root / ".claude" / "skills" / "radarhound" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text("my own skill\n", encoding="utf-8")
        for _ in range(2):
            code, out = self._run(agent="claude-code", yes=True, canary=False)
            self.assertEqual(code, 0)
        self.assertEqual(own.read_text(encoding="utf-8"), "my own skill\n")
        self.assertIn("untouched", out)
        exclude = (self.root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertEqual(exclude.count(".radarhound/"), 1)

    def test_a_skill_that_is_not_utf8_stays(self):
        own = self.root / ".claude" / "skills" / "radarhound" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_bytes(b"my own \xff skill\n")
        self.assertEqual(setup_mod.write_skill(self.root, ".claude/skills"),
                         (own, False))
        self.assertEqual(own.read_bytes(), b"my own \xff skill\n")

    def test_chooser_takes_a_number_and_defaults_to_the_first_found(self):
        out = setup_mod._Out(_Stream(), False, False)
        answers = iter(["9", "x", "2"])
        self.assertEqual(setup_mod.choose_agent(out, ["claude-code"], lambda _p: next(answers)),
                         "codex")
        self.assertEqual(setup_mod.choose_agent(out, ["opencode"], lambda _p: ""), "opencode")
        self.assertEqual(setup_mod.choose_agent(out, [], lambda _p: ""), "none")

    def test_outside_a_git_repo_it_refuses(self):
        outside = Path(tempfile.mkdtemp(prefix="rh-test-nogit-")).resolve()
        self.addCleanup(shutil.rmtree, str(outside), True)
        stream = _Stream()
        with mock.patch("radarhound.project.find_root",
                        side_effect=__import__("radarhound.gitutil").gitutil.GitError("no")):
            code = setup_mod.run(stream=stream, cwd=str(outside), agent="none",
                                 yes=True, canary=False)
        self.assertEqual(code, 2)
        self.assertIn("not a git repository", stream.getvalue())


class SkillTextTest(unittest.TestCase):
    def test_skill_calls_rh_even_when_rh_is_missing(self):
        with mock.patch("radarhound.setup.shutil.which", return_value=None):
            text = setup_mod.skill_text(45)
        self.assertNotIn("radarhound.cli", text)
        self.assertIn("    rh\n", text)
        self.assertIn("`rh review`", text)

    def test_skill_says_how_to_install_rh(self):
        text = " ".join(setup_mod.skill_text(45).split())
        self.assertIn("uv tool install radarhound", text)
        self.assertIn("command -v rh", text)

    def test_skill_gives_typical_duration_and_ceiling(self):
        text = " ".join(setup_mod.skill_text(45).split())
        self.assertIn("usually takes 5 to 20 minutes", text)
        self.assertIn("it stops at 45 minutes", text)
        self.assertNotIn("can take up to", text)

    def test_changelog_names_the_skill_fix(self):
        text = (Path(__file__).resolve().parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("The skill file rh setup writes calls rh on PATH", " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
