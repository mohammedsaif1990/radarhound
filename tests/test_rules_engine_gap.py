"""B8: project review rules + engine start gap."""

import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path
import shutil
import unittest
from unittest import mock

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


FIXTURE_YAML = """\
# project review rules (rules YAML shape)
reviews:
  # other scalar keys are ignored
  some_key: value  # trailing comment
  path_instructions:
    - path: "**/*.kt"
      instructions: |
        1. Always close cursors.
        2. Use `TxManager` for writes.

        # this line is rule text, not a comment
        3. Never swallow `IOException`.
    - path: "app/src/main/java/**/sync/**"
      instructions: |
        1. Sync must be idempotent.
        2. Retry with backoff `retry(3)`.

        # keep this hash line
        3. Log row ids.
knowledge_base:
  code_guidelines:
    enabled: true
    filePatterns:
      - "CLAUDE.md"
      - ".claude/skills/pre-mr-self-review/SKILL.md"
"""


class ParserB8Test(unittest.TestCase):
    def test_fixture_instructions_and_patterns(self):
        from radarhound import rules as rules_mod
        data = rules_mod._parse_rules_yaml(FIXTURE_YAML)
        errs = list(getattr(data, "errors", []) or [])
        self.assertEqual(errs, [])
        instrs = data["reviews"]["path_instructions"]
        self.assertEqual(len(instrs), 2)
        self.assertEqual(instrs[0]["path"], "**/*.kt")
        self.assertIn("1. Always close cursors.", instrs[0]["instructions"])
        self.assertIn("2. Use `TxManager` for writes.", instrs[0]["instructions"])
        self.assertIn("# this line is rule text, not a comment",
                      instrs[0]["instructions"])
        self.assertIn("3. Never swallow `IOException`.",
                      instrs[0]["instructions"])
        # blank line inside the block is kept (double newline present)
        self.assertIn("\n\n", instrs[0]["instructions"])
        self.assertEqual(instrs[1]["path"],
                         "app/src/main/java/**/sync/**")
        self.assertIn("1. Sync must be idempotent.",
                      instrs[1]["instructions"])
        pats = data["knowledge_base"]["code_guidelines"]["filePatterns"]
        self.assertEqual(pats, ["CLAUDE.md",
                                ".claude/skills/pre-mr-self-review/SKILL.md"])

    def test_flow_list_one_error_rest_parsed(self):
        from radarhound import rules as rules_mod
        text = ("reviews:\n"
                "  path_instructions:\n"
                "    - path: a\n"
                "      instructions: |\n"
                "        keep me\n"
                "knowledge_base:\n"
                "  code_guidelines:\n"
                "    enabled: true\n"
                "    filePatterns: [a, b]\n")
        errs = []
        data = rules_mod._parse_rules_yaml(text, errs)
        self.assertEqual(len(errs), 1)
        self.assertIn("line", errs[0])
        self.assertEqual(data["reviews"]["path_instructions"][0]["path"], "a")
        self.assertIn("keep me",
                      data["reviews"]["path_instructions"][0]["instructions"])

    def test_enabled_false_no_patterns(self):
        from radarhound import rules as rules_mod
        text = ("knowledge_base:\n"
                "  code_guidelines:\n"
                "    enabled: false\n"
                "    filePatterns:\n"
                '      - "CLAUDE.md"\n')
        data = rules_mod._parse_rules_yaml(text)
        cfg_val = data["knowledge_base"]["code_guidelines"]
        self.assertFalse(rules_mod._enabled_flag(cfg_val.get("enabled")))


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo),
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo_with_rules():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b8-repo-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "t@localhost")
    (repo / "CLAUDE.md").write_text("# rules\nAlways do X.\n",
                                    encoding="utf-8")
    (repo / ".review-rules.yaml").write_text(FIXTURE_YAML, encoding="utf-8")
    (repo / "other.txt").write_text("hi\n", encoding="utf-8")
    _git(repo, "add", "CLAUDE.md", ".review-rules.yaml", "other.txt")
    _git(repo, "-c", "user.name=RH Test", "-c", "user.email=t@localhost",
         "commit", "-m", "base")
    return repo


