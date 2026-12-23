"""#204, #384: folders outside the repository that the verify step reads."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace

from radarhound import config as config_mod
from radarhound import output as output_mod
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
                           ("..", "holds this repository"),
                           (".", "holds this repository"),
                           ("~", "holds your home folder")):
            folders, err = self._load(entry, "../server")
            self.assertEqual(folders, [str(self.server)], entry)
            self.assertIn("read_dirs: '%s' %s; left out" % (entry, why), err)

    def _argv(self, name, tools, folders):
        engine = template_mod.TemplateEngine(
            name, template_mod.SHIPPED_ENGINES[name], timeout_s=5,
            inline_max_chars=1000)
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

    def _verify(self, evidence, wide=True):
        """Verify one finding that the engine refutes with ``evidence``:
        ``(kept, refuted, the task, the folders the engine got)``."""
        given = []

        class Engine(FakeEngine):
            if wide:
                def with_read_dirs(self, folders):
                    given.extend(folders)
                    return self

        engine = Engine({"*": json.dumps({
            "index": 0, "verdict": "REFUTED", "why": "the server checks it",
            "evidence": [evidence]})})
        tree = self.top / "tree"
        tree.mkdir(exist_ok=True)
        self.err = io.StringIO()
        with redirect_stderr(self.err):
            kept, refuted, _calls = verify_mod.run_verify(
                [{"file": "a.py", "line_start": 1, "title": "No check"}], 2,
                engine, "fake",
                SimpleNamespace(parallel=1, read_dirs=[str(self.server)]),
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

    def test_the_note_on_unread_source_names_the_key(self):
        note = output_mod.source_unread_run_note(
            [{"title": "t", "file": "a.go", "source_unread": True}])
        self.assertIn("The config key read_dirs names folders", note)


if __name__ == "__main__":
    unittest.main()
