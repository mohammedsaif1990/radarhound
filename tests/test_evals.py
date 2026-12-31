"""The public evaluation set in ``evals/`` and the script that builds it."""

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import cli
from radarhound import eval as eval_mod

EVALS = Path(__file__).resolve().parent.parent / "evals"
_SPEC = importlib.util.spec_from_file_location(
    "evals_build", EVALS / "build.py")
build = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build)


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True).stdout.decode("utf-8")


def _main(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = build.main([str(arg) for arg in args])
    return code, out.getvalue(), err.getvalue()


class PublicSetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="rh-evals-")
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "set"
        cls.code, cls.printed, _err = _main(cls.out)
        cls.repo = cls.out / "repo"
        cls.cases = {path.stem: build.read_case(path)
                     for path in (EVALS / "cases").glob("*.md")}

    def test_every_case_is_one_change_with_its_answers(self):
        self.assertEqual(self.code, 0)
        key = eval_mod.load_key(self.out / "key.json")
        self.assertEqual(sorted(key), sorted(self.cases))
        eval_mod.check_shas_exist(self.repo, sorted(key.items()))
        for name, entry in key.items():
            with self.subTest(name):
                both = (entry["base"], entry["head"])
                self.assertEqual(
                    _git(self.repo, "diff", "--name-only", *both).split(),
                    sorted(self.cases[name]["after"]))
                # Only Major and Critical count, and the matcher reads the
                # first 600 characters.
                found = eval_mod.denominator_findings(entry["findings"])
                self.assertEqual(found, entry["findings"])
                self.assertEqual(len(found), not name.startswith("clean-"))
                for item in found:
                    self.assertLessEqual(len(item["body"]), 600)
                    text = self.cases[name]["after"][item["file"]]
                    added = _git(self.repo, "diff", *both, "--", item["file"])
                    self.assertIn("+" + text[item["line"] - 1],
                                  added.splitlines())

    def test_the_commits_do_not_depend_on_the_day(self):
        dates = _git(self.repo, "log", "--all", "--format=%at %ct").split()
        self.assertEqual(set(dates), {"1767225600"})

    def test_the_answers_stay_out_of_the_repository(self):
        shown = _git(self.repo, "log", "--all", "-p", "--format=%B")
        shown += (self.out / "context.json").read_text(encoding="utf-8")
        for name, case in self.cases.items():
            with self.subTest(name):
                self.assertNotIn(case["shape"], shown)
                for item in case["findings"]:
                    self.assertNotIn(item["body"], shown)

    def test_the_printed_commands_are_real(self):
        lines = [line.split() for line in self.printed.splitlines()]
        commands = [line[1:] for line in lines if line[0] == "rh"]
        self.assertEqual([line[0] for line in commands],
                         ["init", "canary", "eval"])
        for command in commands:
            args = cli.build_parser().parse_args(command)
        # The paths of the last one count from the printed folder.
        folder = Path(self.printed.split("  cd ")[1].splitlines()[0])
        self.assertEqual(folder, self.repo)
        for name in (args.key, args.context):
            self.assertTrue((folder / name).is_file(), name)

    def test_the_clean_prune_reads_the_local_rows_before_the_list(self):
        # The other way round it removes a supplier sent in between.
        lines = self.cases["clean-guards"]["after"]["suppliers/prune.ts"]
        reads = [line.strip() for line in lines if "await" in line]
        self.assertEqual(reads[:2], [
            "const before = await store.all();",
            "const list = await fetchList();"])

    def test_the_readme_lists_every_case(self):
        text = (EVALS / "README.md").read_text(encoding="utf-8")
        for name, case in self.cases.items():
            with self.subTest(name):
                self.assertIn("| [%s](cases/%s.md) | %s |" % (
                    name, name, case["shape"]), text)
        self.assertEqual(text.count("](cases/"), len(self.cases))

    def test_the_python_code_of_the_cases_compiles(self):
        for name, case in self.cases.items():
            for part in ("before", "after"):
                for path, lines in case[part].items():
                    if path.endswith(".py"):
                        with self.subTest(name, path=path, part=part):
                            compile("\n".join(lines), path, "exec")


class RefusedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rh-evals-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_folder_with_files_is_left_alone(self):
        (self.root / "mine.txt").write_text("mine", encoding="utf-8")
        code, _out, err = _main(self.root)
        self.assertEqual(code, 2)
        self.assertIn("is not an empty folder", err)
        code, _out, err = _main(self.root / "mine.txt")
        self.assertEqual(code, 2)
        self.assertIn("is not an empty folder", err)
        self.assertEqual([p.name for p in self.root.iterdir()], ["mine.txt"])

    def test_a_git_that_cannot_be_started_is_said_plainly(self):
        denied = PermissionError(13, "Access is denied")
        with mock.patch.object(build.subprocess, "run", side_effect=denied):
            code, _out, err = _main(self.root / "set")
        self.assertEqual(code, 2)
        self.assertIn("git could not be started", err)

    def test_a_case_that_cannot_be_used_is_named(self):
        good = (EVALS / "cases" / "list-root.md").read_text(encoding="utf-8")
        entry = json.dumps('rows = payload.get("items", [])')
        self.assertIn(entry, good)
        for text, why in (
                ("", "not a case file"),
                (good.replace("## Key", "## Answer"), "not a case file"),
                (good.replace('"sev"', '"severity"'), "not a case file"),
                (good.replace(entry, '"rows = 1"'), "the quote is on 0 lines"),
                (good.replace("## After: ", "## Then: "), "not a case file"),
                (good.rstrip().removesuffix("~~~"), "not a case file")):
            with self.subTest(why):
                path = self.root / "bad.md"
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(build.CaseError, "bad.md: " + why):
                    build.read_case(path)


if __name__ == "__main__":
    unittest.main()