class LoadRulesB8Test(unittest.TestCase):
    def test_guideline_dedup_and_missing_silently_skipped(self):
        from radarhound import rules as rules_mod
        repo = _make_repo_with_rules()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg(rules_files=["CLAUDE.md", "MISSING.md"])
        rules = rules_mod.load_rules(str(repo), cfg)
        paths = [p for p, _t in rules.guidelines]
        self.assertIn("CLAUDE.md", paths)
        self.assertEqual(paths.count("CLAUDE.md"), 1)
        self.assertNotIn("MISSING.md", paths)
        # no error for the missing-file pattern
        self.assertEqual(rules.errors, [])
        self.assertEqual(len(rules.path_instructions), 2)

    def test_rules_yaml_false_only_rules_files(self):
        from radarhound import rules as rules_mod
        repo = _make_repo_with_rules()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg(rules_yaml=False, rules_files=["CLAUDE.md"])
        rules = rules_mod.load_rules(str(repo), cfg)
        self.assertEqual(rules.path_instructions, [])
        paths = [p for p, _t in rules.guidelines]
        self.assertEqual(paths, ["CLAUDE.md"])

    def test_rules_yaml_file_names_the_file_read(self):
        from radarhound import rules as rules_mod
        repo = _make_repo_with_rules()
        self.addCleanup(shutil.rmtree, str(repo), True)
        (repo / "team-rules.yaml").write_text(FIXTURE_YAML, encoding="utf-8")
        (repo / ".review-rules.yaml").unlink()
        default = rules_mod.load_rules(str(repo), _cfg(rules_files=[]))
        self.assertEqual(default.path_instructions, [])
        named = rules_mod.load_rules(
            str(repo), _cfg(rules_yaml_file="team-rules.yaml", rules_files=[]))
        self.assertEqual(len(named.path_instructions), 2)
        self.assertEqual(named.errors, [])

    def test_enabled_false_ignores_yaml_patterns(self):
        from radarhound import rules as rules_mod
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b8-off-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "t@localhost")
        (repo / "CLAUDE.md").write_text("local\n", encoding="utf-8")
        (repo / ".review-rules.yaml").write_text(
            "knowledge_base:\n  code_guidelines:\n    enabled: false\n"
            "    filePatterns:\n      - \"CLAUDE.md\"\n",
            encoding="utf-8")
        _git(repo, "add", "CLAUDE.md", ".review-rules.yaml")
        _git(repo, "-c", "user.name=RH Test", "-c", "user.email=t@localhost",
             "commit", "-m", "base")
        cfg = _cfg(rules_files=["CLAUDE.md"])
        rules = rules_mod.load_rules(str(repo), cfg)
        paths = [p for p, _t in rules.guidelines]
        self.assertEqual(paths, ["CLAUDE.md"])


class RulesForChunkB8Test(unittest.TestCase):
    def _rules(self):
        from radarhound import rules as rules_mod
        return rules_mod.Rules(
            path_instructions=[
                ("**/*.kt", "KT RULES"),
                ("app/src/main/java/**/sync/**", "SYNC RULES"),
                ("**/*Dao.kt", "DAO RULES"),
            ],
            guidelines=[("CLAUDE.md", "GUIDE TEXT")],
            errors=[],
        )

    def test_sync_chunk_matches_two_not_dao(self):
        from radarhound import rules as rules_mod
        text = rules_mod.rules_for_chunk(
            self._rules(),
            ["app/src/main/java/x/data/repository/sync/X.kt"], 40000)
        self.assertIn("### Files matching **/*.kt", text)
        self.assertIn("### Files matching app/src/main/java/**/sync/**", text)
        self.assertNotIn("Dao", text)
        self.assertIn("## Project guidelines (CLAUDE.md)", text)
        self.assertLess(text.index("## Project review rules"),
                        text.index("### Files matching"))

    def test_readme_gets_guidelines_only(self):
        from radarhound import rules as rules_mod
        text = rules_mod.rules_for_chunk(
            self._rules(), ["README.md"], 40000)
        self.assertNotIn("Files matching", text)
        self.assertIn("## Project guidelines (CLAUDE.md)", text)

    def test_cut_at_line_break(self):
        from radarhound import rules as rules_mod
        big = rules_mod.Rules(
            path_instructions=[("**/*.kt", "A\n" * 500)],
            guidelines=[("CLAUDE.md", "B\n" * 500)],
            errors=[],
        )
        text = rules_mod.rules_for_chunk(big, ["x.kt"], 200)
        self.assertTrue(text.endswith("[rules cut at 200 chars]"))
        self.assertLess(len(text), 400)
        head = text[:text.rfind("[rules cut")]
        self.assertIn("\n", head)


