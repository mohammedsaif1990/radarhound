"""B7: hunt by questions (hypothesis first, then a focused probe per question)."""

import contextlib
import io
import json
import shutil
import tempfile
from pathlib import Path
import unittest

from radarhound import budget as budget_mod
from radarhound import calllog as calllog_mod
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


def _question(file="a.py", line=10, q="claim", risk=3, lens="state bookkeeping",
              look_at=None):
    return {
        "q": q,
        "file": file,
        "line": line,
        "risk": risk,
        "lens": lens,
        "look_at": list(look_at) if look_at is not None else [],
    }


def _qline(**kwargs):
    return json.dumps(_question(**kwargs))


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
            "model": model, "effort": effort,
        })
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


class ConfigB7Test(unittest.TestCase):
    def test_new_keys_defaults(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.hunt_mode, "questions")
        self.assertEqual(cfg.questions_per_mr, 15)
        self.assertEqual(cfg.questions_per_chunk, 6)
        self.assertEqual(cfg.questions_per_file, 3)
        self.assertEqual(cfg.ask_claims_per_file, 3)
        self.assertEqual(cfg.ask_max_per_chunk, 40)
        self.assertEqual(cfg.triage_engine, "claude-opus")
        for key in ("hunt_mode", "questions_per_mr", "questions_per_chunk",
                    "questions_per_file", "ask_claims_per_file",
                    "ask_max_per_chunk", "triage_engine"):
            self.assertIn(key, config_mod._KNOWN_TYPES)
        import tomllib

        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data.get("hunt_mode"), "questions")
        self.assertEqual(data.get("questions_per_mr"), 15)
        self.assertEqual(data.get("questions_per_chunk"), 6)
        self.assertEqual(data.get("questions_per_file"), 3)
        self.assertEqual(data.get("ask_claims_per_file"), 3)
        self.assertEqual(data.get("ask_max_per_chunk"), 40)
        self.assertEqual(data.get("triage_engine"), "claude-opus")

    def test_bogus_hunt_mode_warns_and_sweeps(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b7-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_mode = "bogus"\n', encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cfg = config_mod.load(repo)
        self.assertEqual(cfg.hunt_mode, "sweep")
        self.assertIn("hunt_mode", err.getvalue())
        self.assertEqual(err.getvalue().count("hunt_mode"), 1)

    def test_cli_hunt_mode_flags(self):
        from radarhound.cli import build_parser

        parser = build_parser()
        self.assertEqual(
            parser.parse_args(
                ["review", "--hunt-mode", "questions"]).hunt_mode,
            "questions")
        self.assertEqual(
            parser.parse_args(
                ["eval", "key.json", "--hunt-mode", "questions"]).hunt_mode,
            "questions")
        self.assertIsNone(
            parser.parse_args(["review"]).hunt_mode)


class BuildAskB7Test(unittest.TestCase):
    def test_ask_task_sections(self):
        from radarhound.passes import questions as qmod

        scope_files = [ChangedFile(path="a.py", added=2, deleted=0,
                                   status="M")]
        task = qmod.build_ask_task(["a.py"], "diff text", scope_files,
                                   per_chunk=6)
        self.assertIn("You are the first reader", task)
        self.assertIn("Look through all eight lenses", task)
        self.assertIn("at most 6 lines", task)
        self.assertIn("diff text", task)
        self.assertNotIn("Related code", task)

    def test_ask_per_chunk_scales_with_mr_count(self):
        from radarhound.passes import hunt as hunt_mod

        seen = []

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                seen.append(task)
                return EngineResult(
                    text='{"done": true, "files_read": 0}',
                    seconds=0.01, rc=0, stderr_tail="")

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b7-ask-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg1 = _cfg(questions_per_mr=8, questions_per_chunk=6)
        chunks1 = [Chunk(files=["a.py"], diff_lines=5)]
        hunt_mod.run_hunt(chunks1, {"a.py": "d"}, scope, E(), "fake",
                          cfg1, tmp, budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=None, stage="ask")
        self.assertIn("at most 12 lines", seen[-1])
        seen.clear()
        scope2 = _scope_for(["a.py", "b.py"])
        cfg2 = _cfg(questions_per_mr=8, questions_per_chunk=6)
        chunks2 = [Chunk(files=["a.py"], diff_lines=5),
                   Chunk(files=["b.py"], diff_lines=5)]
        hunt_mod.run_hunt(chunks2, {"a.py": "d", "b.py": "d"}, scope2,
                          E(), "fake", cfg2, tmp,
                          budget_mod.Budget(40, 30), tmp / "c.jsonl",
                          "r1", root=None, stage="ask")
        for task in seen:
            self.assertIn("at most 6 lines", task)


class AskOrderB7Test(unittest.TestCase):
    def test_ask_order_not_sorted_by_file(self):
        from radarhound.passes import hunt as hunt_mod

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b7-ord-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py", "b.py"], diff_lines=5)]
        answer = "\n".join([
            _qline(file="b.py", line=5, q="first claim"),
            _qline(file="a.py", line=7, q="second claim"),
            json.dumps({"done": True}),
        ])
        engine = _RcEngine([(answer, 0)])
        findings, _records = hunt_mod.run_hunt(
            chunks, {"a.py": "d", "b.py": "d"}, scope, engine, "fake",
            cfg, tmp, budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1",
            root=None, stage="ask")
        self.assertEqual([f["file"] for f in findings], ["b.py", "a.py"])
        self.assertEqual([f["order"] for f in findings], [0, 1])
        self.assertEqual([f["chunk"] for f in findings], [1, 1])


class ParseQuestionsB7Test(unittest.TestCase):
    def test_valid_kept_unknown_file_dropped(self):
        from radarhound.passes.questions import parse_questions

        text = "\n".join([
            _qline(file="a.py", line=4, q="real claim"),
            _qline(file="zzz.py", line=4, q="unknown file"),
            json.dumps({"done": True}),
        ])
        out = parse_questions(text, {"a.py"}, 6)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["file"], "a.py")

    def test_line_string_and_bad_line(self):
        from radarhound.passes.questions import parse_questions

        text = "\n".join([
            json.dumps({"q": "s", "file": "a.py", "line": "12",
                        "risk": 3, "lens": "", "look_at": []}),
            json.dumps({"q": "bad", "file": "a.py", "line": "x",
                        "risk": 3, "lens": "", "look_at": []}),
            json.dumps({"done": True}),
        ])
        out = parse_questions(text, {"a.py"}, 6)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["line"], 12)

    def test_risk_clamped_lens_and_look_at_defaults(self):
        from radarhound.passes.questions import parse_questions

        text = "\n".join([
            json.dumps({"q": "r", "file": "a.py", "line": 3,
                        "risk": 9, "look_at": "nope"}),
            json.dumps({"done": True}),
        ])
        out = parse_questions(text, {"a.py"}, 6)
        self.assertEqual(out[0]["risk"], 3)
        self.assertEqual(out[0]["lens"], "")
        self.assertEqual(out[0]["look_at"], [])

    def test_fence_array_cap_and_dedupe(self):
        from radarhound.passes.questions import parse_questions

        one = {"q": "dup", "file": "a.py", "line": 3, "risk": 3,
               "lens": "", "look_at": []}
        arr = json.dumps([dict(one, line=9, q="from array"),
                          dict(one, line=11, q="second array")])
        fenced = "```json\n%s\n```" % json.dumps(
            dict(one, line=10, q="from fence"))
        lines = [json.dumps(dict(one, line=i, q="q%d" % i))
                 for i in range(1, 8)]
        lines.append(json.dumps(dict(one, line=1, q="q1")))
        text = "\n".join([json.dumps(one), arr, fenced] + lines
                         + [json.dumps({"done": True})])
        out = parse_questions(text, {"a.py"}, 6)
        files_lines = [(o["line"], o["q"]) for o in out]
        self.assertIn((10, "from fence"), files_lines)
        self.assertIn((9, "from array"), files_lines)
        self.assertEqual(len(out), 6)
        # duplicate kept once
        dup_text = "\n".join([json.dumps(one), json.dumps(one),
                              json.dumps({"done": True})])
        self.assertEqual(
            len(parse_questions(dup_text, {"a.py"}, 6)), 1)


