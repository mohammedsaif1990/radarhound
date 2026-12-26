"""Old code in a file the change deletes is not filed against it (#474)."""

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

from radarhound import findings as findings_mod
from radarhound import gitutil
from radarhound import scope as scope_mod
from radarhound.engines.fake import FakeEngine

LOAD = ("def load(path):\n"
        "    handle = open(path, encoding='utf-8')\n"
        "    return handle.read()\n")
TOTAL = ("def total(rows):\n"
         "    result = sum(rows)\n"
         "    return result\n")
ONLY_HERE = ("def only_here(values):\n"
             "    return values[len(values)]\n")


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _finding(path, line, origin="pre-existing"):
    return {"file": path, "line_start": line, "line_end": line,
            "severity": "Minor", "title": "Handle left open",
            "body": "Body.", "origin": origin}


class DeletedFileFindingsTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-gone-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "RH Test")
        _git(self.repo, "config", "user.email", "rh-test@example.com")
        files = {"app.py": "import os\n\n" + LOAD, "app.py.bak-1": LOAD,
                 "old.py": ONLY_HERE, "other.py": "x = 1\n",
                 "mod.py": TOTAL + "print(total([]))\n", "mod.py.bak-1": TOTAL,
                 "zz.py": LOAD}
        for name, text in files.items():
            (self.repo / name).write_text(text, encoding="utf-8")
        _git(self.repo, "add", *files)
        _git(self.repo, "commit", "-m", "base")
        _git(self.repo, "checkout", "-b", "feat")
        _git(self.repo, "rm", "-q", "app.py.bak-1", "mod.py.bak-1",
             "old.py")
        (self.repo / "other.py").write_text("x = 2\n", encoding="utf-8")
        _git(self.repo, "commit", "-am", "drop the old files")
        self.scope = scope_mod.resolve(self.repo, "main", "feat", False, {})

    def _settle(self, finding):
        return findings_mod.settle_deleted_files(
            [finding], self.scope, self.repo)[:2]

    def test_a_deleted_copy_moves_to_the_live_file(self):
        kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(refuted, [])
        self.assertEqual(
            (kept[0]["file"], kept[0]["line_start"], kept[0]["line_end"]),
            ("app.py", 4, 4))
        self.assertEqual(kept[0]["moved_from"], "app.py.bak-1:2")
        self.assertIn("app.py.bak-1, which this change deletes",
                      kept[0]["body"])

    def test_a_short_line_takes_its_neighbours(self):
        kept, _refuted = self._settle(_finding("app.py.bak-1", 3))
        self.assertEqual((kept[0]["file"], kept[0]["line_start"]),
                         ("app.py", 5))

    def test_code_no_live_file_holds_is_refuted(self):
        kept, refuted = self._settle(_finding("old.py", 2))
        self.assertEqual(kept, [])
        self.assertIn("this change deletes its file", refuted[0]["reason"])

    def test_a_finding_the_deletion_introduced_stays(self):
        finding = _finding("old.py", 2, "introduced")
        kept, refuted = self._settle(finding)
        self.assertEqual((kept, refuted), ([finding], []))
        self.assertEqual(finding["file"], "old.py")

    def test_a_copy_followed_by_more_code_is_found(self):
        kept, refuted = self._settle(_finding("mod.py.bak-1", 3))
        self.assertEqual(refuted, [])
        self.assertEqual((kept[0]["file"], kept[0]["line_start"]),
                         ("mod.py", 3))

    def test_evidence_in_the_deleted_file_moves_too(self):
        finding = _finding("app.py.bak-1", 2)
        finding["evidence"] = ["app.py.bak-1:2", "other.py:1"]
        kept, _refuted = self._settle(finding)
        self.assertEqual(kept[0]["evidence"], ["app.py:4", "other.py:1"])

    def test_a_merge_with_the_same_finding_is_counted(self):
        kept, refuted, merged = findings_mod.settle_deleted_files(
            [_finding("app.py", 4), _finding("app.py.bak-1", 2)],
            self.scope, self.repo)
        self.assertEqual((len(kept), refuted, merged), (1, [], 1))

    def test_several_places_are_said(self):
        kept, _refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(kept[0]["file"], "app.py")
        self.assertIn("Other places that hold it: 1.", kept[0]["body"])

    def test_a_finding_with_no_line_says_so(self):
        _kept, refuted = self._settle(_finding("old.py", 0))
        self.assertIn("cites no line", refuted[0]["reason"])

    def test_a_failed_search_says_so(self):
        real = gitutil.run

        def run(args, **kwargs):
            if args[0] == "grep":
                raise gitutil.GitError("boom", returncode=128)
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            _kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertIn("looking for a live copy failed: boom",
                      refuted[0]["reason"])

    def test_a_review_files_nothing_against_a_deleted_file(self):
        from radarhound import canary as canary_mod
        from radarhound.cli import main as rh_main
        from radarhound.review import run_review

        old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old_cwd)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rh_main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n', encoding="utf-8")
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [], "seconds": 0.1,
                 "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        hunt = "\n".join([
            json.dumps({
                "severity": "Minor", "category": "state bookkeeping",
                "file": "old.py", "line_start": 2, "line_end": 2,
                "title": "Index past the end", "body": "Body.",
                "trigger": "Run it.", "evidence": ["old.py:2"]}),
            '{"done": true, "files_read": 1}'])
        verify = json.dumps({"index": 0, "verdict": "CONFIRMED",
                             "why": "real", "origin": "pre-existing",
                             "evidence": ["old.py:2"]})

        def respond(task, workdir, tools, model, effort):
            return verify if task.startswith(
                "## Findings under review") else hunt

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = run_review(repo=self.repo, base="main",
                              engines={"fake": FakeEngine(responses=respond)})
        self.assertEqual([f["file"] for f in info["findings"]], [])
        self.assertIn("this change deletes its file",
                      info["refuted"][-1]["reason"])


if __name__ == "__main__":
    unittest.main()