class PromptsB8Test(unittest.TestCase):
    def test_rules_placement_before_lessons(self):
        from radarhound.passes import hunt as hunt_mod
        from radarhound.passes import questions as qmod
        scope_files = [ChangedFile(path="a.py", added=2, deleted=0,
                                   status="M")]
        rules_text = ("## Project review rules\n\nbody\n")
        hunt_task = hunt_mod.build_task(["a.py"], "diff", scope_files,
                                        rules_text=rules_text)
        self.assertIn("## Project review rules", hunt_task)
        self.assertLess(hunt_task.index("## Project review rules"),
                        hunt_task.index("## Project lessons"))
        ask_task = qmod.build_ask_task(["a.py"], "diff", scope_files,
                                       rules_text=rules_text)
        self.assertIn("## Project review rules", ask_task)
        self.assertLess(ask_task.index("## Project review rules"),
                        ask_task.index("## Project lessons"))
        q = {"q": "c", "file": "a.py", "line": 1, "lens": "",
             "look_at": []}
        probe_task = qmod.build_probe_task(q, ["a.py"], "diff", scope_files,
                                           rules_text=rules_text)
        self.assertIn("## Project review rules", probe_task)
        self.assertLess(probe_task.index("## Project review rules"),
                        probe_task.index("## Project lessons"))
        # without rules_text there is no rules section
        self.assertNotIn("## Project review rules",
                         hunt_mod.build_task(["a.py"], "diff", scope_files))
        self.assertNotIn("## Project review rules",
                         qmod.build_ask_task(["a.py"], "diff", scope_files))
        self.assertNotIn("## Project review rules",
                         qmod.build_probe_task(q, ["a.py"], "diff",
                                               scope_files))
        # None and "" give the same text as omitting the argument
        self.assertEqual(
            hunt_mod.build_task(["a.py"], "diff", scope_files,
                                rules_text=None),
            hunt_mod.build_task(["a.py"], "diff", scope_files,
                                rules_text=""))
        self.assertIn(
            "When project review rules are given below",
            qmod.load_ask_prefix())

    def test_config_new_keys(self):
        cfg = config_mod.default_config()
        self.assertTrue(cfg.project_rules)
        self.assertTrue(cfg.rules_yaml)
        self.assertEqual(cfg.rules_files, ["CLAUDE.md"])
        self.assertEqual(cfg.rules_max_chars, 40000)
        for key in ("project_rules", "rules_yaml", "rules_files",
                    "rules_max_chars"):
            self.assertIn(key, config_mod._KNOWN_TYPES)
        import tomllib
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertTrue(data.get("project_rules"))
        self.assertTrue(data.get("rules_yaml"))
        self.assertEqual(data.get("rules_files"), ["CLAUDE.md"])
        self.assertEqual(data.get("rules_max_chars"), 40000)
        self.assertEqual(config_mod._ENGINE_TYPES["start_gap_seconds"],
                         "float")


class _FakeAskEngine:
    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.calls = []
        self.name = name
        self.spec = {"model": "m", "effort": "e"}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        self.calls.append({"task": task, "tools": tools})
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


