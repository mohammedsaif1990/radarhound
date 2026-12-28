"""B9g: group duplicate findings after verify; compact test/doc list."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import resume as resume_mod
from radarhound.chunking import Chunk
from radarhound.engines.fake import FakeEngine
from radarhound.passes import group as group_mod
from radarhound.router import Decision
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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b9g-")).resolve()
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


def _four_findings():
    return [
        {"severity": "Major", "category": "c", "file": "src/a.py",
         "line_start": 10, "line_end": 11, "title": "cap drops notice",
         "body": "b1", "trigger": "t1", "evidence": ["src/a.py:10"],
         "verdict": "CONFIRMED", "lessons": []},
        {"severity": "Minor", "category": "c", "file": "src/b.py",
         "line_start": 2, "line_end": 2, "title": "other",
         "body": "b2", "trigger": "t2", "evidence": ["src/b.py:2"],
         "verdict": "CONFIRMED", "lessons": []},
        {"severity": "Minor", "category": "c", "file": "docs/plan.md",
         "line_start": 5, "line_end": 5, "title": "plan says cap drops",
         "body": "b3", "trigger": "t3", "evidence": ["docs/plan.md:5"],
         "verdict": "CONFIRMED", "lessons": []},
        {"severity": "Minor", "category": "c", "file": "tests/test_a.py",
         "line_start": 7, "line_end": 7, "title": "cap test weak",
         "body": "b4", "trigger": "t4", "evidence": ["tests/test_a.py:7"],
         "verdict": "CONFIRMED", "lessons": []},
    ]


def _budget():
    return budget_mod.Budget(40, 30)


class MemberCitesNewCodeTest(unittest.TestCase):
    def test_a_members_new_code_stays_in_the_head_entry(self):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b528-group-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(
            responses=json.dumps({"groups": [[1, 3], [2], [4]]}))
        findings = _four_findings()
        findings[2]["cites_new_code"] = True
        group_mod.group_findings(
            findings, fake, "fake", config_mod.default_config(), str(tmp),
            _budget(), str(tmp / "calls.jsonl"), "r1",
            raw_dir=str(tmp / "raw"))
        self.assertTrue(findings[0]["also"][0].get("cites_new_code"))


class ParseGroupsTest(unittest.TestCase):
    def test_basic_appends_missing_as_singles(self):
        self.assertEqual(
            group_mod.parse_groups('{"groups": [[2, 1], [3]]}', 4),
            [[2, 1], [3], [4]])

    def test_repeated_out_of_range_and_non_int_ids_skipped(self):
        self.assertEqual(
            group_mod.parse_groups('{"groups": [[1, 1, 9, "x"], [2]]}', 2),
            [[1], [2]])

    def test_no_json_returns_none(self):
        self.assertIsNone(group_mod.parse_groups("no json", 2))

    def test_groups_not_list_of_lists_returns_none(self):
        self.assertIsNone(group_mod.parse_groups('{"groups": 5}', 2))

    def test_the_last_of_two_answers_holds(self):
        for text in (
                '{"groups": [[1, 2]]}\n\nWait, {1} and {2} differ.\n\n'
                '{"groups": [[1], [2]]}',
                '```json\n{"groups": [[1], [2]]}\n```\nThat is all of {x}.'):
            with self.subTest(text=text):
                self.assertEqual(
                    group_mod.parse_groups(text, 2), [[1], [2]])


class FindingKindTest(unittest.TestCase):
    def test_code_test_doc(self):
        cfg = config_mod.default_config()
        self.assertEqual(group_mod.finding_kind("src/a.py", cfg), "code")
        self.assertEqual(
            group_mod.finding_kind("tests/test_a.py", cfg), "test")
        self.assertEqual(
            group_mod.finding_kind("docs/plan.md", cfg), "doc")


class GroupFindingsTest(unittest.TestCase):
    def test_groups_and_annotates_in_place(self):
        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-group-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        calls_file = tmp / "calls.jsonl"
        raw_dir = tmp / "raw"
        fake = FakeEngine(
            responses=json.dumps({"groups": [[3, 1], [2], [4]]}))
        findings = _four_findings()
        out, info, records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), _budget(),
            str(calls_file), "r1", raw_dir=str(raw_dir))
        self.assertIs(out, findings)
        self.assertEqual(
            [item["kind"] for item in findings],
            ["code", "code", "doc", "test"])
        self.assertEqual(
            [(item["group"], item["group_head"]) for item in findings],
            [(1, True), (2, True), (1, False), (3, True)])
        head = findings[0]
        self.assertEqual(head["also"], [{
            "file": "docs/plan.md", "line_start": 5,
            "title": "plan says cap drops", "severity": "Minor",
            "origin": None, "trigger": "t3", "kind": "doc"}])
        self.assertEqual(head["group_severity"], "Major")
        self.assertEqual(
            info, {"findings": 4, "groups": 3, "ran": True, "reason": ""})
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["stage"], "group")
        self.assertEqual(records[0]["pass"], "hunt")
        self.assertFalse(records[0]["failed"])
        self.assertEqual(fake.calls[0]["tools"], "none")
        entries = [json.loads(line) for line in
                   calls_file.read_text(encoding="utf-8").splitlines()
                   if line.strip()]
        self.assertEqual(
            sum(1 for e in entries
                if isinstance(e, dict) and e.get("stage") == "group"), 1)
        self.assertTrue((raw_dir / "group-1.txt").is_file())


class SplitByOriginTest(unittest.TestCase):
    """#94: an introduced defect never hides in an older one's group."""

    def test_split_keeps_order_and_unknown_goes_with_the_change(self):
        items = [{"origin": "pre-existing"}, {"origin": "introduced"},
                 {"origin": None}, {"origin": "worsened"},
                 {"origin": "pre-existing"}]
        self.assertEqual(
            group_mod.split_by_origin([[1, 2, 3], [4], [5, 1]], items),
            [[2, 3], [1], [4], [5, 1]])

    def test_group_findings_splits_a_mixed_group(self):
        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-split-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        findings = _four_findings()[:2]
        findings[0]["origin"] = "pre-existing"   # the Major, outside the diff
        findings[1]["origin"] = "introduced"     # the change's own defect
        fake = FakeEngine(responses=json.dumps({"groups": [[1, 2]]}))
        _out, info, _records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), _budget(),
            str(tmp / "calls.jsonl"), "r1")
        self.assertEqual(
            [(item["group"], item["group_head"]) for item in findings],
            [(2, True), (1, True)])
        self.assertEqual(findings[0]["also"], [])
        self.assertEqual(findings[1]["also"], [])
        self.assertEqual(info["groups"], 2)

    def test_the_model_sees_each_origin_and_the_rule(self):
        findings = _four_findings()[:2]
        findings[0]["origin"] = "pre-existing"
        task = group_mod.build_group_task(findings)
        self.assertIn("| src/a.py:10 | pre-existing | cap drops notice", task)
        self.assertIn("| src/b.py:2 | origin unknown | other", task)
        self.assertIn("even in the same function", task)
        self.assertIn("A defect the change added and an older one stay "
                      "apart", task)


