"""rh setup, the banner, and rh with no command."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import banner
from radarhound import cli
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

    def test_chooser_takes_a_number_and_defaults_to_the_first_found(self):
        out = setup_mod._Out(_Stream(), False, False)
        answers = iter(["9", "x", "2"])
        self.assertEqual(setup_mod.choose_agent(out, ["claude-code"], lambda _p: next(answers)),
                         "codex")
        self.assertEqual(setup_mod.choose_agent(out, ["opencode"], lambda _p: ""), "opencode")
        self.assertEqual(setup_mod.choose_agent(out, [], lambda _p: ""), "none")

    def test_terminal_chooser_uses_arrows_and_enter_or_defaults_on_eof(self):
        for final_key, selected in (("enter", "codex"), ("eof", "claude-code")):
            with self.subTest(final_key=final_key):
                stream = _Stream()
                stream.isatty = lambda: True
                stdin = _Stream("1\n")
                stdin.isatty = lambda: True
                out = setup_mod._Out(stream, False, False)
                keys = iter(["down", "", "down", "up", final_key])
                with (
                    mock.patch.object(sys, "stdin", stdin),
                    mock.patch.dict(os.environ, {"TERM": "xterm"}),
                    contextlib.redirect_stdout(stream),
                    mock.patch.object(
                        setup_mod, "_terminal_keys",
                        return_value=contextlib.nullcontext(lambda: next(keys)),
                    ),
                ):
                    self.assertEqual(setup_mod.choose_agent(out, ["claude-code"]), selected)
                self.assertIn("Up/Down", stream.getvalue())
                self.assertIn("> Codex", stream.getvalue())
                self.assertNotIn("Choose 1-4", stream.getvalue())

    def test_posix_escape_does_not_swallow_enter(self):
        for keys in ([b"\x1b", b"\r"], [b"\x1b", b"[", b"\n"]):
            with self.subTest(keys=keys):
                with mock.patch.object(os, "read", side_effect=keys), \
                        mock.patch("select.select", return_value=([0], [], [])):
                    self.assertEqual(setup_mod._posix_key(0, lambda: b"\x04"), "enter")

    def test_posix_key_distinguishes_configured_and_disabled_eof(self):
        with mock.patch.object(os, "read", side_effect=[b"\x07", b"\x04", b""]):
            self.assertEqual(setup_mod._posix_key(0, lambda: b"\x07"), "eof")
            self.assertEqual(setup_mod._posix_key(0, lambda: None), "")
            self.assertEqual(setup_mod._posix_key(0, lambda: None), "eof")

    def test_terminal_chooser_falls_back_when_key_input_is_unavailable(self):
        stream = _Stream()
        stream.isatty = lambda: True
        stdin = _Stream("3\n")
        stdin.isatty = lambda: True
        out = setup_mod._Out(stream, False, False)
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch.dict(os.environ, {"TERM": "xterm"}),
            contextlib.redirect_stdout(stream),
            mock.patch.object(
                setup_mod, "_terminal_keys", side_effect=OSError,
            ),
        ):
            self.assertEqual(setup_mod.choose_agent(out, ["claude-code"]), "opencode")
        self.assertIn("3. OpenCode", stream.getvalue())

    def test_windows_console_keys(self):
        keys = iter(["\x00", "H", "\xe0", "P", "\xe0", "K", "\r"])
        self.assertEqual([setup_mod._windows_key(keys.__next__) for _ in range(4)],
                         ["up", "down", "", "enter"])

    def test_windows_ctrl_z_is_eof(self):
        keys = iter(["\x1a"])
        self.assertEqual(setup_mod._windows_key(keys.__next__), "eof")

    def _choose_with_keys(self, read_key, found=("claude-code",), columns=80):
        stream = _Stream()
        stream.isatty = lambda: True
        stdin = _Stream()
        stdin.isatty = lambda: True
        out = setup_mod._Out(stream, False, False)
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch.dict(os.environ, {"TERM": "xterm"}),
            mock.patch.object(shutil, "get_terminal_size",
                              return_value=os.terminal_size((columns, 24))),
            mock.patch.object(
                setup_mod, "_terminal_keys",
                return_value=contextlib.nullcontext(read_key),
            ),
        ):
            selected = setup_mod.choose_agent(out, list(found))
        text = stream.getvalue()
        self.assertNotIn("Choose 1-4", text)
        hint = "  Use Up/Down to choose and Enter to select.\n"
        # What follows the hint is the list and its redraws.
        return selected, text[text.index(hint) + len(hint):]

    def test_terminal_chooser_shows_every_agent_and_moves_the_marker(self):
        keys = iter(["down", "down", "enter"])
        selected, body = self._choose_with_keys(lambda: next(keys))
        self.assertEqual(selected, "opencode")
        frames = body.split("\x1b[4A")
        self.assertEqual(len(frames), 3)
        expected_states = ["(found)", "(not found)", "(not found)", "(terminal only)"]
        labels = ["Claude Code", "Codex", "OpenCode (Muse)", "None"]
        for marked, frame in enumerate(frames):
            rows = [row for row in frame.split("\n") if row]
            self.assertEqual(len(rows), 4, frame)
            for number, row in enumerate(rows):
                row = row.replace("\r\x1b[2K", "")
                self.assertIn(labels[number], row)
                self.assertTrue(row.endswith(expected_states[number]), row)
                self.assertEqual(row.startswith("  > "), number == marked, row)
        self.assertTrue(body.endswith("(terminal only)\n"))

    def test_terminal_chooser_redraws_exactly_its_rows_in_place(self):
        keys = iter(["down", "up", "", "eof"])
        selected, body = self._choose_with_keys(lambda: next(keys), found=[])
        self.assertEqual(selected, "none")
        # The first draw starts where the cursor is; each redraw moves up the
        # four rows it drew and rewrites them, so nothing is left behind.
        self.assertTrue(body.startswith("\r\x1b[2K    Claude Code"), body)
        self.assertEqual(body.count("\x1b[4A"), 3)
        self.assertNotRegex(body, r"\x1b\[(?!4A|2K)")
        self.assertEqual(body.count("\x1b[2K"), 16)
        self.assertEqual(body.count("\n"), 16)
        self.assertTrue(body.endswith("\n"))

    def test_terminal_chooser_draws_a_fresh_list_after_a_resume(self):
        reader = setup_mod._KeyReader(None)
        keys = iter(["down", "enter"])

        def read():
            reader.resumed = True
            return next(keys)

        reader._read = read
        selected, body = self._choose_with_keys(reader)
        self.assertEqual(selected, "codex")
        self.assertNotIn("\x1b[4A", body)
        self.assertEqual(body.count("\n"), 8)
        self.assertIn("  > Codex", body)

    def test_terminal_chooser_rows_never_wrap(self):
        keys = iter(["enter"])
        _selected, body = self._choose_with_keys(lambda: next(keys), columns=20)
        rows = [row.replace("\r\x1b[2K", "") for row in body.split("\n") if row]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(len(row) <= 19 for row in rows), rows)

    def test_terminal_chooser_ctrl_z_on_windows_picks_the_default(self):
        keys = iter(["\xe0", "P", "\xe0", "P", "\x1a"])
        reader = setup_mod._KeyReader(lambda: setup_mod._windows_key(keys.__next__))
        selected, body = self._choose_with_keys(reader, found=["codex"])
        self.assertEqual(selected, "codex")
        # The marker reached None before Ctrl+Z took the default instead.
        self.assertTrue(body.endswith("  > None               (terminal only)\n"), body)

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


if __name__ == "__main__":
    unittest.main()
