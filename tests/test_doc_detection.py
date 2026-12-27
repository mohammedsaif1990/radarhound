"""B4b: content-based doc detection (temp repos, fake engines)."""

import dataclasses
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import router as router_mod
from radarhound.chunking import Chunk
from radarhound.engines.fake import FakeEngine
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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b4b-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _scope_with(*files):
    return Scope(
        base_sha="b" * 40,
        head_sha="h" * 40,
        range_from="b" * 40,
        files=list(files),
        incremental=False,
    )


SPEC_TEXT = """\
# Spec: items sync

## Requirements

The system must validate invoices.
The worker shall retry sync when offline.
Stock is required to match the ledger.
The job must not lose money.
It should always reconcile totals.

- FR-1 Validate invoices
- FR-2 Retry sync
- FR-3 Match ledger
"""

README_TEXT = """\
# My App

A short readme about use.

## Install

Download and run it.

1. Download
2. Run
3. Enjoy
"""

CHANGELOG_TEXT = """\
# Changelog

## 1.2.3

- Fix sync bug

## 1.2.2

- Fix ledger bug

## 2026-11-22

- Release notes
"""

LOG_TEXT = """\
$ radarhound review
[INFO] starting review
[INFO] loading config
2026-11-22 10:00:00 starting
> output line
$ git status
[DEBUG] done
[INFO] finished
"""

PLAN_TEXT = """\
# Audit plan

## Scope

The review must check sync.
The worker shall verify the ledger.
Stock is required to match totals.

## Plan

| step | status | owner |
|------|--------|-------|
| open | open | alice |
| check | open | bob |

1. Open the code
2. Reproduce the bug
3. Fix the code
4. Verify the fix
5. Record lessons
"""

ADR_TEXT = """\
# ADR 7
## Decision
We must use sync.
We shall retry.
We must not lose data.
"""


def _classifier_engine(kind_by_path, calls, fail=False):
    def respond(task, workdir, tools, model, effort):
        if fail:
            raise RuntimeError("model down")
        out = []
        for raw_line in task.splitlines():
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if "excerpt" not in obj:
                continue
            doc_path = obj.get("path")
            kind = kind_by_path.get(doc_path, "decision")
            out.append(json.dumps({
                "path": doc_path, "kind": kind, "why": "states build plan",
            }))
        return "\n".join(out)
    engine = FakeEngine(responses=respond)
    orig_run = engine.run
    def counting_run(task, workdir, tools, model, effort, task_name="task.md"):
        calls.append(task)
        return orig_run(task, workdir, tools, model, effort, task_name)
    engine.run = counting_run
    return engine


class SignalsTest(unittest.TestCase):
    def test_spec_is_decision(self):
        from radarhound import doctype as doctype_mod

        score, names = doctype_mod.signals("specs/089/spec.md", SPEC_TEXT, Path.cwd())
        self.assertGreater(score, 0)
        self.assertIn("normative", names)
        self.assertIn("requirements", names)

    def test_readme_is_prose(self):
        from radarhound import doctype as doctype_mod

        score, names = doctype_mod.signals("README.md", README_TEXT, Path.cwd())
        self.assertLessEqual(score, 0)

    def test_changelog_is_prose(self):
        from radarhound import doctype as doctype_mod

        score, names = doctype_mod.signals("CHANGELOG.md", CHANGELOG_TEXT, Path.cwd())
        self.assertLessEqual(score, 0)
        self.assertIn("changelog", names)

    def test_log_is_prose(self):
        from radarhound import doctype as doctype_mod

        score, names = doctype_mod.signals("notes/log.md", LOG_TEXT, Path.cwd())
        self.assertLessEqual(score, 0)
        self.assertIn("generated", names)

    def test_plan_is_decision(self):
        from radarhound import doctype as doctype_mod

        score, names = doctype_mod.signals("audit/33/plan.md", PLAN_TEXT, Path.cwd())
        self.assertGreater(score, 0)
        self.assertIn("table", names)
        self.assertIn("steps", names)

    def test_path_alone_never_decides(self):
        from radarhound import doctype as doctype_mod

        score_notes, _ = doctype_mod.signals("notes/x.md", SPEC_TEXT, Path.cwd())
        self.assertGreater(score_notes, 0)
        score_specs, _ = doctype_mod.signals("specs/x/spec.md", README_TEXT, Path.cwd())
        self.assertLessEqual(score_specs, 0)