class GroupNoCallTest(unittest.TestCase):
    def _run(self, findings, **overrides):
        cfg = config_mod.default_config()
        for key, value in overrides.items():
            setattr(cfg, key, value)
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-nocall-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(responses=json.dumps({"groups": [[1, 2]]}))
        out, info, records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), _budget(),
            str(tmp / "calls.jsonl"), "r1")
        return fake, out, info, records

    def test_disabled_config_makes_no_call(self):
        fake, out, info, records = self._run(
            _four_findings(), group_findings=False)
        self.assertEqual(
            info, {"findings": 4, "groups": 4, "ran": False,
                   "reason": "off"})
        self.assertEqual(fake.calls, [])
        self.assertEqual(records, [])
        self.assertTrue(all("kind" in item for item in out))

    def test_single_finding_makes_no_call(self):
        fake, out, info, records = self._run(_four_findings()[:1])
        self.assertFalse(info["ran"])
        self.assertEqual(info["reason"], "fewer than 2")
        self.assertEqual(fake.calls, [])

    def test_over_max_findings_makes_no_call(self):
        fake, out, info, records = self._run(
            _four_findings(), group_max_findings=3)
        self.assertFalse(info["ran"])
        self.assertEqual(info["reason"], "over 3")
        self.assertEqual(fake.calls, [])


class GroupReasonTest(unittest.TestCase):
    def test_a_resumed_review_keeps_the_reason_of_either_part(self):
        ran = {"ran": True, "findings": 3, "groups": 2, "reason": ""}
        over = {"ran": False, "findings": 9, "groups": 9, "reason": "budget"}
        few = {"ran": False, "findings": 1, "groups": 1,
               "reason": "fewer than 2"}
        for parts, reason in (((ran, over), "budget"),
                              ((over, few), "budget"),
                              ((ran, few), "fewer than 2"),
                              ((None, ran), "")):
            with self.subTest(parts=parts):
                self.assertEqual(
                    resume_mod.merge_grouping(*parts)["reason"], reason)


class GroupFailureTest(unittest.TestCase):
    def test_unparsed_answer_keeps_kind_only(self):
        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-fail-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(responses="not json")
        findings = _four_findings()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            _out, info, _records = group_mod.group_findings(
                findings, fake, "fake", cfg, str(tmp), _budget(),
                str(tmp / "calls.jsonl"), "r1")
        self.assertIn("finding groups skipped", err.getvalue())
        self.assertFalse(info["ran"])
        self.assertEqual(info["reason"], "unparsed")
        self.assertTrue(all("kind" in item for item in findings))
        self.assertTrue(all("group" not in item for item in findings))