class RunHuntRulesB8Test(unittest.TestCase):
    def test_ask_task_holds_matching_instructions(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b8-hunt-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        (tmp / ".review-rules.yaml").write_text(
            "reviews:\n  path_instructions:\n"
            "    - path: \"**/*.kt\"\n"
            "      instructions: |\n"
            "        KT RULE LINE\n",
            encoding="utf-8")
        (tmp / "CLAUDE.md").write_text("GUIDE\n", encoding="utf-8")
        scope = _scope_for(["a.kt"])
        cfg = _cfg()
        cfg.rules_files = []
        chunks = [Chunk(files=["a.kt"], diff_lines=5)]
        engine = _FakeAskEngine([('{"done": true, "files_read": 0}', 0)])
        hunt_mod.run_hunt(chunks, {"a.kt": "d"}, scope, engine, "fake",
                          cfg, str(tmp), budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=None, stage="ask")
        self.assertIn("KT RULE LINE", engine.calls[0]["task"])
        self.assertIn("rules_chars", chunks[0].hunt)
        self.assertGreater(int(chunks[0].hunt["rules_chars"]), 0)

    def test_project_rules_false_hides_instructions(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b8-off-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        (tmp / ".review-rules.yaml").write_text(
            "reviews:\n  path_instructions:\n"
            "    - path: \"**/*.kt\"\n"
            "      instructions: |\n"
            "        KT RULE LINE\n",
            encoding="utf-8")
        scope = _scope_for(["a.kt"])
        cfg = _cfg(project_rules=False)
        chunks = [Chunk(files=["a.kt"], diff_lines=5)]
        engine = _FakeAskEngine([('{"done": true, "files_read": 0}', 0)])
        hunt_mod.run_hunt(chunks, {"a.kt": "d"}, scope, engine, "fake",
                          cfg, str(tmp), budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=None, stage="ask")
        self.assertNotIn("KT RULE LINE", engine.calls[0]["task"])
        self.assertEqual(int(chunks[0].hunt.get("rules_chars", 0)), 0)

    def test_run_questions_shares_one_rules_object(self):
        from radarhound import budget as budget_mod
        from radarhound import rules as rules_mod
        from radarhound.passes import questions as qmod
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b8-share-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        seen = []

        def fake_run_hunt(chunks_a, *a, **kw):
            seen.append(kw.get("rules"))
            for number, chunk in enumerate(chunks_a, 1):
                chunk.hunt = {"status": "ok", "engine": "fake", "rc": 0,
                              "answer_chars": 0, "findings": 0,
                              "rules_chars": 0}
            if kw.get("stage") == "ask":
                return ([{"q": "q", "file": "a.py", "line": 1,
                          "risk": 3, "lens": "", "look_at": [],
                          "chunk": 1, "order": 0}], [])
            return [], []
        calls = {"n": 0}
        real_load = rules_mod.load_rules

        def counting_load(repo_dir, cfg_a, root=None):
            calls["n"] += 1
            return real_load(repo_dir, cfg_a, root=root)

        with mock.patch.object(hunt_mod, "run_hunt",
                               side_effect=fake_run_hunt):
            with mock.patch.object(rules_mod, "load_rules",
                                   side_effect=counting_load):
                qmod.run_questions(chunks, {"a.py": "d"}, scope,
                                   _FakeAskEngine([]), "fake", cfg,
                                   str(tmp), budget_mod.Budget(40, 30),
                                   tmp / "c.jsonl", "r1", root=None)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(seen), 2)
        self.assertIs(seen[0], seen[1])


class AskRuleKeyB8Test(unittest.TestCase):
    def test_rule_kept_and_default_empty(self):
        from radarhound.passes.questions import parse_questions
        text = "\n".join([
            json.dumps({"q": "with rule", "file": "a.py", "line": 3,
                        "risk": 3, "lens": "", "look_at": [],
                        "rule": "2"}),
            json.dumps({"q": "no rule", "file": "a.py", "line": 9,
                        "risk": 3, "lens": "", "look_at": []}),
            json.dumps({"done": True}),
        ])
        out = parse_questions(text, {"a.py"}, 6)
        by_q = {item["q"]: item for item in out}
        self.assertEqual(by_q["with rule"]["rule"], "2")
        self.assertEqual(by_q["no rule"]["rule"], "")

    def test_run_questions_entries_carry_rule(self):
        from radarhound import budget as budget_mod
        from radarhound import rules as rules_mod
        from radarhound.passes import questions as qmod
        from radarhound.passes import hunt as hunt_mod
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b8-rule-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        scope = _scope_for(["a.py"])
        cfg = _cfg()
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        qline = json.dumps({"q": "claim", "file": "a.py", "line": 10,
                            "risk": 5, "lens": "", "look_at": [],
                            "rule": "SYNC-2"})
        empty_rules = rules_mod.Rules([], [], [])
        with mock.patch.object(hunt_mod, "run_hunt") as mocked:
            mocked.side_effect = [
                ([{"q": "claim", "file": "a.py", "line": 10, "risk": 5,
                   "lens": "", "look_at": [], "rule": "SYNC-2",
                   "chunk": 1, "order": 0}], []),
                ([], []),
            ]
            _f, _r, questions, _p = qmod.run_questions(
                chunks, {"a.py": "d"}, scope, _FakeAskEngine([]),
                "fake", cfg, str(tmp), budget_mod.Budget(40, 30),
                tmp / "c.jsonl", "r1", root=None, rules=empty_rules)
        kept = [q for q in questions if q.get("kept")]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["rule"], "SYNC-2")