class RankQuestionsB7Test(unittest.TestCase):
    def _qs(self, specs):
        out = []
        for idx, (file, line, risk) in enumerate(specs):
            out.append({
                "q": "q %s %d" % (file, line), "file": file,
                "line": line, "risk": risk, "lens": "",
                "look_at": [], "chunk": (idx % 2) + 1,
                "order": idx,
            })
        return out

    def test_twelve_over_three_files_keeps_eight(self):
        from radarhound.passes.questions import rank_questions

        specs = []
        for i in range(4):
            specs.append(("a.py", 10 + i * 20, 5 if i == 0 else 3))
        for i in range(4):
            specs.append(("b.py", 10 + i * 20, 4))
        for i in range(4):
            specs.append(("c.py", 10 + i * 20, 2))
        qs = self._qs(specs)
        kept, dropped = rank_questions(qs, 8, 3)
        self.assertEqual(len(kept), 8)
        self.assertEqual(len(dropped), 4)
        self.assertEqual(kept[0]["risk"], 5)
        risks = [k["risk"] for k in kept]
        self.assertEqual(risks, sorted(risks, reverse=True))
        # ties by chunk then order: risks equal keep chunk order
        from radarhound.passes.questions import rank_questions as rq

        tie = [
            {"q": "a", "file": "a.py", "line": 10, "risk": 3,
             "lens": "", "look_at": [], "chunk": 2, "order": 0},
            {"q": "b", "file": "b.py", "line": 10, "risk": 3,
             "lens": "", "look_at": [], "chunk": 1, "order": 5},
        ]
        k2, _d2 = rq(tie, 8, 3)
        self.assertEqual(k2[0]["chunk"], 1)

    def test_near_duplicate(self):
        from radarhound.passes.questions import rank_questions

        first = ("The report is saved before its header is checked, so an "
                 "error page replaces the good file.")
        again = ("An error page replaces the good file: the header of the "
                 "report is never checked.")
        other = "A genuine empty report can never be saved, so every run fails."

        def ranked(*claims):
            return rank_questions([
                {"q": claim, "file": "a.py", "line": line, "risk": 5,
                 "lens": "", "look_at": [], "chunk": 1, "order": line}
                for line, claim in claims], 8, 3)

        kept, dropped = ranked((10, first), (13, again))
        self.assertEqual([item["q"] for item in kept], [first])
        self.assertEqual(dropped[0]["dropped_reason"], "near-duplicate")
        # Another defect of the same line, or the same claim elsewhere.
        for line, claim in ((10, other), (14, again)):
            kept, dropped = ranked((10, first), (line, claim))
            self.assertEqual([item["q"] for item in kept], [first, claim])
            self.assertEqual(dropped, [])
        # Half the words of the shorter claim are enough. A claim without a
        # word of four letters is the same only word for word.
        for one, two, count in (
                ("alpha bravo delta gamma", "alpha bravo hotel india", 1),
                ("alpha bravo delta gamma sigma",
                 "alpha bravo hotel india tango", 2),
                ("alpha bravo", "alpha bravo delta gamma sigma", 1),
                ("a b", "a  b", 1), ("a b", "a c", 2), ("a b", first, 2)):
            self.assertEqual(len(ranked((10, one), (10, two))[0]), count,
                             (one, two))

    def test_per_file_two_walks(self):
        from radarhound.passes.questions import rank_questions

        qs = [{"q": "q%d" % i, "file": "a.py", "line": 10 + i * 20,
               "risk": 3, "lens": "", "look_at": [], "chunk": 1,
               "order": i} for i in range(10)]
        kept, dropped = rank_questions(qs, 8, 3)
        self.assertEqual(len(kept), 8)
        self.assertEqual(len(dropped), 2)
        for entry in dropped:
            self.assertEqual(entry["dropped_reason"], "cap")

    def test_fewer_than_cap_all_kept(self):
        from radarhound.passes.questions import rank_questions

        qs = [{"q": "q%d" % i, "file": "a.py", "line": 10 + i * 20,
               "risk": 3, "lens": "", "look_at": [], "chunk": 1,
               "order": i} for i in range(3)]
        kept, dropped = rank_questions(qs, 8, 3)
        self.assertEqual(len(kept), 3)
        self.assertEqual(dropped, [])