class DecideTest(unittest.TestCase):
    def test_score_zero_never_calls_model(self):
        from radarhound import doctype as doctype_mod

        cfg = config_mod.default_config()
        calls = []
        def getter():
            calls.append(1)
            return _classifier_engine({}, [])
        out = doctype_mod.decide([("README.md", README_TEXT)], cfg, getter)
        self.assertEqual(out["README.md"].kind, "prose")
        self.assertEqual(out["README.md"].by, "signals")
        self.assertEqual(len(calls), 0)

    def test_adr_above_zero_calls_model_once(self):
        from radarhound import doctype as doctype_mod

        cfg = config_mod.default_config()
        engine_calls = []
        engine = _classifier_engine({"a.md": "decision"}, engine_calls)
        getter_calls = []
        def getter():
            getter_calls.append(1)
            return engine
        out = doctype_mod.decide([("a.md", ADR_TEXT)], cfg, getter)
        self.assertEqual(len(getter_calls), 1)
        self.assertEqual(len(engine_calls), 1)
        self.assertEqual(out["a.md"].kind, "decision")
        self.assertEqual(out["a.md"].by, "model")
        task_score, task_names = doctype_mod.signals("a.md", ADR_TEXT, Path.cwd())
        for task_name in task_names:
            self.assertIn(task_name, engine_calls[0])

    def test_model_prose_answer_skips(self):
        from radarhound import doctype as doctype_mod

        cfg = config_mod.default_config()
        engine = _classifier_engine({"s.md": "prose"}, [])
        out = doctype_mod.decide([("s.md", SPEC_TEXT)], cfg, lambda: engine)
        self.assertEqual(out["s.md"].kind, "prose")
        self.assertEqual(out["s.md"].by, "model")

    def test_failed_call_reviews(self):
        from radarhound import doctype as doctype_mod

        cfg = config_mod.default_config()
        engine = _classifier_engine({}, [], fail=True)
        out = doctype_mod.decide([("s.md", SPEC_TEXT)], cfg, lambda: engine)
        self.assertEqual(out["s.md"].kind, "decision")
        self.assertEqual(out["s.md"].by, "fail-open")

    def test_one_call_within_cap_two_calls_past_cap(self):
        from radarhound import doctype as doctype_mod

        cfg = dataclasses.replace(
            config_mod.default_config(), doc_classify_max_chars=60000)
        many = [("d%d.md" % i, SPEC_TEXT) for i in range(3)]
        engine_calls = []
        engine = _classifier_engine({p: "decision" for p, _t in many}, engine_calls)
        doctype_mod.decide(many, cfg, lambda: engine)
        self.assertEqual(len(engine_calls), 1)
        small_cfg = dataclasses.replace(
            config_mod.default_config(), doc_classify_max_chars=10)
        two = [("a.md", SPEC_TEXT), ("b.md", SPEC_TEXT)]
        engine_calls2 = []
        engine2 = _classifier_engine({"a.md": "decision", "b.md": "decision"}, engine_calls2)
        doctype_mod.decide(two, small_cfg, lambda: engine2)
        self.assertEqual(len(engine_calls2), 2)


