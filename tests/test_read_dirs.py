"""#204, #384: folders outside the repository that the verify step reads."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import config as config_mod
from radarhound.budget import Budget
from radarhound.engines import template as template_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import verify as verify_mod


class ReadDirsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.repo = self.top / "app"
        self.server = self.top / "server"
        (self.repo / ".radarhound").mkdir(parents=True)
        self.server.mkdir()
        (self.server / "api.py").write_text("one\ntwo\n", encoding="utf-8")
        self._git("init", "-q")

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True,
                       capture_output=True)

    def _load(self, *entries):
        """The loaded ``read_dirs`` and what the loader printed."""
        (self.repo / ".radarhound" / "config.toml").write_text(
            "read_dirs = %s\n" % json.dumps(entries), encoding="utf-8")
        err = io.StringIO()
        config_mod._WARNED.clear()
        with redirect_stderr(err):
            return config_mod.load(self.repo).read_dirs, err.getvalue()

    def test_the_config_gives_full_paths(self):
        folders, err = self._load("../server", str(self.server))
        self.assertEqual(folders, [str(self.server)])
        self.assertEqual(err, "")

    def test_a_folder_that_cannot_be_used_is_named_and_left_out(self):
        for entry, why in (("../gone", "is not a folder"),
                           ("../server/api.py", "is not a folder"),
                           ("", "is not a folder"),
                           ("..", "holds this repository"),
                           (".", "holds this repository"),
                           ("~", "holds your home folder"),
                           (tempfile.gettempdir(),
                            "holds the snapshots of other reviews")):
            folders, err = self._load(entry, "../server")
            self.assertEqual(folders, [str(self.server)], entry)
            self.assertIn("read_dirs: '%s' %s; left out" % (entry, why), err)

    def test_a_folder_on_another_drive_can_be_used(self):
        with mock.patch.object(config_mod.os.path, "commonpath",
                               side_effect=ValueError("two drives")):
            self.assertEqual(self._load("../server"),
                             ([str(self.server)], ""))

    def test_a_folder_in_the_repository_needs_files_that_git_ignores(self):
        for name in ("vendor", "packages"):
            (self.repo / name).mkdir()
            (self.repo / name / "a.py").write_text("x\n", encoding="utf-8")
        self._git("add", "vendor")
        folders, err = self._load("vendor", "packages")
        self.assertEqual(folders, [str(self.repo / "packages")])
        self.assertIn("'vendor' holds files of this repository", err)
        # On macOS the config can spell the name with other capitals.
        with mock.patch.object(config_mod.os.path, "relpath",
                               return_value="VENDOR"):
            self.assertEqual(self._load("vendor")[0], [])

    def test_a_config_file_that_git_has_names_no_folder(self):
        self.assertEqual(self._load("../server")[0], [str(self.server)])
        self._git("add", "-f", ".radarhound/config.toml")
        folders, err = self._load("../server")
        self.assertEqual(folders, [])
        self.assertIn("read_dirs is not used: it counts only in a config "
                      "file that git does not have", err)
        self._git("mv", ".radarhound/config.toml", ".radarhound/Config.toml")
        self.assertEqual(self._load("../server")[0], [])

    def test_without_an_answer_from_git_no_folder_is_used(self):
        with mock.patch.object(config_mod.gitutil, "run",
                               side_effect=config_mod.gitutil.GitError("no")):
            folders, err = self._load("../server")
            self.assertEqual(folders, [])
            self.assertIn("read_dirs is not used: git does not say whether "
                          "it has the config file", err)
            self.assertEqual(self._load(), ([], ""))

    def test_a_folder_that_git_says_nothing_about_is_left_out(self):
        (self.repo / "packages").mkdir()
        with mock.patch.object(config_mod, "_in_git", side_effect=[[], None]):
            folders, err = self._load("packages")
        self.assertEqual(folders, [])
        self.assertIn("'packages' could not be checked with git", err)

    def test_a_config_file_cannot_give_an_engine_the_option(self):
        path = self.repo / ".radarhound" / "config.toml"
        path.write_text('[engines.codex]\nread_dir_flag = "--add-dir"\n',
                        encoding="utf-8")
        config_mod._WARNED.clear()
        err = io.StringIO()
        with redirect_stderr(err):
            spec = config_mod.load(self.repo).engines["codex"]
        self.assertNotIn("read_dir_flag", spec)
        self.assertIn("unknown config key 'engines.codex.read_dir_flag'",
                      err.getvalue())

    def _argv(self, name, tools, folders, **spec):
        engine = template_mod.TemplateEngine(
            name, dict(template_mod.SHIPPED_ENGINES[name], **spec),
            timeout_s=5, inline_max_chars=1000)
        if folders:
            engine = engine.with_read_dirs(folders)
        return engine and engine.build_command(
            "task", self.top / "tree", tools)[0]

    def test_the_command_names_the_folders_only_with_tools(self):
        plain = self._argv("claude", "readonly", [])
        self.assertNotIn("--add-dir", plain)
        self.assertEqual(self._argv("claude", "readonly", ["/a", "/b"]),
                         plain + ["--add-dir", "/a", "--add-dir", "/b"])
        self.assertEqual(self._argv("claude", "none", ["/a"]),
                         self._argv("claude", "none", []))
        self.assertIsNone(self._argv("codex", "readonly", ["/a"]))
        # A shipped engine whose name is not that of its program.
        self.assertEqual(self._argv("claude-opus", "readonly", ["/a"]),
                         self._argv("claude-opus", "readonly", [])
                         + ["--add-dir", "/a"])

    def test_the_program_decides_and_not_the_name_of_the_engine(self):
        self.assertIsNone(self._argv(
            "claude", "readonly", ["/a"], cmd_tools=["other", "{prompt}"]))
        self.assertEqual(self._argv(
            "claude-opus", "readonly", ["/a"],
            cmd_tools=["/bin/claude.exe", "{prompt}"])[-2:],
            ["--add-dir", "/a"])

    def _verify(self, evidence, wide=True, read_dirs=None, cfg=None,
                **answer):
        """Verify one finding that the engine refutes with ``evidence``:
        ``(kept, refuted, the task, the folders the engine got)``."""
        if read_dirs is None:
            read_dirs = [str(self.server)]
        given = []

        class Engine(FakeEngine):
            if wide:
                def with_read_dirs(self, folders):
                    given.extend(folders)
                    return self

        engine = Engine({"*": json.dumps({
            "index": 0, "verdict": "REFUTED", "why": "the server checks it",
            "evidence": [evidence], **answer})})
        tree = self.top / "tree"
        tree.mkdir(exist_ok=True)
        self.err = io.StringIO()
        with redirect_stderr(self.err):
            kept, refuted, _calls = verify_mod.run_verify(
                [{"file": "a.py", "line_start": 1, "title": "No check"}], 2,
                engine, "fake",
                cfg or SimpleNamespace(parallel=1, read_dirs=read_dirs),
                tree, Budget(5, 5), self.top / "calls.jsonl", "r1")
        return kept, refuted, engine.calls[0], given

    def test_a_line_in_such_a_folder_can_refute_a_finding(self):
        api = self.server.as_posix() + "/api.py"
        kept, refuted, call, given = self._verify(api + ":2")
        self.assertEqual((len(kept), len(refuted)), (0, 1))
        self.assertEqual(given, [str(self.server)])
        self.assertIn("## More folders to read", str(call))
        self.assertIn("- " + self.server.as_posix(), str(call))
        kept, refuted, _call, _given = self._verify(api + ":3")
        self.assertEqual((len(kept), len(refuted)), (1, 0))

    def test_an_engine_without_the_option_says_so(self):
        api = self.server.as_posix() + "/api.py"
        kept, refuted, call, _given = self._verify(api + ":2", wide=False)
        self.assertEqual((len(kept), len(refuted)), (1, 0))
        self.assertNotIn("## More folders to read", str(call))
        self.assertIn("read_dirs is not used: the verify engine 'fake' has "
                      "no option for more folders", self.err.getvalue())

    def test_the_key_is_named_only_where_it_can_help(self):
        hint = "the config key read_dirs can name folders"
        unread = {"verdict": "CONFIRMED",
                  "why": "I could not read the dependency"}
        for wide, read_dirs, shown in ((True, [], True), (False, [], False),
                                       (True, [str(self.server)], False)):
            kept = self._verify("a.py:1", wide, read_dirs, **unread)[0]
            self.assertTrue(kept[0]["source_unread"])
            self.assertEqual(hint in self.err.getvalue(), shown)
        self._verify("a.py:1", True, [], verdict="CONFIRMED", why="yes")
        self.assertNotIn(hint, self.err.getvalue())

    def test_a_key_whose_folders_were_all_left_out_is_not_named(self):
        for entries, shown in ((["../gone"], False), ([], True)):
            self._load(*entries)
            with redirect_stderr(io.StringIO()):
                cfg = config_mod.load(self.repo)
            self.assertEqual(cfg.read_dirs, [])
            self._verify("a.py:1", cfg=cfg, verdict="CONFIRMED",
                         why="I could not read the dependency")
            self.assertEqual("the config key read_dirs can name folders"
                             in self.err.getvalue(), shown)


if __name__ == "__main__":
    unittest.main()
