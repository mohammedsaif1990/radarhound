"""B9b1: per-chunk ask caps, Opus triage, rc!=0 completeness, probe repair."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound.chunking import Chunk
from radarhound.engines import EngineResult
from radarhound.engines.fake import FakeEngine
from radarhound.scope import ChangedFile, Scope


def _scope_for(files):
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path=p, added=5, deleted=0, status="M")
               for p in files],
    )


def _cfg(**overrides):
    cfg = config_mod.default_config()
    cfg.probe_group_max = 1  # these suites pin one claim per probe call (pre-B9h)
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


def _question(file="a.py", line=10, q="claim", risk=3, lens="",
              look_at=None, rule=""):
    return {
        "q": q,
        "file": file,
        "line": line,
        "risk": risk,
        "lens": lens,
        "look_at": list(look_at) if look_at is not None else [],
        "rule": rule,
    }


def _qline(**kwargs):
    return json.dumps(_question(**kwargs))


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit(repo, mapping):
    for rel_path, text in mapping.items():
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", "add files")
    return _git(repo, "rev-parse", "HEAD").strip()


def _pass_entry(name, engine):
    from radarhound import canary as canary_mod

    return {
        "engine": name,
        "find": True,
        "write_blocked": True,
        "shell_blocked": True,
        "effort_names": [],
        "seconds": 0.1,
        "help_excerpt": "",
        "ts": "2026-01-01T00:00:00+00:00",
        "cmd_hash": canary_mod.engine_cmd_hash(engine),
    }


class _RcEngine:
    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.calls = []
        self.name = name
        self.spec = {"model": "m-%s" % name, "effort": "e-%s" % name}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        self.calls.append({
            "task": task, "workdir": str(workdir), "tools": tools,
            "model": model, "effort": effort, "task_name": task_name,
        })
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


class AskCapB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-cap-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, cfg, chunks, files):
        from radarhound.passes import hunt as hunt_mod

        seen = []

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                seen.append(task)
                return EngineResult(
                    text=json.dumps({"done": True, "files_read": 0}),
                    seconds=0.01, rc=0, stderr_tail="")

        scope = _scope_for(files)
        diffs = {f: "diff %s" % f for f in files}
        hunt_mod.run_hunt(
            chunks, diffs, scope, E(), "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="ask")
        return seen

    def test_per_file_scales_chunk_caps(self):
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   ask_claims_per_file=3, ask_max_per_chunk=40,
                   parallel=1)
        chunks = [Chunk(files=["a%d.py" % i for i in range(5)],
                        diff_lines=50),
                  Chunk(files=["b.py"], diff_lines=5)]
        seen = self._run(cfg, chunks, [f for c in chunks for f in c.files])
        self.assertEqual(len(seen), 2)
        by_files = {}
        for task in seen:
            for line in task.splitlines():
                if line.startswith("Files: "):
                    by_files[line] = task
        five = [t for k, t in by_files.items() if "a0.py" in k]
        one = [t for k, t in by_files.items() if "b.py" in k and "a0.py" not in k]
        self.assertEqual(len(five), 1)
        self.assertEqual(len(one), 1)
        self.assertIn("at most 15 lines", five[0])
        self.assertIn("at most 12 lines", one[0])

    def test_max_clamps_both_chunks(self):
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   ask_claims_per_file=3, ask_max_per_chunk=10)
        chunks = [Chunk(files=["a%d.py" % i for i in range(5)],
                        diff_lines=50),
                  Chunk(files=["b.py"], diff_lines=5)]
        seen = self._run(cfg, chunks, [f for c in chunks for f in c.files])
        for task in seen:
            self.assertIn("at most 10 lines", task)

    def test_parse_cut_follows_cap(self):
        from radarhound.passes import hunt as hunt_mod

        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   ask_claims_per_file=3, ask_max_per_chunk=40,
                   parallel=1)
        files = ["a%d.py" % i for i in range(5)] + ["b.py"]
        scope = _scope_for(files)
        chunks = [Chunk(files=files[:5], diff_lines=50),
                  Chunk(files=["b.py"], diff_lines=5)]
        lines = [_qline(file=files[i % 5], line=10 + i * 20,
                        q="claim %d" % i)
                 for i in range(20)]
        lines.append(json.dumps({"done": True}))
        answer1 = "\n".join(lines)
        blines = [_qline(file="b.py", line=10 + i * 20,
                         q="b claim %d" % i)
                  for i in range(20)]
        blines.append(json.dumps({"done": True}))
        answer2 = "\n".join(blines)

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                files_line = ""
                for line in task.splitlines():
                    if line.startswith("Files: "):
                        files_line = line
                        break
                if "a0.py" in files_line:
                    return EngineResult(text=answer1, seconds=0.01,
                                        rc=0, stderr_tail="")
                return EngineResult(text=answer2, seconds=0.01,
                                    rc=0, stderr_tail="")

        diffs = {f: "diff %s" % f for f in files}
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, E(), "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="ask")
        chunk1 = [f for f in findings if f.get("chunk") == 1]
        self.assertEqual(len(chunk1), 15)
        chunk2 = [f for f in findings if f.get("chunk") == 2]
        self.assertEqual(len(chunk2), 12)

    def test_max_below_min_ignored(self):
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   ask_claims_per_file=3, ask_max_per_chunk=4,
                   parallel=1)
        chunks = [Chunk(files=["a%d.py" % i for i in range(5)],
                        diff_lines=50),
                  Chunk(files=["b.py"], diff_lines=5)]
        seen = self._run(cfg, chunks, [f for c in chunks for f in c.files])
        by_files = {}
        for task in seen:
            for line in task.splitlines():
                if line.startswith("Files: "):
                    by_files[line] = task
        one = [t for k, t in by_files.items()
               if "b.py" in k and "a0.py" not in k]
        self.assertEqual(len(one), 1)
        self.assertIn("at most 12 lines", one[0])


def _ask_20_answer():
    lines = [_qline(file="a.py", line=10 + i * 20, q="claim %d" % i,
                    risk=3 if i % 2 == 0 else 4)
             for i in range(20)]
    lines.append(json.dumps({"done": True}))
    return "\n".join(lines)


def _probe_ok_answer():
    return "\n".join([
        json.dumps({"no_defect": True, "why": "x",
                    "evidence": ["a.py:1"]}),
        json.dumps({"done": True, "files_read": 1}),
    ])


class TriageB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-tri-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, triage_script, questions_per_mr=15, ask_text=None,
             budget=None, triage_engine="given"):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=questions_per_mr,
                   questions_per_chunk=6, questions_per_file=3,
                   parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_text = ask_text if ask_text is not None else _ask_20_answer()
        ask_fake = _RcEngine([(ask_text, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                               name="hunt")
        triage_fake = _RcEngine(list(triage_script), name="triage")
        if budget is None:
            budget = budget_mod.Budget(40, 30)
        if triage_engine == "given":
            triage_pair = ("triage", triage_fake)
        elif triage_engine is None:
            triage_pair = None
        else:
            triage_pair = triage_engine
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            findings, records, questions, probes = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg, self.tmp,
                budget, self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake),
                triage_engine=triage_pair)
        return {
            "findings": findings, "records": records,
            "questions": questions, "probes": probes,
            "ask": ask_fake, "probe": probe_fake,
            "triage": triage_fake, "stderr": err.getvalue(),
            "budget": budget,
        }

    def test_triage_picks_ids_in_order(self):
        out = self._run([('{"ids": [5, 3, 99, 3, "x", true, 1]}', 0)])
        self.assertEqual(out["budget"].calls_made, 1 + 1 + 3)
        triage_records = [r for r in out["records"]
                          if r.get("stage") == "triage"]
        self.assertEqual(len(triage_records), 1)
        calls_lines = (self.tmp / "c.jsonl").read_text(
            encoding="utf-8").splitlines()
        triage_lines = [json.loads(line) for line in calls_lines
                        if line.strip()]
        self.assertEqual(
            sum(1 for entry in triage_lines
                if isinstance(entry, dict)
                and entry.get("stage") == "triage"), 1)
        self.assertTrue((self.tmp / "raw" / "triage-1.txt").exists())
        self.assertEqual(len(out["triage"].calls), 1)
        self.assertEqual(out["triage"].calls[0]["tools"], "none")
        task = out["triage"].calls[0]["task"]
        self.assertIn("## Claims to triage", task)
        self.assertIn("1 |", task)
        self.assertIn("20 |", task)
        self.assertEqual(len(out["probe"].calls), 3)
        claims = []
        for call in out["probe"].calls:
            for line in call["task"].splitlines():
                if line.startswith("Claim: "):
                    claims.append(line[len("Claim: "):])
        self.assertEqual(claims, ["claim 4", "claim 2", "claim 0"])
        kept = sorted((q for q in out["questions"] if q["kept"]),
                        key=lambda q: q["rank"])
        self.assertEqual([q["rank"] for q in kept], [1, 2, 3])
        self.assertEqual([q["q"] for q in kept],
                         ["claim 4", "claim 2", "claim 0"])
        dropped = [q for q in out["questions"] if not q["kept"]]
        self.assertEqual(len(dropped), 17)
        for q in dropped:
            self.assertEqual(q["dropped_reason"], "triage")

    def test_triage_prose_falls_back_to_rank(self):
        from radarhound.passes.questions import rank_questions

        out = self._run([("I would pick the first few.", 0)])
        reconstructed = [{
            "q": q["q"], "file": q["file"], "line": q["line"],
            "risk": q["risk"], "lens": q.get("lens", ""),
            "look_at": q.get("look_at") or [],
            "chunk": q["chunk"], "order": q["order"],
        } for q in out["questions"]]
        exp_kept, _exp_dropped = rank_questions(reconstructed, 15, 3)
        got_kept = sorted(
            (q for q in out["questions"] if q["kept"]),
            key=lambda q: q["rank"] or 0)
        self.assertEqual([q["q"] for q in got_kept],
                         [e["q"] for e in exp_kept])
        self.assertIn("triage gave no usable ids", out["stderr"])

    def test_triage_rc1_complete_answer_used(self):
        out = self._run([('{"ids": [2]}', 1)])
        kept = [q for q in out["questions"] if q["kept"]]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["q"], "claim 1")
        self.assertEqual(kept[0]["rank"], 1)

    def test_no_triage_pair_uses_rank(self):
        from radarhound.passes.questions import rank_questions

        out = self._run([], triage_engine=None)
        self.assertEqual(len(out["triage"].calls), 0)
        reconstructed = [{
            "q": q["q"], "file": q["file"], "line": q["line"],
            "risk": q["risk"], "lens": q.get("lens", ""),
            "look_at": q.get("look_at") or [],
            "chunk": q["chunk"], "order": q["order"],
        } for q in out["questions"]]
        exp_kept, _exp_dropped = rank_questions(reconstructed, 15, 3)
        got_kept = sorted(
            (q for q in out["questions"] if q["kept"]),
            key=lambda q: q["rank"] or 0)
        self.assertEqual([q["q"] for q in got_kept],
                         [e["q"] for e in exp_kept])

    def test_few_questions_skips_triage(self):
        lines = [_qline(file="a.py", line=10 + i * 20, q="claim %d" % i)
                 for i in range(10)]
        lines.append(json.dumps({"done": True}))
        out = self._run([], ask_text="\n".join(lines))
        self.assertEqual(len(out["triage"].calls), 0)
        self.assertEqual(len(out["questions"]), 10)

    def test_budget_blocked_skips_triage(self):
        from radarhound.passes.questions import rank_questions

        out = self._run([('{"ids": [1]}', 0)],
                        budget=budget_mod.Budget(2, 30))
        self.assertEqual(len(out["triage"].calls), 0)
        self.assertIn("triage skipped", out["stderr"])
        reconstructed = [{
            "q": q["q"], "file": q["file"], "line": q["line"],
            "risk": q["risk"], "lens": q.get("lens", ""),
            "look_at": q.get("look_at") or [],
            "chunk": q["chunk"], "order": q["order"],
        } for q in out["questions"]]
        exp_kept, _exp_dropped = rank_questions(reconstructed, 15, 3)
        got_kept = sorted(
            (q for q in out["questions"] if q["kept"]),
            key=lambda q: q["rank"] or 0)
        self.assertEqual([q["q"] for q in got_kept],
                         [e["q"] for e in exp_kept])


class ParseTriageB9b1Test(unittest.TestCase):
    def test_last_ids_wins(self):
        from radarhound.passes.questions import parse_triage

        text = "\n".join([
            json.dumps({"ids": [1, 2]}),
            json.dumps({"ids": [3]}),
        ])
        self.assertEqual(parse_triage(text, 20, 15), [3])

    def test_empty_ids_gives_none(self):
        from radarhound.passes.questions import parse_triage

        self.assertIsNone(parse_triage(json.dumps({"ids": []}), 20, 15))

    def test_fenced_json_works(self):
        from radarhound.passes.questions import parse_triage

        text = "```json\n%s\n```" % json.dumps({"ids": [2]})
        self.assertEqual(parse_triage(text, 20, 15), [2])


class BuildTriageB9b1Test(unittest.TestCase):
    def test_sections_and_claim_lines(self):
        from radarhound.passes.questions import build_triage_task

        qs = [_question(file="a.py", line=10 + i, q="claim %d" % i,
                        rule="R%d" % i)
              for i in range(3)]
        task = build_triage_task(qs, 15)
        self.assertIn("## Claims to triage", task)
        self.assertIn("1 | a.py:10 | R0 | claim 0", task)
        self.assertIn("3 |", task)
        self.assertNotIn("## Project profile", task)

    def test_profile_section_only_when_given(self):
        from radarhound.passes.questions import build_triage_task

        qs = [_question(file="a.py", line=10, q="claim")]
        with_profile = build_triage_task(qs, 15, "Shop rules.")
        self.assertIn("## Project profile", with_profile)
        self.assertIn("Shop rules.", with_profile)
        without = build_triage_task(qs, 15, "")
        self.assertNotIn("## Project profile", without)


class ResolveTriageB9b1Test(unittest.TestCase):
    def test_empty_name_gives_none_quietly(self):
        from radarhound import review as review_mod

        cfg = _cfg(triage_engine="")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(
                review_mod._resolve_triage_engine(cfg, {}, None))
        self.assertEqual(err.getvalue(), "")

    def test_missing_canary_entry_warns(self):
        from radarhound import review as review_mod

        cfg = _cfg(triage_engine="triage-fake")
        fake = FakeEngine(responses={"*": ""})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(
                review_mod._resolve_triage_engine(
                    cfg, {}, {"triage-fake": fake}))
        self.assertIn("not usable", err.getvalue())


class HuntCompleteB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-rc-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run_stage(self, stage, answer, rc, probe_q=None):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        engine = _RcEngine([(answer, rc)])
        kwargs = {"root": None, "stage": stage}
        if stage == "probe":
            kwargs["probe_questions"] = probe_q if probe_q is not None else [
                {"q": "claim", "file": "a.py", "line": 1,
                 "risk": 3, "lens": "", "look_at": []}]
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            **kwargs)
        return findings, chunks[0].hunt

    def test_probe_rc1_with_done_is_ok(self):
        answer = _answer(_finding(file="a.py", line=1), done=True)
        findings, meta = self._run_stage("probe", answer, 1)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(len(findings), 1)

    def test_probe_rc1_no_defect_only_is_ok(self):
        answer = json.dumps({"no_defect": True, "why": "guarded",
                             "evidence": ["a.py:1"]})
        findings, meta = self._run_stage("probe", answer, 1)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(findings, [])
        self.assertEqual(meta.get("no_defect_why"), "guarded")

    def test_ask_rc1_with_done_is_ok(self):
        answer = "\n".join([
            _qline(file="a.py", line=10, q="first"),
            _qline(file="a.py", line=30, q="second"),
            json.dumps({"done": True}),
        ])
        findings, meta = self._run_stage("ask", answer, 1)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(len(findings), 2)

    def test_rc1_without_done_stays_failed(self):
        answer = json.dumps(_finding(file="a.py", line=1))
        _findings, meta = self._run_stage("probe", answer, 1)
        self.assertEqual(meta["status"], "failed")


class VerifyCompleteB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-vf-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, batch, answer, rc):
        from radarhound.passes import verify as verify_mod

        cfg = _cfg()
        engine = _RcEngine([(answer, rc)])
        kept, refuted, records = verify_mod.run_verify(
            batch, "light", engine, "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1")
        return kept, refuted, records

    def _batch2(self):
        return [_finding(file="a.py", line=1, title="First"),
                _finding(file="a.py", line=10, title="Second")]

    def test_rc1_full_verdicts_applied(self):
        (self.tmp / "a.py").write_text("guard\n", encoding="utf-8")
        answer = "\n".join([
            json.dumps({"index": 0, "verdict": "REFUTED",
                        "why": "guarded", "evidence": ["a.py:1"]}),
            json.dumps({"index": 1, "verdict": "CONFIRMED",
                        "why": "real", "evidence": []}),
        ])
        kept, refuted, _records = self._run(self._batch2(), answer, 1)
        self.assertEqual(len(refuted), 1)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["verdict"], "CONFIRMED")

    def test_rc1_partial_verdicts_stays_failed(self):
        answer = json.dumps({"index": 0, "verdict": "REFUTED",
                             "why": "guarded", "evidence": []})
        kept, _refuted, records = self._run(self._batch2(), answer, 1)
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(k["verdict"] == "UNSURE" for k in kept))
        self.assertTrue(records[0]["failed"])


class ProbeRepairB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-rp-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, repair_answer, budget=None):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        probe_q = [{"q": "retry claim", "file": "a.py", "line": 10,
                    "risk": 5, "lens": "", "look_at": []}]

        def respond(task, workdir, tools, model, effort):
            if "## Your previous answer was not in the output contract" in task:
                return repair_answer
            return "prose with no json at all"

        class E:
            name = "fake"
            spec = {}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append({
                    "task": task, "tools": tools,
                    "task_name": task_name,
                })
                return EngineResult(
                    text=respond(task, workdir, tools, model, effort),
                    seconds=0.01, rc=0, stderr_tail="")

        engine = E()
        if budget is None:
            budget = budget_mod.Budget(40, 30)
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "c.jsonl", "r1", root=None,
            stage="probe", probe_questions=probe_q,
            raw_dir=str(self.tmp / "raw"))
        return findings, chunks[0].hunt, engine

    def test_repair_ok_marks_repaired(self):
        answer = _answer(_finding(file="a.py", line=10,
                                  title="Fixed defect"))
        findings, meta, engine = self._run(answer)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(len(findings), 1)
        self.assertTrue(meta.get("repaired"))
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(engine.calls[1]["tools"], "none")
        self.assertTrue(
            (self.tmp / "raw" / "probe-repair-1.txt").exists())

    def test_repair_no_defect_keeps_unread(self):
        answer = "\n".join([
            json.dumps({"no_defect": True, "why": "guarded",
                        "evidence": ["a.py:3"],
                        "unread": ["../sibling/run.sh"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])
        findings, meta, engine = self._run(answer)
        self.assertEqual(meta["status"], "ok")
        self.assertTrue(meta.get("repaired"))
        self.assertEqual(findings, [])
        self.assertEqual(meta.get("no_defect_why"),
                         "guarded (could not read ../sibling/run.sh)")

    def test_repair_prose_stays_unparsed(self):
        _findings, meta, engine = self._run("more prose, still no json")
        self.assertEqual(meta["status"], "unparsed")
        self.assertEqual(len(engine.calls), 2)

    def test_budget_blocked_skips_repair(self):
        answer = _answer(_finding(file="a.py", line=10,
                                  title="Fixed defect"))
        _findings, meta, engine = self._run(
            answer, budget=budget_mod.Budget(1, 30))
        self.assertEqual(meta["status"], "unparsed")
        self.assertEqual(len(engine.calls), 1)

    def test_repair_task_holds_previous_answer(self):
        answer = _answer(_finding(file="a.py", line=10,
                                  title="Fixed defect"))
        _findings, _meta, engine = self._run(answer)
        self.assertEqual(len(engine.calls), 2)
        repair_task = engine.calls[1]["task"]
        self.assertIn(
            "## Your previous answer was not in the output contract",
            repair_task)
        self.assertIn("prose with no json", repair_task)

    def test_repair_raise_counts_call(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        probe_q = [{"q": "retry claim", "file": "a.py", "line": 10,
                    "risk": 5, "lens": "", "look_at": []}]

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                if "## Your previous answer was not in the output contract" in task:
                    raise RuntimeError("repair boom")
                return EngineResult(text="prose with no json at all",
                                    seconds=0.01, rc=0, stderr_tail="")

        budget = budget_mod.Budget(40, 30)
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, E(), "fake", cfg, self.tmp,
            budget, self.tmp / "c.jsonl", "r1", root=None,
            stage="probe", probe_questions=probe_q,
            raw_dir=str(self.tmp / "raw"))
        self.assertEqual(findings, [])
        self.assertEqual(chunks[0].hunt["status"], "unparsed")
        self.assertEqual(budget.calls_made, 2)
        lines = (self.tmp / "c.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertTrue(any('"stage": "probe-repair"' in line
                            for line in lines))


class TriageRaiseB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-raise-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_triage_raise_falls_back_to_rank(self):
        from radarhound.passes import questions as qmod
        from radarhound.passes.questions import rank_questions

        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_text = _ask_20_answer()
        ask_fake = _RcEngine([(ask_text, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                               name="hunt")

        class _Raise:
            name = "triage"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                raise RuntimeError("triage boom")

        budget = budget_mod.Budget(40, 30)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            findings, records, questions, probes = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg, self.tmp,
                budget, self.tmp / "c.jsonl", "r1", root=None,
                ask_engine=("ask", ask_fake),
                triage_engine=("triage", _Raise()))
        reconstructed = [{
            "q": q["q"], "file": q["file"], "line": q["line"],
            "risk": q["risk"], "lens": q.get("lens", ""),
            "look_at": q.get("look_at") or [],
            "chunk": q["chunk"], "order": q["order"],
        } for q in questions]
        exp_kept, _exp_dropped = rank_questions(reconstructed, 15, 3)
        got_kept = sorted(
            (q for q in questions if q["kept"]),
            key=lambda q: q["rank"] or 0)
        self.assertEqual([q["q"] for q in got_kept],
                         [e["q"] for e in exp_kept])
        self.assertIn("triage gave no usable ids (rc 1)", err.getvalue())
        triage_records = [r for r in records
                          if r.get("stage") == "triage"]
        self.assertEqual(len(triage_records), 1)
        self.assertEqual(int(triage_records[0].get("rc") or 0), 1)


class ParseTriageZeroB9b1Test(unittest.TestCase):
    def test_per_mr_zero_gives_none(self):
        from radarhound.passes.questions import parse_triage

        self.assertIsNone(parse_triage('{"ids": [1]}', 5, 0))

    def test_zero_per_mr_skips_triage_call(self):
        from radarhound.passes import questions as qmod

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-zero-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=0, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_fake = _RcEngine([(_ask_20_answer(), 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                               name="hunt")
        triage_fake = _RcEngine([('{"ids": [1]}', 0)], name="triage")
        budget = budget_mod.Budget(40, 30)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _findings, _records, _questions, _probes = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg, tmp,
                budget, tmp / "c.jsonl", "r1", root=None,
                ask_engine=("ask", ask_fake),
                triage_engine=("triage", triage_fake))
        self.assertEqual(len(triage_fake.calls), 0)


class RepairDoneOnlyB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-done-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_repair_done_only_stays_unparsed(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        probe_q = [{"q": "retry claim", "file": "a.py", "line": 10,
                    "risk": 5, "lens": "", "look_at": []}]

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                if "## Your previous answer was not in the output contract" in task:
                    return EngineResult(
                        text=json.dumps({"done": True}),
                        seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(text="prose with no json at all",
                                    seconds=0.01, rc=0, stderr_tail="")

        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, E(), "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="probe", probe_questions=probe_q,
            raw_dir=str(self.tmp / "raw"))
        self.assertEqual(findings, [])
        self.assertEqual(chunks[0].hunt["status"], "unparsed")
        self.assertNotIn("repaired", chunks[0].hunt)


class AnswerCompleteB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-ac-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run_probe(self, answer, rc):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        probe_q = [{"q": "claim", "file": "a.py", "line": 1,
                    "risk": 3, "lens": "", "look_at": []}]
        engine = _RcEngine([(answer, rc)])
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="probe", probe_questions=probe_q)
        return findings, chunks[0].hunt

    def test_done_not_last_stays_failed(self):
        first = json.dumps(_finding(file="a.py", line=1))
        done = json.dumps({"done": True, "files_read": 1})
        last = json.dumps(_finding(file="a.py", line=2,
                                   title="Later defect"))
        _findings, meta = self._run_probe(
            "\n".join([first, done, last]), 1)
        self.assertEqual(meta["status"], "failed")

    def test_done_then_no_defect_is_ok(self):
        done = json.dumps({"done": True, "files_read": 1})
        nodefect = json.dumps({"no_defect": True, "why": "guarded",
                               "evidence": ["a.py:1"]})
        findings, meta = self._run_probe(
            "\n".join([done, nodefect]), 1)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(findings, [])

    def _run_ask(self, answer, rc):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        engine = _RcEngine([(answer, rc)])
        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="ask")
        return findings, chunks[0].hunt

    def test_ask_task_echo_stays_failed(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}

        class _EchoTaskEngine:
            def __init__(self):
                self.spec = {"model": "m-echo", "effort": "e-echo"}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                return EngineResult(text=task, seconds=0.01, rc=1,
                                    stderr_tail="")

        findings, _records = hunt_mod.run_hunt(
            chunks, diffs, scope, _EchoTaskEngine(), "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None, stage="ask")
        self.assertEqual(chunks[0].hunt["status"], "failed")
        self.assertEqual(findings, [])

    def test_ask_done_prefix_stays_failed(self):
        answer = "\n".join([
            _qline(file="a.py", line=10, q="first"),
            _qline(file="a.py", line=30, q="second"),
            'Done: {"done": true}',
        ])
        _findings, meta = self._run_ask(answer, 1)
        self.assertEqual(meta["status"], "failed")


class VerifyExtraIndexB9b1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b1-ve-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_extra_index_stays_failed(self):
        from radarhound.passes import verify as verify_mod

        batch = [_finding(file="a.py", line=1, title="First"),
                 _finding(file="a.py", line=10, title="Second")]
        answer = "\n".join([
            json.dumps({"index": 0, "verdict": "REFUTED",
                        "why": "guarded", "evidence": []}),
            json.dumps({"index": 1, "verdict": "CONFIRMED",
                        "why": "real", "evidence": []}),
            json.dumps({"index": 5, "verdict": "CONFIRMED",
                        "why": "extra", "evidence": []}),
        ])
        cfg = _cfg()
        engine = _RcEngine([(answer, 1)])
        kept, _refuted, records = verify_mod.run_verify(
            batch, "light", engine, "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1")
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(k["verdict"] == "UNSURE" for k in kept))
        self.assertTrue(records[0]["failed"])


class OutputTriageB9b1Test(unittest.TestCase):
    def test_dropped_triage_count_in_markdown(self):
        from radarhound import output as output_mod
        from radarhound.router import Decision
        from radarhound.scope import Scope

        scope = Scope(base_sha="b" * 40, head_sha="h" * 40,
                      range_from="b" * 40, files=[],
                      incremental=False)
        decision = Decision(review=True, depth="light", reason="test")
        chunks = []
        questions = [
            {"q": "kept", "file": "a.py", "line": 10,
             "risk": 5, "lens": "", "look_at": [], "chunk": 1,
             "order": 0, "kept": True, "rank": 1,
             "dropped_reason": None, "probe_status": "ok",
             "probe_findings": 1, "no_defect_why": None},
            {"q": "d1", "file": "a.py", "line": 30, "risk": 2,
             "lens": "", "look_at": [], "chunk": 1,
             "order": 1, "kept": False, "rank": None,
             "dropped_reason": "triage", "probe_status": None,
             "probe_findings": 0, "no_defect_why": None},
            {"q": "d2", "file": "a.py", "line": 50, "risk": 1,
             "lens": "", "look_at": [], "chunk": 1,
             "order": 2, "kept": False, "rank": None,
             "dropped_reason": "triage", "probe_status": None,
             "probe_findings": 0, "no_defect_why": None},
        ]
        payload = output_mod.build_payload(
            "r1", scope, decision, chunks, [], [], [], [],
            [], None, {"hunt": "fake", "verify": "fake"}, 1.0,
            hunt_mode="questions", questions=questions,
            probe_failures=[], probe_skipped=[])
        md = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("triage 2", md)


class StageSecondsB9b1Test(unittest.TestCase):
    def test_stage_seconds_sums_new_stages(self):
        from radarhound.eval import _stage_seconds

        calls = [
            {"stage": "ask", "seconds": 1.5},
            {"stage": "triage", "seconds": 2.5},
            {"stage": "probe", "seconds": 3.0},
            {"stage": "probe-repair", "seconds": 4.0},
            {"stage": "verify", "seconds": 99.0},
            {"seconds": 50.0},
            "not-a-dict",
        ]
        self.assertAlmostEqual(
            _stage_seconds(calls, ("ask", "triage")), 4.0)
        self.assertAlmostEqual(
            _stage_seconds(calls, ("probe", "probe-repair")), 7.0)


class FailedCallsB9b1Test(unittest.TestCase):
    def _run_review_with_probe(self, probe_text, probe_rc):
        from radarhound import engines as engines_mod
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})
        ask_answer = "\n".join([
            json.dumps({"q": "first claim", "file": "a.py",
                        "line": 1, "risk": 5, "lens": "",
                        "look_at": []}),
            json.dumps({"done": True}),
        ])
        verify_answer = json.dumps({"index": 0, "verdict": "CONFIRMED",
                                    "why": "real", "evidence": []})

        class E:
            name = "fake"
            spec = {}

            def __init__(self):
                self.calls = []

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                self.calls.append({"task": task, "tools": tools})
                if task.startswith("## Findings under review"):
                    return EngineResult(text=verify_answer, seconds=0.01,
                                        rc=0, stderr_tail="")
                if "checkable claim" in task:
                    return EngineResult(text=ask_answer, seconds=0.01,
                                        rc=0, stderr_tail="")
                return EngineResult(text=probe_text, seconds=0.01,
                                    rc=probe_rc, stderr_tail="")

        engine = E()
        engines_mod.register("fake", engine)
        self.addCleanup(engines_mod.unregister, "fake")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\nask_engine = ""\n'
            'triage_engine = ""\nquestions_per_mr = 15\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", engine)}),
            encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            info = run_review(repo=repo, engines={"fake": engine})
        return err.getvalue(), info, engine

    def test_complete_rc1_probe_prints_no_failed_line(self):
        probe_text = _answer(_finding(file="a.py", line=1), done=True)
        stderr, _info, engine = self._run_review_with_probe(probe_text, 1)
        self.assertTrue(any("The claim to check" in c["task"] for c in engine.calls))
        self.assertNotIn("calls failed", stderr)

    def test_empty_rc1_probe_prints_one_failed(self):
        stderr, _info, _engine = self._run_review_with_probe("", 1)
        self.assertIn("1 calls failed", stderr)


class TriageReviewB9b1Test(unittest.TestCase):
    def test_run_review_counts_triage_call(self):
        from radarhound import engines as engines_mod
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})
        ask_answer = "\n".join([
            json.dumps({"q": "first claim alpha", "file": "a.py",
                        "line": 1, "risk": 5, "lens": "",
                        "look_at": []}),
            json.dumps({"q": "second claim beta", "file": "a.py",
                        "line": 3, "risk": 4, "lens": "",
                        "look_at": []}),
            json.dumps({"done": True}),
        ])
        probe_ok = "\n".join([
            json.dumps({"no_defect": True, "why": "guarded",
                        "evidence": ["a.py:3"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            if "checkable claim" in task:
                return ask_answer
            return probe_ok

        fake = FakeEngine(responses=respond)
        tri = FakeEngine(responses={"*": json.dumps({"ids": [2]})})
        engines_mod.register("fake", fake)
        self.addCleanup(engines_mod.unregister, "fake")
        engines_mod.register("tri", tri)
        self.addCleanup(engines_mod.unregister, "tri")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\nask_engine = ""\n'
            'triage_engine = "tri"\nquestions_per_mr = 1\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake),
                        "tri": _pass_entry("tri", tri)}),
            encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            info = run_review(repo=repo,
                              engines={"fake": fake, "tri": tri})
        self.assertIsNotNone(info)
        self.assertEqual(len(tri.calls), 1)
        self.assertEqual(tri.calls[0]["tools"], "none")
        probe_tasks = [c["task"] for c in fake.calls
                       if "The claim to check" in c["task"]]
        self.assertEqual(len(probe_tasks), 1)
        self.assertIn("second claim beta", probe_tasks[0])
        calls_lines = (repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8").splitlines()
        entries = [json.loads(line) for line in calls_lines if line.strip()]
        self.assertEqual(
            sum(1 for e in entries
                if isinstance(e, dict) and e.get("stage") == "triage"), 1)


class TriageEvalB9b1Test(unittest.TestCase):
    def test_run_eval_review_counts_triage_call(self):
        from radarhound import config as config_mod
        from radarhound.review import run_eval_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})
        base = _git(repo, "rev-parse", "HEAD").strip()
        _commit(repo, {"a.py": "x = 9\ny = 2\nz = 3\n"})
        head = _git(repo, "rev-parse", "HEAD").strip()
        ask_answer = "\n".join([
            json.dumps({"q": "first claim alpha", "file": "a.py",
                        "line": 1, "risk": 5, "lens": "",
                        "look_at": []}),
            json.dumps({"q": "second claim beta", "file": "a.py",
                        "line": 3, "risk": 4, "lens": "",
                        "look_at": []}),
            json.dumps({"done": True}),
        ])
        probe_ok = "\n".join([
            json.dumps({"no_defect": True, "why": "guarded",
                        "evidence": ["a.py:3"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            if "checkable claim" in task:
                return ask_answer
            return probe_ok

        fake = FakeEngine(responses=respond)
        tri = FakeEngine(responses={"*": json.dumps({"ids": [2]})})
        (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake),
                        "tri": _pass_entry("tri", tri)}),
            encoding="utf-8")
        cfg = config_mod.default_config()
        cfg.hunt_engines = ["fake"]
        cfg.verify_engine = "fake"
        cfg.hunt_mode = "questions"
        cfg.ask_engine = ""
        cfg.triage_engine = "tri"
        cfg.questions_per_mr = 1
        out = run_eval_review(str(repo), base, head, cfg,
                              engines={"fake": fake, "tri": tri},
                              memory_lessons=[], review_id="eval-tri")
        self.assertIsNotNone(out)
        self.assertEqual(len(tri.calls), 1)


if __name__ == "__main__":
    unittest.main()