class DecideCallsFileTest(unittest.TestCase):
    def test_no_calls_file_writes_nothing_to_cwd(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-doctype-cwd-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        old_cwd = Path.cwd()
        os.chdir(tmpdir)
        try:
            cfg = config_mod.default_config()
            engine_calls = []
            engine = _classifier_engine({"a.md": "decision"}, engine_calls)
            out = doctype_mod.decide([("a.md", ADR_TEXT)], cfg, lambda: engine)
        finally:
            os.chdir(old_cwd)
        self.assertEqual(len(engine_calls), 1)
        self.assertEqual(out["a.md"].by, "model")
        self.assertFalse((tmpdir / ".radarhound").exists())

    def test_explicit_calls_file_records_line(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-doctype-calls-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        cfg = config_mod.default_config()
        engine_calls = []
        engine = _classifier_engine({"a.md": "decision"}, engine_calls)
        calls_path = tmpdir / "c.jsonl"
        out = doctype_mod.decide(
            [("a.md", ADR_TEXT)], cfg, lambda: engine, calls_file=calls_path)
        self.assertEqual(len(engine_calls), 1)
        self.assertEqual(out["a.md"].by, "model")
        lines = calls_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry["pass"], "doctype")


class ReviewDocsModeTest(unittest.TestCase):
    def test_auto_decision_reviewed_prose_skipped(self):
        from radarhound import doctype as doctype_mod

        cfg = config_mod.default_config()
        decision_verdicts = {
            "specs/089/spec.md": doctype_mod.Verdict(
                kind="decision", score=4,
                signals=["normative", "requirements"], by="model",
                why="states build steps"),
        }
        scope = _scope_with(
            ChangedFile(path="specs/089/spec.md", added=10, deleted=0, status="M"))
        decision = router_mod.decide(scope, cfg, decision_verdicts)
        self.assertTrue(decision.review)
        self.assertIn("decision document", decision.reason)
        self.assertIn("specs/089/spec.md", decision.reason)
        prose_verdicts = {
            "notes/n.md": doctype_mod.Verdict(
                kind="prose", score=-2, signals=["changelog"],
                by="signals", why="score -2 <= 0"),
        }
        scope2 = _scope_with(
            ChangedFile(path="notes/n.md", added=10, deleted=0, status="M"))
        skipped = router_mod.decide(scope2, cfg, prose_verdicts)
        self.assertFalse(skipped.review)
        self.assertIn("notes/n.md", skipped.reason)
        self.assertIn("-2", skipped.reason)

    def test_all_and_none(self):
        cfg_all = dataclasses.replace(
            config_mod.default_config(), review_docs="all")
        cfg_none = dataclasses.replace(
            config_mod.default_config(), review_docs="none")
        scope = _scope_with(
            ChangedFile(path="notes/n.md", added=5, deleted=0, status="M"))
        self.assertTrue(router_mod.decide(scope, cfg_all, {}).review)
        self.assertFalse(router_mod.decide(scope, cfg_none, {}).review)

    def test_depth_test_file_deep_doc_light(self):
        from radarhound import doctype as doctype_mod

        cfg = dataclasses.replace(
            config_mod.default_config(), high_risk=["**/sync/**"])
        scope_test = _scope_with(
            ChangedFile(path="src/a.py", added=5, deleted=0, status="M"),
            ChangedFile(path="tests/sync/helper.py", added=5, deleted=0, status="M"))
        decision_test = router_mod.decide(scope_test, cfg, {})
        self.assertEqual(decision_test.depth, "deep")
        verdicts = {
            "audit/plan.md": doctype_mod.Verdict(
                kind="decision", score=4, signals=["table", "steps"],
                by="model", why="states build plan"),
        }
        _base_doc = config_mod.default_config()
        cfg_doc = dataclasses.replace(
            _base_doc, high_risk=["audit/**"],
            docs_globs=list(_base_doc.docs_globs) + ["audit/**"])
        scope_doc = _scope_with(
            ChangedFile(path="src/a.py", added=5, deleted=0, status="M"),
            ChangedFile(path="audit/plan.md", added=5, deleted=0, status="M"))
        decision_doc = router_mod.decide(scope_doc, cfg_doc, verdicts)
        self.assertEqual(decision_doc.depth, "light")


class AgentDocsTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def _commit_files(self, mapping):
        for rel_path, file_text in mapping.items():
            target_path = self.repo / rel_path
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(file_text, encoding="utf-8")
            _git(self.repo, "add", rel_path)
        _git(self.repo, "commit", "-m", "add agent docs")
        return _git(self.repo, "rev-parse", "HEAD").strip()

    def test_auto_agent_only_skipped_without_model_call(self):
        from radarhound import review as review_mod

        cfg_auto = dataclasses.replace(
            config_mod.default_config(), classifier_engine="opencode")
        head_auto = self._commit_files({
            "CLAUDE.md": SPEC_TEXT,
            ".claude/rules/x.md": SPEC_TEXT,
        })
        scope_auto = Scope(
            base_sha="b" * 40, head_sha=head_auto, range_from="b" * 40,
            files=[
                ChangedFile(path="CLAUDE.md", added=10, deleted=0, status="M"),
                ChangedFile(path=".claude/rules/x.md", added=10, deleted=0, status="M"),
            ],
            incremental=False)
        classifier_tasks_auto = []
        classifier_engine_auto = _classifier_engine({}, classifier_tasks_auto)
        engines_auto = {"opencode": classifier_engine_auto}
        calls_path_auto = self.repo / ".radarhound" / "calls.jsonl"
        agent_verdicts_auto = review_mod._classify_changed_docs(
            self.repo, scope_auto, cfg_auto, engines_auto,
            calls_path_auto, "test-agent-auto")
        self.assertEqual(len(classifier_tasks_auto), 0)
        self.assertEqual(agent_verdicts_auto["CLAUDE.md"].kind, "prose")
        self.assertEqual(agent_verdicts_auto["CLAUDE.md"].by, "signals")
        self.assertEqual(
            agent_verdicts_auto["CLAUDE.md"].why,
            "agent doc; review_agent_docs off")
        self.assertEqual(
            agent_verdicts_auto[".claude/rules/x.md"].why,
            "agent doc; review_agent_docs off")
        decision_auto = router_mod.decide(scope_auto, cfg_auto, agent_verdicts_auto)
        self.assertFalse(decision_auto.review)

    def test_all_code_plus_agent_doc_reviewed_but_excluded(self):
        from radarhound import budget as budget_mod
        from radarhound import chunking as chunking_mod
        from radarhound import review as review_mod
        from radarhound.passes import hunt as hunt_mod

        cfg_all = dataclasses.replace(
            config_mod.default_config(), review_docs="all",
            classifier_engine="opencode")
        head_all = self._commit_files({
            "code.py": "print(1)\n",
            "CLAUDE.md": SPEC_TEXT,
        })
        scope_all = Scope(
            base_sha="b" * 40, head_sha=head_all, range_from="b" * 40,
            files=[
                ChangedFile(path="code.py", added=1, deleted=0, status="M"),
                ChangedFile(path="CLAUDE.md", added=10, deleted=0, status="M"),
            ],
            incremental=False)
        classifier_tasks_all = []
        classifier_engine_all = _classifier_engine({}, classifier_tasks_all)
        engines_all = {"opencode": classifier_engine_all}
        calls_path_all = self.repo / ".radarhound" / "calls.jsonl"
        verdicts_all = review_mod._classify_changed_docs(
            self.repo, scope_all, cfg_all, engines_all,
            calls_path_all, "test-agent-all")
        self.assertEqual(verdicts_all["CLAUDE.md"].kind, "prose")
        self.assertEqual(
            verdicts_all["CLAUDE.md"].why,
            "agent doc; review_agent_docs off")
        decision_all = router_mod.decide(scope_all, cfg_all, verdicts_all)
        self.assertTrue(decision_all.review)
        diff_all = {
            "code.py": "@@ diff code\n+print(1)",
            "CLAUDE.md": "@@ diff doc\n+" + SPEC_TEXT.replace("\n", "\n+"),
        }
        chunks_all = chunking_mod.make_chunks(
            scope_all, diff_all, cfg_all, verdicts_all)
        self.assertTrue(len(chunks_all) > 0)
        for chunk_all in chunks_all:
            self.assertNotIn("CLAUDE.md", chunk_all.files)
        self.assertTrue(
            any("code.py" in candidate_chunk.files for candidate_chunk in chunks_all))
        hunt_engine_all = FakeEngine(
            responses={"*": '{"done": true, "files_read": 0}\n'})
        budget_all = budget_mod.Budget(40, 30)
        hunt_calls_path_all = self.repo / ".radarhound" / "calls-hunt.jsonl"
        hunt_mod.run_hunt(
            chunks_all, diff_all, scope_all, hunt_engine_all, "fake",
            cfg_all, self.repo, budget_all, hunt_calls_path_all,
            "test-agent-all", doc_verdicts=verdicts_all)
        self.assertTrue(len(hunt_engine_all.calls) > 0)
        for call_record_all in hunt_engine_all.calls:
            task_text_all = call_record_all["task"]
            for line_text_all in task_text_all.splitlines():
                if line_text_all.startswith("Files: "):
                    self.assertNotIn("CLAUDE.md", line_text_all)
            self.assertNotIn(
                "You are reviewing a spec or plan document", task_text_all)
            self.assertIn("Look through all eight lenses:", task_text_all)

    def test_agent_docs_true_reviewed_as_code(self):
        from radarhound import chunking as chunking_mod
        from radarhound import review as review_mod
        from radarhound.passes import hunt as hunt_mod

        cfg_true = dataclasses.replace(
            config_mod.default_config(), review_agent_docs=True,
            classifier_engine="opencode")
        head_true = self._commit_files({"CLAUDE.md": SPEC_TEXT})
        scope_true = Scope(
            base_sha="b" * 40, head_sha=head_true, range_from="b" * 40,
            files=[ChangedFile(path="CLAUDE.md", added=10, deleted=0, status="M")],
            incremental=False)
        classifier_tasks_true = []
        classifier_engine_true = _classifier_engine({}, classifier_tasks_true)
        engines_true = {"opencode": classifier_engine_true}
        calls_path_true = self.repo / ".radarhound" / "calls.jsonl"
        verdicts_true = review_mod._classify_changed_docs(
            self.repo, scope_true, cfg_true, engines_true,
            calls_path_true, "test-agent-true")
        self.assertNotIn("CLAUDE.md", verdicts_true)
        decision_true = router_mod.decide(scope_true, cfg_true, verdicts_true)
        self.assertTrue(decision_true.review)
        diff_true = {"CLAUDE.md": "@@ diff\n+" + SPEC_TEXT.replace("\n", "\n+")}
        chunks_true = chunking_mod.make_chunks(
            scope_true, diff_true, cfg_true, verdicts_true)
        self.assertTrue(
            any("CLAUDE.md" in candidate_true.files for candidate_true in chunks_true))
        task_true = hunt_mod.build_task(
            ["CLAUDE.md"], diff_true["CLAUDE.md"], list(scope_true.files),
            is_doc=False)
        self.assertIn("Look through all eight lenses:", task_true)
        self.assertNotIn(
            "You are reviewing a spec or plan document", task_true)


class OutputVerdictsTest(unittest.TestCase):
    def test_json_and_md_list_verdicts(self):
        from radarhound import doctype as doctype_mod

        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="specs/a.md", added=3, deleted=0, status="M")],
            incremental=False)
        chunks = [Chunk(files=["specs/a.md"], diff_lines=3)]
        verdicts = {
            "specs/a.md": doctype_mod.Verdict(
                kind="decision", score=4,
                signals=["normative", "requirements"], by="model",
                why="states build steps"),
        }
        decision = router_mod.decide(scope, config_mod.default_config(), verdicts)
        payload = output_mod.build_payload(
            "r1", scope, decision, chunks, [], [], [], [], [],
            None, {"hunt": "muse", "verify": "opencode"}, 1.0,
            branch="feat", context=None, doc_verdicts=verdicts)
        self.assertIn("specs/a.md", payload["doc_verdicts"])
        self.assertEqual(payload["doc_verdicts"]["specs/a.md"]["kind"], "decision")
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("## Documents", text)
        self.assertIn("specs/a.md", text)
        self.assertIn("decision", text)


class LearnHookTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)

    def _commit_doc(self, rel, text):
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(self.repo, "add", rel)
        _git(self.repo, "commit", "-m", "add %s" % rel)
        return _git(self.repo, "rev-parse", "HEAD").strip()

    def test_import_prose_doc_becomes_miss(self):
        from radarhound import botimport as botimport_mod
        from radarhound import feedback as feedback_mod

        head = self._commit_doc("notes/app.md", README_TEXT)
        data_path = self.repo / "history.jsonl"
        entry = {
            "repo": "app", "mr": 501, "state": "merged",
            "created": "2026-01-01", "title": "MR 501", "desc": "",
            "files": [], "head_sha": head,
            "findings": [{
                "sev": "Major", "file": "notes/app.md",
                "title": "Missing check", "human": "looks good",
                "bot_replies": 0, "resolved": False,
                "body": "The doc misses a check.",
            }],
        }
        data_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        summary = botimport_mod.import_file(
            self.repo, str(data_path), repo="app", since=501)
        self.assertEqual(summary["added"], 1)
        items = feedback_mod.load_feedback(self.repo)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "miss")
        self.assertIn("doc classified prose", items[0]["reason"])

    def test_import_declined_doc_not_miss(self):
        from radarhound import botimport as botimport_mod
        from radarhound import feedback as feedback_mod

        head = self._commit_doc("notes/app.md", README_TEXT)
        data_path = self.repo / "history.jsonl"
        entry = {
            "repo": "app", "mr": 502, "state": "merged",
            "created": "2026-01-01", "title": "MR 502", "desc": "",
            "files": [], "head_sha": head,
            "findings": [{
                "sev": "Major", "file": "notes/app.md",
                "title": "Nit name", "human": "Declined: by design",
                "bot_replies": 0, "resolved": False, "body": "Name nit.",
            }],
        }
        data_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        botimport_mod.import_file(
            self.repo, str(data_path), repo="app", since=502)
        items = feedback_mod.load_feedback(self.repo)
        kinds = [entry_item["kind"] for entry_item in items]
        self.assertNotIn("miss", kinds)


class StatsHookTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        from radarhound.cli import main

        self.assertEqual(main(["init"]), 0)

    def test_stats_prints_doc_missed(self):
        from radarhound import feedback as feedback_mod
        from radarhound import stats as stats_mod

        feedback_mod.append_feedback(self.repo, {
            "ts": "2026-01-01T00:00:00+00:00", "kind": "miss",
            "fp": None, "file": "notes/a.md", "title": "T",
            "body": "B", "severity": "Major",
            "reason": "doc classified prose (score 0)",
            "source": "app!1#0", "lessons": [], "distilled": True,
        })
        out = io.StringIO()
        with redirect_stdout(out):
            summary = stats_mod.run_stats(self.repo)
        self.assertIn("doc findings missed: 1", out.getvalue())
        self.assertEqual(summary["doc_missed"], 1)


class NoneInputTest(unittest.TestCase):
    def test_no_text_scores_nothing(self):
        from radarhound import doctype
        self.assertEqual(doctype.signals("notes.md", None), (0, []))
        self.assertEqual(doctype._excerpt_of(None), "")


if __name__ == "__main__":
    unittest.main()