class ReviewPayloadB8Test(unittest.TestCase):
    def _repo_two_commits(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b8-eval-")).resolve()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "t@localhost")
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "CLAUDE.md").write_text("GUIDE\n", encoding="utf-8")
        (repo / ".review-rules.yaml").write_text(
            "reviews:\n  path_instructions:\n"
            "    - path: \"**/*.py\"\n"
            "      instructions: |\n"
            "        PY RULE\n",
            encoding="utf-8")
        _git(repo, "add", "a.py", "CLAUDE.md", ".review-rules.yaml")
        _git(repo, "-c", "user.name=RH Test", "-c", "user.email=t@localhost",
             "commit", "-m", "base")
        base = _git(repo, "rev-parse", "HEAD").strip()
        (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        _git(repo, "-c", "user.name=RH Test", "-c", "user.email=t@localhost",
             "commit", "-m", "head")
        head = _git(repo, "rev-parse", "HEAD").strip()
        return repo, base, head

    def test_eval_payload_has_rules_errors_once_in_questions_mode(self):
        from radarhound import review as review_mod
        from radarhound import rules as rules_mod
        repo, base, head = self._repo_two_commits()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = _cfg(hunt_mode="questions", hunt_engines=["fake"],
                   verify_engine="fake", project_rules=True,
                   rules_files=["CLAUDE.md"])

        class DoneEngine:
            name = "fake"
            spec = {"model": "m", "effort": "e"}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                if tools == "none":
                    return EngineResult(
                        text=json.dumps({"done": True, "files_read": 0}),
                        seconds=0.01, rc=0, stderr_tail="")
                return EngineResult(
                    text=json.dumps({"done": True, "files_read": 0}),
                    seconds=0.01, rc=0, stderr_tail="")

        loads = {"n": 0}
        real_load = rules_mod.load_rules

        def counting_load(repo_dir, cfg_a, root=None):
            loads["n"] += 1
            return real_load(repo_dir, cfg_a, root=root)

        with mock.patch("radarhound.canary.read_canary",
                        return_value={}):
            with mock.patch("radarhound.canary.canary_passes",
                            return_value=True):
                with mock.patch("radarhound.canary.require_engine",
                                return_value=None):
                    with mock.patch.object(rules_mod, "load_rules",
                                           side_effect=counting_load):
                        out = review_mod.run_eval_review(
                            str(repo), base, head, cfg,
                            engines={"fake": DoneEngine()},
                            memory_lessons=[], review_id="eval-b8")
        self.assertEqual(loads["n"], 1)
        self.assertIn("rules_errors", out["payload"])
        self.assertIsInstance(out["payload"]["rules_errors"], list)


class StartGapB8Test(unittest.TestCase):
    def test_spaced_starts_and_hash_ignores_gap(self):
        from radarhound.engines import template as template_mod
        from radarhound import canary as canary_mod
        template_mod._LAST_START.clear()
        spec = dict(template_mod.SHIPPED_ENGINES["muse"])
        spec["cmd_tools"] = ["python", "-c", "pass"]
        spec["cmd_notools"] = ["python", "-c", "pass"]
        spec["start_gap_seconds"] = 0.3
        engine = template_mod.TemplateEngine("muse-gap", spec,
                                             timeout_s=30,
                                             inline_max_chars=30000)
        starts = []
        lock = threading.Lock()

        real_popen = template_mod.subprocess.Popen

        class _Out:
            def __init__(self, data):
                self._data = data

            def decode(self, *a, **k):
                return ""

        class _FakeProc:
            def __init__(self):
                self.returncode = 0
                self.pid = 1

            def communicate(self, input=None, timeout=None):
                return (b"", b"")

        def fake_popen(*a, **k):
            with lock:
                starts.append(time.monotonic())
            return _FakeProc()

        with mock.patch.object(template_mod.subprocess, "Popen",
                               side_effect=fake_popen):
            with mock.patch.object(template_mod.shutil, "which",
                                   return_value="python"):
                def call():
                    return engine.run("task", tempfile.gettempdir(),
                                      "none", None, None)

                threads = [threading.Thread(target=call) for _ in range(3)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
        self.assertEqual(len(starts), 3)
        starts.sort()
        self.assertGreaterEqual(starts[1] - starts[0], 0.29)
        self.assertGreaterEqual(starts[2] - starts[1], 0.29)
        # gap 0 takes no lock: _LAST_START untouched for a fresh name
        template_mod._LAST_START.clear()
        spec0 = dict(template_mod.SHIPPED_ENGINES["muse"])
        spec0["cmd_tools"] = ["python", "-c", "pass"]
        spec0["cmd_notools"] = ["python", "-c", "pass"]
        spec0["start_gap_seconds"] = 0
        engine0 = template_mod.TemplateEngine("muse-nogap", spec0,
                                              timeout_s=30,
                                              inline_max_chars=30000)
        with mock.patch.object(template_mod.subprocess, "Popen",
                               side_effect=fake_popen):
            with mock.patch.object(template_mod.shutil, "which",
                                   return_value="python"):
                engine0.run("task", tempfile.gettempdir(), "none",
                            None, None)
        self.assertNotIn("muse-nogap", template_mod._LAST_START)
        # canary hash ignores the gap key
        base_spec = dict(template_mod.SHIPPED_ENGINES["muse"])
        without_gap = {k: v for k, v in base_spec.items()
                       if k != "start_gap_seconds"}
        self.assertEqual(canary_mod.spec_cmd_hash(base_spec),
                         canary_mod.spec_cmd_hash(without_gap))

    def test_per_name_locks_isolate_engines(self):
        from radarhound.engines import template as template_mod
        template_mod._LAST_START.clear()
        try:
            template_mod._START_LOCKS.clear()
        except AttributeError:
            pass

        def _spec():
            spec = dict(template_mod.SHIPPED_ENGINES["muse"])
            spec["cmd_tools"] = ["python", "-c", "pass"]
            spec["cmd_notools"] = ["python", "-c", "pass"]
            spec["start_gap_seconds"] = 0.3
            return spec

        engine_a = template_mod.TemplateEngine(
            "a", _spec(), timeout_s=30, inline_max_chars=30000)
        engine_b = template_mod.TemplateEngine(
            "b", _spec(), timeout_s=30, inline_max_chars=30000)
        starts = []
        a_waits, b_started = threading.Event(), threading.Event()

        class _FakeProc:
            def __init__(self):
                self.returncode = 0
                self.pid = 1

            def communicate(self, input=None, timeout=None):
                return (b"", b"")

        def fake_popen(*a, **k):
            starts.append(time.monotonic())
            if threading.current_thread().name == "b":
                b_started.set()
            return _FakeProc()

        def wait_for_b(_seconds):
            a_waits.set()
            b_started.wait(10)

        # "a" waits for its gap, with its lock held, until "b" has started
        template_mod._LAST_START["a"] = time.monotonic()
        with mock.patch.object(template_mod.subprocess, "Popen",
                               side_effect=fake_popen), \
                mock.patch.object(template_mod.shutil, "which",
                                  return_value="python"), \
                mock.patch.object(template_mod.time, "sleep", wait_for_b):
            threads = [
                threading.Thread(
                    name=e.name, target=e.run,
                    args=("task", tempfile.gettempdir(), "none", None, None))
                for e in (engine_a, engine_b)
            ]
            threads[0].start()
            self.assertTrue(a_waits.wait(10))
            threads[1].start()
            started_alone = b_started.wait(5)
            for thread in threads:
                thread.join()
        self.assertTrue(started_alone)
        self.assertEqual(len(starts), 2)
        # two starts of "a" stay spaced by the gap
        template_mod._LAST_START.clear()
        try:
            template_mod._START_LOCKS.clear()
        except AttributeError:
            pass
        starts.clear()
        with mock.patch.object(template_mod.subprocess, "Popen",
                               side_effect=fake_popen):
            with mock.patch.object(template_mod.shutil, "which",
                                   return_value="python"):
                engine_a.run("task", tempfile.gettempdir(),
                             "none", None, None)
                engine_a.run("task", tempfile.gettempdir(),
                             "none", None, None)
        self.assertEqual(len(starts), 2)
        starts.sort()
        self.assertGreaterEqual(starts[1] - starts[0], 0.29)


if __name__ == "__main__":
    unittest.main()




