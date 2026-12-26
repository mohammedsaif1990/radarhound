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
TINY = "def f():\n    return 1\n"
CFG = "DEBUG = True\nPORT = 80\n"
RUN = "def run():\n    x = %d\n    return go(x)\n"
EDGE = "def %s(items):\n    return items[len(items) + 1]\n"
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
                 "zz.py": LOAD, "tiny.py": TINY, "unrelated.py": TINY,
                 "cfg.py": CFG, "cfg.py.bak-1": CFG,
                 "legacy/util.py": LOAD, "util.py": "y = 1\n",
                 "lone.py": "y = 9\n",
                 "svc.py": RUN % 2, "svc.py.bak-1": RUN % 1,
                 "conf": "MODE = 1\n", "conf.py": "MODE = 1\n",
                 "more.py": TINY, "edge.py": EDGE % "first_only",
                 "near.py": EDGE % "second",
                 "dup.py": RUN % 2 + "\n\ndef other():\n    return go(x)\n",
                 "dup.py.bak-1": RUN % 1, "lost.py.bak-1": RUN % 1}
        for name, text in files.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")
        _git(self.repo, "add", *files)
        _git(self.repo, "commit", "-m", "base")
        _git(self.repo, "checkout", "-b", "feat")
        _git(self.repo, "rm", "-q", "app.py.bak-1", "mod.py.bak-1",
             "old.py", "tiny.py", "cfg.py.bak-1", "legacy/util.py",
             "lone.py", "svc.py.bak-1", "conf.py", "edge.py",
             "dup.py.bak-1", "lost.py.bak-1")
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

    def test_a_failed_search_keeps_the_finding(self):
        real = gitutil.run

        def run(args, **kwargs):
            if args[0] == "grep":
                raise gitutil.GitError("boom", returncode=128)
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(refuted, [])
        self.assertEqual(kept[0]["file"], "app.py.bak-1")

    def test_an_odd_file_name_does_not_stop_the_review(self):
        real = gitutil.run
        odd = "%s:we\nird" % self.scope.head_sha

        def run(args, **kwargs):
            if args[0] == "grep":
                return "%s\x001\x00x\n" % odd + real(args, **kwargs)
            if args == ["show", odd]:
                return "x\n"
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(refuted, [])
        self.assertEqual(kept[0]["file"], "app.py")

    def test_code_too_short_to_tell_apart_is_not_moved(self):
        kept, refuted = self._settle(_finding("tiny.py", 2))
        self.assertEqual(kept, [])
        self.assertIn("too short to tell a copy by", refuted[0]["reason"])

    def test_a_short_backup_still_moves_to_its_file(self):
        kept, _refuted = self._settle(_finding("cfg.py.bak-1", 2))
        self.assertEqual((kept[0]["file"], kept[0]["line_start"]),
                         ("cfg.py", 2))

    def test_the_deleted_file_is_read_where_its_diff_starts(self):
        _git(self.repo, "checkout", "-q", "-b", "side", "main")
        (self.repo / "app.py.bak-1").write_text(
            "# one\n# two\n" + LOAD, encoding="utf-8")
        _git(self.repo, "commit", "-qam", "longer copy")
        self.scope.starts["app.py.bak-1"] = _git(
            self.repo, "rev-parse", "HEAD").strip()
        kept, refuted = self._settle(_finding("app.py.bak-1", 4))
        self.assertEqual(refuted, [])
        self.assertEqual((kept[0]["file"], kept[0]["line_start"]),
                         ("app.py", 4))

    def test_a_bare_name_a_live_file_also_has_stays_in_the_evidence(self):
        finding = _finding("legacy/util.py", 2)
        finding["evidence"] = ["legacy/util.py:2", "util.py:1"]
        kept, _refuted = self._settle(finding)
        self.assertEqual(kept[0]["evidence"], ["app.py:4", "util.py:1"])

    def test_a_moved_finding_does_not_absorb_an_introduced_one(self):
        kept, _refuted, merged = findings_mod.settle_deleted_files(
            [_finding("app.py.bak-1", 2),
             _finding("app.py", 4, "introduced")],
            self.scope, self.repo)
        self.assertEqual(([f["origin"] for f in kept], merged),
                         (["introduced"], 1))

    def test_short_code_no_live_file_holds_says_no_copy(self):
        _kept, refuted = self._settle(_finding("lone.py", 1))
        self.assertIn("no other file at the head holds", refuted[0]["reason"])

    def test_an_unreadable_file_list_keeps_the_bare_name(self):
        real = gitutil.run

        def run(args, **kwargs):
            if args[0] == "ls-tree":
                raise gitutil.GitError("boom", returncode=128)
            return real(args, **kwargs)

        finding = _finding("legacy/util.py", 2)
        finding["evidence"] = ["legacy/util.py:2", "util.py:1"]
        with mock.patch.object(gitutil, "run", run):
            kept, _refuted = self._settle(finding)
        self.assertEqual(kept[0]["evidence"], ["app.py:4", "util.py:1"])

    def test_a_search_the_system_refuses_keeps_the_finding(self):
        real = gitutil.run

        def run(args, **kwargs):
            if args[0] == "grep":
                raise OSError(7, "Argument list too long")
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", run):
            kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(refuted, [])
        self.assertEqual(kept[0]["file"], "app.py.bak-1")

    def test_an_edited_neighbour_does_not_hide_the_line(self):
        kept, refuted = self._settle(_finding("svc.py.bak-1", 3))
        self.assertEqual(refuted, [])
        self.assertEqual((kept[0]["file"], kept[0]["line_start"]),
                         ("svc.py", 3))

    def test_a_path_prefix_is_no_backup(self):
        kept, refuted = self._settle(_finding("conf.py", 1))
        self.assertEqual(kept, [])
        self.assertIn("too short to tell a copy by", refuted[0]["reason"])

    def test_evidence_with_backslashes_moves_too(self):
        finding = _finding("legacy/util.py", 2)
        finding["evidence"] = ["legacy\\util.py:2", "util.py:1"]
        kept, _refuted = self._settle(finding)
        self.assertEqual(kept[0]["evidence"], ["app.py:4", "util.py:1"])

    def test_a_search_cut_short_keeps_the_finding(self):
        with mock.patch.object(findings_mod, "_COPY_FILES", 0, create=True):
            kept, refuted = self._settle(_finding("app.py.bak-1", 2))
        self.assertEqual(refuted, [])
        self.assertEqual(kept[0]["file"], "app.py.bak-1")

    def test_a_drop_for_a_deleted_file_is_not_the_verifiers(self):
        from radarhound import compare as compare_mod

        _kept, refuted = self._settle(_finding("old.py", 2))
        self.assertEqual(refuted[0]["deleted_file"], "old.py")
        self.assertEqual(
            compare_mod.stored_findings({"refuted": refuted}), [])

    def test_a_dated_copy_is_still_a_backup(self):
        for name in ("a.py.bak", "a.py-old", "a.py~", "a.py.20240101",
                     "a.py.2024-01-01", "a.py_backup_240101"):
            match = findings_mod._BACKUP_NAME.match(name)
            self.assertEqual(match and match.group(1), "a.py", name)
        for name in ("a.py", "conf.py", "a_old.py"):
            self.assertIsNone(findings_mod._BACKUP_NAME.match(name), name)

    def test_a_drop_for_a_deleted_file_rules_nothing_out(self):
        _kept, refuted = self._settle(_finding("old.py", 2))
        later = _finding("old.py", 2)
        findings_mod.attach_ruled_out([later], {"r1": {"refuted": refuted}})
        self.assertNotIn("ruled_out", later)

    def test_a_question_says_its_finding_went_with_the_file(self):
        from radarhound import output as output_mod

        finding = dict(_finding("old.py", 2), question=1)
        _kept, refuted = self._settle(finding)
        self.assertEqual(
            output_mod._question_outcome({}, 1, {"refuted": refuted}),
            "dropped with its deleted file: Handle left open")

    def test_a_programming_error_is_not_hidden(self):
        with mock.patch.object(findings_mod, "_live_copy",
                               side_effect=AttributeError("boom")):
            with self.assertRaises(AttributeError):
                self._settle(_finding("app.py.bak-1", 2))

    def test_a_short_line_past_the_cap_is_still_refused(self):
        with mock.patch.object(findings_mod, "_COPY_FILES", 1):
            kept, refuted = self._settle(_finding("tiny.py", 2))
        self.assertEqual(kept, [])
        self.assertIn("too short to tell a copy by", refuted[0]["reason"])

    def test_a_cap_that_every_hit_fits_in_still_refuses(self):
        with mock.patch.object(findings_mod, "_COPY_FILES", 1):
            kept, refuted = self._settle(_finding("edge.py", 2))
        self.assertEqual(kept, [])
        self.assertIn(findings_mod._NO_COPY, refuted[0]["reason"])

    def test_a_line_twice_in_the_original_is_not_placed(self):
        kept, refuted = self._settle(_finding("dup.py.bak-1", 3))
        self.assertEqual((kept, len(refuted)), ([], 1))

    def test_a_backup_of_a_file_that_is_gone_is_refused(self):
        kept, refuted = self._settle(_finding("lost.py.bak-1", 3))
        self.assertEqual(kept, [])
        self.assertIn(findings_mod._NO_COPY, refuted[0]["reason"])

    def test_evidence_with_a_dot_prefix_moves_too(self):
        finding = _finding("legacy/util.py", 2)
        finding["evidence"] = ["./legacy/util.py:2", "../legacy/util.py:2"]
        kept, _refuted = self._settle(finding)
        self.assertEqual(kept[0]["evidence"],
                         ["app.py:4", "../legacy/util.py:2"])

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
        report = next((self.repo / ".radarhound" / "reviews").glob(
            "*.md")).read_text(encoding="utf-8")
        self.assertIn("## Dropped with a deleted file\n\n- Index past the end",
                      report)
        self.assertIn("## Refuted by the verifier\n\n(none)\n", report)


if __name__ == "__main__":
    unittest.main()
