"""A Worker's entry file that exports a plain value (#450, no model call)."""

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import compare as compare_mod
from radarhound import review as review_mod
from radarhound import workers
from radarhound.engines.fake import FakeEngine
from radarhound.scope import ChangedFile, Scope

BASE = "export const OLD = 'was here';\nexport default { fetch() {} };\n"

HEAD = """export const OLD = 'was here';
export const GREETING = "hi";
export const LIMIT: number = 60 * 1000; // ms
export const ON = true
export const TAG = `v1` as const;
export const table = {};
export const later = () => 1;
export class Room {}
export const joined = "a" + suffix;
const HIDDEN = 1;
// export const COMMENTED = 2;
export default { fetch() {} };
"""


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
        path.write_text(text, encoding="utf-8")
        _git(repo, "add", name)


class WorkerEntryExportTest(unittest.TestCase):
    def _repo(self, base, head):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-worker-")).resolve()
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

    def _found(self, repo, path, status="M"):
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path=path, added=1, deleted=0, status=status,
                               old_path=None)],
            incremental=False)
        return workers.entry_export_findings(repo, scope)

    def test_the_plain_values_the_change_adds_are_named(self):
        repo = self._repo(
            {"wrangler.toml": 'name = "x"\nmain = "src/index.ts"\n',
             "src/index.ts": BASE},
            {"src/index.ts": HEAD})
        found = self._found(repo, "src/index.ts")
        self.assertEqual(
            [(f["line_start"], f["title"].split(" exports ")[1].split()[0])
             for f in found],
            [(2, "GREETING"), (3, "LIMIT"), (4, "ON"), (5, "TAG")])
        self.assertEqual(found[0]["severity"], "Major")

    def test_a_json_config_in_a_folder_names_a_new_entry_file(self):
        repo = self._repo(
            {"api/wrangler.jsonc":
             '{ // the Worker\n  "name": "x", "main": "./src/worker.ts" }\n'},
            {"api/src/worker.ts": "export const NAME = 'x';\n"})
        found = self._found(repo, "api/src/worker.ts", status="A")
        self.assertEqual([f["file"] for f in found], ["api/src/worker.ts"])

    def test_an_export_that_is_no_code_says_nothing(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": BASE},
            {"src/index.ts": BASE + (
                "/*\nexport const IN_COMMENT = 1;\n*/\n"
                "const doc = `\nexport const IN_TEXT = 2;\n`;\n"
                "export const REAL = 3 /* ms */;\n")})
        found = self._found(repo, "src/index.ts")
        self.assertEqual(
            [f["title"].split(" exports ")[1].split()[0] for f in found],
            ["REAL"])

    def test_only_a_main_of_the_worker_is_an_entry(self):
        for config, text in (
                ("wrangler.jsonc",
                 '{\n  // "main": "src/other.ts"\n'
                 '  "vars": {"main": "src/other.ts"}\n}\n'),
                ("wrangler.json", '{"main": "src/other.ts",,}\n'),
                ("wrangler.toml", '[vars]\nmain = "src/other.ts"\n'),
                ("wrangler.toml", "main = \n")):
            repo = self._repo(
                {config: text, "src/other.ts": "\n"},
                {"src/other.ts": "export const NAME = 'x';\n"})
            self.assertEqual(self._found(repo, "src/other.ts"), [], text)

    def test_the_main_of_an_environment_is_an_entry(self):
        for config, text in (
                ("wrangler.toml", '[env.prod]\nmain = "src/prod.ts"\n'),
                ("wrangler.jsonc",
                 '{"env": {"prod": {"main": "src/prod.ts",},},}\n')):
            repo = self._repo(
                {config: text, "src/prod.ts": "\n"},
                {"src/prod.ts": "export const NAME = 'x';\n"})
            self.assertEqual(len(self._found(repo, "src/prod.ts")), 1, text)

    def test_a_config_that_newly_names_a_file_reports_its_exports(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n',
             "src/index.ts": BASE,
             "src/next.ts": "export const NAME = 'x';\n"},
            {"wrangler.toml": 'main = "src/next.ts"\n'})
        found = self._found(repo, "wrangler.toml")
        self.assertEqual(
            [(f["file"], f["line_start"]) for f in found], [("src/next.ts", 1)])

    def test_a_config_edit_that_keeps_the_entry_says_nothing(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": BASE},
            {"wrangler.toml": 'name = "y"\nmain = "src/index.ts"\n'})
        self.assertEqual(self._found(repo, "wrangler.toml"), [])

    def test_a_check_that_fails_is_noted_in_the_report(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": BASE},
            {"src/index.ts": BASE + "// edit\n"})
        with mock.patch.object(workers, "entry_export_findings",
                               side_effect=RuntimeError("boom at /home/x")):
            payload, _ = self._review(repo)
        # The note is posted with the report, so the message stays out.
        self.assertIn("worker entry check failed (RuntimeError)",
                      payload["engine_notes"])
        self.assertNotIn("boom", "".join(payload["engine_notes"]))

    def test_a_file_that_is_no_entry_says_nothing(self):
        for config in ({"wrangler.toml": 'main = "src/index.ts"\n'}, {}):
            repo = self._repo(
                dict({"src/other.ts": "\n"}, **config),
                {"src/other.ts": "export const NAME = 'x';\n"})
            self.assertEqual(self._found(repo, "src/other.ts"), [])

    def test_a_review_reports_it_without_an_engine(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": BASE},
            {"src/index.ts": BASE + 'export const NAME = "x";\n'})
        payload, report = self._review(repo)
        self.assertIn("exports NAME as a plain value", report)
        self.assertEqual(
            [f["file"] for f in payload["findings"] if f.get("no_model")],
            ["src/index.ts"])
        self.assertEqual(
            compare_mod.stored_findings(payload), [])

    def _review(self, repo):
        """``(payload, report)`` of a review of ``repo`` with a fake
        engine that finds nothing."""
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
        return payload, Path(info["md"]).read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