class GroupRenderTest(unittest.TestCase):
    def _payload(self, findings, grouping):
        from radarhound import output as output_mod

        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="src/a.py", added=10, deleted=2,
                               status="M")],
        )
        decision = Decision(review=True, depth="deep", reason="r")
        chunks = [Chunk(files=["src/a.py"], diff_lines=12)]
        return output_mod.build_payload(
            "r1", scope, decision, chunks, findings, [], [], [], [],
            None, {"hunt": "fake", "verify": "fake"}, 2.5,
            grouping=grouping,
        ), output_mod, chunks, scope

    def test_the_report_says_what_was_not_grouped(self):
        for ran, reason, said in (
                (False, "budget", "\nFinding groups skipped: budget\n"),
                (True, "budget", "\nGrouped: 4 findings into 3\nFinding groups "
                                 "skipped for a part of the review: budget\n"),
                (False, "off", ""), (False, "fewer than 2", ""),
                (True, "", ""), (True, None, ""), (False, "  ", "")):
            payload, output_mod, chunks, scope = self._payload(
                _four_findings(), {"ran": ran, "findings": 4, "groups": 3,
                                   "reason": reason})
            with self.subTest(ran=ran, reason=reason):
                text = output_mod.render_markdown(payload, chunks, scope)
                self.assertIn(said, text)
                self.assertEqual("groups skipped" in text, bool(said))

    def test_grouped_sections(self):
        from radarhound import output as output_mod

        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-render-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(
            responses=json.dumps({"groups": [[3, 1], [2], [4]]}))
        findings = _four_findings()
        _out, info, _records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), _budget(),
            str(tmp / "calls.jsonl"), "r1")
        payload, _mod, chunks, scope = self._payload(findings, info)
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Grouped: 4 findings into 3", text)
        self.assertIn("### Major: cap drops notice", text)
        self.assertIn("Also: Minor docs/plan.md:5 plan says cap drops", text)
        self.assertIn("### Minor: other", text)
        section = text.split("## Tests and docs", 1)[1].split(
            "## Still open", 1)[0]
        self.assertIn("tests/test_a.py", section)
        self.assertNotIn("docs/plan.md", section)

    def test_legacy_payload_gains_only_tests_and_docs(self):
        from radarhound import output as output_mod

        finding = {
            "severity": "Critical", "category": "c", "file": "a.py",
            "line_start": 3, "line_end": 4, "title": "Null value written",
            "body": "It writes None.", "trigger": "Save None.",
            "evidence": ["a.py:3"], "verdict": "CONFIRMED", "fp": "abc123",
        }
        payload, _mod, chunks, scope = self._payload([finding], None)
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("### Critical: Null value written", text)
        self.assertIn("a.py:3-4", text)
        self.assertIn("## Tests and docs", text)
        section = text.split("## Tests and docs", 1)[1].split(
            "## Still open", 1)[0]
        self.assertIn("(none)", section)


