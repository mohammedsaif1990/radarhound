"""B30: ``rh config`` (show / get / set) and installable ``/rh-*`` commands."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import cli as cli_mod
from radarhound import config as config_mod
from radarhound import slash as slash_mod


def _workdir(prefix):
    return Path(tempfile.mkdtemp(prefix=prefix)).resolve()


def _write_config(root, text):
    conf_dir = root / ".radarhound"
    conf_dir.mkdir(parents=True, exist_ok=True)
    (conf_dir / "config.toml").write_text(text, encoding="utf-8")


@contextlib.contextmanager
def _chdir(path):
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_mod.main(argv)
    return code, out.getvalue(), err.getvalue()


class ParseValueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b30-parse-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_bool_words(self):
        for word in ("true", "True", "TRUE", "on", "On", "yes", "YES"):
            self.assertTrue(config_mod.parse_value("structure_pins", word))
        for word in ("false", "False", "off", "Off", "no", "NO"):
            self.assertFalse(config_mod.parse_value("structure_pins", word))
        with self.assertRaises(ValueError):
            config_mod.parse_value("structure_pins", "maybe")

    def test_int_and_float(self):
        self.assertEqual(config_mod.parse_value("parallel", "4"), 4)
        self.assertEqual(config_mod.parse_value("minutes_per_file", "0.5"), 0.5)
        with self.assertRaises(ValueError):
            config_mod.parse_value("parallel", "4.5")
        with self.assertRaises(ValueError):
            config_mod.parse_value("minutes_per_file", "abc")

    def test_strlist_forms(self):
        self.assertEqual(
            config_mod.parse_value("high_risk", '["a", "b"]'), ["a", "b"])
        self.assertEqual(
            config_mod.parse_value("high_risk", "a,b"), ["a", "b"])
        self.assertEqual(config_mod.parse_value("high_risk", "a"), ["a"])
        with self.assertRaises(ValueError):
            config_mod.parse_value("high_risk", '["a", 1]')

    def test_choice_outside_choices(self):
        with self.assertRaises(ValueError) as raised:
            config_mod.parse_value("report_mode", "nope")
        self.assertIn("report_mode", str(raised.exception))

    def test_unknown_key_names_close_match(self):
        with self.assertRaises(ValueError) as raised:
            config_mod.parse_value("report_mod", "scout")
        self.assertIn("report_mode", str(raised.exception))

    def test_str_strips_one_quote_pair(self):
        self.assertEqual(
            config_mod.parse_value("target_branch", '"main"'), "main")
        self.assertEqual(
            config_mod.parse_value("target_branch", "'main'"), "main")
        self.assertEqual(
            config_mod.parse_value("target_branch", "main"), "main")


class SetValueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b30-set-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _fixture(self):
        return (
            'custom_extra = "keep"\n'
            'report_mode = "hound"  # "hound": every real finding\n'
            'code_lines_deep = 300  # more code lines than this\n'
            '# [engines.muse]\n'
            '# cmd_tools = ["x"]\n'
        )

    def test_change_keeps_comment_and_neighbours(self):
        _write_config(self.tmp, self._fixture())
        before = (self.tmp / ".radarhound" / "config.toml").read_text(
            encoding="utf-8").splitlines()
        config_mod.set_value(self.tmp, "report_mode", "scout")
        after = (self.tmp / ".radarhound" / "config.toml").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(before), len(after))
        for old, new in zip(before, after):
            if old.startswith("report_mode"):
                self.assertIn('report_mode = "scout"', new)
                self.assertIn('# "hound": every real finding', new)
            else:
                self.assertEqual(old, new)

    def test_insert_before_first_table(self):
        _write_config(
            self.tmp,
            'target_branch = "main"  # base branch\n'
            "[engines.claude]\n"
            'model = "d-2"\n',
        )
        config_mod.set_value(self.tmp, "report_mode", "scout")
        lines = (self.tmp / ".radarhound" / "config.toml").read_text(
            encoding="utf-8").splitlines()
        table_at = next(
            i for i, line in enumerate(lines)
            if line.strip() == "[engines.claude]")
        inserted_at = next(
            i for i, line in enumerate(lines)
            if line.startswith("report_mode"))
        self.assertLess(inserted_at, table_at)
        self.assertEqual(config_mod.load(self.tmp).report_mode, "scout")

    def test_insert_at_end_when_no_table(self):
        _write_config(self.tmp, 'target_branch = "main"  # base\n')
        config_mod.set_value(self.tmp, "report_mode", "scout")
        lines = (self.tmp / ".radarhound" / "config.toml").read_text(
            encoding="utf-8").splitlines()
        self.assertTrue(lines[-1].startswith("report_mode"))
        self.assertEqual(config_mod.load(self.tmp).report_mode, "scout")

    def test_bad_value_rolls_back_byte_identical(self):
        _write_config(
            self.tmp,
            'router = "docs"  # router help\n'
            'report_mode = "hound"  # mode help\n',
        )
        path = self.tmp / ".radarhound" / "config.toml"
        old_bytes = path.read_bytes()
        with self.assertRaises(ValueError):
            config_mod.set_value(self.tmp, "router", "zzz")
        self.assertEqual(path.read_bytes(), old_bytes)

    def test_a_failed_load_says_whether_the_old_file_is_back(self):
        real = os.replace
        for error, cause in (
                (SystemExit(2), "the error above names the cause"),
                (RuntimeError("bad"), "the cause: bad")):
            with self.subTest(error=error):
                _write_config(self.tmp, self._fixture())
                path = self.tmp / ".radarhound" / "config.toml"
                before = path.read_bytes()
                with mock.patch.object(config_mod, "load", side_effect=error):
                    with self.assertRaises(ValueError) as ctx:
                        config_mod.set_value(self.tmp, "report_mode", "scout")
                    self.assertEqual(
                        str(ctx.exception),
                        "config would not load after setting report_mode; "
                        "restored")
                    self.assertEqual(path.read_bytes(), before)
                    # The second replace is the one that restores.
                    replaced = []

                    def replace(src, dst):
                        replaced.append(dst)
                        if len(replaced) == 2:
                            raise OSError("disk full")
                        return real(src, dst)

                    with mock.patch.object(config_mod.os, "replace", replace):
                        with self.assertRaises(ValueError) as ctx:
                            config_mod.set_value(
                                self.tmp, "report_mode", "scout")
                self.assertEqual(
                    str(ctx.exception),
                    "config would not load after setting report_mode, and "
                    "the old file could not be put back (disk full); fix "
                    ".radarhound/config.toml by hand, " + cause)
                # The new file is whole, not emptied by a half-done restore.
                after = path.read_text(encoding="utf-8")
                self.assertIn('report_mode = "scout"', after)
                self.assertEqual(len(after.splitlines()),
                                 len(before.decode("utf-8").splitlines()))
                self.assertEqual(
                    [p.name for p in path.parent.iterdir()], ["config.toml"])

    def test_a_locked_file_is_restored_in_place(self):
        _write_config(self.tmp, self._fixture())
        path = self.tmp / ".radarhound" / "config.toml"
        before = path.read_bytes()
        real = os.replace
        replaced = []

        def replace(src, dst):
            replaced.append(dst)
            if len(replaced) > 1:
                raise PermissionError("held open")
            return real(src, dst)

        with mock.patch.object(config_mod, "load", side_effect=SystemExit(2)), \
                mock.patch.object(config_mod.os, "replace", replace), \
                mock.patch.object(config_mod.time, "sleep"):
            with self.assertRaises(ValueError) as ctx:
                config_mod.set_value(self.tmp, "report_mode", "scout")
        self.assertEqual(
            str(ctx.exception),
            "config would not load after setting report_mode; restored")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(
            [p.name for p in path.parent.iterdir()], ["config.toml"])

    def test_missing_file(self):
        with self.assertRaises(ValueError) as raised:
            config_mod.set_value(self.tmp, "report_mode", "scout")
        self.assertIn("rh init", str(raised.exception))

    def test_replace_locked_once_then_succeeds(self):
        _write_config(self.tmp, self._fixture())
        real = os.replace
        calls = []

        def _side(src, dst):
            if not calls:
                calls.append(1)
                raise PermissionError("locked")
            return real(src, dst)

        with mock.patch.object(
                config_mod.os, "replace",
                side_effect=_side) as replace_mock:
            with mock.patch.object(config_mod.time, "sleep") as sleep_mock:
                config_mod.set_value(self.tmp, "report_mode", "scout")
        self.assertEqual(replace_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)
        lines = (self.tmp / ".radarhound" / "config.toml").read_text(
            encoding="utf-8").splitlines()
        self.assertTrue(
            any(line.startswith('report_mode = "scout"') for line in lines))

    def test_gives_up_with_original_error_and_file_unchanged(self):
        _write_config(self.tmp, self._fixture())
        before = (self.tmp / ".radarhound" / "config.toml").read_bytes()
        err = PermissionError("locked")
        with mock.patch.object(
                config_mod.os, "replace", side_effect=err):
            with mock.patch.object(config_mod.time, "sleep"):
                with self.assertRaises(PermissionError) as ctx:
                    config_mod.set_value(self.tmp, "report_mode", "scout")
        self.assertIs(ctx.exception, err)
        self.assertEqual(
            (self.tmp / ".radarhound" / "config.toml").read_bytes(), before)
        self.assertEqual(
            sorted(p.name for p in (self.tmp / ".radarhound").iterdir()),
            ["config.toml"])

    def test_docstring_notes_concurrent_loss(self):
        self.assertIn(
            "Two writers running at once can still lose one update",
            " ".join(config_mod.set_value.__doc__.split()))


class ReplaceRetryTest(unittest.TestCase):
    def test_retries_permission_error_then_succeeds(self):
        with mock.patch.object(
                config_mod.os, "replace",
                side_effect=[PermissionError(), PermissionError(), None]
                ) as replace_mock:
            with mock.patch.object(
                    config_mod.time, "sleep") as sleep_mock:
                config_mod._replace_retry("a", "b")
        self.assertEqual(replace_mock.call_count, 3)
        self.assertEqual(sleep_mock.call_count, 2)

    def test_permission_error_raises_after_attempts(self):
        with mock.patch.object(
                config_mod.os, "replace",
                side_effect=PermissionError("locked")) as replace_mock:
            with self.assertRaises(PermissionError):
                config_mod._replace_retry("a", "b", attempts=3)
        self.assertEqual(replace_mock.call_count, 3)

    def test_other_os_error_raises_at_once(self):
        with mock.patch.object(
                config_mod.os, "replace",
                side_effect=FileNotFoundError("gone")) as replace_mock:
            with self.assertRaises(FileNotFoundError):
                config_mod._replace_retry("a", "b", attempts=3)
        self.assertEqual(replace_mock.call_count, 1)

    def test_attempts_below_one_still_calls_once(self):
        with mock.patch.object(
                config_mod.os, "replace",
                side_effect=PermissionError("locked")) as replace_mock:
            with mock.patch.object(
                    config_mod.time, "sleep") as sleep_mock:
                with self.assertRaises(PermissionError):
                    config_mod._replace_retry("a", "b", attempts=0)
        self.assertEqual(replace_mock.call_count, 1)
        self.assertEqual(sleep_mock.call_count, 0)


class DescribeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b30-desc-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_source_and_help(self):
        _write_config(self.tmp, 'report_mode = "scout"  # mode help\n')
        rows = config_mod.describe(self.tmp)
        by_key = {row["key"]: row for row in rows}
        self.assertEqual(by_key["report_mode"]["source"], "file")
        self.assertEqual(by_key["report_mode"]["value"], "scout")
        self.assertEqual(by_key["parallel"]["source"], "default")
        helps = config_mod.key_help()
        self.assertTrue(helps.get("report_mode"))
        self.assertEqual(
            by_key["report_mode"]["help"], helps["report_mode"])
        self.assertEqual(
            list(by_key), [row["key"] for row in rows])
        self.assertEqual(
            by_key["report_mode"]["choices"], ["hound", "scout"])
        self.assertIsNone(by_key["parallel"]["choices"])


class CliConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b30-cli-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_get_set_and_bad_value(self):
        _write_config(self.tmp, 'report_mode = "hound"  # mode help\n')
        with _chdir(self.tmp):
            code, out, _err = _run_cli(["config", "get", "report_mode"])
            self.assertEqual(code, 0)
            self.assertIn('"hound"', out)
            code, out, _err = _run_cli(["config", "set", "report_mode",
                                        "scout"])
            self.assertEqual(code, 0)
            self.assertEqual(
                out, 'report_mode: "hound" -> "scout" (file)\n')
            self.assertEqual(config_mod.load(self.tmp).report_mode, "scout")
            self.assertEqual(
                (self.tmp / ".radarhound" / "config.toml").read_text(
                    encoding="utf-8").splitlines(),
                ['report_mode = "scout"  # mode help'])
            code, out, err = _run_cli(["config", "set", "report_mode",
                                       "nope"])
            self.assertEqual(code, 2)
            self.assertIn("report_mode", out + err)

    def test_show_and_json(self):
        _write_config(self.tmp, 'report_mode = "scout"  # mode help\n')
        with _chdir(self.tmp):
            code, out, _err = _run_cli(["config", "show"])
            self.assertEqual(code, 0)
            self.assertIn("report_mode", out)
            code, out, _err = _run_cli(["config", "show", "--json"])
            self.assertEqual(code, 0)
            rows = json.loads(out)
            by_key = {row["key"]: row for row in rows}
            self.assertEqual(by_key["report_mode"]["value"], "scout")

    def _refused_set(self, error):
        _write_config(self.tmp, 'report_mode = "hound"  # mode help\n')
        with _chdir(self.tmp):
            with mock.patch.object(
                    config_mod, "set_value", side_effect=error):
                code, out, err = _run_cli(
                    ["config", "set", "report_mode", "scout"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("cannot write .radarhound/config.toml", err)
        return err

    def test_locked_file_says_so(self):
        error = PermissionError("locked")
        error.rh_locked = True
        self.assertIn("another program holds it open",
                      self._refused_set(error))

    def test_a_refused_file_that_is_not_locked_names_the_permissions(self):
        err = self._refused_set(PermissionError(13, "Permission denied"))
        self.assertNotIn("another program", err)
        self.assertIn("check that you may write the file and its folder",
                      err)

    def test_changelog_notes_locked_file(self):
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("another program holds the config file open",
                      " ".join(text.split()))


class SlashTest(unittest.TestCase):
    def setUp(self):
        self.shadow = _workdir("rh-test-b30-shadow-")
        self.addCleanup(shutil.rmtree, str(self.shadow), True)
        self.cmds = _workdir("rh-test-b30-cmds-")
        self.addCleanup(shutil.rmtree, str(self.cmds), True)

    def _names(self, prefix="rh"):
        return ["%s-%s.md" % (prefix, name) for name in (
            "review", "mode", "hunt", "pre", "scope", "depth",
            "status", "config")]

    def test_install_and_refresh(self):
        _write_config(self.shadow, 'report_mode = "hound"  # mode help\n')
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
            self.assertEqual(code, 0)
            for name in self._names():
                self.assertTrue((self.cmds / name).is_file(), name)
            mode_text = (self.cmds / "rh-mode.md").read_text(
                encoding="utf-8")
            self.assertIn("argument-hint", mode_text)
            self.assertIn("hound", mode_text)
            code, _out, _err = _run_cli(
                ["config", "set", "report_mode", "scout"])
            self.assertEqual(code, 0)
            mode_text = (self.cmds / "rh-mode.md").read_text(
                encoding="utf-8")
            self.assertIn("scout", mode_text)

    def test_review_command_waits_then_reads_the_report(self):
        _write_config(self.shadow, 'max_minutes = 45  # time budget\n')
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
            self.assertEqual(code, 0)
        text = (self.cmds / "rh-review.md").read_text(encoding="utf-8")
        self.assertIn("rh review $ARGUMENTS", text)
        self.assertIn("rh is not on PATH", text)
        self.assertNotIn("-m radarhound.cli", text)
        self.assertIn("usually takes 5 to 20 minutes", text)
        self.assertIn("it stops at 45 minutes", text)
        self.assertNotIn("can take up to", text)
        self.assertIn("in the background", text)
        self.assertIn("Read that file", text)
        self.assertIn("shell metacharacter", text)
        self.assertTrue(slash_mod._is_generated(text))

    def test_non_generated_left_untouched(self):
        _write_config(self.shadow, 'report_mode = "hound"  # mode help\n')
        foreign = "# my own command\nDo not touch.\n"
        (self.cmds / "rh-mode.md").write_text(foreign, encoding="utf-8")
        with _chdir(self.shadow):
            code, out, err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
            self.assertEqual(code, 0)
            self.assertEqual(
                (self.cmds / "rh-mode.md").read_text(encoding="utf-8"),
                foreign)
            self.assertIn("rh-mode.md", out + err)
            for name in self._names():
                if name == "rh-mode.md":
                    continue
                self.assertTrue((self.cmds / name).is_file(), name)

    def _user_dir_is_cmds(self):
        """Point ``~/.claude/commands`` at this test's folder."""
        old = slash_mod.user_commands_dir
        slash_mod.user_commands_dir = lambda: self.cmds
        self.addCleanup(setattr, slash_mod, "user_commands_dir", old)

    def _all_text(self):
        return "".join(p.read_text(encoding="utf-8")
                       for p in sorted(self.cmds.glob("rh-*.md")))

    def test_user_level_commands_run_in_the_repo_they_are_typed_in(self):
        # #87: user-level commands were pinned to the install's project.
        _write_config(self.shadow, 'report_mode = "scout"\nmax_minutes = 45\n')
        self._user_dir_is_cmds()
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(["slash", "install", "--user"])
        self.assertEqual(code, 0)
        text = self._all_text()
        self.assertIn('cd "$(git rev-parse --show-toplevel)" && ', text)
        self.assertNotIn(str(self.shadow), text)
        # No one project's values in descriptions shared by every project.
        mode_text = (self.cmds / "rh-mode.md").read_text(encoding="utf-8")
        self.assertIn('description: "report mode (hound or scout)"', mode_text)
        self.assertNotIn("now scout", text)
        self.assertNotIn("45 minutes", text)
        self.assertIn("it stops at the project's max_minutes", text)
        # No project records it, so no project's config change rewrites it.
        self.assertFalse(
            (self.shadow / ".radarhound" / "slash.json").exists())

    def test_project_level_commands_run_in_the_repo_they_are_typed_in(self):
        _write_config(self.shadow, 'report_mode = "scout"\nmax_minutes = 45\n')
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
        self.assertEqual(code, 0)
        text = self._all_text()
        self.assertIn('cd "$(git rev-parse --show-toplevel)" && ', text)
        self.assertNotIn(str(self.shadow), text)
        self.assertTrue(
            (self.shadow / ".radarhound" / "slash.json").exists())

    def test_no_flag_installs_into_the_repos_commands_folder(self):
        # #136: no flag was refused; it now uses <repo>/.claude/commands.
        _write_config(self.shadow, 'report_mode = "hound"\n')
        with _chdir(self.shadow):
            code, _out, err = _run_cli(["slash", "install"])
        self.assertEqual(code, 0, err)
        for name in self._names():
            self.assertTrue(
                (self.shadow / ".claude" / "commands" / name).is_file(), name)
        marker = json.loads((self.shadow / ".radarhound" / "slash.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(Path(marker["dir"]).resolve(),
                         (self.shadow / ".claude" / "commands").resolve())

    def test_no_flag_from_a_subfolder_uses_the_repo_top(self):
        # #136 review: the folder is the repository's, not the cwd's.
        import subprocess

        subprocess.run(["git", "init", "-q", str(self.shadow)], check=True)
        _write_config(self.shadow, 'report_mode = "hound"\n')
        sub = self.shadow / "src" / "deep"
        sub.mkdir(parents=True)
        with _chdir(sub):
            code, _out, err = _run_cli(["slash", "install"])
        self.assertEqual(code, 0, err)
        self.assertTrue(
            (self.shadow / ".claude" / "commands" / "rh-review.md").is_file())
        self.assertFalse((sub / ".claude").exists())

    def test_a_refresh_refuses_a_blank_stored_dir(self):
        # #146: a blank dir in slash.json installed into the cwd.
        _write_config(self.shadow, 'report_mode = "hound"\n')
        marker = self.shadow / ".radarhound" / "slash.json"
        for data in ({"dir": " ", "prefix": "rh"}, {"dir": ""},
                     {"prefix": "rh"}, {"dir": None}, ["not", "an object"]):
            with self.subTest(data=data):
                marker.write_text(json.dumps(data), encoding="utf-8")
                with _chdir(self.shadow):
                    with self.assertRaises(ValueError) as raised:
                        slash_mod.refresh(self.shadow)
                self.assertIn("names no folder; run rh slash install",
                              str(raised.exception))
                self.assertEqual(list(self.shadow.glob("rh-*.md")), [])

    def test_a_refresh_with_a_blank_prefix_uses_rh(self):
        _write_config(self.shadow, 'report_mode = "hound"\n')
        (self.shadow / ".radarhound" / "slash.json").write_text(json.dumps(
            {"dir": str(self.cmds), "prefix": " "}),
            encoding="utf-8")
        with _chdir(self.shadow):
            slash_mod.refresh(self.shadow)
        self.assertTrue((self.cmds / "rh-review.md").is_file())

    def test_an_empty_dir_is_refused(self):
        with _chdir(self.shadow):
            code, _out, err = _run_cli(["slash", "install", "--dir", ""])
        self.assertEqual(code, 2)
        self.assertIn("--dir needs a folder", err)
        self.assertFalse((self.shadow / ".claude").exists())

    def test_dir_and_user_are_exclusive(self):
        with _chdir(self.shadow):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    cli_mod.main(["slash", "install", "--user",
                                  "--dir", str(self.cmds)])
        self.assertEqual(raised.exception.code, 2)

    def test_commands_call_rh_on_path_without_pythonpath(self):
        installed = _workdir("rh-test-b30-site-")
        self.addCleanup(shutil.rmtree, str(installed), True)
        expected = 'command -v rh >/dev/null 2>&1 || { echo "radarhound: rh is not on PATH; install it with: uv tool install radarhound"; exit 127; }; cd "/repo" && rh stats'
        line = slash_mod._cmd('"/repo"', "/py/python", str(installed), "stats")
        self.assertEqual(line, expected)
        (installed / "pyproject.toml").write_text("", encoding="utf-8")
        line = slash_mod._cmd('"/repo"', "/py/python", str(installed), "stats")
        self.assertEqual(line, expected)
        self.assertNotIn("PYTHONPATH", line)

    def test_installing_from_a_source_checkout_does_not_warn(self):
        source = _workdir("rh-test-b30-src-")
        self.addCleanup(shutil.rmtree, str(source), True)
        (source / "pyproject.toml").write_text("", encoding="utf-8")
        _write_config(self.shadow, "")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            slash_mod.install(self.shadow, self.cmds, pkg_root=str(source))
        self.assertNotIn("source checkout", err.getvalue())
        self.assertNotIn("PYTHONPATH", self._all_text())

    def test_refresh_uses_the_running_package_not_a_stored_path(self):
        _write_config(self.shadow, "")
        (self.shadow / ".radarhound" / "slash.json").write_text(json.dumps(
            {"dir": str(self.cmds), "prefix": "rh",
             "pkg_root": "/old/source/tree"}), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            summary = slash_mod.refresh(self.shadow)
        self.assertTrue(summary["refreshed"])
        self.assertNotIn("/old/source/tree", self._all_text())

    def test_refresh_leaves_user_level_commands_alone(self):
        # A pre-#87 marker pointing at ~/.claude/commands must not pin
        # the shared commands to this project again.
        _write_config(self.shadow, "")
        self._user_dir_is_cmds()
        (self.shadow / ".radarhound" / "slash.json").write_text(json.dumps(
            {"dir": str(self.cmds), "prefix": "rh"}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            summary = slash_mod.refresh(self.shadow)
        self.assertFalse(summary["refreshed"])
        self.assertEqual(list(self.cmds.glob("rh-*.md")), [])
        # The commands still run in this project: say how to fix them.
        self.assertIn("rh slash install --user", err.getvalue())
        self.assertIn(str(self.cmds), err.getvalue())
        self.assertIn(str(self.shadow), err.getvalue())
        # Doing what it says clears the marker, so the warning stops.
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(["slash", "install", "--user"])
        self.assertEqual(code, 0)
        self.assertFalse(
            (self.shadow / ".radarhound" / "slash.json").exists())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertFalse(slash_mod.refresh(self.shadow)["refreshed"])
        self.assertEqual(err.getvalue(), "")

    def test_install_user_keeps_a_project_level_marker(self):
        _write_config(self.shadow, "")
        self._user_dir_is_cmds()
        project_cmds = _workdir("rh-test-b30-proj-")
        self.addCleanup(shutil.rmtree, str(project_cmds), True)
        marker = self.shadow / ".radarhound" / "slash.json"
        marker.write_text(json.dumps(
            {"dir": str(project_cmds), "prefix": "rh"}), encoding="utf-8")
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(["slash", "install", "--user"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["dir"],
                         str(project_cmds))

    def test_a_dir_that_is_the_user_folder_installs_user_level(self):
        _write_config(self.shadow, 'report_mode = "scout"\n')
        self._user_dir_is_cmds()
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
        self.assertEqual(code, 0)
        self.assertIn("$(git rev-parse --show-toplevel)", self._all_text())
        self.assertFalse(
            (self.shadow / ".radarhound" / "slash.json").exists())


class VersionTest(unittest.TestCase):
    def test_version_names_the_release_and_where_it_runs_from(self):
        # #86
        from radarhound import __version__
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as raised:
                cli_mod.main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        line = out.getvalue().strip()
        self.assertTrue(line.startswith("rh %s (" % __version__), line)
        self.assertIn(str(Path(cli_mod.__file__).resolve().parent), line)

    def test_version_is_one_line_in_a_narrow_terminal(self):
        # argparse's version action wrapped the folder at the terminal width.
        old = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "20"
        self.addCleanup(
            lambda: os.environ.pop("COLUMNS", None) if old is None
            else os.environ.__setitem__("COLUMNS", old))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                cli_mod.main(["--version"])
        self.assertEqual(out.getvalue(), cli_mod.version_line() + "\n")


if __name__ == "__main__":
    unittest.main()