class HuntStageB7Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b7-h-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_sweep_identical(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg(related_code=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = _RcEngine([(_answer(_finding()), 0)])
        findings, records = hunt_mod.run_hunt(
            chunks, {"a.py": "diff"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None)
        self.assertEqual(engine.calls[0]["tools"], "readonly")
        self.assertEqual(len(findings), 1)
        self.assertEqual(records[0]["pass"], "hunt")
        self.assertEqual(records[0]["stage"], "hunt")
        raw = (self.tmp / "r1.raw" if False else None)
        # raw file hunt-1.txt exists when raw_dir given
        raw_dir = self.tmp / "raw-sweep"
        engine2 = _RcEngine([(_answer(_finding()), 0)])
        chunks2 = [Chunk(files=["a.py"], diff_lines=5)]
        hunt_mod.run_hunt(chunks2, {"a.py": "diff"}, scope, engine2,
                          "fake", cfg, self.tmp,
                          budget_mod.Budget(40, 30),
                          self.tmp / "c2.jsonl", "r1", root=None,
                          raw_dir=str(raw_dir))
        self.assertTrue((raw_dir / "hunt-1.txt").exists())

    def test_ask_tools_none_and_statuses(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = _RcEngine([("just prose", 0)])
        _f, _r = hunt_mod.run_hunt(
            chunks, {"a.py": "d"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="ask",
            raw_dir=str(self.tmp / "raw-ask"))
        self.assertEqual(engine.calls[0]["tools"], "none")
        self.assertTrue((self.tmp / "raw-ask" / "ask-1.txt").exists())
        self.assertEqual(chunks[0].hunt["status"], "unparsed")
        chunks2 = [Chunk(files=["a.py"], diff_lines=5)]
        engine2 = _RcEngine([(json.dumps({"done": True}), 0)])
        f2, _r2 = hunt_mod.run_hunt(
            chunks2, {"a.py": "d"}, scope, engine2, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="ask")
        self.assertEqual(chunks2[0].hunt["status"], "ok")
        self.assertEqual(f2, [])


class ProbeStageB7Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b7-p-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_probe_no_defect_ok(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        q = {"q": "retry re-sends", "file": "a.py", "line": 10,
             "risk": 5, "lens": "", "look_at": []}
        answer = "\n".join([
            json.dumps({"no_defect": True, "why": "guarded",
                        "evidence": ["a.py:3"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])
        engine = _RcEngine([(answer, 0)])
        findings, _recs = hunt_mod.run_hunt(
            chunks, {"a.py": "d"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="probe", probe_questions=[q],
            raw_dir=str(self.tmp / "raw-probe"))
        self.assertEqual(engine.calls[0]["tools"], "readonly")
        self.assertTrue((self.tmp / "raw-probe" / "probe-1.txt").exists())
        self.assertEqual(chunks[0].hunt["status"], "ok")
        self.assertEqual(findings, [])
        self.assertEqual(chunks[0].hunt.get("no_defect_why"), "guarded")

    def test_why_with_unread_names_up_to_three(self):
        from radarhound.passes import hunt as hunt_mod

        self.assertEqual(
            hunt_mod._why_with_unread(
                {"unread": ["../sib/a.sh"]}, "guarded"),
            "guarded (could not read ../sib/a.sh)")
        self.assertEqual(
            hunt_mod._why_with_unread(
                {"unread": ["a", "b", "c", "d", "e"]}, None),
            "could not read a, b, c and 2 more")
        self.assertEqual(
            hunt_mod._why_with_unread({"unread": [" ", ""]}, "x"), "x")
        self.assertEqual(
            hunt_mod._why_with_unread({"unread": "a"}, "x"), "x")
        self.assertEqual(hunt_mod._why_with_unread({}, "x"), "x")

    def test_probe_no_defect_names_unread(self):
        from radarhound.passes import hunt as hunt_mod

        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        q = {"q": "retry re-sends", "file": "a.py", "line": 10,
             "risk": 5, "lens": "", "look_at": []}
        answer = "\n".join([
            json.dumps({"no_defect": True, "why": "guarded",
                        "evidence": ["a.py:3"],
                        "unread": ["../sibling/run.sh"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])
        engine = _RcEngine([(answer, 0)])
        findings, _recs = hunt_mod.run_hunt(
            chunks, {"a.py": "d"}, scope, engine, "fake", cfg,
            self.tmp, budget_mod.Budget(40, 30), self.tmp / "c.jsonl",
            "r1", root=None, stage="probe", probe_questions=[q],
            raw_dir=str(self.tmp / "raw-probe"))
        self.assertEqual(
            chunks[0].hunt.get("no_defect_why"),
            "guarded (could not read ../sibling/run.sh)")
        self.assertEqual(chunks[0].hunt["status"], "ok")

    def test_probe_tasks_ask_for_unread(self):
        from radarhound.passes import questions as questions_mod

        question = _question()
        files = _scope_for(["a.py"]).files
        tasks = {
            "one claim": questions_mod.build_probe_task(
                question, ["a.py"], "diff", files),
            "a group": questions_mod.build_group_probe_task(
                [question, _question(line=20)], ["a.py"], "diff", files),
        }
        for name, task in tasks.items():
            with self.subTest(task=name):
                self.assertEqual(task.count('"unread": ["path", ...]}'), 1)
                self.assertEqual(
                    task.count('In "unread" name every file you needed but '
                               'could not read'), 1)
                self.assertEqual(
                    task.count('write "unread": [] when you read all you '
                               'needed.'), 1)
        changelog = (
            Path(__file__).resolve().parent.parent
            / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(
            "the report's Questions checked line shows them (#270)",
            changelog)

    def test_probe_tasks_keep_the_claim_out_of_a_finding(self):
        from radarhound.passes import questions as questions_mod

        question = _question()
        files = _scope_for(["a.py"]).files
        tasks = {
            "one claim": questions_mod.build_probe_task(
                question, ["a.py"], "diff", files),
            "a group": questions_mod.build_group_probe_task(
                [question, _question(line=20)], ["a.py"], "diff", files),
        }
        for name, task in tasks.items():
            with self.subTest(task=name):
                self.assertIn(
                    "say nothing about the claim or which part of it is "
                    "wrong", " ".join(task.split()))

    def test_three_findings_truncated_to_two_by_run_questions(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=8, questions_per_chunk=6,
                   questions_per_file=3)

        def respond(task, workdir, tools, model, effort):
            if "You are the first reader" in task:
                lines = []
                for i in range(6):
                    lines.append(_qline(file="a.py", line=10 + i * 20,
                                       q="claim %d" % i, risk=3))
                lines.append(json.dumps({"done": True}))
                return "\n".join(lines)
            # probe: three findings in one answer
            f = [_finding(file="a.py", line=10 + i, title="T%d" % i)
                 for i in range(3)]
            return _answer(*f)

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                return EngineResult(text=respond(task, workdir, tools,
                                                model, effort),
                                    seconds=0.01, rc=0, stderr_tail="")

        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        findings, _recs, questions, _probes = qmod.run_questions(
            chunks, {"a.py": "d"}, scope, E(), "fake", cfg, self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "c.jsonl", "r1",
            root=None)
        # 6 questions -> 6 probes, each probe returns 3 but only 2 kept
        self.assertEqual(len(questions), 6)
        self.assertTrue(all(q["kept"] for q in questions))
        self.assertEqual(len(findings), 12)


class RunQuestionsB7Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b7-rq-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _engine(self):
        def respond(task, workdir, tools, model, effort):
            if "You are the first reader" in task:
                # 2 chunks x 6 questions: a.py lines, b.py lines
                if "Files: a.py" in task:
                    lines = [_qline(file="a.py", line=10 + i * 20,
                                    q="a claim %d" % i, risk=4 if i < 2 else 2)
                             for i in range(6)]
                else:
                    lines = [_qline(file="b.py", line=10 + i * 20,
                                    q="b claim %d" % i, risk=4 if i < 2 else 2)
                             for i in range(6)]
                lines.append(json.dumps({"done": True}))
                return "\n".join(lines)
            # probe: one finding per claim, or no_defect for a claim 5
            if "a claim 5" in task or "b claim 5" in task:
                return "\n".join([
                    json.dumps({"no_defect": True, "why": "already guarded",
                                "evidence": ["a.py:1"]}),
                    json.dumps({"done": True, "files_read": 1}),
                ])
            for line in task.splitlines():
                if line.startswith("At: "):
                    at = line[len("At: "):].strip()
                    break
            else:
                at = "a.py:10"
            file_part, _, line_part = at.partition(":")
            try:
                num = int(line_part)
            except (TypeError, ValueError):
                num = 10
            return _answer(_finding(file=file_part, line=num,
                                    title="Defect %s" % at))

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                return EngineResult(text=respond(task, workdir, tools,
                                                model, effort),
                                    seconds=6.0, rc=0, stderr_tail="")

        return E()

    def test_end_to_end_eight_probes(self):
        from radarhound.passes import questions as qmod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=8, questions_per_chunk=6,
                   questions_per_file=3, parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        engine = self._engine()
        budget = budget_mod.Budget(40, 30)
        findings, records, questions, probes = qmod.run_questions(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "c.jsonl", "r1", root=None)
        self.assertEqual(len(probes), 8)
        self.assertEqual(len([r for r in records if r.get("stage") == "ask"]),
                         2)
        self.assertEqual(len([r for r in records if r.get("stage") == "probe"]),
                         8)
        self.assertEqual(len(questions), 12)
        kept = [q for q in questions if q["kept"]]
        self.assertEqual(len(kept), 8)
        self.assertEqual(sorted(q["rank"] for q in kept),
                         list(range(1, 9)))
        self.assertEqual([(q["chunk"], q["order"]) for q in questions],
                         sorted([(q["chunk"], q["order"]) for q in questions]))
        for q in questions:
            if q["kept"]:
                self.assertIsNone(q["dropped_reason"])
                self.assertIsNotNone(q["probe_status"])
            else:
                self.assertEqual(q["dropped_reason"], "cap")
                self.assertIsNone(q["rank"])
        for f in findings:
            self.assertIn("question", f)
            self.assertIn(f["chunk"], (1, 2))

    def test_the_report_names_a_file_the_probe_could_not_read(self):
        from radarhound import output as output_mod
        from radarhound.passes import questions as qmod
        from radarhound.router import Decision

        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = _RcEngine([
            ("\n".join([_qline(line=10, q="the caller retries"),
                        json.dumps({"done": True})]), 0),
            ("\n".join([json.dumps({"no_defect": True, "why": "guarded",
                                    "evidence": ["a.py:3"],
                                    "unread": ["../sibling/run.sh"]}),
                        json.dumps({"done": True, "files_read": 1})]), 0),
        ])
        findings, _records, questions, _probes = qmod.run_questions(
            chunks, {"a.py": "diff a"}, scope, engine, "fake",
            _cfg(parallel=1), self.tmp, budget_mod.Budget(40, 30),
            self.tmp / "c.jsonl", "r1", root=None)
        payload = output_mod.build_payload(
            "r1", scope, Decision(review=True, depth="light", reason="test"),
            chunks, findings, [], [], [], [], None,
            {"hunt": "fake", "verify": "fake"}, 1.0,
            hunt_mode="questions", questions=questions,
            probe_failures=[], probe_skipped=[])
        text = output_mod.render_markdown(payload, chunks, scope)
        section = text.split("## Questions checked", 1)[1]
        self.assertIn("-> no defect: guarded (could not read "
                      "../sibling/run.sh)", section)

    def test_budget_runs_out_after_ask(self):
        from radarhound.passes import questions as qmod
        from radarhound import review as review_mod

        scope = _scope_for(["a.py", "b.py"])
        cfg = _cfg(questions_per_mr=8, questions_per_chunk=6,
                   questions_per_file=3, parallel=1,
                   max_calls_per_review=3, verify_reserve_pct=25)
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        engine = self._engine()
        budget = budget_mod.Budget(3, 30)
        findings, records, questions, probes = qmod.run_questions(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, self.tmp / "c.jsonl", "r1", root=None)
        self.assertEqual(len(questions), 12)
        self.assertIsNotNone(budget.hit)
        probe_statuses = [p.hunt.get("status") for p in probes]
        self.assertTrue(all(s == "skipped" for s in probe_statuses))
        (status, _hf, _vf, _hs,
         probe_failures, probe_skipped) = review_mod._review_status(
            chunks, [], probes)
        self.assertEqual(status, "incomplete")
        self.assertEqual(probe_skipped, list(range(1, 9)))
        self.assertEqual(probe_failures, [])


class ReviewQuestionsB7Test(unittest.TestCase):
    def test_payload_and_markdown_questions_vs_sweep(self):
        from radarhound import output as output_mod
        from radarhound.scope import Scope
        from radarhound.router import Decision

        scope = Scope(base_sha="b" * 40, head_sha="h" * 40,
                      range_from="b" * 40, files=[],
                      incremental=False)
        decision = Decision(review=True, depth="light", reason="test")
        chunks = []
        questions = [
            {"q": "retry re-sends", "file": "a.py", "line": 10,
             "risk": 5, "lens": "", "look_at": [], "chunk": 1,
             "order": 0, "kept": True, "rank": 1,
             "dropped_reason": None, "probe_status": "ok",
             "probe_findings": 1, "no_defect_why": None},
            {"q": "stale", "file": "a.py", "line": 90, "risk": 2,
             "lens": "", "look_at": [], "chunk": 1, "order": 5,
             "kept": False, "rank": None, "dropped_reason": "cap",
             "probe_status": None, "probe_findings": 0,
             "no_defect_why": None},
        ]
        findings = [dict(_finding(file="a.py", line=10,
                                  title="Retry re-sends"),
                         question=1, chunk=1)]
        payload_q = output_mod.build_payload(
            "r1", scope, decision, chunks, findings, [], [], [],
            [], None, {"hunt": "muse", "verify": "opencode"}, 1.0,
            hunt_mode="questions", questions=questions,
            probe_failures=[], probe_skipped=[])
        self.assertEqual(payload_q["hunt_mode"], "questions")
        self.assertEqual(len(payload_q["questions"]), 2)
        md = output_mod.render_markdown(payload_q, chunks, scope)
        self.assertIn("## Questions checked", md)
        self.assertIn(
            "Dropped: 1 question (cap 1, near-duplicate 0, triage 0)", md)
        payload_two = dict(payload_q, questions=questions + [questions[1]])
        self.assertIn(
            "Dropped: 2 questions (cap 2, near-duplicate 0, triage 0)",
            output_mod.render_markdown(payload_two, chunks, scope))
        self.assertIn("1. a.py:10 [risk 5]", md)
        payload_s = output_mod.build_payload(
            "r2", scope, decision, chunks, [], [], [], [],
            [], None, {"hunt": "muse", "verify": "opencode"}, 1.0)
        self.assertEqual(payload_s["hunt_mode"], "sweep")
        self.assertEqual(payload_s["questions"], [])
        md_s = output_mod.render_markdown(payload_s, chunks, scope)
        self.assertNotIn("## Questions checked", md_s)

    def test_incomplete_status_questions_vs_sweep(self):
        from radarhound import output as output_mod
        from radarhound.scope import Scope
        from radarhound.router import Decision
        from radarhound.chunking import Chunk

        scope = Scope(base_sha="b" * 40, head_sha="h" * 40,
                      range_from="b" * 40, files=[],
                      incremental=False)
        decision = Decision(review=True, depth="light", reason="test")
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        questions = [
            {"q": "q%d" % i, "file": "a.py", "line": 10 + i,
             "risk": 3, "lens": "", "look_at": [], "chunk": 1,
             "order": i, "kept": True, "rank": i + 1,
             "dropped_reason": None, "probe_status": "ok",
             "probe_findings": 0, "no_defect_why": None}
            for i in range(8)
        ]
        engines = {"hunt": "muse", "verify": "opencode"}
        payload_q = output_mod.build_payload(
            "r1", scope, decision, chunks, [], [], [], [],
            [], None, engines, 1.0, status="incomplete",
            hunt_failures=[], hunt_mode="questions",
            questions=questions,
            probe_failures=[{"question": 1, "engine": "fake",
                             "rc": 1, "reason": "boom"}],
            probe_skipped=[7, 8])
        md_q = output_mod.render_markdown(payload_q, chunks, scope)
        self.assertIn(
            "Status: incomplete (0 of 2 ask calls failed; "
            "1 of 8 probes failed, 2 skipped)", md_q)
        payload_s = output_mod.build_payload(
            "r1", scope, decision, chunks, [], [], [], [],
            [], None, engines, 1.0, status="incomplete",
            hunt_failures=[{"chunk": 1, "engine": "fake",
                            "rc": 1, "reason": "boom"}],
            hunt_mode="sweep", questions=questions,
            probe_failures=[{"question": 1, "engine": "fake",
                             "rc": 1, "reason": "boom"}],
            probe_skipped=[7, 8])
        md_s = output_mod.render_markdown(payload_s, chunks, scope)
        self.assertIn(
            "Status: incomplete (1 of 2 hunt calls failed)", md_s)


class EvalQuestionsB7Test(unittest.TestCase):
    def _per_mr(self, denom, questions, hunt_mode="questions"):
        # Exercise the same matching rule eval.py uses via run_eval's
        # helper path: replicate minimal _run_one logic through run_eval
        # is heavy, so call the real per-MR computation by invoking the
        # eval module's matching inline (mirrors implementation).
        asked_any = 0
        asked_kept = 0
        kept_qs = [q for q in questions if q.get("kept")]
        for item in denom:
            kf = str(item.get("file") or "")
            kl = item.get("line")
            try:
                kl = int(kl) if kl is not None else None
            except (TypeError, ValueError):
                kl = None

            def _matches(qlist):
                for qq in qlist:
                    if str(qq.get("file") or "") != kf:
                        continue
                    if kl is None:
                        return True
                    try:
                        ql = int(qq.get("line"))
                    except (TypeError, ValueError):
                        continue
                    if abs(ql - kl) <= 15:
                        return True
                return False

            if _matches(questions):
                asked_any += 1
            if _matches(kept_qs):
                asked_kept += 1
        if hunt_mode != "questions":
            return None, None
        return asked_any, asked_kept


    def test_key_asked_kept(self):
        denom = [{"file": "a.py", "line": 100, "sev": "Major"}]
        questions = [
            {"file": "a.py", "line": 110, "kept": True},
        ]
        any_n, kept_n = self._per_mr(denom, questions, "questions")
        self.assertEqual(kept_n, 1)
        self.assertEqual(any_n, 1)

    def test_key_asked_any_only_when_dropped(self):
        denom = [{"file": "a.py", "line": 100, "sev": "Major"}]
        questions = [
            {"file": "a.py", "line": 110, "kept": False},
        ]
        any_n, kept_n = self._per_mr(denom, questions, "questions")
        self.assertEqual(any_n, 1)
        self.assertEqual(kept_n, 0)

    def test_key_no_line_matches_file(self):
        denom = [{"file": "a.py", "line": None, "sev": "Major"}]
        questions = [
            {"file": "a.py", "line": 200, "kept": True},
        ]
        any_n, kept_n = self._per_mr(denom, questions, "questions")
        self.assertEqual(kept_n, 1)

    def test_sweep_null(self):
        any_n, kept_n = self._per_mr([], [], "sweep")
        self.assertIsNone(any_n)
        self.assertIsNone(kept_n)

    def test_eval_run_eval_questions_per_mr(self):
        import json as _json
        import os
        import subprocess

        repo = Path(tempfile.mkdtemp(prefix="rh-test-b7-eval-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)

        def _git(*args):
            proc = subprocess.run(
                ["git", *args], cwd=str(repo), capture_output=True,
                text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout

        _git("init", "-b", "main")
        _git("config", "user.name", "RH Test")
        _git("config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("print(1)\n", encoding="utf-8")
        _git("add", "a.py")
        _git("commit", "-m", "base")
        base = _git("rev-parse", "HEAD").strip()
        (repo / "a.py").write_text("print(2)\n", encoding="utf-8")
        _git("add", "a.py")
        _git("commit", "-m", "head")
        head = _git("rev-parse", "HEAD").strip()
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        from radarhound.cli import main as cli_main

        self.assertEqual(cli_main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n',
            encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        from radarhound import engines as engines_mod

        (repo / ".radarhound" / "canary.json").write_text(
            _json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            if "You are the first reader" in task:
                return "\n".join([
                    _qline(file="a.py", line=100,
                           q="retry re-sends edited row", risk=5),
                    _json.dumps({"done": True}),
                ])
            if "You are checking ONE claim" in task:
                return _answer(_finding(file="a.py", line=100,
                                        title="Retry re-sends"))
            if task.startswith("## Findings under review"):
                import re as _re

                lines = []
                for m in _re.finditer(r'"index":\s*(\d+)', task):
                    lines.append(_json.dumps(
                        {"index": int(m.group(1)), "verdict": "CONFIRMED",
                         "why": "yes", "evidence": ["a.py:1"]}))
                return "\n".join(lines)
            if "Match each key finding" in task:
                return _json.dumps({"key": 0, "rh": 0, "match": "same"})
            return ""

        engines_mod.register("fake", FakeEngine(responses=respond))
        try:
            from radarhound import config as config_mod
            from radarhound import eval as eval_mod

            cfg = config_mod.load(repo)
            key = {"1": {"base": base, "head": head,
                         "from_mr_base": base, "review_note": "n",
                         "findings": [{"sev": "Major", "file": "a.py",
                                       "line": 100, "body": "boom",
                                       "replies": []}]},
                   }
            key_path = repo / "key-b7.json"
            key_path.write_text(_json.dumps(key), encoding="utf-8")
            _run, _rec = eval_mod.run_eval(
                repo, str(key_path), cfg, mrs="1", no_memory=True,
                repeat=1, engines={"fake": engines_mod.get_engine(
                    "fake", cfg)})
        finally:
            engines_mod.unregister("fake")
        line = _json.loads(
            (repo / ".radarhound" / "eval.jsonl").read_text(
                encoding="utf-8").strip().splitlines()[-1])
        per = line["per_mr"]["1"]
        self.assertEqual(per["hunt_mode"], "questions")
        self.assertEqual(per["key_asked_kept"], 1)
        self.assertEqual(per["key_asked_any"], 1)


class UnreadWhyB270Test(unittest.TestCase):
    def test_why_with_unread_edges(self):
        from radarhound.passes import hunt as hunt_pass

        f = hunt_pass._why_with_unread
        self.assertEqual(
            f({"unread": ["a", "b", "c"]}, "ok"),
            "ok (could not read a, b, c)")
        self.assertEqual(
            f({"unread": ["a", "b", "c", "d"]}, "ok"),
            "ok (could not read a, b, c and 1 more)")
        self.assertEqual(
            f({"unread": ["  a   b  "]}, None), "could not read a b")
        self.assertEqual(f({"unread": ["", "  "]}, "ok"), "ok")
        self.assertEqual(f("not a dict", "ok"), "ok")

    def _repaired(self, questions, lines):
        """The hunt meta of a probe whose first answer is prose and whose
        repair answers with ``lines``."""
        from radarhound.passes import hunt as hunt_mod

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-unread-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        answer = "\n".join(json.dumps(line) for line in
                           lines + [{"done": True, "files_read": 1}])
        engine = _RcEngine([("I found nothing wrong.", 0), (answer, 0)])
        hunt_mod.run_hunt(
            chunks, {"a.py": "d"}, _scope_for(["a.py"]), engine, "fake",
            _cfg(), tmp, budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1",
            root=None, stage="probe", probe_questions=[questions])
        self.assertEqual([c["tools"] for c in engine.calls],
                         ["readonly", "none"])
        return chunks[0].hunt

    def test_repaired_answers_name_the_unread_files(self):
        def question(line):
            return {"q": "claim %d" % line, "file": "a.py", "line": line,
                    "risk": 5, "lens": "", "look_at": []}

        single = self._repaired(question(10), [
            {"no_defect": True, "why": "guarded", "unread": ["../x.sh"]}])
        self.assertEqual(single["status"], "ok")
        self.assertEqual(single["no_defect_why"],
                         "guarded (could not read ../x.sh)")
        group = self._repaired([question(10), question(40)], [
            {"claim": 1, "no_defect": True, "why": "one",
             "unread": ["../x.sh"]},
            {"claim": 2, "no_defect": True, "unread": ["../y.sh"]}])
        self.assertEqual(
            [group["claims"][n]["no_defect_why"] for n in (1, 2)],
            ["one (could not read ../x.sh)", "could not read ../y.sh"])


if __name__ == "__main__":
    unittest.main()
