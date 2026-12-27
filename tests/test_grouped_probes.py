"""B9h: grouped probes and parallel sibling calls."""

import contextlib
import io
import json
import shutil
import tempfile
import threading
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


class _FakeAskEngine:
    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.calls = []
        self.name = name
        self.spec = {"model": "m", "effort": "e"}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        self.calls.append({"task": task, "tools": tools,
                           "task_name": task_name})
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        if isinstance(text, Exception):
            raise text
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


def _question(file="a.py", line=10, q="claim", risk=3, lens="",
              look_at=None, rule="", chunk=1):
    return {
        "q": q,
        "file": file,
        "line": line,
        "risk": risk,
        "lens": lens,
        "look_at": list(look_at) if look_at is not None else [],
        "rule": rule,
        "chunk": chunk,
    }


def _qline(**kwargs):
    kwargs.pop("chunk", None)
    return json.dumps(_question(**kwargs))


def _finding_line(file="a.py", start=5, claim=None, severity="Major",
                  title="t", extra=None):
    obj = {
        "severity": severity,
        "category": "c",
        "file": file,
        "line_start": start,
        "line_end": start,
        "title": title,
        "body": "b",
        "trigger": "tr",
        "evidence": ["a.py:1"],
    }
    if claim is not None or (extra and "claim" in extra):
        obj["claim"] = claim
    if extra:
        obj.update({k: v for k, v in extra.items() if k != "claim"})
        if "claim" in (extra or {}):
            obj["claim"] = extra["claim"]
    return json.dumps(obj)


def _no_defect_line(claim, why="handled"):
    return json.dumps({"claim": claim, "no_defect": True, "why": why,
                       "evidence": ["a.py:1"]})


def _done_line():
    return json.dumps({"done": True, "files_read": 1})


class ConfigB9hTest(unittest.TestCase):
    def test_defaults(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.probe_group_max, 3)
        self.assertEqual(cfg.probe_group_lines, 60)

    def test_known_types_and_toml(self):
        self.assertEqual(config_mod._KNOWN_TYPES["probe_group_max"], "int")
        self.assertEqual(config_mod._KNOWN_TYPES["probe_group_lines"], "int")
        import tomllib
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data.get("probe_group_max"), 3)
        self.assertEqual(data.get("probe_group_lines"), 60)
        self.assertIn("claims checked in one probe call", config_mod.DEFAULT_TOML)
        self.assertIn("sharing a look_at symbol may share a probe",
                      config_mod.DEFAULT_TOML)

    def test_clamp_helpers(self):
        from radarhound.passes import questions as qmod
        self.assertEqual(qmod._probe_group_max(_cfg(probe_group_max=0)), 1)
        self.assertEqual(qmod._probe_group_max(_cfg(probe_group_max=-4)), 1)
        self.assertEqual(qmod._probe_group_max(_cfg(probe_group_max=10)), 5)
        self.assertEqual(qmod._probe_group_max(_cfg(probe_group_max=3)), 3)
        self.assertEqual(qmod._probe_group_lines(_cfg(probe_group_lines=0)), 1)
        self.assertEqual(qmod._probe_group_lines(_cfg(probe_group_lines=60)), 60)


