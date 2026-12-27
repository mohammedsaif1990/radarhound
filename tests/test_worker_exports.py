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
from radarhound import config as config_mod
from radarhound import findings as findings_mod
from radarhound import review as review_mod
from radarhound import workers
from radarhound.engines.fake import FakeEngine
from radarhound.passes import variants as variants_mod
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
            [(f["line_start"], f["title"].split("`")[1])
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
            [f["title"].split("`")[1] for f in found],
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

    def _since(self, repo, start, files):
        """The names found by an incremental review from ``start``."""
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from=start,
            files=[ChangedFile(path=path, added=1, deleted=0, status=status,
                               old_path=None) for status, path in files],
            incremental=True)
        return [f["title"].split("`")[1]
                for f in workers.entry_export_findings(repo, scope)]

    def _commit(self, repo, files):
        _write(repo, files)
        _git(repo, "commit", "-m", "more")
        return _git(repo, "rev-parse", "HEAD")

    def test_an_incremental_review_reports_only_what_is_new(self):
        greeting = BASE + 'export const GREETING = "hi";\n'
        # The reviewed commit made the file an entry; the base has none.
        repo = self._repo(
            {"src/index.ts": BASE},
            {"wrangler.toml": 'main = "src/index.ts"\n',
             "src/index.ts": greeting})
        reviewed = _git(repo, "rev-parse", "HEAD")
        self._commit(
            repo, {"src/index.ts": greeting + "export const OTHER = 1;\n"})
        self.assertEqual(
            self._since(repo, reviewed, [("M", "src/index.ts")]), ["OTHER"])

    def test_what_a_merged_base_brought_is_not_new(self):
        greeting = BASE + 'export const GREETING = "hi";\n'
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n',
             "src/index.ts": greeting, "src/util.ts": "// one\n"},
            {"src/util.ts": "// two\n"})
        # The last reviewed commit has neither the Worker nor its value.
        _git(repo, "checkout", "-b", "reviewed", "main")
        _git(repo, "rm", "-q", "wrangler.toml")
        reviewed = self._commit(repo, {"src/index.ts": BASE})
        _git(repo, "checkout", "-q", "feat")
        # The Worker came in with the base, and no file of it changed.
        self.assertEqual(
            self._since(repo, reviewed, [("M", "src/util.ts")]), [])
        # A file of it did change: only what the base lacks is new.
        self._commit(
            repo, {"src/index.ts": greeting + "export const OTHER = 1;\n"})
        self.assertEqual(
            self._since(repo, reviewed, [("M", "src/index.ts")]), ["OTHER"])

    def test_a_moved_entry_shown_as_a_new_file_keeps_its_old_values(self):
        old = "export const OLD = 'x';\n"
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": old},
            {"wrangler.toml": 'main = "src/worker.ts"\n',
             "src/worker.ts": old + "export const NEW = 1;\n"})
        _git(repo, "rm", "-q", "src/index.ts")
        _git(repo, "commit", "-m", "remove the old file")
        self.assertEqual(self._since(repo, "main", [
            ("A", "src/worker.ts"), ("D", "src/index.ts"),
            ("M", "wrangler.toml")]), ["NEW"])

    def test_a_renamed_entry_keeps_its_old_values(self):
        old = "export const OLD = 'x';\n"
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": old},
            {"wrangler.toml": 'main = "src/worker.ts"\n'})
        _git(repo, "mv", "src/index.ts", "src/worker.ts")
        self._commit(repo, {"src/worker.ts": old + "export const NEW = 1;\n"})
        scope = Scope(
            base_sha=_git(repo, "rev-parse", "main"),
            head_sha=_git(repo, "rev-parse", "HEAD"), range_from="main",
            files=[ChangedFile(path="src/worker.ts", added=1, deleted=0,
                               status="R", old_path="src/index.ts")],
            incremental=False)
        self.assertEqual(
            [f["title"].split("`")[1]
             for f in workers.entry_export_findings(repo, scope)], ["NEW"])

    def test_every_way_to_write_a_number_is_plain(self):
        values = ("0xFF", "0b101", "0o17", "10n", ".5", "+1", "1e-3",
                  "1E+3", "1.", "-2.5e10")
        head = "".join("export const N%d = %s;\n" % pair
                       for pair in enumerate(values))
        head += "export const TEXT = 1e3.toString();\n"
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": BASE},
            {"src/index.ts": BASE + head})
        self.assertEqual(
            [f["title"].split("`")[1]
             for f in self._found(repo, "src/index.ts")],
            ["N%d" % number for number in range(len(values))])

    def test_the_line_is_the_one_in_the_file(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.ts"\n', "src/index.ts": "\n"},
            {"src/index.ts": "/* one\n   two */\nconst t = `a\nb`;\n"
                             "export const NAME = 'x';\n"})
        self.assertEqual(
            [f["line_start"]
             for f in self._found(repo, "src/index.ts")], [5])

    def test_another_worker_s_deleted_entry_gives_no_old_values(self):
        text = "export const NAME = 'x';\n"
        repo = self._repo(
            {"a/wrangler.toml": 'main = "x.ts"\n', "a/x.ts": text},
            {"b/wrangler.toml": 'main = "y.ts"\n', "b/y.ts": text})
        _git(repo, "rm", "-q", "-r", "a")
        _git(repo, "commit", "-m", "remove the other Worker")
        self.assertEqual(self._since(repo, "main", [
            ("A", "b/y.ts"), ("A", "b/wrangler.toml"), ("D", "a/x.ts"),
            ("D", "a/wrangler.toml")]), ["NAME"])

    def test_a_cts_entry_is_read(self):
        repo = self._repo(
            {"wrangler.toml": 'main = "src/index.cts"\n',
             "src/index.cts": BASE},
            {"src/index.cts": BASE + 'export const NAME = "x";\n'})
        self.assertEqual(len(self._found(repo, "src/index.cts")), 1)

    def test_a_later_review_asks_no_engine_about_it(self):
        snap = Path(tempfile.mkdtemp(prefix="rh-test-worker-store-"))
        self.addCleanup(shutil.rmtree, str(snap), True)
        (snap / "a.ts").write_text(
            'export const NAME = "x";\n', encoding="utf-8")
        store = snap / "findings.jsonl"
        found = {"file": "a.ts", "line_start": 1, "severity": "Major",
                 "kind": "code"}
        findings_mod.apply_review(store, "r1", [
            dict(found, title="read from the text", no_model=True),
            dict(found, title="said by an engine")], {"a.ts"}, snap)
        carried = findings_mod.apply_review(
            store, "r2", [], {"a.ts"}, snap, carry_from={"r1"})["carried"]
        # A touched finding is what a later review sends to the engine.
        self.assertEqual(
            sorted((item["title"], item["touched"]) for item in carried),
            [("read from the text", False), ("said by an engine", True)])

    def test_the_look_for_variants_leaves_it_out(self):
        item = {"file": "a.ts", "verdict": "CONFIRMED",
                "origin": "introduced"}
        self.assertEqual(variants_mod._code_findings(
            [dict(item, no_model=True), item], config_mod.Config()), [item])

    def test_the_record_follows_who_raised_it_last(self):
        snap = Path(tempfile.mkdtemp(prefix="rh-test-worker-record-"))
        self.addCleanup(shutil.rmtree, str(snap), True)
        (snap / "a.ts").write_text(
            'export const NAME = "x";\n', encoding="utf-8")
        store = snap / "findings.jsonl"
        found = {"file": "a.ts", "line_start": 1, "severity": "Major",
                 "kind": "code", "title": "T"}
        # The check, then an engine, then the check again.
        for number, more in enumerate(
                ({"no_model": True}, {}, {"no_model": True}), 1):
            findings_mod.apply_review(
                store, "r%d" % number, [dict(found, **more)], {"a.ts"}, snap)
            self.assertEqual(
                [record.get("no_model", False)
                 for record in findings_mod.load_store(store).values()],
                ["no_model" in more])

    def test_a_config_nested_too_deep_is_skipped(self):
        self.assertEqual(workers._mains("wrangler.json", "[" * 100000), [])

    def test_a_config_with_a_mark_or_an_odd_env_is_still_read(self):
        mark = chr(0xFEFF)
        for path, text in (
                ("wrangler.json", mark + '{"main": "a.ts"}'),
                ("wrangler.toml", mark + 'main = "a.ts"\n'),
                ("wrangler.json", '{"main": "a.ts", "env": ["prod"]}'),
                ("wrangler.jsonc", '{"main": "a.ts",\n  // c\n}')):
            self.assertEqual(workers._mains(path, text), ["a.ts"], text)
        self.assertEqual(workers._mains(
            "wrangler.jsonc", '{"main": "src/a,}.ts",}'), ["src/a,}.ts"])
        self.assertEqual(
            workers._plain_exports(mark + "export const A = 1;"), {"A": 1})

    def test_a_value_that_goes_on_to_the_next_line_is_not_plain(self):
        for text in (
                "export const A = 1\n  + base;",
                "export const A = true\n  && on;",
                "export const A = 'a'\n\n  .concat(b)",
                "export const A = 1 // note\n  * unit;",
                "export const A = 1\n(run)()",
                "export const A = 1\r\n  ? b : c",
                "export const A = 'a'\n  in table"):
            self.assertEqual(workers._plain_exports(text), {}, text)
        self.assertEqual(
            workers._plain_exports(
                "export const A = 1\nexport const B = 'x'\n\ninit()\n"),
            {"A": 1, "B": 2})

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
        self.assertIn("exports `NAME` as a plain value", report)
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
