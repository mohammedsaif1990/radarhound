"""Lessons store: add/list/show/retire, numbering, md, retirement (B2)."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import lessons as lessons_mod
from radarhound.cli import main


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-lessons-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _setup(repo):
    old_cwd = Path.cwd()
    os.chdir(repo)
    main(["init"])
    os.chdir(old_cwd)


def _lesson(lid, kind="check", scope=None, hits=0, accepted=0, declined=0,
            misses=0, retired=False, text="Some lesson text here."):
    return {
        "id": lid,
        "kind": kind,
        "scope": list(scope) if scope is not None else [],
        "text": text,
        "source": ["manual"],
        "hits": hits,
        "accepted": accepted,
        "declined": declined,
        "miss_catches": misses,
        "created": "2026-01-01T00:00:00+00:00",
        "last_used": "2026-01-01T00:00:00+00:00",
        "retired": retired,
    }


class LessonsStoreTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _setup(self.repo)

    def test_add_numbers_ids_from_one(self):
        first = lessons_mod.add_lesson(
            self.repo, "check", ["**/sync/**"], "Watch the sync path.")
        second = lessons_mod.add_lesson(
            self.repo, "suppress", [], "No Safe Args here.")
        self.assertEqual(first["id"], "L1")
        self.assertEqual(second["id"], "L2")
        loaded = lessons_mod.load_lessons(self.repo)
        self.assertEqual([item["id"] for item in loaded], ["L1", "L2"])

    def test_add_after_retire_keeps_numbering(self):
        lessons_mod.add_lesson(self.repo, "check", [], "First.")
        lessons = lessons_mod.load_lessons(self.repo)
        lessons[0]["retired"] = "stale"
        lessons_mod.save_lessons(self.repo, lessons)
        third = lessons_mod.add_lesson(self.repo, "fact", [], "Second.")
        self.assertEqual(third["id"], "L2")

    def test_add_rejects_bad_kind_and_long_text(self):
        with self.assertRaises(ValueError):
            lessons_mod.add_lesson(self.repo, "hint", [], "x")
        with self.assertRaises(ValueError):
            lessons_mod.add_lesson(self.repo, "check", [], "")
        with self.assertRaises(ValueError):
            lessons_mod.add_lesson(self.repo, "check", [], "x" * 301)

    def test_lessons_md_sections(self):
        lessons_mod.add_lesson(
            self.repo, "check", ["**/sync/**"], "Watch the sync path.")
        lessons_mod.add_lesson(
            self.repo, "suppress", [], "No Safe Args requests.")
        lessons_mod.add_lesson(self.repo, "fact", ["app/**"], "Totals win.")
        md = (self.repo / ".radarhound" / "memory"
              / "lessons.md").read_text(encoding="utf-8")
        for section in ("## Checks", "## Suppressions", "## Facts",
                        "## Retired"):
            self.assertIn(section, md)
        self.assertIn("- **L1** [**/sync/**] Watch the sync path.", md)
        self.assertIn("- **L2** [all] No Safe Args requests.", md)
        self.assertIn("(used 0, +0 / -0)", md)

    def test_retired_section_lists_reasons(self):
        lessons_mod.add_lesson(self.repo, "check", [], "Old rule.")
        lessons = lessons_mod.load_lessons(self.repo)
        lessons[0]["retired"] = "stale reason"
        lessons_mod.save_and_regenerate(self.repo, lessons)
        md = (self.repo / ".radarhound" / "memory"
              / "lessons.md").read_text(encoding="utf-8")
        self.assertIn("## Retired", md)
        self.assertIn("L1", md)
        self.assertIn("stale reason", md)

    def test_check_retires_at_ten_hits_zero_usefulness(self):
        lessons = [_lesson("L1", hits=10, accepted=2, declined=2)]
        self.assertEqual(lessons_mod.check_retirement(lessons), 1)
        self.assertEqual(
            lessons[0]["retired"], "usefulness <= 0 after 10 uses")

    def test_check_below_ten_hits_stays(self):
        lessons = [_lesson("L1", hits=9, accepted=0, declined=0)]
        self.assertEqual(lessons_mod.check_retirement(lessons), 0)
        self.assertFalse(lessons[0]["retired"])

    def test_check_positive_usefulness_stays(self):
        lessons = [_lesson("L1", hits=12, accepted=3, declined=1)]
        self.assertEqual(lessons_mod.check_retirement(lessons), 0)
        self.assertFalse(lessons[0]["retired"])

    def test_suppress_never_retires_on_usefulness(self):
        lessons = [_lesson("L1", kind="suppress", hits=12,
                           accepted=0, declined=0)]
        self.assertEqual(lessons_mod.check_retirement(lessons), 0)
        self.assertFalse(lessons[0]["retired"])

    def test_fact_never_retires_on_usefulness(self):
        lessons = [_lesson("L1", kind="fact", hits=50,
                           accepted=0, declined=0)]
        self.assertEqual(lessons_mod.check_retirement(lessons), 0)
        self.assertFalse(lessons[0]["retired"])

    def test_usefulness_counts_misses(self):
        lesson = _lesson("L1", accepted=1, declined=2, misses=2)
        self.assertEqual(lessons_mod.usefulness(lesson), 1)

    def test_sources_mrs_parses_both_forms(self):
        lesson = _lesson("L1")
        lesson["source"] = ["app!301#0", "app!305#n12", "fp:abcdef01",
                            "manual"]
        self.assertEqual(lessons_mod.sources_mrs(lesson), {301, 305})

    def test_sources_mrs_reads_a_pull_request(self):
        lesson = _lesson("L1")
        lesson["source"] = ["app#12#n5", "c#app!10#1", "fp:abcdef01"]
        self.assertEqual(lessons_mod.sources_mrs(lesson), {10, 12})

    def test_sources_mrs_empty_without_mrs(self):
        lesson = _lesson("L1")
        lesson["source"] = ["fp:abcdef01", "manual"]
        self.assertEqual(lessons_mod.sources_mrs(lesson), set())


class LessonsCliTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _setup(self.repo)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def _run(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(argv)
        return code, out.getvalue()

    def test_add_list_show_retire_round_trip(self):
        code, out = self._run(["lessons", "add", "--kind", "check",
                               "--scope", "**/sync/**",
                               "--text", "Watch the sync path."])
        self.assertEqual(code, 0)
        self.assertIn("L1", out)
        code, out = self._run(["lessons", "list"])
        self.assertEqual(code, 0)
        self.assertIn("L1", out)
        self.assertIn("Watch the sync path.", out)
        code, out = self._run(["lessons", "show", "L1"])
        self.assertEqual(code, 0)
        shown = json.loads(out)
        self.assertEqual(shown["id"], "L1")
        self.assertEqual(shown["kind"], "check")
        code, out = self._run(
            ["lessons", "retire", "L1", "--reason", "no longer true"])
        self.assertEqual(code, 0)
        lesson = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(lesson["retired"], "no longer true")
        code, out = self._run(["lessons", "list"])
        self.assertNotIn("L1", out)
        code, out = self._run(["lessons", "list", "--all"])
        self.assertIn("L1", out)

    def test_replace_keeps_the_kind_and_the_scope(self):
        self._run(["lessons", "add", "--kind", "fact", "--scope", "app/**",
                   "--text", "The field is required everywhere."])
        code, out = self._run(["lessons", "replace", "L1", "--text",
                               "The field is optional on the web."])
        self.assertEqual((code, out), (0, "replaced L1 by L2\n"))
        old, new = lessons_mod.load_lessons(self.repo)
        self.assertEqual(old["retired"], "replaced by L2")
        self.assertEqual(
            [new[key] for key in ("id", "kind", "scope", "text", "retired")],
            ["L2", "fact", ["app/**"], "The field is optional on the web.",
             False])

    def test_replace_refuses_what_it_cannot_replace(self):
        self._run(["lessons", "add", "--kind", "fact", "--text", "Old."])
        self._run(["lessons", "add", "--kind", "fact", "--text", "Gone."])
        self._run(["lessons", "retire", "L2", "--reason", "x"])
        before = lessons_mod.load_lessons(self.repo)
        for lesson_id, text, why in (("L9", "New.", "unknown lesson: L9"),
                                     ("L2", "New.", "retired lesson: L2"),
                                     ("L1", "", "must be 1-300 chars")):
            err = io.StringIO()
            with self.subTest(why), redirect_stderr(err):
                code, _out = self._run(
                    ["lessons", "replace", lesson_id, "--text", text])
                self.assertEqual(code, 2)
                self.assertIn(why, err.getvalue())
        self.assertEqual(lessons_mod.load_lessons(self.repo), before)

    def test_list_cites_from(self):
        self._run(["lessons", "add", "--kind", "check",
                   "--text", "Old rule."])
        self._run(["lessons", "add", "--kind", "check",
                   "--text", "New rule."])
        lessons = lessons_mod.load_lessons(self.repo)
        for lesson, source in zip(lessons, [["app!301#0"], ["app!310#2"]]):
            lesson["source"] = source
        lessons_mod.save_and_regenerate(self.repo, lessons)
        code, out = self._run(["lessons", "list", "--cites-from", "305"])
        self.assertEqual(code, 0)
        self.assertNotIn("L1", out)
        self.assertIn("L2", out)

    def test_show_unknown_id_exits_2(self):
        self.assertEqual(self._run(["lessons", "show", "L9"])[0], 2)

    def test_retire_keeps_a_reason_and_wants_one(self):
        self._run(["lessons", "add", "--kind", "fact", "--text", "Old."])
        self._run(["lessons", "replace", "L1", "--text", "New."])
        before = lessons_mod.load_lessons(self.repo)
        for lesson_id, reason, why in (
                ("L1", "other", "retired lesson: L1"),
                ("L2", " ", "--reason is empty")):
            err = io.StringIO()
            with self.subTest(why), redirect_stderr(err):
                code, _out = self._run(
                    ["lessons", "retire", lesson_id, "--reason", reason])
                self.assertEqual(code, 2)
                self.assertIn(why, err.getvalue())
        self.assertEqual(lessons_mod.load_lessons(self.repo), before)

    def test_retire_unknown_id_exits_2(self):
        self.assertEqual(
            self._run(["lessons", "retire", "L9",
                       "--reason", "x"])[0], 2)


if __name__ == "__main__":
    unittest.main()