class GroupingB9hTest(unittest.TestCase):
    def test_close_lines_same_file(self):
        from radarhound.passes import questions as qmod
        kept = [
            _question(file="a.py", line=10),
            _question(file="a.py", line=40),
            _question(file="a.py", line=200),
            _question(file="b.py", line=12),
        ]
        self.assertEqual(qmod.group_probe_questions(kept, 3, 60),
                         [[0, 1], [2], [3]])

    def test_look_at_joins_far_line(self):
        from radarhound.passes import questions as qmod
        kept = [
            _question(file="a.py", line=10, look_at=["f"]),
            _question(file="a.py", line=300, look_at=["f"]),
        ]
        self.assertEqual(qmod.group_probe_questions(kept, 3, 60), [[0, 1]])

    def test_max_size_caps(self):
        from radarhound.passes import questions as qmod
        kept = [_question(file="a.py", line=n) for n in (1, 2, 3, 4)]
        self.assertEqual(qmod.group_probe_questions(kept, 3, 60),
                         [[0, 1, 2], [3]])

    def test_chunk_mismatch_never_groups(self):
        from radarhound.passes import questions as qmod
        kept = [
            _question(file="a.py", line=10, chunk=1),
            _question(file="a.py", line=11, chunk=2),
        ]
        self.assertEqual(qmod.group_probe_questions(kept, 3, 60),
                         [[0], [1]])

    def test_max_one_singletons(self):
        from radarhound.passes import questions as qmod
        kept = [_question(file="a.py", line=10),
                _question(file="a.py", line=11)]
        self.assertEqual(qmod.group_probe_questions(kept, 1, 60),
                         [[0], [1]])


class GroupTaskB9hTest(unittest.TestCase):
    def test_two_claims(self):
        from radarhound.passes import questions as qmod
        scope = _scope_for(["a.py"])
        q1 = _question(file="a.py", line=10, q="first defect",
                       lens="lens-a", look_at=["sym"])
        q2 = _question(file="a.py", line=40, q="second defect",
                       lens="lens-b")
        task = qmod.build_group_probe_task([q1, q2], ["a.py"], "diff",
                                           scope.files)
        self.assertIn("Claim 1:", task)
        self.assertIn("Claim 2:", task)
        self.assertIn("At: a.py:10", task)
        self.assertIn("At: a.py:40", task)
        self.assertIn("checking SEVERAL claims", task)
        self.assertNotIn("checking ONE claim", task)
        self.assertIn("## The claims to check", task)
        self.assertIn("first defect", task)
        self.assertIn("second defect", task)
        self.assertIn("The reader does not see the claim numbers", task)


class GroupHuntB9hTest(unittest.TestCase):
    def _run_probe(self, answer, claim_count=2):
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9h-hunt-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        q1 = _question(file="a.py", line=10, q="one")
        q2 = _question(file="a.py", line=40, q="two")
        engine = _FakeAskEngine([(answer, 0)])
        hunt_mod.run_hunt(chunks, {"a.py": "d"}, scope, engine, "fake",
                          cfg, str(tmp), budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=None,
                          stage="probe",
                          probe_questions=[[q1, q2][:claim_count]], rules=None)
        return chunks, engine

    def test_claim_numbers_and_no_defect(self):
        answer = "\n".join([
            _finding_line(claim=2, title="t2"),
            _no_defect_line(1, why="handled one"),
            _done_line(),
        ])
        chunks, _engine = self._run_probe(answer, claim_count=2)
        meta = dict(chunks[0].hunt or {})
        self.assertEqual(meta.get("status"), "ok")
        claims = meta.get("claims")
        self.assertIsNotNone(claims)
        self.assertTrue(claims[1]["answered"])
        self.assertEqual(claims[1]["no_defect_why"], "handled one")
        self.assertEqual(claims[1]["findings"], 0)
        self.assertTrue(claims[2]["answered"])
        self.assertEqual(claims[2]["findings"], 1)

    def test_grouped_no_defect_names_unread(self):
        line = json.loads(_no_defect_line(1, why="handled one"))
        line["unread"] = ["/x/y.sh"]
        answer = "\n".join([
            json.dumps(line),
            _finding_line(claim=2, title="t2"),
            _done_line(),
        ])
        chunks, _engine = self._run_probe(answer, claim_count=2)
        self.assertEqual(
            dict(chunks[0].hunt or {})["claims"][1]["no_defect_why"],
            "handled one (could not read /x/y.sh)")

    def test_missing_claim_counts_for_none(self):
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9h-noclaim-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(parallel=1)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        q1 = _question(file="a.py", line=10, q="one")
        q2 = _question(file="a.py", line=40, q="two")
        answer = "\n".join([
            _finding_line(claim=None, title="t0"),
            _done_line(),
        ])
        engine = _FakeAskEngine([(answer, 0)])
        findings, _records = hunt_mod.run_hunt(
            chunks, {"a.py": "d"}, scope, engine, "fake", cfg, str(tmp),
            budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1", root=None,
            stage="probe",
            probe_questions=[[q1, q2]], rules=None)
        self.assertEqual(len(findings), 1)
        self.assertIsNone(findings[0].get("claim"))
        meta = dict(chunks[0].hunt or {})
        self.assertFalse(meta["claims"][1]["answered"])
        self.assertEqual(meta["claims"][1]["findings"], 0)
        self.assertEqual(meta["unattributed"], 1)

    def test_keep_claim_parsing(self):
        from radarhound.passes import hunt as hunt_mod
        text = "\n".join([
            _finding_line(claim=2, title="t2"),
            _finding_line(claim="1", title="t1"),
            _finding_line(claim=9, title="t9"),
            _done_line(),
        ])
        out = hunt_mod.parse_findings(text, {"a.py"}, keep_claim=True,
                                      claim_count=2)
        by_title = {f["title"]: f.get("claim") for f in out}
        self.assertEqual(by_title["t2"], 2)
        self.assertEqual(by_title["t1"], 1)
        self.assertIsNone(by_title["t9"])
        plain = hunt_mod.parse_findings(text, {"a.py"})
        self.assertNotIn("claim", plain[0])


