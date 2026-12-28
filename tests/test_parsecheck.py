"""A changed file that does not parse (#494, no model call)."""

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

from radarhound import canary as canary_mod
from radarhound import gitutil
from radarhound import parsecheck
from radarhound import review as review_mod
from radarhound import tempsweep
from radarhound.config import Config
from radarhound.engines.fake import FakeEngine
from radarhound.scope import ChangedFile, Scope

LFS_POINTER = ("version https://git-lfs.github.com/spec/v1\n"
               "oid sha256:" + "0" * 64 + "\nsize 12\n")
HAS_NODE = bool(parsecheck._node(Path(__file__).resolve().parent))
# An older node names a broken script and does not judge it.
NODE_JUDGES = HAS_NODE and bool(parsecheck._every_node(parsecheck._node_version(
    parsecheck._node(Path(__file__).resolve().parent))))
GOOD_JS = "const label = 'a b';\nfunction show() { return label; }\n"
# A real line break inside a quoted string: the script cannot load.
BROKEN_JS = "const label = 'a\nb';\nfunction show() { return label; }\n"


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout.strip()


def _write(repo, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        _git(repo, "add", name)


class ParseCheckTest(unittest.TestCase):
    def _repo(self, base, head):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-parse-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        _write(repo, dict({".gitignore": ".radarhound/\n"}, **base))
        _git(repo, "commit", "-m", "base")
        _git(repo, "checkout", "-b", "feat")
        _write(repo, head)
        _git(repo, "commit", "-m", "change")
        return repo

    def _check(self, base, head):
        repo = self._repo(base, head)
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path=path, added=1, deleted=0,
                               status="M" if path in base else "A",
                               old_path=None) for path in head])
        return parsecheck.parse_findings(repo, scope)

    def test_a_file_that_the_change_breaks_is_critical(self):
        findings, notes = self._check(
            {"a.py": "x = 1\n"}, {"a.py": "x = 1\ny = 'open\n",
                                  "b.py": "x = (\n", "c.py": "z = 2\n"})
        self.assertEqual(
            [(f["file"], f["line_start"], f["severity"]) for f in findings],
            [("a.py", 2, "Critical"), ("b.py", 1, "Critical")])
        self.assertIn("The version before this change parses.",
                      findings[0]["body"])
        self.assertIn("The file is new.", findings[1]["body"])
        self.assertEqual(notes, [])

    def test_a_file_that_was_broken_before_is_only_named(self):
        findings, notes = self._check(
            {"a.py": "print 'old'\n"}, {"a.py": "print 'new'\n"})
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("a.py does not parse, and did not before", notes[0])

    def test_a_sample_file_is_only_named(self):
        findings, notes = self._check({}, {"tests/fixtures/bad.py": "def f(:\n"})
        self.assertEqual(findings, [])
        self.assertIn("looks like a sample or a template", notes[0])

    def test_other_samples_and_templates_are_only_named(self):
        findings, notes = self._check({}, {
            "examples/a.py": "def f(:\n",
            "{{cookiecutter.slug}}/b.py": "class {{name}}:\n",
            "tests/data/c.py": "x = (\n"})
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 3)

    def test_a_symbolic_link_is_not_parsed(self):
        repo = self._repo({"a.py": "x = 1\n"}, {"b.py": "y = 2\n"})
        (repo / "target").write_text("../shared/impl.py", encoding="utf-8")
        blob = _git(repo, "hash-object", "-w", "target")
        _git(repo, "update-index", "--add", "--cacheinfo",
             "120000,%s,current.py" % blob)
        _git(repo, "commit", "-m", "link")
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path="current.py", added=1, deleted=0,
                               status="A", old_path=None)])
        self.assertEqual(parsecheck.parse_findings(repo, scope), ([], []))

    def test_a_check_that_cannot_run_is_a_note(self):
        real = compile
        for stuck, head, said in (
                ("x = 2\n", "x = 2\n", "a.py: syntax not checked"),
                # The new text is known not to parse: the note says so.
                ("x = 1\n", "x = (\n", "could not be checked")):
            def fake(source, *args, _stuck=stuck, **kwargs):
                if source.replace(b"\r\n", b"\n") == _stuck.encode():
                    raise RecursionError
                return real(source, *args, **kwargs)

            with mock.patch.object(parsecheck, "compile", fake, create=True):
                findings, notes = self._check({"a.py": "x = 1\n"},
                                              {"a.py": head})
            self.assertEqual(findings, [], head)
            self.assertEqual(len(notes), 1, head)
            self.assertIn(said, notes[0])
            if head != stuck:
                self.assertIn("a.py does not parse", notes[0])

    def test_a_file_that_parses_and_does_not_compile(self):
        findings, _notes = self._check({"a.py": "x = 1\n"},
                                       {"a.py": "x = 1\nreturn x\n"})
        self.assertEqual([(f["file"], f["line_start"]) for f in findings],
                         [("a.py", 2)])

    def test_a_new_python_2_file_is_only_named(self):
        findings, notes = self._check({}, {
            "old.py": "print 'hello'\n",
            "older.py": "exec 'x = 1'\n"})
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 2)
        self.assertIn("old.py does not parse; it looks like Python 2", notes[0])

    def test_a_link_that_becomes_a_file_is_judged_as_new(self):
        repo = self._repo({"a.py": "x = 1\n"}, {"b.py": "y = 2\n"})

        def entry(mode, text):
            (repo / "blob").write_text(text, encoding="utf-8")
            blob = _git(repo, "hash-object", "-w", "blob")
            _git(repo, "update-index", "--add", "--cacheinfo",
                 "%s,%s,current.py" % (mode, blob))
            _git(repo, "commit", "-m", mode)
            return _git(repo, "rev-parse", "HEAD")

        link = entry("120000", "../shared/impl.py")
        head = entry("100644", "x = (\n")
        scope = Scope(
            base_sha=link, head_sha=head, range_from=link,
            files=[ChangedFile(path="current.py", added=1, deleted=1,
                               status="T", old_path=None)])
        findings, _notes = parsecheck.parse_findings(repo, scope)
        self.assertEqual([f["file"] for f in findings], ["current.py"])

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_the_message_is_the_one_of_node(self):
        findings, _notes = self._check(
            {}, {"a.js": "const a = 1;\nSyntaxError: can't;\n"})
        self.assertEqual(
            findings[0]["title"],
            "This file does not parse: `SyntaxError: Invalid or unexpected "
            "token`")

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_a_line_break_in_a_quoted_string_of_a_script(self):
        findings, notes = self._check({"app.js": GOOD_JS},
                                      {"app.js": BROKEN_JS})
        self.assertEqual([(f["file"], f["line_start"]) for f in findings],
                         [("app.js", 1)])
        self.assertIn("SyntaxError", findings[0]["title"])
        self.assertEqual(notes, [])

    @unittest.skipUnless(HAS_NODE, "node is not installed")
    def test_a_module_and_jsx_are_not_broken(self):
        findings, notes = self._check({}, {
            "m.js": "import x from './x';\nexport default x;\n",
            "view.js": "const view = () => <div>a</div>;\n",
            "old.cjs": "if (x) return;\n",
            "deco.js": "class A {\n  @sealed\n  run() {}\n}\n"})
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("syntax not checked in view.js, deco.js", notes[0])

    @unittest.skipUnless(HAS_NODE, "node is not installed")
    def test_a_long_list_of_dialect_files_is_one_short_note(self):
        _findings, notes = self._check({}, {
            "v%d.js" % n: "const view = () => <br />;\n" for n in range(7)})
        self.assertEqual(len(notes), 1)
        self.assertIn("v4.js and 2 more (JSX", notes[0])

    def test_scripts_without_node_are_named(self):
        with mock.patch.object(parsecheck, "_node", return_value=None):
            findings, notes = self._check({}, {"a.js": BROKEN_JS})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["JavaScript files were not parsed: node is not installed"])

    def test_a_file_too_long_to_check_is_named(self):
        with mock.patch.object(parsecheck, "_MAX_CHARS", 4):
            findings, notes = self._check({}, {"a.py": "def f(:\n"})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["a.py: syntax not checked (over 4 characters)"])

    def test_a_file_that_is_not_utf8_is_named_and_not_judged(self):
        findings, notes = self._check({}, {"a.py": b"caf\xe9 = 1\n"})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["a.py: syntax not checked (the file is not UTF-8)"])

    def test_the_mark_of_a_wrong_byte_as_text_is_judged(self):
        findings, notes = self._check(
            {"a.py": "x = 'bad \ufffd'\n"},
            {"a.py": "x = 'bad \ufffd'\ny = 'open\n"})
        self.assertEqual([(f["file"], f["line_start"]) for f in findings],
                         [("a.py", 2)])
        self.assertEqual(notes, [])

    def test_a_git_lfs_pointer_is_named_and_not_parsed(self):
        findings, notes = self._check(
            {"pyproject.toml": '[project]\nrequires-python = ">=3.9"\n'},
            {"big.py": LFS_POINTER})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["big.py: syntax not checked (a Git LFS pointer)"])

    def test_a_file_that_leaves_git_lfs_broken_is_a_finding(self):
        findings, _notes = self._check(
            {"pyproject.toml": '[project]\nrequires-python = ">=3.9"\n',
             "big.py": LFS_POINTER}, {"big.py": "x = (\n"})
        self.assertEqual([f["file"] for f in findings], ["big.py"])

    def test_a_coding_line_is_followed(self):
        self.assertEqual(self._check({}, {
            "a.py": b"# -*- coding: latin-1 -*-\ncaf\xe9 = 1\n"}), ([], []))

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_an_import_that_is_not_code_does_not_make_a_module(self):
        findings, _notes = self._check({}, {"a.js": (
            "/*\nimport nothing\n*/\nimport('./x.js');\n"
            "with (Math) { PI; }\nvar a = 'open\n")})
        self.assertEqual([(f["file"], f["line_start"]) for f in findings],
                         [("a.js", 6)])

    def test_a_broken_file_with_a_coding_line_is_a_finding(self):
        findings, _notes = self._check({}, {"a.py": (
            b"# -*- coding: latin-1 -*-\ncaf\xe9 = 1\ny = 'open\n")})
        self.assertEqual([(f["file"], f["line_start"]) for f in findings],
                         [("a.py", 3)])

    def test_a_renamed_file_that_was_no_source_is_judged_as_new(self):
        repo = self._repo({"tool.txt": "just words here\n"},
                          {"b.py": "y = 2\n"})
        _git(repo, "mv", "tool.txt", "tool.py")
        _write(repo, {"tool.py": "x = (\n"})
        _git(repo, "commit", "-m", "rename")
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path="tool.py", added=1, deleted=1,
                               status="R", old_path="tool.txt")])
        findings, _notes = parsecheck.parse_findings(repo, scope)
        self.assertEqual([f["file"] for f in findings], ["tool.py"])

    def test_a_folder_left_behind_is_swept(self):
        base = Path(tempfile.mkdtemp(prefix="rh-test-parse-")).resolve()
        self.addCleanup(shutil.rmtree, str(base), True)
        (base / "rh-parse-left").mkdir()
        self.assertEqual(tempsweep.sweep_stale(str(base), max_age_s=-60), 1)

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_the_text_before_a_rename_is_read_as_what_it_was(self):
        repo = self._repo({"app.mjs": "export const a = 1;\n"},
                          {"b.py": "y = 2\n"})
        _git(repo, "mv", "app.mjs", "app.cjs")
        _write(repo, {"app.cjs": "const a = 'open\n"})
        _git(repo, "commit", "-m", "rename")
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path="app.cjs", added=1, deleted=1,
                               status="R", old_path="app.mjs")])
        findings, _notes = parsecheck.parse_findings(repo, scope)
        self.assertEqual([f["file"] for f in findings], ["app.cjs"])
        self.assertIn("The version before this change parses.",
                      findings[0]["body"])

    def test_a_later_review_compares_with_what_it_reviewed_last(self):
        repo = self._repo({"a.py": "x = 1\n"}, {"a.py": "x = (\n"})
        reviewed = _git(repo, "rev-parse", "HEAD")
        _write(repo, {"a.py": "x = (\n\n"})
        _git(repo, "commit", "-m", "more")
        # The whole range starts there, or only the diff of this file.
        for start, starts in ((reviewed, {}), ("main", {"a.py": reviewed})):
            scope = Scope(
                base_sha=_git(repo, "rev-parse", "main"),
                head_sha=_git(repo, "rev-parse", "HEAD"), range_from=start,
                starts=starts,
                files=[ChangedFile(path="a.py", added=1, deleted=0,
                                   status="M", old_path=None)])
            findings, notes = parsecheck.parse_findings(repo, scope)
            self.assertEqual(findings, [], starts)
            self.assertIn("and did not before", notes[0])

    def test_the_line_of_an_error_is_within_the_file(self):
        def fake(data):
            if b"(" in data:
                return (99, "SyntaxError: '(' was never closed")
            return None

        with mock.patch.object(parsecheck, "_python_error", fake):
            findings, _notes = self._check({}, {"a.py": "y = 1\nx = (\n"})
        self.assertEqual(
            [(f["line_start"], f["evidence"]) for f in findings],
            [(2, ["a.py:2"])])

    def test_a_file_that_counts_as_a_document_is_only_named(self):
        repo = self._repo({}, {"docs/conf.py": "x = (\n"})
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path="docs/conf.py", added=1, deleted=0,
                               status="A", old_path=None)])
        findings, notes = parsecheck.parse_findings(
            repo, scope, Config(docs_globs=["docs/**"]))
        self.assertEqual(findings, [])
        self.assertIn("counts as a document", notes[0])

    def test_an_error_a_newer_python_might_accept_is_only_named(self):
        for text in ("x = = 1\n", "def run(async=False):\n    pass\n",
                     "data = await fetch()\n"):
            findings, notes = self._check(
                {"pyproject.toml": '[project]\nrequires-python = ">=3.12"\n'},
                {"a.py": text})
            self.assertEqual(findings, [], text)
            self.assertIn("may be written for another version", notes[0])

    @unittest.skipUnless(HAS_NODE, "node is not installed")
    def test_an_error_a_newer_node_might_accept_is_only_named(self):
        findings, notes = self._check({}, {"a.js": "const a = = 1;\n"})
        self.assertEqual(findings, [])
        self.assertIn("may be written for another version", notes[0])

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_the_node_a_project_asks_for_does_not_hide_a_broken_file(self):
        findings, _notes = self._check(
            {"package.json": '{"engines": {"node": ">=999"}}\n'},
            {"a.js": BROKEN_JS})
        self.assertEqual([f["file"] for f in findings], ["a.js"])

    @unittest.skipUnless(HAS_NODE, "node is not installed")
    def test_a_decorator_later_on_its_line_is_a_dialect(self):
        findings, notes = self._check({}, {
            "a.js": "export @sealed class A {}\n",
            "b.js": "class S { @observable count = 0 }\n"})
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("syntax not checked in a.js, b.js", notes[0])

    @unittest.skipUnless(HAS_NODE, "node is not installed")
    def test_an_old_node_names_a_file_and_does_not_judge_it(self):
        for version in ("v10.24.1", "v16.20.2", ""):
            with mock.patch.object(parsecheck, "_node_version",
                                   return_value=version):
                findings, notes = self._check({}, {"a.js": BROKEN_JS})
            self.assertEqual(findings, [], version)
            self.assertIn("may be written for another version", notes[0])

    @unittest.skipUnless(NODE_JUDGES, "node 18 or newer is needed")
    def test_the_words_of_the_checker_are_shown_as_code(self):
        findings, _notes = self._check(
            {}, {"a.js": "const r = /`([a](b)/;\n"})
        self.assertEqual(findings[0]["title"].count("`"), 2)
        self.assertRegex(
            findings[0]["title"],
            r"^This file does not parse: `SyntaxError: .*'\(\[a\]\(b\).*`$")
        self.assertRegex(findings[0]["body"], r"with `SyntaxError: [^`]*`, so")

    def _check_with_git_failing_at(self, sha_of, base, head):
        real = gitutil.run
        repo = self._repo(base, head)
        sha = sha_of(repo)

        def run(args, **kwargs):
            if args[0] == "ls-tree" and args[1] == sha:
                raise OSError("boom")
            return real(args, **kwargs)

        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path=path, added=1, deleted=0,
                               status="M" if path in base else "A",
                               old_path=None) for path in head])
        with mock.patch.object(gitutil, "run", run):
            return parsecheck.parse_findings(repo, scope)

    def test_a_file_git_cannot_read_is_named(self):
        findings, notes = self._check_with_git_failing_at(
            lambda repo: _git(repo, "rev-parse", "HEAD"),
            {}, {"a.py": "x = (\n"})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["a.py: syntax not checked (git could not read it)"])

    def test_a_file_is_not_new_when_git_cannot_read_what_it_was(self):
        findings, notes = self._check_with_git_failing_at(
            lambda repo: "main", {"a.py": "x = 1\n"}, {"a.py": "x = (\n"})
        self.assertEqual(findings, [])
        self.assertIn("the version before could not be checked "
                      "(git could not read it)", notes[0])

    def test_a_git_that_cannot_be_started_for_a_blob_is_a_note(self):
        real = parsecheck.subprocess.run

        def run(args, **kwargs):
            if list(args[1:2]) == ["cat-file"]:
                raise OSError("boom")
            return real(args, **kwargs)

        with mock.patch.object(parsecheck.subprocess, "run", run):
            findings, notes = self._check({}, {"a.py": "x = (\n"})
        self.assertEqual(findings, [])
        self.assertEqual(
            notes, ["a.py: syntax not checked (git could not read it)"])

    def test_node_of_the_checkout_is_not_used(self):
        root = Path(tempfile.mkdtemp(prefix="rh-test-parse-")).resolve()
        self.addCleanup(shutil.rmtree, str(root), True)
        name = "node.exe" if os.name == "nt" else "node"
        (root / name).write_text("", encoding="utf-8")
        os.chmod(str(root / name), 0o755)
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(
                [".", str(root)])}):
            self.assertIsNone(parsecheck._node(root))

    def test_a_review_reports_it_without_an_engine(self):
        repo = self._repo({"a.py": "x = 1\n"},
                          {"a.py": "x = (\n", "docs/conf.py": "x = (\n"})
        state = repo / ".radarhound"
        state.mkdir()
        (state / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'classifier_engine = "fake"\n', encoding="utf-8")
        (state / "canary.json").write_text(json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [], "seconds": 0.1,
            "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        engine = FakeEngine(
            responses={"*": '{"done": true, "files_read": 1}'})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(repo=repo, engines={"fake": engine})
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(
            [f["file"] for f in payload["findings"] if f.get("no_model")],
            ["a.py"])
        self.assertIn("This file does not parse",
                      Path(info["md"]).read_text(encoding="utf-8"))


    def test_a_broken_test_file_is_not_marked_by_its_line(self):
        repo = self._repo(
            {"tests/test_a.py": "x = (1,\n     2,\n     )\n"},
            {"tests/test_a.py": "x = (1,\n     2,\n"})
        state = repo / ".radarhound"
        state.mkdir()
        (state / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'classifier_engine = "fake"\n', encoding="utf-8")
        (state / "canary.json").write_text(json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [], "seconds": 0.1,
            "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        engine = FakeEngine(
            responses={"*": '{"done": true, "files_read": 1}'})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(repo=repo, engines={"fake": engine})
        report = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("tests/test_a.py:1", report)
        self.assertNotIn("(unchanged line)", report)

if __name__ == "__main__":
    unittest.main()
