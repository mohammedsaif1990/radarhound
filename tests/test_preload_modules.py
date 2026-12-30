"""#125: long commands load all of radarhound before they start."""

import io
import os
import subprocess
import sys
import unittest
import unittest.mock as mock
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import cli
from radarhound import review as review_mod

ROOT = Path(__file__).resolve().parent.parent


class PreloadTest(unittest.TestCase):
    def test_every_module_is_imported_in_a_fresh_process(self):
        # In this process other tests import them already; a fresh one
        # proves the loop does the work.
        code = ("import sys; from radarhound import review; "
                "assert 'radarhound.page' not in sys.modules; "
                "review._preload_modules(); "
                "print(all(n in sys.modules for n in ("
                "'radarhound.page', 'radarhound.feedback', "
                "'radarhound.passes.verify', 'radarhound.engines.template')))")
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.stdout.strip(), "True", proc.stderr)

    def test_a_character_the_console_lacks_does_not_stop_a_command(self):
        code = ("import sys; from radarhound import cli; "
                "cli._main = lambda argv: print('a \\u2212 b') or print("
                "'\\u2212', file=sys.stderr) or 0; "
                "sys.exit(cli.main(['config', 'show']))")
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="0",
                   PYTHONIOENCODING="cp1252:strict")
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                              env=env, capture_output=True, text=True)
        self.assertEqual(
            (proc.returncode, proc.stdout, proc.stderr),
            (0, "a \\u2212 b\n", "\\u2212\n"))

    def test_a_long_command_preloads_before_it_runs(self):
        calls = []
        with mock.patch.object(review_mod, "_preload_modules",
                               side_effect=lambda: calls.append("preload")):
            with mock.patch.object(cli, "_main",
                                   side_effect=lambda argv: calls.append(
                                       argv[0]) or 0):
                cli.main(["review", "--base", "main"])
                cli.main(["config", "show"])
                cli.main(["--memory-dir", "m", "learn", "--distill"])
        self.assertEqual(calls, ["preload", "review", "config",
                                 "preload", "--memory-dir"])

    def test_an_import_error_in_any_long_command_says_run_it_again(self):
        for argv in (["review", "--base", "main"], ["learn", "--distill"],
                     ["eval", "k.json"]):
            err = io.StringIO()
            with mock.patch.object(
                    cli, "_main",
                    side_effect=ImportError("cannot import name 'feedback'")):
                with redirect_stderr(err):
                    code = cli.main(argv)
            self.assertEqual(code, 5)
            self.assertIn("probably upgraded or reinstalled while `rh %s` "
                          "ran. Run it again; if it fails the same way, reinstall radarhound."
                          % argv[0], err.getvalue())

    def test_a_missing_package_file_says_run_it_again(self):
        package = Path(cli.__file__).resolve().parent
        missing = FileNotFoundError(2, "No such file",
                                    str(package / "resources" / "x.md"))
        err = io.StringIO()
        with mock.patch.object(cli, "_main", side_effect=missing):
            with redirect_stderr(err):
                self.assertEqual(cli.main(["review"]), 5)
        self.assertIn("Run it again; if it fails the same way", err.getvalue())
        other = FileNotFoundError(2, "No such file", "/elsewhere/x")
        with mock.patch.object(cli, "_main", side_effect=other):
            with self.assertRaises(FileNotFoundError):
                cli.main(["review"])


class BundledTest(unittest.TestCase):
    """#173: the prompts are read once, so removing them mid-run does
    not end a review."""

    def test_preload_reads_every_shipped_file(self):
        from radarhound import bundled
        names = {p.name for p in bundled.DIR.iterdir() if p.is_file()}
        bundled._TEXT.clear()
        self.assertEqual(bundled.preload(), len(names))
        self.assertIn("hunt_prefix.md", names)
        self.assertEqual(set(bundled._TEXT), names)
        for name in names:
            self.assertEqual(bundled._TEXT[name],
                             (bundled.DIR / name).read_text(encoding="utf-8"))

    def test_a_preloaded_prompt_survives_its_file_going_away(self):
        from radarhound import bundled
        from radarhound.passes import hunt as hunt_mod
        from radarhound.passes import questions as questions_mod
        bundled.preload()
        expected = hunt_mod.load_prefix()
        real_dir = bundled.DIR
        self.addCleanup(setattr, bundled, "DIR", real_dir)
        bundled.DIR = Path(real_dir.parent / "no-such-resources")
        self.assertEqual(hunt_mod.load_prefix(), expected)
        self.assertTrue(questions_mod.load_probe_prefix())

    def test_a_file_not_preloaded_is_read_on_first_use(self):
        from radarhound import bundled
        self.addCleanup(bundled._TEXT.pop, "router_b.md", None)
        bundled._TEXT.pop("router_b.md", None)
        self.assertTrue(bundled.text("router_b.md"))
        with self.assertRaises(OSError):
            bundled.text("no-such-file.md")

    def test_review_preloads_the_prompts(self):
        from radarhound import bundled
        with mock.patch.object(bundled, "preload") as preload:
            review_mod._preload_modules()
        preload.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
