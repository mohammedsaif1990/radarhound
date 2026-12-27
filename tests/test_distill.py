"""Distillation: ops applied, invalid ops dropped, failures stay (B2)."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import distill as distill_mod
from radarhound import feedback as feedback_mod
from radarhound import lessons as lessons_mod
from radarhound.cli import main
from radarhound.config import default_config
from radarhound.engines.fake import FakeEngine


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-distill-")).resolve()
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


class LessonLabelTest(unittest.TestCase):
    def test_it_names_the_words_and_the_findings(self):
        batch = [dict(_item("fixed", "a.py", 0), fp="fp0"),
                 dict(_item("fixed", "a.py", 1), fp="fp1"),
                 dict(_item("fixed", "a.py", 2), source="manual"),
                 dict(_item("fixed", "a.py", 3), fp="fp0")]
        label = distill_mod._lesson_label(
            'Check the "lock" before every write to the jobs table here.',
            batch, [0, 1, 2, 3])
        self.assertEqual(
            label, "\"Check the 'lock' before every write to the ...\", "
            "learned from finding fp0, finding fp1, a lesson added by hand")

    def test_more_than_three_are_counted(self):
        batch = [dict(_item("fixed", "a.py", n), fp="fp%d" % n)
                 for n in range(5)]
        self.assertTrue(distill_mod._lesson_label("x", batch, range(5))
                        .endswith("finding fp2 and 2 more"))


def _item(kind, path, index, severity="Major"):
    return {
        "ts": "2026-01-01T00:00:00+00:00",
        "kind": kind,
        "fp": None,
        "file": path,
        "title": "Title %d" % index,
        "body": "Body %d" % index,
        "severity": severity,
        "reason": "reason %d" % index,
        "source": "app!301#%d" % index,
        "lessons": [],
        "distilled": False,
    }


def _base_lesson(lid="L1", kind="check", scope=None, text="Watch it."):
    return {
        "id": lid,
        "kind": kind,
        "scope": list(scope) if scope is not None else ["**/sync/**"],
        "text": text,
        "source": ["app!300#0"],
        "hits": 0,
        "accepted": 0,
        "declined": 0,
        "miss_catches": 0,
        "created": "2026-01-01T00:00:00+00:00",
        "last_used": "2026-01-01T00:00:00+00:00",
        "retired": False,
    }


def _write_passing_canary(repo, name="fake"):
    import json as _json
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    path = repo / ".radarhound" / "canary.json"
    entry = {"engine": name, "find": True, "write_blocked": True,
             "shell_blocked": True, "effort_names": [],
             "seconds": 0.1, "help_excerpt": "",
             "ts": "2026-01-01T00:00:00+00:00",
             "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}
    try:
        existing = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        existing = {}
    existing[name] = entry
    path.write_text(_json.dumps(existing), encoding="utf-8")


class DistillTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _setup(self.repo)
        _write_passing_canary(self.repo, "fake")

    def _run(self, items, lesson_rows, answer, batch=40):
        feedback_mod.save_feedback(self.repo, items)
        lessons_mod.save_lessons(self.repo, lesson_rows)
        cfg = default_config()
        cfg.distill_batch = batch
        err = io.StringIO()
        with redirect_stderr(err):
            summary = distill_mod.run_distillation(
                self.repo, cfg, engine=FakeEngine(responses={"*": answer}))
        return summary, err.getvalue()

    def test_add_strengthen_edit_skip_applied(self):
        items = [_item("accepted", "app/sync/a.py", 0),
                 _item("miss", "app/sync/b.py", 1),
                 _item("declined", "app/ui/c.py", 2),
                 _item("accepted", "app/other/d.py", 3)]
        lessons = [_base_lesson()]
        answer = "\n".join([
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["**/sync/**"], "text": "Flush sync writes.",
                        "items": [0]}),
            json.dumps({"op": "strengthen", "id": "L1", "items": [1]}),
            json.dumps({"op": "edit", "id": "L1",
                        "text": "Watch it, closely.", "items": [0]}),
            json.dumps({"op": "skip", "items": [2, 3]}),
            json.dumps({"done": True}),
        ])
        summary, _err = self._run(items, lessons, answer)
        self.assertEqual(summary["distilled"], 4)
        self.assertEqual(summary["added"], 1)
        self.assertEqual(summary["strengthened"], 1)
        self.assertEqual(summary["edited"], 1)
        self.assertEqual(summary["skipped"], 1)
        loaded = lessons_mod.load_lessons(self.repo)
        self.assertEqual(len(loaded), 2)
        new = lessons_mod.get_lesson(loaded, "L2")
        self.assertEqual(new["kind"], "check")
        self.assertEqual(new["scope"], ["**/sync/**"])
        self.assertIn("app!301#0", new["source"])
        old = lessons_mod.get_lesson(loaded, "L1")
        self.assertEqual(old["text"], "Watch it, closely.")
        self.assertEqual(old["miss_catches"], 1)
        self.assertIn("app!301#1", old["source"])
        for item in feedback_mod.load_feedback(self.repo):
            self.assertTrue(item["distilled"])

    def test_a_lesson_changed_while_it_runs_stays_changed(self):
        # #452: the save at the end wrote the list read at the start.
        feedback_mod.save_feedback(
            self.repo, [_item("accepted", "app/sync/a.py", 0)])
        lessons_mod.save_lessons(self.repo, [_base_lesson()])
        answer = "\n".join([
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["**/sync/**"], "text": "Flush sync writes.",
                        "items": [0]}), json.dumps({"done": True})])

        def meanwhile(*_args):
            lessons = lessons_mod.load_lessons(self.repo)
            lessons[0]["retired"] = "by hand"
            lessons.append(_base_lesson("L2", text="Added by hand."))
            lessons_mod.save_lessons(self.repo, lessons)
            return answer

        with redirect_stderr(io.StringIO()):
            distill_mod.run_distillation(
                self.repo, default_config(),
                engine=FakeEngine(responses=meanwhile))
        loaded = lessons_mod.load_lessons(self.repo)
        self.assertEqual(
            [(item["id"], item["text"], item["retired"]) for item in loaded],
            [("L1", "Watch it.", "by hand"),
             ("L2", "Added by hand.", False),
             ("L3", "Flush sync writes.", False)])

    def test_items_wait_until_their_lessons_are_saved(self):
        lesson = _base_lesson()
        items = [_item("accepted", "app/sync/a.py", 0)]
        answer = "\n".join([
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["**/sync/**"], "text": "Flush sync writes.",
                        "items": [0]}), json.dumps({"done": True})])
        feedback_mod.save_feedback(self.repo, items)
        lessons_mod.save_lessons(self.repo, [lesson])
        engine = FakeEngine(responses={"*": answer})
        for broken in ((lessons_mod, "save_lessons"),
                       (feedback_mod, "save_distilled")):
            with self.subTest(broken=broken[1]):
                with mock.patch.object(*broken, side_effect=OSError("full")):
                    with self.assertRaises(OSError):
                        distill_mod.run_distillation(
                            self.repo, default_config(), engine=engine)
                self.assertEqual(feedback_mod.load_feedback(self.repo), items)
                self.assertEqual(lessons_mod.load_lessons(self.repo), [lesson])
        summary, _err = self._run(items, [lesson], answer)
        self.assertEqual((summary["distilled"], summary["added"]), (1, 1))

    def test_scope_keeps_the_patterns_its_findings_back(self):
        # #139: one pattern of the list matches no source file. The lesson
        # is kept on the patterns that do, and the message names the one
        # left out instead of saying the whole list matched nothing.
        items = [_item("accepted", "app/jobs.py", 0)]
        answer = "\n".join([
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["app/jobs.py", "app/locks.py"],
                        "text": "Hold the lock.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["app/x.py", "app/y/**"],
                        "text": "Nothing here.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check", "scope": None,
                        "text": "No list.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check", "scope": ["app/*", 3],
                        "text": "Not text.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["app/jobs.py", "app/jobs.py", "a/x.py",
                                  "b/**"],
                        "text": "Twice.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["app/*", "app/*"],
                        "text": "Twice, all match.", "items": [0]}),
            json.dumps({"done": True}),
        ])
        summary, err = self._run(items, [], answer)
        self.assertEqual(summary["added"], 3)
        self.assertEqual(lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L3")["scope"], ["app/*"])
        loaded = lessons_mod.load_lessons(self.repo)
        new = lessons_mod.get_lesson(loaded, "L1")
        self.assertEqual(new["scope"], ["app/jobs.py"])
        self.assertEqual(lessons_mod.get_lesson(loaded, "L2")["scope"],
                         ["app/jobs.py"])
        self.assertIn('a proposed lesson ("Not text.", learned from '
                      "app!301#0) was not saved: its file pattern "
                      "['app/*', 3] is not a list of patterns", err)
        self.assertIn("saved without the file patterns 'a/x.py', 'b/**': "
                      "they match none of the files it was learned from "
                      "(app/jobs.py); it covers 'app/jobs.py'", err)
        # #253: the note names the lesson and what it was learned from.
        self.assertIn('lesson L1 ("Hold the lock.", learned from '
                      'app!301#0) was saved without the file pattern '
                      "'app/locks.py': it matches none of the files it was "
                      "learned from (app/jobs.py); it covers 'app/jobs.py'",
                      err)
        self.assertIn("its file patterns 'app/x.py', 'app/y/**' match none "
                      "of the files it was learned from (app/jobs.py)", err)
        self.assertIn('a proposed lesson ("No list.", learned from '
                      "app!301#0) was not saved: its file pattern None is "
                      "not a list of patterns", err)
        self.assertNotIn("['app/jobs.py'", err)

    def test_invalid_ops_dropped_with_stderr(self):
        items = [_item("accepted", "app/sync/a.py", 0)]
        lessons = [_base_lesson()]
        answer = "\n".join([
            json.dumps({"op": "add", "kind": "hint", "scope": [],
                        "text": "Bad kind.", "items": [0]}),
            json.dumps({"op": "add", "kind": "check", "scope": [],
                        "text": "", "items": [0]}),
            json.dumps({"op": "add", "kind": "check",
                        "scope": ["**/nowhere/**"], "text": "No file.",
                        "items": [0]}),
            json.dumps({"op": "strengthen", "id": "L9", "items": [0]}),
            json.dumps({"op": "strengthen", "id": "L1", "items": [7]}),
            json.dumps({"op": "strengthen", "id": "L1", "items": [0, 9]}),
            json.dumps({"op": "add", "kind": "check", "scope": [],
                        "text": ["a"], "items": [0]}),
            json.dumps({"op": "edit", "id": "L1", "text": None,
                        "items": [0]}),
            json.dumps({"op": "retire", "id": "L9", "why": "x",
                        "items": [0]}),
            json.dumps({"op": "retire", "id": "L1", "why": " ",
                        "items": [0]}),
            json.dumps({"op": "merge", "items": [0]}),
            json.dumps({"op": "skip", "items": [0]}),
            json.dumps({"done": True}),
        ])
        summary, err = self._run(items, lessons, answer)
        self.assertEqual(summary["added"], 0)
        self.assertEqual(summary["strengthened"], 0)
        self.assertEqual(summary["skipped"], 1)
        # #100: each drop says in plain words what was not saved and why.
        self.assertNotIn("dropping", err)
        self.assertIn('a proposed lesson ("Bad kind.", learned from '
                      "app!301#0) was not saved: its kind 'hint' is "
                      "not one of check, fact, suppress", err)
        self.assertIn('a proposed lesson ("no text", learned from '
                      'app!301#0) was not saved: its text is empty',
                      err)
        self.assertIn('a proposed lesson ("No file.", learned from '
                      'app!301#0) was not saved: its file pattern '
                      "'**/nowhere/**' matches none of the files it was "
                      "learned from (app/sync/a.py)", err)
        self.assertIn("a proposed strengthen of lesson 'L9' was not saved: "
                      "there is no such lesson", err)
        self.assertIn("a proposed lesson change was not saved: its items "
                      "must be a list of finding numbers from 0 to 0 "
                      "(items [7])", err)
        self.assertIn("from 0 to 0 (items [0, 9])", err)
        self.assertIn('a proposed lesson ("no text", learned from '
                      "app!301#0) was not saved: its text is not "
                      "text (list)", err)
        self.assertIn("a proposed edit of lesson 'L1' was not saved: its "
                      "text is not text (NoneType)", err)
        self.assertIn("lesson 'L9' was not retired: there is no such "
                      "lesson, or it is retired already", err)
        self.assertIn("lesson 'L1' was not retired: no reason was given",
                      err)
        self.assertIn("an unknown lesson action 'merge' was ignored", err)
        self.assertEqual(len(lessons_mod.load_lessons(self.repo)), 1)

    def test_a_failed_batch_says_why_scrubbed(self):
        # #117: the raw head of stderr, unscrubbed and with no exit code.
        from radarhound.engines import EngineResult

        class _Failing(FakeEngine):
            def run(self, *args, **kwargs):
                return EngineResult(
                    text="", seconds=0.1, rc=1,
                    stderr_tail="starting\nError: auth failed "
                                "(api_key=sk-abcdefgh12345)\n")

        feedback_mod.save_feedback(
            self.repo, [_item("accepted", "app/a.py", 0)])
        lessons_mod.save_lessons(self.repo, [_base_lesson()])
        out = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            summary = distill_mod.run_distillation(
                self.repo, default_config(),
                engine=_Failing(responses={"*": ""}))
        self.assertEqual(summary["first_error"],
                         "exit 1: Error: auth failed (api_key=***")
        self.assertNotIn("sk-abcdefgh12345", out.getvalue())
        record = json.loads((self.repo / ".radarhound" / "calls.jsonl")
                            .read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(record["error"],
                         "exit 1: Error: auth failed (api_key=***")

    def test_a_raised_call_and_a_missing_done_line_are_named(self):
        # #117 review: a call that raised is not "exit 1", and a clean
        # exit with no done line still records why the batch failed.
        class _Raising(FakeEngine):
            def run(self, *args, **kwargs):
                raise RuntimeError("engine 'x' executable not found")

        for engine, want in (
                (_Raising(responses={"*": ""}),
                 "could not run: engine 'x' executable not found"),
                (FakeEngine(responses={"*": '{"op":"skip","items":[0]}'}),
                 "the answer had no done line")):
            feedback_mod.save_feedback(
                self.repo, [_item("accepted", "app/a.py", 0)])
            lessons_mod.save_lessons(self.repo, [_base_lesson()])
            out = io.StringIO()
            from contextlib import redirect_stdout
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                summary = distill_mod.run_distillation(
                    self.repo, default_config(), engine=engine)
            self.assertEqual(summary["first_error"], want)
            self.assertIn("run `rh canary", out.getvalue())
            record = json.loads(
                (self.repo / ".radarhound" / "calls.jsonl")
                .read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(record["error"], want)

    def test_a_failing_engine_stops_the_batches_left(self):
        from contextlib import redirect_stdout

        cfg = default_config()
        cfg.distill_batch = 1
        cfg.engine_fail_streak = 2
        feedback_mod.save_feedback(
            self.repo, [_item("accepted", "app/a%d.py" % index, index)
                        for index in range(5)])
        lessons_mod.save_lessons(self.repo, [])
        engine = FakeEngine(responses={"*": ""})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            summary = distill_mod.run_distillation(
                self.repo, cfg, engine=engine)
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(summary["failed"], 2)
        self.assertEqual(summary["not_tried"], 3)
        self.assertIn("distilled 0 items in 2 batches: ", out.getvalue())
        # #360: the line after it does not claim that lessons were made.
        self.assertEqual(
            out.getvalue().splitlines()[-1],
            "  this took 2 engine calls (fake); no batch worked, so the "
            "verdicts stay collected")
        self.assertIn("calls.jsonl); 3 batches not tried: engine failing: "
                      "2 calls in a row failed", out.getvalue())
        self.assertFalse(any(
            item["distilled"]
            for item in feedback_mod.load_feedback(self.repo)))

    def test_a_call_that_worked_names_the_lessons_file(self):
        from contextlib import redirect_stdout

        out = io.StringIO()
        with redirect_stdout(out):
            self._run([_item("declined", "app/a.py", 0)], [],
                      '{"op":"skip","items":[0]}\n{"done": true}\n')
        self.assertEqual(
            out.getvalue().splitlines()[-1],
            "  this took 1 engine call (fake); verdicts, declines included, "
            "feed the lessons in %s" % lessons_mod.lessons_md_path(self.repo))

    def test_failed_call_leaves_batch_undistilled(self):
        from contextlib import redirect_stdout

        items = [_item("accepted", "app/zero.py", 0),
                 _item("accepted", "app/one.py", 1)]

        def respond(task, workdir, tools, model, effort):
            if "Title 0" in task:
                return '{"done": true}\n'
            return '{"op":"skip","items":[0]}\n'

        cfg = default_config()
        cfg.distill_batch = 1
        feedback_mod.save_feedback(self.repo, items)
        lessons_mod.save_lessons(self.repo, [])
        out = io.StringIO()
        with redirect_stdout(out):
            summary = distill_mod.run_distillation(
                self.repo, cfg, engine=FakeEngine(responses=respond))
        self.assertEqual(summary["distilled"], 1)
        flags = [item["distilled"]
                 for item in feedback_mod.load_feedback(self.repo)]
        self.assertEqual(flags, [True, False])
        # #360: one batch worked, so the line names the lessons file.
        self.assertIn("1 batches failed", out.getvalue())
        self.assertEqual(
            out.getvalue().splitlines()[-1],
            "  this took 2 engine calls (fake); verdicts, declines included, "
            "feed the lessons in %s" % lessons_mod.lessons_md_path(self.repo))

    def test_miss_credited_as_miss_catches(self):
        items = [_item("miss", "app/sync/a.py", 0)]
        lessons = [_base_lesson()]
        answer = "\n".join([
            json.dumps({"op": "strengthen", "id": "L1", "items": [0]}),
            json.dumps({"done": True}),
        ])
        self._run(items, lessons, answer)
        old = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(old["miss_catches"], 1)

    def test_declined_confirming_suppress_adds_accepted(self):
        items = [_item("declined", "app/ui/a.py", 0)]
        lessons = [_base_lesson("L1", kind="suppress", scope=["**/ui/**"],
                                text="Team skips this.")]
        answer = "\n".join([
            json.dumps({"op": "strengthen", "id": "L1", "items": [0]}),
            json.dumps({"done": True}),
        ])
        self._run(items, lessons, answer)
        old = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(old["accepted"], 1)

    def test_retire_suppress_on_accepted_items(self):
        items = [_item("accepted", "app/ui/a.py", 0)]
        lessons = [_base_lesson("L1", kind="suppress", scope=["**/ui/**"],
                                text="Team skips this.")]
        answer = "\n".join([
            json.dumps({"op": "retire", "id": "L1", "items": [0],
                        "why": "the team always skips it"}),
            json.dumps({"done": True}),
        ])
        self._run(items, lessons, answer)
        old = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertEqual(old["retired"], "distill: the team always skips it")

    def test_retire_citing_declined_item_dropped(self):
        items = [_item("declined", "app/ui/a.py", 0)]
        lessons = [_base_lesson("L1", kind="suppress", scope=["**/ui/**"],
                                text="Team skips this.")]
        answer = "\n".join([
            json.dumps({"op": "retire", "id": "L1", "items": [0],
                        "why": "nope"}),
            json.dumps({"done": True}),
        ])
        summary, err = self._run(items, lessons, answer)
        old = lessons_mod.get_lesson(
            lessons_mod.load_lessons(self.repo), "L1")
        self.assertFalse(old["retired"])
        self.assertIn("lesson 'L1' was not retired: the findings it cites "
                      "are ones the lesson would not have hidden", err)


if __name__ == "__main__":
    unittest.main()