def _ask_text(lines):
    return "\n".join(lines + [_done_line()])


class GroupWiringB9hTest(unittest.TestCase):
    def _run(self, ask_lines, probe_script, probe_group_max=3):
        from radarhound.passes import questions as qmod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9h-wire-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=10, parallel=1,
                   sibling_step=False, probe_group_max=probe_group_max,
                   probe_group_lines=60, project_rules=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_fake = _FakeAskEngine([(_ask_text(ask_lines), 0)], name="ask")
        probe_fake = _FakeAskEngine(list(probe_script), name="hunt")
        findings, records, questions, probes = qmod.run_questions(
            chunks, diffs, scope, probe_fake, "hunt", cfg, str(tmp),
            budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1", root=None,
            raw_dir=str(tmp / "raw"),
            ask_engine=("ask", ask_fake), triage_engine=None)
        return {"findings": findings, "records": records,
                "questions": questions, "probes": probes,
                "ask": ask_fake, "probe": probe_fake}

    def _three_claims(self):
        return [
            _qline(file="a.py", line=1, q="claim one text", risk=5),
            _qline(file="a.py", line=5, q="claim two text", risk=5),
            _qline(file="a.py", line=9, q="claim three text", risk=5),
        ]

    def test_one_group_call(self):
        group_answer = "\n".join([
            _finding_line(start=5, claim=2, title="t2"),
            _no_defect_line(1, why="why one"),
            _no_defect_line(3, why="why three"),
            _done_line(),
        ])
        out = self._run(self._three_claims(), [(group_answer, 0)])
        self.assertEqual(len(out["probe"].calls), 1)
        self.assertIn("Claim 3:", out["probe"].calls[0]["task"])
        self.assertIn("claim three text", out["probe"].calls[0]["task"])
        got = [f for f in out["findings"] if f.get("question") == 2]
        self.assertEqual(len(got), 1)
        by_rank = {q["rank"]: q for q in out["questions"] if q.get("kept")}
        self.assertEqual(by_rank[1]["probe_status"], "ok")
        self.assertEqual(by_rank[2]["probe_status"], "ok")
        self.assertEqual(by_rank[3]["probe_status"], "ok")
        self.assertEqual(by_rank[1]["no_defect_why"], "why one")
        self.assertEqual(by_rank[3]["no_defect_why"], "why three")

    def test_a_cited_claim_is_named_by_its_place(self):
        group_answer = "\n".join([
            _finding_line(start=5, claim=2, title="t2", extra={
                "body": "Claim 1 covers it, as the claim #3 and claim 7 do.",
                "trigger": "Same as claim 1."}),
            _no_defect_line(1, why="why one"),
            _no_defect_line(3, why="why three"),
            _done_line(),
        ])
        out = self._run(self._three_claims(), [(group_answer, 0)])
        got = [f for f in out["findings"] if f.get("question") == 2]
        self.assertEqual(
            got[0]["body"],
            "The claim about a.py:1 covers it, as the claim about a.py:9 "
            "and claim 7 do.")
        self.assertEqual(got[0]["trigger"],
                         "Same as the claim about a.py:1.")

    def test_a_list_or_range_of_cited_claims_is_named_in_full(self):
        group_answer = "\n".join([
            _finding_line(
                start=5, claim=2, title="Claim 3 skips it", extra={
                    "body": "Claims 1 and 3 agree, as claims 1, #2, and 3 "
                            "and claim 1-3 do.",
                    "trigger": "See claim 0, claims 2 and 7, claims 3-1."}),
            _no_defect_line(1, why="why one"),
            _no_defect_line(3, why="why three"),
            _done_line(),
        ])
        out = self._run(self._three_claims(), [(group_answer, 0)])
        got = [f for f in out["findings"] if f.get("question") == 2]
        every = "the claims about a.py:1, a.py:5 and a.py:9"
        self.assertEqual(got[0]["title"], "The claim about a.py:9 skips it")
        self.assertEqual(
            got[0]["body"],
            "The claims about a.py:1 and a.py:9 agree, as %s and %s do."
            % (every, every))
        self.assertEqual(got[0]["trigger"],
                         "See claim 0, claims 2 and 7, claims 3-1.")

    def test_a_cited_claim_reads_as_part_of_its_sentence(self):
        group_answer = "\n".join([
            _finding_line(start=5, claim=2, title="t2", extra={
                "body": "This claim 1 skips it; see Claim 3. A claim 1 to 3 "
                        "check is missing.",
                "trigger": "Claims 1-3 and 2 all skip it, unlike that claim 1."
            }),
            _no_defect_line(1, why="why one"),
            _no_defect_line(3, why="Handled the same way as claim 1."),
            _done_line(),
        ])
        out = self._run(self._three_claims(), [(group_answer, 0)])
        got = [f for f in out["findings"] if f.get("question") == 2]
        every = "claims about a.py:1, a.py:5 and a.py:9"
        self.assertEqual(
            got[0]["body"],
            "The claim about a.py:1 skips it; see the claim about a.py:9. "
            "The %s check is missing." % every)
        self.assertEqual(
            got[0]["trigger"],
            "The %s all skip it, unlike the claim about a.py:1." % every)
        by_rank = {q["rank"]: q for q in out["questions"] if q.get("kept")}
        self.assertEqual(by_rank[3]["no_defect_why"],
                         "Handled the same way as the claim about a.py:1.")
        self.assertIn("the lower number when two claims state the same defect",
                      out["probe"].calls[0]["task"])

    def test_a_list_with_or_a_dash_or_a_bare_comma_is_named_in_full(self):
        group_answer = "\n".join([
            _finding_line(
                start=5, claim=2, title="t2", extra={
                    "body": "Unlike claims 1 or 3, claims 1,3 and claims "
                            "1, or 3.",
                    "trigger": "See claims 1%s3." % chr(0x2013)}),
            _no_defect_line(1, why="why one"),
            _no_defect_line(3, why="why three"),
            _done_line(),
        ])
        out = self._run(self._three_claims(), [(group_answer, 0)])
        got = [f for f in out["findings"] if f.get("question") == 2]
        two = "the claims about a.py:1 and a.py:9"
        either = "the claims about a.py:1 or a.py:9"
        self.assertEqual(got[0]["body"],
                         "Unlike %s, %s and %s." % (either, two, either))
        self.assertEqual(got[0]["trigger"],
                         "See the claims about a.py:1, a.py:5 and a.py:9.")

    def test_a_claim_number_counts_within_its_own_group(self):
        ask_lines = [
            _qline(file="a.py", line=line, q="claim at %d" % line, risk=5)
            for line in (1, 5, 500, 505)]
        first = "\n".join([
            _no_defect_line(1, why="why one"),
            _no_defect_line(2, why="why two"),
            _done_line(),
        ])
        second = "\n".join([
            _finding_line(start=505, claim=2, title="t", extra={
                "body": "Unlike claim 1."}),
            _no_defect_line(1, why="why one"),
            _done_line(),
        ])
        out = self._run(ask_lines, [(first, 0), (second, 0)])
        self.assertEqual([f["body"] for f in out["findings"]],
                         ["Unlike the claim about a.py:500."])

    def test_a_claim_probed_alone_keeps_its_text(self):
        ask_lines = [
            _qline(file="a.py", line=1, q="claim one text", risk=5),
            _qline(file="a.py", line=5, q="claim two text", risk=5),
            _qline(file="a.py", line=500, q="claim far text", risk=5),
        ]
        group_answer = "\n".join([
            _no_defect_line(1, why="why one"),
            _no_defect_line(2, why="why two"),
            _done_line(),
        ])
        single_answer = "\n".join([
            _finding_line(start=500, title="far", extra={
                "body": "A second user files claim 1 again."}),
            _done_line(),
        ])
        out = self._run(ask_lines, [(group_answer, 0), (single_answer, 0)])
        self.assertEqual(
            [f["body"] for f in out["findings"]],
            ["A second user files claim 1 again."])

    def test_missing_claim_rechecked_alone(self):
        group_answer = "\n".join([
            _finding_line(start=5, claim=2, title="t2"),
            _no_defect_line(1, why="why one"),
            _done_line(),
        ])
        single_answer = "\n".join([
            _no_defect_line(1, why="why three alone"),
            _done_line(),
        ])
        out = self._run(self._three_claims(),
                        [(group_answer, 0), (single_answer, 0)])
        self.assertEqual(len(out["probe"].calls), 2)
        second = out["probe"].calls[1]["task"]
        self.assertIn("claim three text", second)
        self.assertIn("checking ONE claim", second)

    def test_failed_group_probed_alone(self):
        single = "\n".join([_no_defect_line(1, why="ok"), _done_line()])
        out = self._run(self._three_claims(),
                        [("", 1), (single, 0), (single, 0), (single, 0)])
        self.assertEqual(len(out["probe"].calls), 4)

    def test_max_one_uses_single_tasks(self):
        from radarhound.passes import questions as qmod
        single = "\n".join([_no_defect_line(1, why="ok"), _done_line()])
        out = self._run(self._three_claims(),
                        [(single, 0), (single, 0), (single, 0)],
                        probe_group_max=1)
        self.assertEqual(len(out["probe"].calls), 3)
        for call in out["probe"].calls:
            self.assertIn("## The claim to check", call["task"])
            self.assertNotIn("## The claims to check", call["task"])

    def test_claim_key_removed_from_grouped_finding(self):
        ask_lines = [
            _qline(file="a.py", line=10, q="first claim text", risk=5),
            _qline(file="a.py", line=15, q="second claim text", risk=5),
        ]
        group_answer = "\n".join([
            _finding_line(start=5, claim=2, title="t2"),
            _no_defect_line(1, why="why one"),
            _done_line(),
        ])
        out = self._run(ask_lines, [(group_answer, 0)],
                        probe_group_max=3)
        self.assertEqual(len(out["probe"].calls), 1)
        got = [f for f in out["findings"] if f.get("question") == 2]
        self.assertEqual(len(got), 1)
        self.assertNotIn("claim", got[0])

    def test_recheck_uses_separate_raw_dir(self):
        from radarhound.passes import questions as qmod
        tmp = Path(tempfile.mkdtemp(
            prefix="rh-test-b9h-recheck-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=10, parallel=1,
                   sibling_step=False, probe_group_max=3,
                   probe_group_lines=60, project_rules=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_lines = [
            _qline(file="a.py", line=10, q="first claim text", risk=5),
            _qline(file="a.py", line=15, q="second claim text", risk=5),
        ]
        group_answer = "\n".join([
            _no_defect_line(1, why="why one"),
            _done_line(),
        ])
        single_answer = "\n".join([
            _no_defect_line(1, why="why two alone"),
            _done_line(),
        ])
        ask_fake = _FakeAskEngine([(_ask_text(ask_lines), 0)], name="ask")
        probe_fake = _FakeAskEngine(
            [(group_answer, 0), (single_answer, 0)], name="hunt")
        raw_dir = str(tmp / "raw")
        qmod.run_questions(
            chunks, diffs, scope, probe_fake, "hunt", cfg, str(tmp),
            budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1", root=None,
            raw_dir=raw_dir,
            ask_engine=("ask", ask_fake), triage_engine=None)
        self.assertEqual(
            (Path(raw_dir) / "probe-1.txt").read_text(encoding="utf-8"),
            group_answer)
        self.assertEqual(
            (Path(raw_dir) / "recheck" / "probe-1.txt").read_text(
                encoding="utf-8"),
            single_answer)

    def test_duplicate_finding_rechecks_second_claim(self):
        ask_lines = [
            _qline(file="a.py", line=10, q="first claim text unique",
                   risk=5),
            _qline(file="a.py", line=15, q="second claim text unique",
                   risk=5),
        ]
        dup1 = _finding_line(start=5, title="t-same", claim=1)
        dup2 = _finding_line(start=5, title="t-same", claim=2)
        group_answer = "\n".join([dup1, dup2, _done_line()])
        single_answer = "\n".join([
            _no_defect_line(1, why="why alone"),
            _done_line(),
        ])
        out = self._run(ask_lines,
                        [(group_answer, 0), (single_answer, 0)],
                        probe_group_max=3)
        self.assertEqual(len(out["probe"].calls), 2)
        second = out["probe"].calls[1]["task"]
        self.assertIn("second claim text unique", second)
        self.assertIn("checking ONE claim", second)

    def test_unnumbered_finding_rechecks_first_claim(self):
        ask_lines = [
            _qline(file="a.py", line=10, q="first claim text", risk=5),
            _qline(file="a.py", line=15, q="second claim text", risk=5),
        ]
        group_answer = "\n".join([
            _finding_line(start=5, claim=None, title="t0"),
            _no_defect_line(2, why="why two"),
            _done_line(),
        ])
        single_answer = "\n".join([
            _no_defect_line(1, why="why one alone"),
            _done_line(),
        ])
        out = self._run(ask_lines,
                        [(group_answer, 0), (single_answer, 0)],
                        probe_group_max=3)
        self.assertEqual(len(out["probe"].calls), 2)
        second = out["probe"].calls[1]["task"]
        self.assertIn("first claim text", second)
        self.assertIn("checking ONE claim", second)
        got = [f for f in out["findings"] if f.get("title") == "t0"]
        self.assertEqual(len(got), 1)
        self.assertNotIn("claim", got[0])
        self.assertNotIn("question", got[0])
        by_rank = {q["rank"]: q for q in out["questions"] if q.get("kept")}
        self.assertEqual(by_rank[1]["probe_status"], "ok")
        self.assertEqual(by_rank[1]["no_defect_why"], "why one alone")


def _guard_line(guard="check lock", file="a.py", line=2,
                action="navigate", grep="navigate\\("):
    return json.dumps({
        "guard": guard,
        "file": file,
        "line": line,
        "action": action,
        "grep": grep,
    })


class _ParallelSiblingFake:
    def __init__(self, ask_text, sib1_text, sib2_text):
        self.ask_text = ask_text
        self.sib1_text = sib1_text
        self.sib2_text = sib2_text
        self.calls = []
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.guard1_saw_set = False
        self.spec = {"model": "m", "effort": "e"}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        with self.lock:
            self.calls.append({"task": task, "task_name": task_name})
        if task_name == "sibling-1.md":
            saw = self.event.wait(5)
            with self.lock:
                self.guard1_saw_set = bool(saw)
            return EngineResult(text=self.sib1_text, seconds=0.01, rc=0,
                                stderr_tail="")
        if task_name == "sibling-2.md":
            self.event.set()
            return EngineResult(text=self.sib2_text, seconds=0.01, rc=0,
                                stderr_tail="")
        return EngineResult(text=self.ask_text, seconds=0.01, rc=0,
                            stderr_tail="")


class SiblingParallelB9hTest(unittest.TestCase):
    def _sites(self):
        return [{
            "path": "a.py",
            "line": 10,
            "start": 1,
            "end": 5,
            "text": "1| navigate",
        }]

    def test_calls_overlap_and_order(self):
        from radarhound.passes import questions as qmod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9h-sib-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=10, parallel=3, sibling_step=True,
                   probe_group_max=1, project_rules=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_text = "\n".join([
            _guard_line(guard="guard one", grep="navigate\\("),
            _guard_line(guard="guard two", grep="open\\("),
            _done_line(),
        ])
        sib1 = "\n".join([
            _qline(file="a.py", line=10, q="first claim text"),
            _done_line(),
        ])
        sib2 = "\n".join([
            _qline(file="a.py", line=11, q="second claim text"),
            _done_line(),
        ])
        fake = _ParallelSiblingFake(ask_text, sib1, sib2)
        probe_fake = _FakeAskEngine([(_done_line(), 0)] * 10, name="hunt")
        with mock.patch.object(qmod, "find_sibling_sites",
                               return_value=("guarded", self._sites(), None)):
            findings, records, questions, probes = qmod.run_questions(
                chunks, diffs, scope, probe_fake, "hunt", cfg, str(tmp),
                budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1", root=None,
                raw_dir=str(tmp / "raw"),
                ask_engine=("ask", fake), triage_engine=None)
        self.assertTrue(fake.guard1_saw_set)
        texts = [q.get("q") for q in questions]
        self.assertIn("first claim text", texts)
        self.assertIn("second claim text", texts)
        self.assertLess(texts.index("first claim text"),
                        texts.index("second claim text"))

    def test_budget_stop_no_call(self):
        from radarhound.passes import questions as qmod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9h-stop-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg(questions_per_mr=15, questions_per_chunk=6,
                   questions_per_file=10, parallel=1, sibling_step=True,
                   probe_group_max=1, project_rules=False)
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        diffs = {"a.py": "diff a"}
        ask_text = "\n".join([
            _guard_line(guard="guard one", grep="navigate\\("),
            _done_line(),
        ])
        ask_fake = _FakeAskEngine([(ask_text, 0)], name="ask")
        probe_fake = _FakeAskEngine([(_done_line(), 0)] * 10, name="hunt")
        err = io.StringIO()
        with mock.patch.object(qmod, "find_sibling_sites",
                               return_value=("guarded", self._sites(), None)):
            with contextlib.redirect_stderr(err):
                qmod.run_questions(
                    chunks, diffs, scope, probe_fake, "hunt", cfg, str(tmp),
                    budget_mod.Budget(3, 30), tmp / "c.jsonl", "r1",
                    root=None, raw_dir=str(tmp / "raw"),
                    ask_engine=("ask", ask_fake), triage_engine=None)
        self.assertIn("sibling step stopped", err.getvalue())
        sib_calls = [c for c in ask_fake.calls
                     if c.get("task_name", "").startswith("sibling-")]
        self.assertEqual(sib_calls, [])


if __name__ == "__main__":
    unittest.main()