class GroupReviewTest(unittest.TestCase):
    def test_run_review_groups_findings(self):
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
            if task.startswith("You are merging code-review findings"):
                return json.dumps({"groups": [[1, 2]]})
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
        kept = [
            {"severity": "Major", "category": "state bookkeeping",
             "file": "a.py", "line_start": 1, "line_end": 1,
             "title": "First defect drops notice", "body": "body one",
             "trigger": "trigger one", "evidence": ["a.py:1"],
             "verdict": "CONFIRMED", "lessons": []},
            {"severity": "Minor", "category": "state bookkeeping",
             "file": "a.py", "line_start": 3, "line_end": 3,
             "title": "Second defect mishandles retry", "body": "body two",
             "trigger": "trigger two", "evidence": ["a.py:3"],
             "verdict": "CONFIRMED", "lessons": []},
        ]
        with mock.patch("radarhound.passes.verify.run_verify",
                        return_value=(kept, [], [])):
            info = run_review(repo=repo,
                              engines={"fake": fake, "tri": tri})
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Grouped: 2 findings into 1", md)
        self.assertIn("## Major", md)
        self.assertIn("### Major: First defect drops notice", md)
        self.assertIn("Also: Minor a.py:3 Second defect mishandles retry", md)
        calls_lines = (repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8").splitlines()
        entries = [json.loads(line) for line in calls_lines if line.strip()]
        self.assertEqual(
            sum(1 for e in entries
                if isinstance(e, dict) and e.get("stage") == "group"), 1)


class Fix1SeriousTestDocKindTest(unittest.TestCase):
    def _render(self, findings, grouping=None):
        from radarhound import output as output_mod

        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="tests/test_a.py", added=1, deleted=0,
                               status="M"),
                   ChangedFile(path="docs/plan.md", added=1, deleted=0,
                               status="M")],
        )
        decision = Decision(review=True, depth="deep", reason="r")
        chunks = [Chunk(files=["tests/test_a.py", "docs/plan.md"],
                        diff_lines=2)]
        payload = output_mod.build_payload(
            "r-fix1", scope, decision, chunks, findings, [], [], [], [],
            None, {"hunt": "fake", "verify": "fake"}, 2.5,
            grouping=grouping,
        )
        return output_mod.render_markdown(payload, chunks, scope)

    def test_major_test_kind_rendered_in_full(self):
        findings = [
            {"severity": "Major", "category": "c",
             "file": "tests/test_a.py",
             "line_start": 7, "line_end": 7, "title": "cap test weak",
             "body": "weak body here", "trigger": "t",
             "evidence": ["tests/test_a.py:7"], "verdict": "CONFIRMED",
             "lessons": [], "kind": "test"},
            {"severity": "Minor", "category": "c",
             "file": "docs/plan.md",
             "line_start": 5, "line_end": 5, "title": "plan typo",
             "body": "typo body", "trigger": "t",
             "evidence": ["docs/plan.md:5"], "verdict": "CONFIRMED",
             "lessons": [], "kind": "doc"},
        ]
        text = self._render(findings)
        self.assertIn("### Major: cap test weak", text)
        self.assertIn("weak body here", text)
        self.assertIn("Verdict: CONFIRMED", text)
        section = text.split("## Tests and docs", 1)[1].split(
            "## Still open", 1)[0]
        self.assertNotIn("tests/test_a.py", section)

    def test_minor_doc_kind_stays_compacted(self):
        findings = [
            {"severity": "Major", "category": "c",
             "file": "tests/test_a.py",
             "line_start": 7, "line_end": 7, "title": "cap test weak",
             "body": "weak body here", "trigger": "t",
             "evidence": ["tests/test_a.py:7"], "verdict": "CONFIRMED",
             "lessons": [], "kind": "test"},
            {"severity": "Minor", "category": "c",
             "file": "docs/plan.md",
             "line_start": 5, "line_end": 5, "title": "plan typo",
             "body": "typo body", "trigger": "t",
             "evidence": ["docs/plan.md:5"], "verdict": "CONFIRMED",
             "lessons": [], "kind": "doc"},
        ]
        text = self._render(findings)
        section = text.split("## Tests and docs", 1)[1].split(
            "## Still open", 1)[0]
        self.assertIn("docs/plan.md", section)
        minor_section = text.split("## Minor", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertNotIn("docs/plan.md", minor_section)


class Fix1HeadSeverityTest(unittest.TestCase):
    def test_most_severe_code_member_is_head(self):
        from radarhound import output as output_mod

        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9g-fix1-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(
            responses=json.dumps({"groups": [[2, 1]]}))
        findings = [
            {"severity": "Critical", "category": "c", "file": "src/a.py",
             "line_start": 10, "line_end": 11, "title": "critical defect",
             "body": "critical body", "trigger": "t1",
             "evidence": ["src/a.py:10"], "verdict": "CONFIRMED",
             "lessons": []},
            {"severity": "Minor", "category": "c", "file": "src/b.py",
             "line_start": 2, "line_end": 2, "title": "minor defect",
             "body": "minor body", "trigger": "t2",
             "evidence": ["src/b.py:2"], "verdict": "CONFIRMED",
             "lessons": []},
        ]
        out, info, _records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), _budget(),
            str(tmp / "calls.jsonl"), "r1")
        self.assertIs(out, findings)
        self.assertEqual(
            [(item["group"], item["group_head"]) for item in findings],
            [(1, True), (1, False)])
        self.assertEqual(findings[0]["group_severity"], "Critical")
        self.assertEqual(findings[0]["also"], [{
            "file": "src/b.py", "line_start": 2,
            "title": "minor defect", "severity": "Minor",
            "origin": None, "trigger": "t2", "kind": "code"}])
        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="src/a.py", added=10, deleted=2,
                               status="M")],
        )
        decision = Decision(review=True, depth="deep", reason="r")
        chunks = [Chunk(files=["src/a.py"], diff_lines=12)]
        payload = output_mod.build_payload(
            "r1", scope, decision, chunks, findings, [], [], [], [],
            None, {"hunt": "fake", "verify": "fake"}, 2.5,
            grouping=info,
        )
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("### Critical: critical defect", text)
        self.assertIn("critical body", text)
        self.assertIn("Also: Minor src/b.py:2 minor defect", text)


if __name__ == "__main__":
    unittest.main()
