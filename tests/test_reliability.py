"""B5: reliability of a review and of an eval run (fake engines, temp repos)."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import calllog as calllog_mod
from radarhound import config as config_mod
from radarhound.chunking import Chunk
from radarhound.engines import EngineResult
from radarhound.engines.fake import FakeEngine
from radarhound.passes import hunt as hunt_mod
from radarhound.passes import verify as verify_mod
from radarhound.scope import ChangedFile, Scope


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b5-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-b", "feat")
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "head change")
    head = _git(repo, "rev-parse", "HEAD").strip()
    return repo, base, head


def _scope_for(files):
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path=p, added=5, deleted=0, status="M")
               for p in files],
    )


def _cfg(**overrides):
    cfg = config_mod.default_config()
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _finding(file="a.py", line=3, title="Some defect", severity="Major",
             evidence=None):
    return {
        "severity": severity,
        "category": "state bookkeeping",
        "file": file,
        "line_start": line,
        "line_end": line + 1,
        "title": title,
        "body": "body",
        "trigger": "trigger",
        "evidence": (evidence if isinstance(evidence, list)
                     else [evidence or ("%s:%d" % (file, line))]),
    }


def _answer(*findings, done=True):
    lines = [json.dumps(f) for f in findings]
    if done:
        lines.append(json.dumps({"done": True, "files_read": 1}))
    return "\n".join(lines)


class _RcEngine:
    """Fake engine returning canned (text, rc) per call."""

    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.calls = []
        self.name = name
        self.spec = {"model": "m-%s" % name, "effort": "e-%s" % name}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        self.calls.append({
            "task": task, "workdir": str(workdir), "tools": tools,
            "model": model, "effort": effort,
        })
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


class ConfigB5Test(unittest.TestCase):
    def test_verify_reserve_defaults_and_template(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.verify_reserve_pct, 25)
        self.assertFalse(cfg.related_code)
        import tomllib

        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data.get("verify_reserve_pct"), 25)
        self.assertEqual(data.get("related_code"), False)
        self.assertIn("related-code pack in hunt tasks", config_mod.DEFAULT_TOML)
        self.assertIn("verify_reserve_pct", config_mod.DEFAULT_TOML)

    def test_default_config_no_pack(self):
        from radarhound.passes import hunt as hunt_mod

        scope_files = [ChangedFile(path="a.py", added=1, deleted=0,
                                   status="M")]
        task = hunt_mod.build_task(["a.py"], "diff", scope_files,
                                   related_text="")
        self.assertNotIn("## Related code", task)


class ParserB5Test(unittest.TestCase):
    def test_pretty_array_fenced_all_parsed_once(self):
        finding = _finding(file="a.py", line=3, title="Pretty defect")
        pretty = json.dumps(finding, indent=2)
        second = _finding(file="a.py", line=5, title="Second defect")
        arr = json.dumps([finding, second])
        fenced = "```json\n%s\n```" % json.dumps(second)
        text = "\n".join([
            pretty,
            arr,
            fenced,
            '{"done": true, "files_read": 2}',
        ])
        out = hunt_mod.parse_findings(text, {"a.py"})
        by_title = sorted(f["title"] for f in out)
        self.assertEqual(by_title, ["Pretty defect", "Second defect"])
        self.assertEqual(len(out), 2)

    def test_line_and_pretty_duplicate_once(self):
        finding = _finding(file="a.py", line=3, title="Same defect")
        line = json.dumps(finding)
        pretty = json.dumps(finding, indent=2)
        text = "\n".join([line, pretty, '{"done": true, "files_read": 1}'])
        out = hunt_mod.parse_findings(text, {"a.py"})
        self.assertEqual(len(out), 1)

    def test_pretty_done_counts(self):
        self.assertTrue(hunt_mod._has_done(
            '{\n  "done": true,\n  "files_read": 4\n}'))
        self.assertEqual(hunt_mod.files_read_from_output(
            '{\n  "done": true,\n  "files_read": 4\n}'), 4)


class StatusB5Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-status-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, answers, files=("a.py",)):
        scope = _scope_for(list(files))
        cfg = _cfg(related_code=False)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        engine = _RcEngine(answers)
        budget = budget_mod.Budget(40, 30)
        calls_file = self.tmp / "calls.jsonl"
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, calls_file, "r1", root=None)
        from radarhound import review as review_mod

        status, hf, vf, skipped = review_mod._review_status(chunks, [])
        return chunks, findings, records, status, hf, skipped

    def test_rc1_is_failed_incomplete(self):
        chunks, findings, records, status, hf, skipped = self._run(
            [(json.dumps(_finding()), 1)], files=("a.py",))
        self.assertEqual(status, "incomplete")
        self.assertEqual(len(hf), 1)
        self.assertEqual(hf[0]["chunk"], 1)
        self.assertEqual(hf[0]["reason"], "rc")
        self.assertEqual(chunks[0].hunt["status"], "failed")

    def test_nonjson_nonempty_is_unparsed(self):
        chunks, _f, _r, status, hf, _s = self._run(
            [("just some prose without json", 0)], files=("a.py",))
        self.assertEqual(status, "incomplete")
        self.assertEqual(chunks[0].hunt["status"], "unparsed")
        self.assertEqual(hf[0]["reason"], "unparsed")

    def test_clean_ok_reviewed(self):
        chunks, _f, _r, status, hf, _s = self._run(
            [(_answer(_finding()), 0)], files=("a.py",))
        self.assertEqual(status, "reviewed")
        self.assertEqual(hf, [])
        self.assertEqual(chunks[0].hunt["status"], "ok")

    def test_clean_zero_with_done_is_ok(self):
        chunks, _f, _r, status, _hf, _s = self._run(
            [('{"done": true, "files_read": 1}', 0)], files=("a.py",))
        self.assertEqual(status, "reviewed")
        self.assertEqual(chunks[0].hunt["status"], "ok")


class FallbackB5Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-fb-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _file_answer(self, task):
        for line in task.splitlines():
            if line.startswith("Files: "):
                first = line[len("Files: "):].split(",")[0].strip()
                return _answer(_finding(file=first, line=1,
                                        title="Defect in %s" % first))
        return _answer(_finding())

    def test_failed_chunk_rescued_by_fallback(self):
        from radarhound.passes import hunt as hunt_mod

        files = ["a1.py", "a2.py"]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}

        class FailFirst:
            name = "a"
            spec = {"model": "ma", "effort": "ea"}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                if len(self.calls) == 1:
                    return EngineResult(text="", seconds=0.01, rc=1,
                                        stderr_tail="boom")
                return EngineResult(text=self._ans(task), seconds=0.01,
                                    rc=0, stderr_tail="")

            def _ans(self, task):
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        first = line[len("Files: "):].split(",")[0].strip()
                        return _answer(_finding(file=first, line=1,
                                                title="D in %s" % first))
                return _answer(_finding())

        class Good:
            name = "b"
            spec = {"model": "mb", "effort": "eb"}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        first = line[len("Files: "):].split(",")[0].strip()
                        return EngineResult(
                            text=_answer(_finding(file=first, line=1,
                                                  title="D in %s" % first)),
                            seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(text=_answer(_finding()), seconds=0.01,
                                    rc=0, stderr_tail="")

        eng_a = FailFirst()
        eng_b = Good()
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, eng_a, "a", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None,
            fallback_engines=[("b", eng_b)])
        self.assertEqual(chunks[0].hunt["status"], "ok")
        self.assertEqual(chunks[0].hunt["engine"], "b")
        b_records = [r for r in records if r["engine"] == "b"]
        self.assertTrue(b_records)
        self.assertEqual(b_records[0]["model"], "mb")

    def _hunt_at_once(self, files, engine, budget, fallback=None):
        """Hunt with two calls at a time; the status of each chunk."""
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        hunt_mod.run_hunt(
            chunks, {f: "diff %s" % f for f in files}, _scope_for(files),
            FakeEngine(engine), "a", _cfg(parallel=2, related_code=False),
            self.tmp, budget, self.tmp / "calls.jsonl", "r1", root=None,
            fallback_engines=[("b", FakeEngine(fallback))] if fallback
            else None)
        return [(chunk.hunt["status"], chunk.hunt.get("engine"))
                for chunk in chunks]

    def test_a_failed_call_is_asked_again_while_another_runs(self):
        asked, in_time = threading.Event(), []

        def engine(task, *_):
            if "diff a1.py" in task:
                return ""
            in_time.append(asked.wait(20))
            return _answer()

        def fallback(*_):
            asked.set()
            return _answer()

        self.assertEqual(
            self._hunt_at_once(["a1.py", "a2.py"], engine,
                               budget_mod.Budget(40, 30), fallback),
            [("ok", "b"), ("ok", "a")])
        self.assertEqual(in_time, [True])

    def test_running_calls_count_when_the_budget_is_used_up(self):
        budget = budget_mod.Budget(3, 30)
        noted, in_time = threading.Event(), []
        real = budget.note_outcome

        def note(*args, **kwargs):
            noted.set()
            return real(*args, **kwargs)

        def engine(task, *_):
            if "diff a2.py" in task:
                in_time.append(noted.wait(20))
            return _answer()

        budget.note_outcome = note
        statuses = self._hunt_at_once(
            ["a1.py", "a2.py", "a3.py"], engine, budget)
        self.assertEqual([status for status, _name in statuses],
                         ["ok", "ok", "skipped"])
        self.assertEqual(in_time, [True])

    def test_two_failures_switch_new_chunks_to_fallback(self):
        files = ["f1.py", "f2.py", "f3.py"]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}

        def ans_for(task):
            for line in task.splitlines():
                if line.startswith("Files: "):
                    first = line[len("Files: "):].split(",")[0].strip()
                    return _answer(_finding(file=first, line=1,
                                            title="D %s" % first))
            return _answer(_finding())

        class AlwaysFail:
            name = "a"
            spec = {"model": "ma", "effort": "ea"}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                return EngineResult(text="", seconds=0.01, rc=1,
                                    stderr_tail="x")

        class AlwaysGood:
            name = "b"
            spec = {"model": "mb", "effort": "eb"}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                return EngineResult(text=ans_for(task), seconds=0.01,
                                    rc=0, stderr_tail="")

        eng_a = AlwaysFail()
        eng_b = AlwaysGood()
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, eng_a, "a", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None,
            fallback_engines=[("b", eng_b)])
        # chunk3 goes straight to b (a never sees it a third time).
        self.assertEqual(len(eng_a.calls), 2)
        self.assertEqual(len(eng_b.calls), 3)

    def test_single_engine_no_retry_incomplete(self):
        scope = _scope_for(["a.py"])
        cfg = _cfg(parallel=1, related_code=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = _RcEngine([("", 1)])
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, {"a.py": "diff"}, scope, engine, "a", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None,
            fallback_engines=None)
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(chunks[0].hunt["status"], "failed")


class ReserveB5Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-rsv-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _file_engine(self):
        class E:
            name = "fake"
            spec = {}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        first = line[len("Files: "):].split(",")[0].strip()
                        return EngineResult(
                            text=_answer(_finding(file=first, line=1,
                                                  title="D %s" % first)),
                            seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(text=_answer(_finding()), seconds=0.01,
                                    rc=0, stderr_tail="")

        return E()

    def test_calls_reserve_leaves_verify_share(self):
        files = ["f%d.py" % i for i in range(8)]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False, max_calls_per_review=8,
                   verify_reserve_pct=25)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        engine = self._file_engine()
        budget = budget_mod.Budget(8, 30)
        findings, hunt_records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None)
        self.assertEqual(len(hunt_records), 6)
        from radarhound import review as review_mod

        status, hf, vf, skipped = review_mod._review_status(chunks, [])
        self.assertEqual(skipped, [7, 8])
        self.assertEqual(status, "incomplete")
        kept, refuted, verify_records = verify_mod.run_verify(
            findings, "light", engine, "fake", cfg, self.tmp, budget,
            self.tmp / "calls.jsonl", "r1")
        self.assertEqual(len(verify_records), 2)

    def test_time_reserve_skips_late_chunks(self):
        files = ["f%d.py" % i for i in range(4)]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False, max_calls_per_review=40,
                   max_minutes=20, verify_reserve_pct=25)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        engine = self._file_engine()
        budget = budget_mod.Budget(40, 20, started=1000)
        orig = budget_mod.time.monotonic
        budget_mod.time.monotonic = (
            lambda: 1000 if budget.calls_made < 2 else 1000 + 16 * 60)
        try:
            findings, hunt_records = hunt_mod.run_hunt(
                chunks, diffs, scope, engine, "fake", cfg, self.tmp,
                budget, self.tmp / "calls.jsonl", "r1", root=None)
        finally:
            budget_mod.time.monotonic = orig
        self.assertEqual(len(hunt_records), 2)
        self.assertEqual(chunks[2].hunt["status"], "skipped")
        self.assertEqual(chunks[3].hunt["status"], "skipped")
        self.assertEqual(len(findings), 2)


class DedupeB5Test(unittest.TestCase):
    def test_same_line_title_merges_evidence(self):
        from radarhound import findings as findings_mod

        a = _finding(file="a.py", line=10, title="Null check missing",
                     evidence=["a.py:10"])
        b = _finding(file="a.py", line=10, title="Null check missing",
                     evidence=["a.py:11"], severity="Critical")
        kept, merged = findings_mod.dedupe([a, b])
        self.assertEqual(len(kept), 1)
        self.assertEqual(merged, 1)
        self.assertEqual(kept[0]["evidence"], ["a.py:10", "a.py:11"])
        self.assertEqual(kept[0]["severity"], "Critical")

    def test_near_lines_similar_titles_merge(self):
        from radarhound import findings as findings_mod

        a = _finding(file="a.py", line=10, title="Null check missing on user")
        b = _finding(file="a.py", line=12, title="Missing null check on user")
        kept, merged = findings_mod.dedupe([a, b])
        self.assertEqual(len(kept), 1)
        self.assertEqual(merged, 1)

    def test_far_lines_kept(self):
        from radarhound import findings as findings_mod

        a = _finding(file="a.py", line=10, title="Null check missing")
        b = _finding(file="a.py", line=30, title="Null check missing")
        kept, merged = findings_mod.dedupe([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(merged, 0)

    def test_different_files_kept(self):
        from radarhound import findings as findings_mod

        a = _finding(file="a.py", line=10, title="Same title")
        b = _finding(file="b.py", line=10, title="Same title")
        kept, merged = findings_mod.dedupe([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(merged, 0)


class ParallelVerifyB5Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-pv-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _findings4(self):
        return [_finding(file="f%d.py" % i, line=1,
                          title="T%d" % i, evidence=["f%d.py:1" % i])
                for i in (1, 2, 3, 4)]

    def _sleepy(self, delays):
        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                for key, secs in delays.items():
                    if key in task:
                        time.sleep(secs)
                        break
                lines = []
                import re as _re

                for m in _re.finditer(r'"index":\s*(\d+)', task):
                    idx = int(m.group(1))
                    lines.append(json.dumps({"index": idx,
                                             "verdict": "CONFIRMED",
                                             "why": "yes",
                                             "evidence": ["f1.py:1"]}))
                return EngineResult(text="\n".join(lines), seconds=0.01,
                                    rc=0, stderr_tail="")

        return E()

    def test_order_matches_serial(self):
        cfg_serial = _cfg(parallel=1, related_code=False)
        cfg_par = _cfg(parallel=2, related_code=False)
        findings = []
        for f in self._findings4():
            c = dict(f)
            c["chunk"] = int(f["file"][1])
            findings.append(c)
        eng1 = self._sleepy({"f1.py": 0.3, "f2.py": 0.2, "f3.py": 0.1,
                             "f4.py": 0.0})
        b1 = budget_mod.Budget(40, 30)
        kept1, ref1, _r1 = verify_mod.run_verify(
            [dict(f) for f in findings], "light", eng1, "fake", cfg_serial,
            self.tmp, b1, self.tmp / "c1.jsonl", "r1")
        eng2 = self._sleepy({"f1.py": 0.3, "f2.py": 0.2, "f3.py": 0.1,
                             "f4.py": 0.0})
        b2 = budget_mod.Budget(40, 30)
        kept2, ref2, rec2 = verify_mod.run_verify(
            [dict(f) for f in findings], "light", eng2, "fake", cfg_par,
            self.tmp, b2, self.tmp / "c2.jsonl", "r1")
        self.assertEqual([f["title"] for f in kept1],
                         [f["title"] for f in kept2])
        for rec in rec2:
            self.assertEqual(rec["pass"], "verify")
            self.assertIn("batch", rec)
            self.assertIn("failed", rec)

    def test_verify_failure_marks_incomplete(self):
        cfg = _cfg(parallel=2, related_code=False)

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                if "f2.py" in task:
                    return EngineResult(text="", seconds=0.01, rc=1,
                                        stderr_tail="boom")
                import re as _re

                lines = []
                for m in _re.finditer(r'"index":\s*(\d+)', task):
                    lines.append(json.dumps({"index": int(m.group(1)),
                                             "verdict": "CONFIRMED",
                                             "why": "yes",
                                             "evidence": ["x:1"]}))
                return EngineResult(text="\n".join(lines), seconds=0.01,
                                    rc=0, stderr_tail="")

        findings = []
        for i in (1, 2):
            f = _finding(file="f%d.py" % i, line=1, title="T%d" % i)
            f["chunk"] = i
            findings.append(f)
        budget = budget_mod.Budget(40, 30)
        kept, refuted, records = verify_mod.run_verify(
            findings, "light", E(), "fake", cfg, self.tmp, budget,
            self.tmp / "calls.jsonl", "r1")
        failed = [r for r in records if r.get("failed")]
        # the failed call is asked once more (#343), so two records fail
        self.assertEqual(len(failed), 2)
        self.assertEqual(failed[0]["batch"], 2)
        self.assertTrue(failed[1]["retry"])
        from radarhound import review as review_mod

        chunks = [Chunk(files=["f1.py"], diff_lines=1),
                  Chunk(files=["f2.py"], diff_lines=1)]
        chunks[0].hunt = {"status": "ok", "engine": "fake", "rc": 0,
                          "answer_chars": 10, "findings": 1}
        chunks[1].hunt = {"status": "ok", "engine": "fake", "rc": 0,
                          "answer_chars": 10, "findings": 1}
        status, hf, vf, skipped = review_mod._review_status(chunks, records)
        self.assertEqual(status, "incomplete")
        self.assertEqual(vf[0]["batch"], 2)


class WindowedB5Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-w-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_at_most_parallel_in_flight_and_chunk_order(self):
        files = ["w%d.py" % i for i in range(4)]
        scope = _scope_for(files)
        cfg = _cfg(parallel=2, related_code=False)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        lock = threading.Lock()
        active = [0]
        peak = [0]

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                try:
                    target = None
                    for line in task.splitlines():
                        if line.startswith("Files: "):
                            target = line[len("Files: "):].split(",")[0].strip()
                    if target == "w1.py":
                        time.sleep(0.25)
                    elif target == "w0.py":
                        time.sleep(0.05)
                    for line in task.splitlines():
                        if line.startswith("Files: "):
                            first = line[len("Files: "):].split(",")[0].strip()
                            return EngineResult(
                                text=_answer(_finding(file=first, line=1,
                                                      title="D %s" % first)),
                                seconds=0.01, rc=0, stderr_tail="")
                    return EngineResult(text=_answer(_finding()),
                                        seconds=0.01, rc=0, stderr_tail="")
                finally:
                    with lock:
                        active[0] -= 1

        engine = E()
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None)
        self.assertLessEqual(peak[0], 2)
        self.assertEqual([c for c in sorted(
            f["chunk"] for f in findings)], [1, 2, 3, 4])
        numbers = [f["chunk"] for f in findings]
        self.assertEqual(numbers, sorted(numbers))
        for chunk in chunks:
            self.assertIn(chunk.hunt.get("status"),
                          ("ok", "failed", "unparsed", "skipped"))
        # no chunk sent more than twice: 4 chunks, <= 8 calls.
        self.assertLessEqual(len(records), 8)

    def test_parallel3_invariants(self):
        files = ["p%d.py" % i for i in range(5)]
        scope = _scope_for(files)
        cfg = _cfg(parallel=3, related_code=False)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        first = line[len("Files: "):].split(",")[0].strip()
                        return EngineResult(
                            text=_answer(_finding(file=first, line=1,
                                                  title="D %s" % first)),
                            seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(text=_answer(_finding()), seconds=0.01,
                                    rc=0, stderr_tail="")

        engine = E()
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None)
        for chunk in chunks:
            self.assertIn(chunk.hunt.get("status"),
                          ("ok", "failed", "unparsed", "skipped"))
        self.assertLessEqual(len(records), 10)
        numbers = [f["chunk"] for f in findings]
        self.assertEqual(numbers, sorted(numbers))


class RawB5Test(unittest.TestCase):
    def test_hunt_raw_written_byte_for_byte(self):
        import io
        import os

        repo, base, head = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        from radarhound.cli import main as cli_main
        from radarhound import canary as canary_mod

        self.assertEqual(cli_main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        from radarhound import engines as engines_mod

        raw_text = _answer(_finding(file="app.py", line=1,
                                    title="Raw defect"))
        def respond(task, workdir, tools, model, effort):
            if "Match each key finding" in task:
                return ""
            if task.startswith("## Findings under review"):
                return json.dumps({"index": 0, "verdict": "CONFIRMED",
                                   "why": "yes", "evidence": []})
            return raw_text

        engines_mod.register("fake", FakeEngine(responses=respond))
        try:
            out = io.StringIO()
            import contextlib

            with contextlib.redirect_stdout(out):
                code = cli_main(["review"])
        finally:
            engines_mod.unregister("fake")
        self.assertEqual(code, 0)
        reviews = sorted((repo / ".radarhound" / "reviews").iterdir())
        raws = [p for p in reviews if p.suffix == ".raw" or ".raw" in p.name]
        raw_dirs = [p for p in (repo / ".radarhound" / "reviews").iterdir()
                    if p.is_dir() and p.name.endswith(".raw")]
        self.assertTrue(raw_dirs)
        content = (raw_dirs[0] / "hunt-1.txt").read_text(encoding="utf-8")
        self.assertEqual(content, raw_text)


class CliB5Test(unittest.TestCase):
    def test_incomplete_unparsed_exits_1(self):
        import io
        import contextlib

        repo, _base, _head = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        from radarhound.cli import main as cli_main
        from radarhound import canary as canary_mod

        self.assertEqual(cli_main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        from radarhound import engines as engines_mod

        engines_mod.register(
            "fake", FakeEngine(responses={"*": "plain prose, no json"}))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli_main(["review"])
        finally:
            engines_mod.unregister("fake")
        self.assertEqual(code, 1)
        # And the real parser accepts --parallel-mrs with quota help.
        from radarhound.cli import build_parser

        parser = build_parser()
        import argparse as _argparse

        subs = next(
            a for a in parser._actions
            if isinstance(a, _argparse._SubParsersAction))
        eval_parser = subs.choices["eval"]
        self.assertIn("--parallel-mrs", eval_parser.format_help())
        self.assertEqual(
            parser.parse_args(
                ["eval", "key.json", "--parallel-mrs", "2"]).parallel_mrs,
            2)


class CalllogThreadB5Test(unittest.TestCase):
    def test_concurrent_record_400_lines(self):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b5-log-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        calls_file = tmp / "calls.jsonl"

        def worker(_n):
            for _i in range(50):
                calllog_mod.record(
                    calls_file, engine="e", model="m", effort="low",
                    tools="readonly", seconds=0.01, rc=0, task_chars=3,
                    answer_chars=5, review_id="r", pass_name="hunt")

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        lines = calls_file.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 400)
        for line in lines:
            entry = json.loads(line)
            for key in ("ts", "engine", "model", "effort", "tools",
                        "seconds", "rc", "task_chars", "answer_chars",
                        "review_id", "pass"):
                self.assertIn(key, entry)


class SnapshotB5Test(unittest.TestCase):
    def test_snapshot_path_is_realpath(self):
        import tempfile as _tempfile

        repo, _base, _head = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        real = Path(tempfile.mkdtemp(prefix="rh-test-b5-real-")).resolve()
        self.addCleanup(shutil.rmtree, str(real), True)
        link = real.parent / ("rh-link-%d" % os.getpid())
        try:
            if os.path.exists(link):
                pass
            else:
                try:
                    link.symlink_to(real, target_is_directory=True)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest("cannot make symlink: %s" % exc)
            old_tempdir = _tempfile.tempdir
            _tempfile.tempdir = str(link)
            try:
                from radarhound import snapshot as snapshot_mod

                with snapshot_mod.Snapshot(repo, head="HEAD") as path:
                    self.assertEqual(str(path),
                                     os.path.realpath(str(path)))
            finally:
                _tempfile.tempdir = old_tempdir
        finally:
            try:
                if link.is_symlink() or link.exists():
                    link.unlink()
            except OSError:
                pass


class EvalB5Test(unittest.TestCase):
    def setUp(self):
        self.repo, self.base, self.head = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old_cwd)
        from radarhound.cli import main as cli_main

        self.assertEqual(cli_main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n',
            encoding="utf-8")
        from radarhound import canary as canary_mod

        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")

    def _key(self, mrs):
        key = {}
        for mr in mrs:
            key[str(mr)] = {"base": self.base, "head": self.head,
                            "from_mr_base": self.base,
                            "review_note": "note", "findings": []}
        path = self.repo / "key-b5.json"
        path.write_text(json.dumps(key), encoding="utf-8")
        return path

    def _engine(self):
        hunt_text = "\n".join([
            json.dumps({
                "severity": "Major", "category": "state bookkeeping",
                "file": "app.py", "line_start": 1, "line_end": 1,
                "title": "Wrong print", "body": "bad",
                "trigger": "run", "evidence": ["app.py:1"]}),
            '{"done": true, "files_read": 1}',
        ])

        def respond(task, workdir, tools, model, effort):
            if "Match each key finding" in task:
                return ""
            if task.startswith("## Findings under review"):
                import re as _re

                lines = []
                for m in _re.finditer(r'"index":\s*(\d+)', task):
                    lines.append(json.dumps({"index": int(m.group(1)),
                                             "verdict": "CONFIRMED",
                                             "why": "yes",
                                             "evidence": ["app.py:1"]}))
                return "\n".join(lines)
            return hunt_text

        return FakeEngine(responses=respond)

    def test_parallel_mrs_same_scores_key_order(self):
        from radarhound import config as config_mod
        from radarhound import eval as eval_mod

        cfg = config_mod.load(self.repo)
        key_path = self._key(["101", "102", "103"])
        eng1 = self._engine()
        _run1, _rec1 = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="101,102,103",
            no_memory=True, repeat=1,
            engines={"fake": eng1}, parallel_mrs=1)
        import json as _json

        line1 = _json.loads(
            (self.repo / ".radarhound" / "eval.jsonl").read_text(
                encoding="utf-8").strip().splitlines()[-1])
        per1 = line1["per_mr"]
        (self.repo / ".radarhound" / "eval.jsonl").unlink()
        shutil.rmtree(str(self.repo / ".radarhound" / "eval"),
                      ignore_errors=True)
        eng2 = self._engine()
        _run2, _rec2 = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="101,102,103",
            no_memory=True, repeat=1,
            engines={"fake": eng2}, parallel_mrs=2)
        line2 = _json.loads(
            (self.repo / ".radarhound" / "eval.jsonl").read_text(
                encoding="utf-8").strip().splitlines()[-1])
        per2 = line2["per_mr"]
        self.assertEqual(list(per2.keys()), ["101", "102", "103"])
        for mr in ("101", "102", "103"):
            self.assertEqual(per1[mr]["score"], per2[mr]["score"])
            self.assertIn("status", per2[mr])


class BudgetFix1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(
            tempfile.mkdtemp(prefix="rh-test-b5-fix1-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _file_engine(self):
        class E:
            name = "fake"
            spec = {}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        first = line[len("Files: "):].split(",")[0].strip()
                        return EngineResult(
                            text=_answer(_finding(file=first, line=1,
                                                  title="D %s" % first)),
                            seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(text=_answer(_finding()), seconds=0.01,
                                    rc=0, stderr_tail="")

        return E()

    def test_check_1_30_reserve_25_blocks_after_one_call(self):
        budget = budget_mod.Budget(1, 30)
        self.assertIsNone(budget.check(25))
        budget.note_call()
        reason = budget.check(25)
        self.assertIsNotNone(reason)
        self.assertIn("max_calls_per_review", reason)

    def test_check_4_30_reserve_25_blocks_after_three_calls(self):
        budget = budget_mod.Budget(4, 30)
        self.assertIsNone(budget.check(25))
        budget.note_call()
        self.assertIsNone(budget.check(25))
        budget.note_call()
        self.assertIsNone(budget.check(25))
        budget.note_call()
        reason = budget.check(25)
        self.assertIsNotNone(reason)
        self.assertIn("max_calls_per_review", reason)

    def test_check_1_30_no_reserve_unchanged(self):
        budget = budget_mod.Budget(1, 30)
        self.assertIsNone(budget.check(0))
        budget.note_call()
        reason = budget.check(0)
        self.assertIsNotNone(reason)
        self.assertIn("max_calls_per_review", reason)

    def test_check_1_30_full_reserve_blocks_immediately(self):
        budget = budget_mod.Budget(1, 30)
        reason = budget.check(100)
        self.assertIsNotNone(reason)
        self.assertIn("max_calls_per_review", reason)

    def test_note_hit_first_wins_and_noop(self):
        budget = budget_mod.Budget(1, 30)
        budget.note_hit("a")
        budget.note_hit("b")
        self.assertEqual(budget.hit, "a")
        fresh = budget_mod.Budget(1, 30)
        fresh.note_hit(None)
        fresh.note_hit("")
        self.assertIsNone(fresh.hit)

    def test_hunt_reserve_skips_second_chunk(self):
        files = ["g1.py", "g2.py"]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False,
                   max_calls_per_review=1, verify_reserve_pct=25)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        engine = self._file_engine()
        budget = budget_mod.Budget(1, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None)
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(chunks[1].hunt["status"], "skipped")
        self.assertIsNotNone(budget.hit)
        self.assertIn("max_calls_per_review", budget.hit)

    def test_hunt_single_chunk_no_hit(self):
        files = ["g1.py"]
        scope = _scope_for(files)
        cfg = _cfg(parallel=1, related_code=False,
                   max_calls_per_review=1, verify_reserve_pct=25)
        chunks = [Chunk(files=[f], diff_lines=5) for f in files]
        diffs = {f: "diff %s" % f for f in files}
        engine = self._file_engine()
        budget = budget_mod.Budget(1, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None)
        self.assertEqual(len(engine.calls), 1)
        self.assertNotEqual(chunks[0].hunt["status"], "skipped")
        self.assertEqual(chunks[0].hunt["status"], "ok")
        self.assertIsNone(budget.hit)

    def test_hunt_fallback_retry_budget_blocked_stays_failed(self):
        scope = _scope_for(["h1.py"])
        cfg = _cfg(parallel=1, related_code=False,
                   max_calls_per_review=1, verify_reserve_pct=25)
        chunks = [Chunk(files=["h1.py"], diff_lines=5)]
        diffs = {"h1.py": "diff h1"}
        primary = _RcEngine([("", 1)])
        fallback = self._file_engine()
        budget = budget_mod.Budget(1, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, primary, "fake", cfg, self.tmp,
            budget, self.tmp / "calls.jsonl", "r1", root=None,
            fallback_engines=[("fb", fallback)])
        self.assertEqual(chunks[0].hunt["status"], "failed")
        self.assertEqual(len(fallback.calls), 0)
        self.assertIsNotNone(budget.hit)
        self.assertIn("max_calls_per_review", budget.hit)

    def test_verify_at_limit_skipped_unsure(self):
        findings = []
        for i in (1, 2):
            finding = _finding(file="v%d.py" % i, line=1,
                               title="T%d" % i)
            finding["chunk"] = i
            findings.append(finding)
        cfg = _cfg(parallel=1, related_code=False)

        class E:
            name = "fake"
            spec = {}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append(task)
                return EngineResult(text="", seconds=0.01, rc=0,
                                    stderr_tail="")

        engine = E()
        budget = budget_mod.Budget(1, 30)
        budget.note_call()
        kept, refuted, records = verify_mod.run_verify(
            [dict(finding) for finding in findings], "light", engine,
            "fake", cfg, self.tmp, budget, self.tmp / "calls.jsonl",
            "r1")
        self.assertEqual(len(records), 0)
        self.assertEqual(len(engine.calls), 0)
        self.assertEqual(len(kept), 2)
        for item in kept:
            self.assertEqual(item["verdict"], "UNSURE")
            self.assertIn("verify skipped", item.get("unsure_why", ""))
        self.assertIsNotNone(budget.hit)
        self.assertIn("max_calls_per_review", budget.hit)


if __name__ == "__main__":
    unittest.main()
