"""B9b2: sibling step, guard added to one action -> same-kind sites asked."""

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound.chunking import Chunk
from radarhound.engines import EngineResult
from radarhound.scope import ChangedFile, Scope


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


def _guard_line(guard="check lock", file="a.py", line=2,
                action="navigate", grep="navigate\\("):
    return json.dumps({
        "guard": guard,
        "file": file,
        "line": line,
        "action": action,
        "grep": grep,
    })


def _probe_ok_answer():
    return "\n".join([
        json.dumps({"no_defect": True, "why": "x",
                    "evidence": ["a.py:1"]}),
        json.dumps({"done": True, "files_read": 1}),
    ])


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-")).resolve()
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
        if isinstance(text, Exception):
            raise text
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


class ParseGuardsB9b2Test(unittest.TestCase):
    def test_valid_line_returned(self):
        from radarhound.passes import questions as qmod

        text = "\n".join([
            _guard_line(guard="check lock", file="a.py", line=2,
                        action="navigate", grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        guards = qmod.parse_guards(text, {"a.py"})
        self.assertEqual(len(guards), 1)
        self.assertEqual(guards[0]["guard"], "check lock")
        self.assertEqual(guards[0]["file"], "a.py")
        self.assertEqual(guards[0]["line"], 2)
        self.assertEqual(guards[0]["action"], "navigate")
        self.assertEqual(guards[0]["grep"], "navigate\\(")

    def test_bad_lines_dropped(self):
        from radarhound.passes import questions as qmod

        cases = [
            _guard_line(file="b.py", line=2),
            _guard_line(line=True),
            _guard_line(line=0),
            _guard_line(guard="   "),
            _guard_line(grep=""),
            _guard_line(grep="x" * 201),
        ]
        for bad in cases:
            text = "\n".join([bad, json.dumps({"done": True})])
            self.assertEqual(qmod.parse_guards(text, {"a.py"}), [],
                             msg=bad[:60])

    def test_same_grep_keeps_first(self):
        from radarhound.passes import questions as qmod

        text = "\n".join([
            _guard_line(guard="first", file="a.py", line=2,
                        grep="navigate\\("),
            _guard_line(guard="second", file="a.py", line=3,
                        grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        guards = qmod.parse_guards(text, {"a.py"})
        self.assertEqual(len(guards), 1)
        self.assertEqual(guards[0]["guard"], "first")

    def test_four_valid_keep_three(self):
        from radarhound.passes import questions as qmod

        lines = [_guard_line(guard="g%d" % i, file="a.py", line=2 + i,
                             grep="pat%d\\(" % i) for i in range(4)]
        lines.append(json.dumps({"done": True}))
        guards = qmod.parse_guards("\n".join(lines), {"a.py"})
        self.assertEqual(len(guards), 3)

    def test_guard_with_q_not_a_claim(self):
        from radarhound.passes import questions as qmod

        obj = {"q": "some claim", "guard": "check",
               "file": "a.py", "line": 2, "grep": "x\\(",
               "risk": 3, "lens": "", "look_at": []}
        text = "\n".join([json.dumps(obj), json.dumps({"done": True})])
        self.assertEqual(qmod.parse_questions(text, {"a.py"}, 6), [])


class BuildAskTaskB9b2Test(unittest.TestCase):
    def _files(self):
        return _scope_for(["a.py"]).files

    def test_code_task_has_guard_paragraph(self):
        from radarhound.passes import questions as qmod

        task = qmod.build_ask_task(["a.py"], "diff a", self._files(),
                                   is_doc=False, per_chunk=6)
        self.assertIn("grep", task)
        self.assertIn("Guard lines are not claims", task)
        self.assertIn("at most 6 lines plus the last one", task)

    def test_doc_task_has_no_guard_paragraph(self):
        from radarhound.passes import questions as qmod

        task = qmod.build_ask_task(["a.py"], "diff a", self._files(),
                                   is_doc=True, per_chunk=6)
        self.assertNotIn("grep", task)
        self.assertNotIn("Guard lines are not claims", task)


class AskMetaB9b2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-meta-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_ok_chunk_carries_guard(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg(parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        answer = "\n".join([
            _qline(file="a.py", line=10, q="claim"),
            _guard_line(file="a.py", line=2),
            json.dumps({"done": True}),
        ])
        engine = _RcEngine([(answer, 0)])
        hunt_mod.run_hunt(
            chunks, {"a.py": "diff a"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="ask")
        guards = chunks[0].hunt.get("guards")
        self.assertEqual(len(guards), 1)
        self.assertEqual(guards[0]["file"], "a.py")

    def test_failed_chunk_has_empty_guards(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg(parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = _RcEngine([("", 0)])
        hunt_mod.run_hunt(
            chunks, {"a.py": "diff a"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="ask")
        self.assertEqual(chunks[0].hunt.get("guards"), [])


def _sibling_repo():
    repo = _make_repo()
    a_py = (
        "def guarded():\n"
        "    if is_locked:\n"
        "        return\n"
        "    navigate(\"x\")\n"
        "\n"
        "\n"
        "def other():\n"
        "    navigate(\"y\")\n"
    )
    b_py = "def f():\n    navigate(\"z\")\n"
    c_py = "def g():\n    navigate(\"w\")\n"
    d_py = "def h():\n    navigate(\"v\")\n"
    t_py = "navigate(\"t\")\n"
    _commit(repo, {
        "a.py": a_py,
        "b.py": b_py,
        "sub/c.py": c_py,
        "d.py": d_py,
        "tests/test_a.py": t_py,
    })
    return repo


class FindSiblingSitesB9b2Test(unittest.TestCase):
    def setUp(self):
        self.repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def _guard(self):
        return {"guard": "check lock", "file": "a.py", "line": 2,
                "action": "navigate", "grep": "navigate\\("}

    def test_order_and_guarded_and_test_dropped(self):
        from radarhound.passes import questions as qmod

        cfg = _cfg()
        guarded, sites, error = qmod.find_sibling_sites(
            str(self.repo), self._guard(), cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertIsNone(error)
        self.assertIsNotNone(guarded)
        paths = [s["path"] for s in sites]
        self.assertEqual(paths, ["a.py", "b.py", "d.py", "sub/c.py"])
        self.assertEqual(sites[0]["line"], 8)

    def test_max_sites_keeps_two(self):
        from radarhound.passes import questions as qmod

        cfg = _cfg()
        _g, sites, _e = qmod.find_sibling_sites(
            str(self.repo), self._guard(), cfg, {"a.py", "b.py"}, 2, 40000)
        self.assertEqual(len(sites), 2)

    def test_small_max_chars_keeps_fewer(self):
        from radarhound.passes import questions as qmod

        cfg = _cfg()
        _g, full, _e = qmod.find_sibling_sites(
            str(self.repo), self._guard(), cfg, {"a.py", "b.py"}, 12, 40000)
        _g2, small, _e2 = qmod.find_sibling_sites(
            str(self.repo), self._guard(), cfg, {"a.py", "b.py"}, 12, 10)
        self.assertTrue(len(small) < len(full))

    def test_no_hits_returns_empty(self):
        from radarhound.passes import questions as qmod

        cfg = _cfg()
        guard = dict(self._guard())
        guard["grep"] = "no_such_call_xyz\\("
        guarded, sites, error = qmod.find_sibling_sites(
            str(self.repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertEqual(sites, [])
        self.assertIsNone(error)

    def test_bad_pattern_returns_error(self):
        from radarhound.passes import questions as qmod

        cfg = _cfg()
        guard = dict(self._guard())
        guard["grep"] = "("
        guarded, sites, error = qmod.find_sibling_sites(
            str(self.repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertIsNotNone(error)
        self.assertEqual(sites, [])


class SiblingRunB9b2Test(unittest.TestCase):
    def setUp(self):
        self.repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-run-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, ask_text, sibling_text, triage_engine=None,
             questions_per_mr=15, cfg_extra=None, budget=None):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg_kwargs = dict(questions_per_mr=questions_per_mr,
                          questions_per_chunk=6, questions_per_file=3,
                          parallel=1)
        if cfg_extra:
            cfg_kwargs.update(cfg_extra)
        cfg = _cfg(**cfg_kwargs)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        if budget is None:
            budget = budget_mod.Budget(40, 30)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch("radarhound.progress.note") as note, \
                mock.patch("radarhound.progress.clear",
                           lambda: note("step ended")):
            findings, records, questions, probes = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget, self.tmp / "c.jsonl", "r1",
                root=None, raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake),
                triage_engine=triage_engine)
        return {"findings": findings, "records": records,
                "notes": [call.args for call in note.call_args_list],
                "questions": questions, "probes": probes,
                "ask": ask_fake, "probe": probe_fake,
                "stderr": err.getvalue(), "budget": budget}

    def _ask_text(self):
        return "\n".join([
            _qline(file="a.py", line=10, q="ask claim"),
            _guard_line(guard="check lock", file="a.py", line=2,
                        action="navigate", grep="navigate\\("),
            json.dumps({"done": True}),
        ])

    def _sibling_text(self):
        return "\n".join([
            _qline(file="b.py", line=2, q="sibling claim"),
            json.dumps({"done": True}),
        ])

    def test_sibling_call_and_claim(self):
        out = self._run(self._ask_text(), self._sibling_text())
        first = out["notes"].index(("sibling", 0, 1))
        self.assertEqual(out["notes"][first:first + 3],
                         [("sibling", 0, 1), ("sibling", 1, 1),
                          ("step ended",)])
        sibling_calls = [c for c in out["ask"].calls
                         if c["task_name"] == "sibling-1.md"]
        self.assertEqual(len(sibling_calls), 1)
        self.assertEqual(sibling_calls[0]["tools"], "none")
        self.assertIn("## Sites of the same kind", sibling_calls[0]["task"])
        self.assertIn("### Site 1: a.py:", sibling_calls[0]["task"])
        got = [q for q in out["questions"]
               if q.get("file") == "b.py" and q.get("q") == "sibling claim"]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["source"], "sibling")
        self.assertEqual(got[0]["guard"], "check lock")
        self.assertEqual(got[0]["chunk"], 1)
        self.assertTrue((self.tmp / "raw" / "sibling-1.txt").exists())
        raw_calls = (self.tmp / "c.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(1 for line in raw_calls
                             if json.loads(line).get("stage") == "sibling"), 1)
        recs = [r for r in out["records"] if r.get("stage") == "sibling"]
        self.assertEqual(len(recs), 1)
        self.assertFalse(recs[0]["failed"])
        probe_claims = []
        for call in out["probe"].calls:
            for line in call["task"].splitlines():
                if line.startswith("Claim: "):
                    probe_claims.append(line[len("Claim: "):])
        self.assertIn("sibling claim", probe_claims)

    def test_sibling_step_false(self):
        out = self._run(self._ask_text(), self._sibling_text(),
                        cfg_extra={"sibling_step": False})
        self.assertEqual([c for c in out["ask"].calls
                          if c["task_name"].startswith("sibling-")], [])
        self.assertEqual(len([q for q in out["questions"]
                              if q.get("source") == "sibling"]), 0)

    def test_budget_stops_sibling(self):
        class OnceBudget(budget_mod.Budget):
            def check(self, reserve_pct=0):
                if self.calls_made == 1:
                    if getattr(self, "_fired", False):
                        return None
                    self._fired = True
                    return "max_calls_per_review reached (40)"
                return None

        out = self._run(self._ask_text(), self._sibling_text(),
                        budget=OnceBudget(40, 30))
        self.assertEqual([c for c in out["ask"].calls
                          if c["task_name"].startswith("sibling-")], [])
        self.assertIn("radarhound: sibling step stopped (",
                      out["stderr"])
        probe_claims = []
        for call in out["probe"].calls:
            for line in call["task"].splitlines():
                if line.startswith("Claim: "):
                    probe_claims.append(line[len("Claim: "):])
        self.assertIn("ask claim", probe_claims)

    def test_sibling_look_at_gets_file_first(self):
        sibling = "\n".join([
            json.dumps({"q": "look claim", "file": "b.py", "line": 2,
                        "risk": 3, "lens": "", "look_at": ["x", "y", "z", "w"]}),
            json.dumps({"done": True}),
        ])
        out = self._run(self._ask_text(), sibling)
        got = [q for q in out["questions"] if q.get("q") == "look claim"][0]
        self.assertEqual(got["look_at"], ["b.py", "x", "y", "z"])

    def test_sibling_order_after_ask(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_text = "\n".join([
            _qline(file="a.py", line=10, q="first"),
            _qline(file="a.py", line=30, q="second"),
            _guard_line(guard="check lock", file="a.py", line=2),
            json.dumps({"done": True}),
        ])
        sibling_text = "\n".join([
            _qline(file="b.py", line=2, q="third"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, questions, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        third = [q for q in questions if q.get("q") == "third"][0]
        self.assertEqual(third["order"], 2)

    def test_sibling_order_after_single_ask(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_text = "\n".join([
            _qline(file="a.py", line=10, q="first"),
            _guard_line(guard="check lock", file="a.py", line=2),
            json.dumps({"done": True}),
        ])
        sibling_text = "\n".join([
            _qline(file="b.py", line=2, q="third"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, questions, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        third = [q for q in questions if q.get("q") == "third"][0]
        self.assertEqual(third["order"], 1)

    def test_sibling_raise_keeps_ask(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_fake = _RcEngine([(self._ask_text(), 0),
                              (RuntimeError("boom"), 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, records, questions, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        recs = [r for r in records if r.get("stage") == "sibling"]
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["failed"])
        self.assertEqual([q for q in questions
                          if q.get("source") == "sibling"], [])
        probe_claims = []
        for call in probe_fake.calls:
            for line in call["task"].splitlines():
                if line.startswith("Claim: "):
                    probe_claims.append(line[len("Claim: "):])
        self.assertIn("ask claim", probe_claims)

    def test_sibling_rc1_complete_kept(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        sibling = "\n".join([
            _qline(file="b.py", line=2, q="rc claim"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(self._ask_text(), 0), (sibling, 1)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, records, questions, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        recs = [r for r in records if r.get("stage") == "sibling"]
        self.assertEqual(len(recs), 1)
        self.assertFalse(recs[0]["failed"])
        self.assertEqual(len([q for q in questions
                              if q.get("q") == "rc claim"]), 1)

    def test_sibling_rc1_no_done_dropped(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        sibling = _qline(file="b.py", line=2, q="rc claim")
        ask_fake = _RcEngine([(self._ask_text(), 0), (sibling, 1)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, records, questions, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        recs = [r for r in records if r.get("stage") == "sibling"]
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["failed"])
        self.assertEqual([q for q in questions
                          if q.get("source") == "sibling"], [])

    def test_sibling_contract_uses_site_paths(self):
        from radarhound.passes import questions as qmod

        guard = {"guard": "check lock", "file": "a.py", "line": 2,
                 "action": "navigate", "grep": "navigate\\("}
        sites = [{"path": "b.py", "line": 2,
                  "text": "2| navigate(\"z\")"}]
        task = qmod.build_sibling_task(guard, "1| def f():", "diff a",
                                       sites)
        self.assertIn(
            'the site\'s path, exactly as in its "### Site" heading', task)
        self.assertNotIn("changed file)", task)
        self.assertNotIn("one of the lenses above", task)

    def test_sibling_task_uses_only_guard_file_diff(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, parallel=1)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff-a-text", "b.py": "diff-b-text"}
        ask_fake = _RcEngine([(self._ask_text(), 0),
                              (self._sibling_text(), 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, _q, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        sibling_calls = [c for c in ask_fake.calls
                         if c["task_name"] == "sibling-1.md"]
        self.assertEqual(len(sibling_calls), 1)
        self.assertIn("diff-a-text", sibling_calls[0]["task"])
        self.assertNotIn("diff-b-text", sibling_calls[0]["task"])


class GuardsAcrossChunksB9b2Test(unittest.TestCase):
    def setUp(self):
        self.repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-multi-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_same_grep_two_chunks_one_call(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask1 = "\n".join([
            _qline(file="a.py", line=10, q="c1"),
            _guard_line(guard="g", file="a.py", line=2,
                        grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        ask2 = "\n".join([
            _qline(file="b.py", line=2, q="c2"),
            _guard_line(guard="g", file="b.py", line=1,
                        grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        sibling = "\n".join([
            _qline(file="b.py", line=2, q="sib"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask1, 0), (ask2, 0), (sibling, 0)], name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, _q, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        self.assertEqual(len([c for c in ask_fake.calls
                              if c["task_name"].startswith("sibling-")]), 1)

    def test_five_guards_capped_at_four(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, parallel=1, sibling_max_guards=4)
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask1 = "\n".join([
            _qline(file="a.py", line=10, q="c1"),
            _guard_line(guard="g0", file="a.py", line=2,
                        grep="navigate\\("),
            _guard_line(guard="g1", file="a.py", line=2, grep="def "),
            _guard_line(guard="g2", file="a.py", line=2, grep="other"),
            json.dumps({"done": True}),
        ])
        ask2 = "\n".join([
            _qline(file="b.py", line=2, q="c2"),
            _guard_line(guard="g3", file="b.py", line=1,
                        grep="g\\(\\)"),
            _guard_line(guard="g4", file="b.py", line=1,
                        grep="h\\(\\)"),
            json.dumps({"done": True}),
        ])
        sibling = "\n".join([
            _qline(file="b.py", line=2, q="sib"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask1, 0), (ask2, 0)] + [(sibling, 0)] * 4,
                             name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30, name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, _q, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(self.repo), budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(self.tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        sibling_calls = [c for c in ask_fake.calls
                         if c["task_name"].startswith("sibling-")]
        self.assertEqual(len(sibling_calls), 4)
        self.assertEqual([c["task_name"] for c in sibling_calls],
                         ["sibling-1.md", "sibling-2.md",
                          "sibling-3.md", "sibling-4.md"])
        self.assertFalse(any("Search used: h\\(\\)" in c["task"]
                             for c in sibling_calls))


class RenderSiblingB9b2Test(unittest.TestCase):
    def test_sibling_counts_in_markdown(self):
        from radarhound import output as output_mod

        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        payload = output_mod.build_payload(
            "r1", scope, type("D", (), {"review": True, "depth": "light",
                                       "reason": "r"})(), chunks, [], [], [], [],
            [], None, {"hunt": "fake", "verify": "fake"}, 1.0,
            hunt_mode="questions",
            questions=[
                {"q": "one", "file": "a.py", "line": 1, "risk": 3,
                 "lens": "", "look_at": [], "rule": "", "chunk": 1,
                 "order": 0, "kept": True, "rank": 1,
                 "dropped_reason": None, "probe_status": "ok",
                 "probe_findings": 0, "no_defect_why": None,
                 "source": "sibling", "guard": "g"},
                {"q": "two", "file": "a.py", "line": 2, "risk": 3,
                 "lens": "", "look_at": [], "rule": "", "chunk": 1,
                 "order": 1, "kept": False, "rank": None,
                 "dropped_reason": "cap", "probe_status": None,
                 "probe_findings": 0, "no_defect_why": None,
                 "source": "sibling", "guard": "g"},
            ],
            probe_failures=[], probe_skipped=[])
        md = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Sibling claims: 2 (kept 1)", md)


class EvalSiblingB9b2Test(unittest.TestCase):
    def test_ask_stages_has_sibling(self):
        from radarhound import eval as eval_mod

        self.assertIn("sibling", eval_mod.ASK_STAGES)
        total = eval_mod._stage_seconds([
            {"stage": "ask", "seconds": 1.0},
            {"stage": "sibling", "seconds": 2.0},
            {"stage": "probe", "seconds": 4.0},
        ], eval_mod.ASK_STAGES)
        self.assertEqual(total, 3.0)


class ConfigSiblingB9b2Test(unittest.TestCase):
    def test_defaults(self):
        cfg = config_mod.default_config()
        self.assertTrue(cfg.sibling_step)
        self.assertEqual(cfg.sibling_max_guards, 4)
        self.assertEqual(cfg.sibling_max_sites, 12)
        self.assertEqual(cfg.sibling_max_chars, 40000)

    def test_toml_types(self):
        root = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(root), True)
        conf_dir = root / ".radarhound"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "config.toml").write_text(
            "sibling_step = false\n"
            "sibling_max_guards = 2\n"
            "sibling_max_sites = 3\n"
            "sibling_max_chars = 100\n",
            encoding="utf-8")
        cfg = config_mod.load(root)
        self.assertFalse(cfg.sibling_step)
        self.assertEqual(cfg.sibling_max_guards, 2)
        self.assertEqual(cfg.sibling_max_sites, 3)
        self.assertEqual(cfg.sibling_max_chars, 100)


class Fix2K1B9b2Test(unittest.TestCase):
    def test_sibling_bounded_renders_few(self):
        from unittest import mock

        from radarhound.passes import questions as qmod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        a_py = ("def guarded():\n"
                "    if is_locked:\n"
                "        return\n"
                '    navigate("x")\n')
        b_py = "".join('def f%d():\n    navigate("n")\n\n' % i
                       for i in range(300))
        _commit(repo, {"a.py": a_py, "b.py": b_py})
        guard = {"guard": "g", "file": "a.py", "line": 2,
                 "action": "", "grep": "navigate\\("}
        cfg = _cfg()
        with mock.patch.object(qmod, "_sibling_render",
                               side_effect=qmod._sibling_render) as spy:
            _guarded, sites, error = qmod.find_sibling_sites(
                str(repo), guard, cfg, {"a.py"}, 2, 40000)
        self.assertIsNone(error)
        self.assertEqual(len(sites), 2)
        self.assertLessEqual(spy.call_count, 5)

    def test_gitutil_timeout_raises(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod

        cmd = ["git", "grep", "-n", "x"]
        with mock.patch.object(
                gitutil_mod.subprocess, "run",
                side_effect=subprocess.TimeoutExpired(cmd, 60)):
            with self.assertRaises(gitutil_mod.GitError) as ctx:
                gitutil_mod.run(["grep", "-n", "x"], cwd=None, timeout=60)
        self.assertIn("timed out", str(ctx.exception))

    def test_sibling_timeout_returns_error(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg()
        guard = {"guard": "g", "file": "a.py", "line": 2,
                 "action": "navigate", "grep": "navigate\\("}
        with mock.patch.object(
                gitutil_mod, "run",
                side_effect=gitutil_mod.GitError(
                    "git grep timed out after 60 s")):
            _guarded, sites, error = qmod.find_sibling_sites(
                str(repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertEqual(sites, [])
        self.assertIsNotNone(error)

    def test_sibling_grep_args_carry_timeout_maxcount_quotepath(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg()
        guard = {"guard": "g", "file": "a.py", "line": 2,
                 "action": "navigate", "grep": "navigate\\("}
        real_run = gitutil_mod.run
        recorded = []

        def _recording(args, cwd=None, env=None, timeout=None):
            recorded.append({"args": list(args), "timeout": timeout})
            return real_run(args, cwd=cwd, env=env, timeout=timeout)

        with mock.patch.object(gitutil_mod, "run",
                               side_effect=_recording):
            qmod.find_sibling_sites(
                str(repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        grep_calls = [c for c in recorded if "grep" in c["args"]]
        self.assertTrue(grep_calls)
        first = grep_calls[0]
        self.assertIn("--max-count", first["args"])
        self.assertIn("core.quotePath=false", first["args"])
        self.assertEqual(first["timeout"], 60)


class Fix2K2B9b2Test(unittest.TestCase):
    def test_inside_snapshot_true(self):
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertTrue(qmod._inside_snapshot(str(repo), "a.py"))

    def test_inside_snapshot_dotdot_false(self):
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertFalse(
            qmod._inside_snapshot(str(repo), "../outside.py"))

    def test_inside_snapshot_symlink_false(self):
        import os

        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        outside_dir = Path(
            tempfile.mkdtemp(prefix="rh-test-b9b2-out-")).resolve()
        self.addCleanup(shutil.rmtree, str(outside_dir), True)
        outside_file = outside_dir / "outside.py"
        outside_file.write_text("x = 1\n", encoding="utf-8")
        try:
            os.symlink(str(outside_file), str(repo / "link.py"))
        except (OSError, NotImplementedError) as exc:
            self.skipTest("symlink not supported: %s" % (exc,))
        self.assertFalse(qmod._inside_snapshot(str(repo), "link.py"))


class Fix2K3B9b2Test(unittest.TestCase):
    def test_sibling_max_guards_zero_makes_no_call(self):
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-g0-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=3, parallel=1,
                   sibling_max_guards=0)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_text = "\n".join([
            _qline(file="a.py", line=10, q="ask claim"),
            _guard_line(guard="check lock", file="a.py", line=2,
                        action="navigate", grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        sibling_text = "\n".join([
            _qline(file="b.py", line=2, q="sibling claim"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)],
                             name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                               name="hunt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _f, _r, _q, _p = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg,
                str(repo), budget_mod.Budget(40, 30),
                tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(tmp / "raw"),
                ask_engine=("ask", ask_fake), triage_engine=None)
        self.assertEqual([c for c in ask_fake.calls
                          if c["task_name"].startswith("sibling-")], [])


class Fix2K4B9b2Test(unittest.TestCase):
    def test_guarded_window_drops_action_keeps_far_site(self):
        from radarhound.passes import questions as qmod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        s_lines = ([""] * 18 + ["if is_locked:", "    exit()",
                    'navigate("x")'] + [""] * 40 + ['navigate("y")'])
        _commit(repo, {"s.py": "\n".join(s_lines) + "\n"})
        far_line = 18 + 3 + 40 + 1
        guard = {"guard": "g", "file": "s.py", "line": 19,
                 "action": "", "grep": "navigate\\("}
        cfg = _cfg()
        _guarded, sites, error = qmod.find_sibling_sites(
            str(repo), guard, cfg, {"s.py"}, 12, 40000)
        self.assertIsNone(error)
        lines = [s["line"] for s in sites]
        self.assertNotIn(21, lines)
        self.assertIn(far_line, lines)


class Fix2K5B9b2Test(unittest.TestCase):
    def _run_with_guard(self, guard_grep, cfg_extra=None,
                        patch_build=False, search_error=None):
        from unittest import mock

        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9b2-k5-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py", "b.py"])
        cfg_kwargs = dict(questions_per_mr=15, questions_per_chunk=6,
                          questions_per_file=3, parallel=1)
        if cfg_extra:
            cfg_kwargs.update(cfg_extra)
        cfg = _cfg(**cfg_kwargs)
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        ask_text = "\n".join([
            _qline(file="a.py", line=10, q="ask claim"),
            _guard_line(guard="check lock", file="a.py", line=2,
                        action="navigate", grep=guard_grep),
            json.dumps({"done": True}),
        ])
        sibling_text = "\n".join([
            _qline(file="b.py", line=2, q="sibling claim"),
            json.dumps({"done": True}),
        ])
        ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)],
                             name="ask")
        probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                               name="hunt")
        err = io.StringIO()
        if patch_build:
            cm = mock.patch.object(
                qmod, "build_sibling_task",
                side_effect=RuntimeError("boom"))
        elif search_error:
            cm = mock.patch.object(
                qmod, "find_sibling_sites",
                return_value=(None, [], search_error))
        else:
            cm = contextlib.nullcontext()
        with cm:
            with contextlib.redirect_stderr(err):
                qmod.run_questions(
                    chunks, diffs, scope, probe_fake, "hunt", cfg,
                    str(repo), budget_mod.Budget(40, 30),
                    tmp / "c.jsonl", "r1", root=None,
                    raw_dir=str(tmp / "raw"),
                    ask_engine=("ask", ask_fake), triage_engine=None)
        return {"ask": ask_fake, "stderr": err.getvalue()}

    def test_sibling_no_sites_is_quiet(self):
        # #120: "sibling guard 1: no sites found" told a reader nothing.
        out = self._run_with_guard("no_such_call_xyz\\(")
        self.assertNotIn("sibling", out["stderr"])
        self.assertNotIn("could not look for other places", out["stderr"])
        self.assertEqual([c for c in out["ask"].calls
                          if c["task_name"].startswith("sibling-")], [])

    def test_a_failed_sibling_search_says_so_in_plain_words(self):
        out = self._run_with_guard("navigate\\(", search_error="grep failed")
        self.assertIn("could not look for other places that may need the "
                      "check this change adds (guard 1: grep failed); the "
                      "rest of the review is unaffected", out["stderr"])

    def test_sibling_build_task_raise_prints_line(self):
        out = self._run_with_guard("navigate\\(", patch_build=True)
        self.assertIn(
            "sibling task for guard 1 could not be built", out["stderr"])


class Fix2K6B9b2Test(unittest.TestCase):
    def test_budget_calls_left_arithmetic(self):
        budget = budget_mod.Budget(4, 30)
        self.assertEqual(budget.calls_left(25), 3)
        budget.note_call()
        self.assertEqual(budget.calls_left(25), 2)

    def test_sibling_yields_to_triage(self):
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)

        def _once(ask_text, sibling_text, triage_engine, budget):
            tmp = Path(
                tempfile.mkdtemp(prefix="rh-test-b9b2-k6-")).resolve()
            self.addCleanup(shutil.rmtree, str(tmp), True)
            scope = _scope_for(["a.py", "b.py"])
            cfg = _cfg(questions_per_mr=1, questions_per_chunk=6,
                       questions_per_file=3, parallel=1,
                       verify_reserve_pct=25)
            chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
            diffs = {"a.py": "diff a", "b.py": "diff b"}
            ask_fake = _RcEngine([(ask_text, 0), (sibling_text, 0)],
                                 name="ask")
            probe_fake = _RcEngine([(_probe_ok_answer(), 0)] * 30,
                                   name="hunt")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                qmod.run_questions(
                    chunks, diffs, scope, probe_fake, "hunt", cfg,
                    str(repo), budget, tmp / "c.jsonl", "r1",
                    root=None, raw_dir=str(tmp / "raw"),
                    ask_engine=("ask", ask_fake),
                    triage_engine=triage_engine)
            return {"ask": ask_fake, "stderr": err.getvalue(),
                    "probe": probe_fake,
                    "triage": (triage_engine[1]
                               if triage_engine is not None else None)}

        ask_text = "\n".join([
            _qline(file="a.py", line=10, q="first"),
            _qline(file="a.py", line=30, q="second"),
            _guard_line(guard="check lock", file="a.py", line=2,
                        action="navigate", grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        sibling_text = "\n".join([
            _qline(file="b.py", line=2, q="sib"),
            json.dumps({"done": True}),
        ])
        triage_fake = _RcEngine([('{"ids": [1]}', 0)], name="triage")
        out = _once(ask_text, sibling_text,
                    ("triage", triage_fake), budget_mod.Budget(4, 30))
        self.assertEqual([c for c in out["ask"].calls
                          if c["task_name"].startswith("sibling-")], [])
        self.assertIn("keeping calls for triage and probes", out["stderr"])
        self.assertEqual(len(triage_fake.calls), 1)
        self.assertEqual(len(out["probe"].calls), 1)
        out2 = _once(ask_text, sibling_text, None,
                     budget_mod.Budget(4, 30))
        self.assertEqual(len([c for c in out2["ask"].calls
                              if c["task_name"] == "sibling-1.md"]), 1)
        self.assertTrue(len(out2["probe"].calls) >= 1)
        out3 = _once(ask_text, sibling_text, None,
                     budget_mod.Budget(3, 30))
        self.assertEqual([c for c in out3["ask"].calls
                          if c["task_name"].startswith("sibling-")], [])
        self.assertIn("keeping a call for probes", out3["stderr"])


class Fix2K7B9b2Test(unittest.TestCase):
    def test_parse_guards_cuts_long_guard(self):
        from radarhound.passes import questions as qmod

        text = "\n".join([
            _guard_line(guard="x" * 1000, file="a.py", line=2,
                        grep="navigate\\("),
            json.dumps({"done": True}),
        ])
        guards = qmod.parse_guards(text, {"a.py"})
        self.assertEqual(len(guards), 1)
        self.assertEqual(len(guards[0]["guard"]), 200)
        self.assertEqual(guards[0]["guard"], "x" * 200)

    def test_sibling_render_cuts_long_line(self):
        from radarhound.passes import questions as qmod

        _s, _e, text = qmod._sibling_render(["x" * 2000], 1, ".py")
        self.assertEqual(text, "1| " + "x" * 400 + " [cut]")


class Fix2bT2B9b2Test(unittest.TestCase):
    def test_grep_empty_returncode_decides(self):
        from radarhound import related as related_mod
        from radarhound.gitutil import GitError

        self.assertTrue(related_mod._is_grep_empty_error(
            GitError("x", stderr="", returncode=1)))
        self.assertFalse(related_mod._is_grep_empty_error(
            GitError("x (exit 1)", stderr="", returncode=-1)))
        self.assertFalse(related_mod._is_grep_empty_error(
            GitError("x", stderr="", returncode=2)))

    def test_grep_empty_old_rule_without_returncode(self):
        from radarhound import related as related_mod
        from radarhound.gitutil import GitError

        self.assertTrue(related_mod._is_grep_empty_error(
            GitError("x (exit 1)", stderr="", returncode=None)))
        self.assertFalse(related_mod._is_grep_empty_error(
            GitError("x", stderr="", returncode=None)))

    def test_gitutil_run_returncode_timeout_and_no_hits(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound import related as related_mod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cmd = ["git", "grep", "-n", "-e", "exit 1"]
        with mock.patch.object(
                gitutil_mod.subprocess, "run",
                side_effect=subprocess.TimeoutExpired(cmd, 60)):
            with self.assertRaises(gitutil_mod.GitError) as ctx:
                gitutil_mod.run(["grep", "-n", "-e", "exit 1"],
                                cwd=str(repo), timeout=60)
        self.assertEqual(ctx.exception.returncode, -1)
        self.assertFalse(
            related_mod._is_grep_empty_error(ctx.exception))
        with self.assertRaises(gitutil_mod.GitError) as ctx2:
            gitutil_mod.run(["grep", "-n", "-e", "no_such_text_xyz",
                             "--", "*.py"], cwd=str(repo))
        self.assertEqual(ctx2.exception.returncode, 1)


class Fix3K2B9b2Test(unittest.TestCase):
    def test_sibling_timeout_no_e_retry(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg()
        guard = {"guard": "g", "file": "a.py", "line": 2,
                 "action": "navigate", "grep": "navigate\\("}
        with mock.patch.object(
                gitutil_mod, "run",
                side_effect=gitutil_mod.GitError(
                    "git grep timed out after 60 s", stderr="",
                    returncode=-1)) as patched:
            _guarded, sites, error = qmod.find_sibling_sites(
                str(repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertEqual(patched.call_count, 1)
        self.assertEqual(sites, [])
        self.assertIsNotNone(error)


class Fix3K3B9b2Test(unittest.TestCase):
    def _wrap_129(self, gitutil_mod):
        real_run = gitutil_mod.run
        recorded = []

        def _wrapper(args, cwd=None, env=None, timeout=None):
            recorded.append(list(args))
            if "--max-count" in list(args):
                raise gitutil_mod.GitError(
                    "usage", stderr="usage", returncode=129)
            return real_run(args, cwd=cwd, env=env, timeout=timeout)

        return recorded, _wrapper

    def test_max_count_129_falls_back_to_plain_p(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound.passes import questions as qmod

        repo = _sibling_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg()
        guard = {"guard": "check lock", "file": "a.py", "line": 2,
                 "action": "navigate", "grep": "navigate\\("}
        recorded, wrapper = self._wrap_129(gitutil_mod)
        with mock.patch.object(gitutil_mod, "run",
                               side_effect=wrapper):
            _guarded, sites, error = qmod.find_sibling_sites(
                str(repo), guard, cfg, {"a.py", "b.py"}, 12, 40000)
        self.assertIsNone(error)
        paths = [s["path"] for s in sites]
        self.assertEqual(paths, ["a.py", "b.py", "d.py", "sub/c.py"])
        self.assertEqual(len(recorded), 2)
        self.assertIn("--max-count", recorded[0])
        self.assertIn("-P", recorded[1])
        self.assertNotIn("--max-count", recorded[1])

    def test_max_count_fallback_caps_twenty_per_path(self):
        from unittest import mock

        from radarhound import gitutil as gitutil_mod
        from radarhound.passes import questions as qmod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        b_py = "".join('def f%d():\n    navigate("n")\n\n' % i
                       for i in range(30))
        _commit(repo, {"b.py": b_py})
        guard = {"guard": "g", "file": "b.py", "line": 1,
                 "action": "", "grep": "navigate\\("}
        cfg = _cfg()
        recorded, wrapper = self._wrap_129(gitutil_mod)
        with mock.patch.object(gitutil_mod, "run",
                               side_effect=wrapper):
            _guarded, sites, error = qmod.find_sibling_sites(
                str(repo), guard, cfg, {"b.py"}, 30, 40000)
        self.assertIsNone(error)
        self.assertEqual(len(sites), 19)


class Fix3K4B9b2Test(unittest.TestCase):
    def test_catch_all_grep_dropped(self):
        from radarhound.passes import questions as qmod

        for grep in [".*", "^", "a*", "x\ny"]:
            text = "\n".join([
                _guard_line(guard="g", file="a.py", line=2,
                            action="navigate", grep=grep),
                json.dumps({"done": True}),
            ])
            self.assertEqual(qmod.parse_guards(text, {"a.py"}), [],
                             msg=repr(grep))

    def test_valid_grep_kept(self):
        from radarhound.passes import questions as qmod

        for grep in ["navigate\\(", "(?<!\\w)go\\("]:
            text = "\n".join([
                _guard_line(guard="g", file="a.py", line=2,
                            action="navigate", grep=grep),
                json.dumps({"done": True}),
            ])
            guards = qmod.parse_guards(text, {"a.py"})
            self.assertEqual(len(guards), 1, msg=repr(grep))
            self.assertEqual(guards[0]["grep"], grep)


if __name__ == "__main__":
    unittest.main()
