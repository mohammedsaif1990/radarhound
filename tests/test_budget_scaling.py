"""B15: the call budget scales with the range, an unfinished review is
loud, and four missed shapes are asked."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import resume as resume_mod
from radarhound import sleepwatch
from radarhound.chunking import Chunk
from radarhound.passes import hunt as hunt_mod
from radarhound.passes import questions as qmod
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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b15-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feat")
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "head change")
    return repo


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


def _scope(n_files=2):
    files = [
        ChangedFile(path="f%d.py" % i, added=5, deleted=0, status="M")
        for i in range(n_files)
    ]
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=files,
    )


def _decision():
    return Decision(review=True, depth="deep", reason="review: x; depth deep")


def _payload(status="incomplete", hunt_mode="questions", **extra):
    scope = _scope()
    chunks = [Chunk(files=["f0.py"], diff_lines=12),
              Chunk(files=["f1.py"], diff_lines=1)]
    payload = output_mod.build_payload(
        "r1", scope, _decision(), chunks, [], [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 2.5,
        status=status, hunt_mode=hunt_mode,
    )
    payload.update(extra)
    return payload, chunks, scope


class EffectiveCallsTest(unittest.TestCase):
    def test_scales_with_files(self):
        self.assertEqual(
            budget_mod.effective_max_calls(40, 4, 149, 1500), 596)

    def test_base_wins_for_small_range(self):
        self.assertEqual(
            budget_mod.effective_max_calls(400, 4, 2, 1500), 400)

    def test_ceiling_caps_a_huge_range(self):
        self.assertEqual(
            budget_mod.effective_max_calls(40, 4, 1000, 1500), 1500)

    def test_zero_per_file_turns_scaling_off(self):
        self.assertEqual(
            budget_mod.effective_max_calls(40, 0, 149, 1500), 40)

    def test_ceiling_never_lowers_the_base(self):
        self.assertEqual(
            budget_mod.effective_max_calls(2000, 4, 10, 1500), 2000)

    def test_bad_inputs_fall_back_to_base(self):
        self.assertEqual(
            budget_mod.effective_max_calls(40, "x", 149, 1500), 40)
        self.assertEqual(
            budget_mod.effective_max_calls(40, 4, "x", 1500), 40)
        self.assertEqual(
            budget_mod.effective_max_calls(40, 4, 149, "x"), 40)
        self.assertEqual(
            budget_mod.effective_max_calls(40, None, 149, 1500), 40)


class EffectiveMinutesTest(unittest.TestCase):
    def test_scales_with_files(self):
        self.assertEqual(
            budget_mod.effective_max_minutes(30, 0.5, 149, 240), 74.5)

    def test_base_wins_for_small_range(self):
        self.assertEqual(
            budget_mod.effective_max_minutes(120, 0.5, 2, 240), 120)

    def test_ceiling_caps_a_huge_range(self):
        self.assertEqual(
            budget_mod.effective_max_minutes(30, 0.5, 1000, 240), 240)

    def test_zero_per_file_turns_scaling_off(self):
        self.assertEqual(
            budget_mod.effective_max_minutes(30, 0, 149, 240), 30)

    def test_bad_inputs_fall_back_to_base(self):
        self.assertEqual(
            budget_mod.effective_max_minutes(30, "x", 149, 240), 30)
        self.assertEqual(
            budget_mod.effective_max_minutes(30, 0.5, None, 240), 30)


class ScaleMinutesForQuestionsTest(unittest.TestCase):
    def test_adds_per_question_minutes_to_the_base(self):
        budget = budget_mod.Budget(40, 30)
        self.assertEqual(
            budget.scale_minutes_for_questions(2.0, 15, 240), 60.0)
        self.assertEqual(budget.max_minutes, 60.0)

    def test_ceiling_caps_but_never_lowers(self):
        budget = budget_mod.Budget(40, 30)
        self.assertEqual(
            budget.scale_minutes_for_questions(2.0, 500, 240), 240)
        self.assertEqual(budget.max_minutes, 240)
        rich = budget_mod.Budget(40, 300)
        self.assertEqual(
            rich.scale_minutes_for_questions(2.0, 500, 240), 300)
        self.assertEqual(rich.max_minutes, 300)

    def test_off_or_bad_inputs_change_nothing(self):
        inf, nan = float("inf"), float("nan")
        for args in ((0, 99, 240), (2.0, 0, 240), ("x", 5, 240),
                     (inf, 5, 240), (nan, 5, 240), (2.0, inf, 240),
                     (2.0, nan, 240), (2.0, 5, nan)):
            budget = budget_mod.Budget(40, 30)
            self.assertEqual(
                budget.scale_minutes_for_questions(*args), 30)
            self.assertEqual(budget.max_minutes, 30)


class ConfigB15Test(unittest.TestCase):
    def test_defaults(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.calls_per_file, 4)
        self.assertEqual(cfg.max_calls_ceiling, 1500)
        self.assertEqual(cfg.minutes_per_file, 0.5)
        self.assertEqual(cfg.max_minutes_ceiling, 240)

    def test_load_from_toml(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b15-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(
            repo,
            "calls_per_file = 7\nmax_calls_ceiling = 900\n"
            "minutes_per_file = 1.5\nmax_minutes_ceiling = 90\n",
        )
        cfg = config_mod.load(repo)
        self.assertEqual(cfg.calls_per_file, 7)
        self.assertEqual(cfg.max_calls_ceiling, 900)
        self.assertEqual(cfg.minutes_per_file, 1.5)
        self.assertEqual(cfg.max_minutes_ceiling, 90)

    def test_wrong_types_exit_2(self):
        for text in ("calls_per_file = \"lots\"\n",
                     "max_calls_ceiling = true\n",
                     "minutes_per_file = \"lots\"\n",
                     "max_minutes_ceiling = [1]\n"):
            repo = Path(tempfile.mkdtemp(prefix="rh-test-b15-cfg-")).resolve()
            self.addCleanup(shutil.rmtree, str(repo), True)
            _write_config(repo, text)
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as raised:
                    config_mod.load(repo)
            self.assertEqual(raised.exception.code, 2)

    def test_new_keys_in_type_map_and_toml(self):
        import tomllib

        for key in ("calls_per_file", "max_calls_ceiling",
                    "minutes_per_file", "max_minutes_ceiling"):
            self.assertIn(key, config_mod._KNOWN_TYPES)
        self.assertEqual(config_mod._KNOWN_TYPES["minutes_per_file"],
                         "float")
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["calls_per_file"], 4)
        self.assertEqual(data["max_calls_ceiling"], 1500)
        self.assertEqual(data["minutes_per_file"], 0.5)
        self.assertEqual(data["max_minutes_ceiling"], 240)
        self.assertEqual(config_mod.render_toml({}), config_mod.DEFAULT_TOML)

    def test_minutes_per_question_key(self):
        import tomllib
        self.assertEqual(
            config_mod.default_config().minutes_per_question, 2.0)
        self.assertEqual(
            config_mod._KNOWN_TYPES["minutes_per_question"], "float")
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["minutes_per_question"], 2.0)
        self.assertEqual(config_mod.render_toml({}), config_mod.DEFAULT_TOML)

    def test_overrun_grace_minutes_key(self):
        import tomllib
        self.assertEqual(
            config_mod.default_config().overrun_grace_minutes, 5.0)
        self.assertEqual(
            config_mod._KNOWN_TYPES["overrun_grace_minutes"], "float")
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["overrun_grace_minutes"], 5.0)
        self.assertEqual(config_mod.render_toml({}), config_mod.DEFAULT_TOML)


class QuestionsScaleBudgetTest(unittest.TestCase):
    def test_run_questions_scales_the_budget_by_kept_questions(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from radarhound.engines import EngineResult

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b260-t3-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        cfg = config_mod.default_config()
        cfg.probe_group_max = 1
        cfg.questions_per_mr = 8
        cfg.questions_per_chunk = 6
        cfg.questions_per_file = 3
        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="a.py", added=5, deleted=0,
                               status="M")],
        )

        def _ask_line(line, num):
            return json.dumps({
                "q": "claim %d" % num,
                "file": "a.py",
                "line": line,
                "risk": 3,
                "lens": "",
                "look_at": [],
            })

        def _respond(task, workdir, tools, model, effort):
            if "You are the first reader" in task:
                lines = [_ask_line(10 + i * 20, i) for i in range(3)]
                lines.append(json.dumps({"done": True}))
                return "\n".join(lines)
            return "\n".join([
                json.dumps({"no_defect": True, "why": "guarded",
                            "evidence": ["a.py:1"]}),
                json.dumps({"done": True, "files_read": 1}),
            ])

        class E:
            name = "fake"
            spec = {}

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="task.md"):
                return EngineResult(
                    text=_respond(task, workdir, tools, model, effort),
                    seconds=0.01, rc=0, stderr_tail="")

        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        with mock.patch.object(
                budget_mod.Budget, "scale_minutes_for_questions",
                autospec=True) as scaled:
            _findings, _records, questions, _probes = qmod.run_questions(
                chunks, {"a.py": "diff"}, scope, E(), "fake", cfg, tmp,
                budget_mod.Budget(40, 30), tmp / "c.jsonl", "r1",
                root=None)
        kept = [item for item in questions if item.get("kept")]
        self.assertTrue(kept)
        self.assertEqual(scaled.call_count, 1)
        args = scaled.call_args[0]
        self.assertEqual(args[1], cfg.minutes_per_question)
        self.assertEqual(args[2], len(kept))
        self.assertEqual(args[3], cfg.max_minutes_ceiling)


class EffectiveBudgetsHelperTest(unittest.TestCase):
    def test_scales_by_scope_files(self):
        from radarhound import review as review_mod

        cfg = config_mod.default_config()
        _call, _minute = review_mod._effective_budgets(cfg, _scope(149))
        self.assertEqual(_call, 596)
        self.assertEqual(_minute, 74.5)


class IncompleteWarningTest(unittest.TestCase):
    def _questions_payload(self):
        return _payload(
            status="incomplete", hunt_mode="questions",
            hunt_failures=[],
            probe_failures=[{"question": 1}, {"question": 2}],
            probe_skipped=[{"question": i} for i in range(3, 40)],
            questions=[{"kept": True, "rank": i} for i in range(1, 511)],
            budget_hit="max_calls_per_review reached (400)",
            call_budget=596, minute_budget=74.5,
            call_budget_base=40, calls_per_file=4,
            max_calls_ceiling=1500, minute_budget_base=30,
            minutes_per_file=0.5, max_minutes_ceiling=240,
        )

    def test_questions_first_line_names_unanswered(self):
        payload, chunks, scope = self._questions_payload()
        text = output_mod.render_markdown(payload, chunks, scope)
        first = text.splitlines()[0]
        self.assertEqual(
            first,
            "> INCOMPLETE REVIEW: 39 of 510 questions not answered "
            "(max_calls_per_review reached (400)). "
            "This is not a clean result.",
        )
        self.assertIn(
            "Call budget: 596 (40 base, 4/file x 2 files, ceiling 1500)",
            text,
        )
        self.assertIn(
            "Time budget: 74.5 min (30 base, 0.5/file, ceiling 240)",
            text,
        )

    def test_time_budget_line_shows_per_question_rate(self):
        payload, chunks, scope = self._questions_payload()
        payload["minutes_per_question"] = 2.0
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Time budget: 74.5 min "
            "(30 base, 0.5/file, 2.0/question, ceiling 240)",
            text,
        )
        plain, chunks, scope = self._questions_payload()
        text = output_mod.render_markdown(plain, chunks, scope)
        self.assertIn(
            "Time budget: 74.5 min (30 base, 0.5/file, ceiling 240)",
            text,
        )

    def test_header_says_verify_was_skipped_for_the_budget(self):
        payload, chunks, scope = self._questions_payload()
        payload["findings"] = [
            {"unsure_why": "verify skipped: max_minutes reached (30)"},
            {"unsure_why": "verify skipped: max_minutes reached (30)"},
            {"unsure_why": "low confidence"},
        ]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Verify skipped: 2 of 3 findings were not checked "
            "(max_minutes reached (30))",
            text,
        )
        payload["findings"] = [{"unsure_why": "low confidence"}]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("Verify skipped:", text)

    def test_header_says_verify_failed_for_findings_not_verified(self):
        payload, chunks, scope = self._questions_payload()
        payload["findings"] = [
            {"unsure_why": "verify failed: empty answer (after a retry)"},
            {"unsure_why": "verify failed: empty answer (after a retry)"},
            {"unsure_why": "low confidence"},
        ]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Verify failed: 2 of 3 findings were not verified "
            "(empty answer (after a retry))",
            text,
        )
        payload["findings"] = [{"unsure_why": "low confidence"}]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("Verify failed:", text)

    def test_header_names_every_distinct_verify_failure_cause(self):
        payload, chunks, scope = self._questions_payload()
        payload["findings"] = [
            {"unsure_why": "verify failed: empty answer (after a retry)"},
            {"unsure_why": "verify failed: timed out"},
            {"unsure_why": "verify failed: empty answer (after a retry)"},
        ]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Verify failed: 3 of 3 findings were not verified "
            "(empty answer (after a retry); timed out)",
            text,
        )

    def test_header_says_how_far_over_budget_the_run_went(self):
        payload, chunks, scope = self._questions_payload()
        payload["budget_overrun_minutes"] = 7.8
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertTrue(
            any(line.startswith("Over budget by 7.8 min:")
                for line in text.splitlines()))
        payload["budget_overrun_minutes"] = 0.0
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("Over budget", text)
        del payload["budget_overrun_minutes"]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("Over budget", text)

    def test_sweep_mode_uses_hunt_chunks(self):
        payload, chunks, scope = _payload(
            status="incomplete", hunt_mode="sweep",
            hunt_failures=[{"chunk": 1}, {"chunk": 2}],
            hunt_skipped=[3], chunks=None,
        )
        payload["chunks"] = [{"files": ["a.py"], "diff_lines": 1}] * 4
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertEqual(
            text.splitlines()[0],
            "> INCOMPLETE REVIEW: 3 of 4 hunt chunks not answered "
            "(engine failures). This is not a clean result.",
        )

    def test_reviewed_payload_has_no_warning(self):
        payload, chunks, scope = _payload(status="reviewed")
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("INCOMPLETE", text)
        self.assertIsNone(output_mod.incomplete_warning(payload))
        self.assertNotIn("Call budget:", text)
        self.assertNotIn("Time budget:", text)

    def test_verify_only_names_verify_batches(self):
        payload, chunks, scope = _payload(
            status="incomplete", hunt_mode="questions",
            probe_failures=[], probe_skipped=[],
            questions=[{"kept": True}],
            verify_failures=[{"batch": 1}, {"batch": 2}],
        )
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertEqual(
            text.splitlines()[0],
            "> INCOMPLETE REVIEW: 2 verify batches failed. "
            "This is not a clean result.",
        )

    def test_both_kinds_appends_verify_count(self):
        payload, chunks, scope = _payload(
            status="incomplete", hunt_mode="questions",
            probe_failures=[{"question": 1}], probe_skipped=[],
            questions=[{"kept": True} for _ in range(5)],
            verify_failures=[{"batch": 1}, {"batch": 2}],
        )
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertEqual(
            text.splitlines()[0],
            "> INCOMPLETE REVIEW: 1 of 5 questions not answered "
            "(engine failures); 2 verify batches failed. "
            "This is not a clean result.",
        )

    def test_report_names_the_version_that_wrote_it(self):
        import radarhound

        payload, chunks, scope = _payload(status="reviewed")
        self.assertEqual(payload["rh_version"], radarhound.__version__)
        lines = output_mod.render_markdown(payload, chunks, scope).splitlines()
        self.assertEqual(lines[2], "Version: %s" % radarhound.__version__)
        self.assertTrue(lines[3].startswith("Range: "))
        # A review saved before 0.1.4 has no version: no line, no error.
        del payload["rh_version"]
        lines = output_mod.render_markdown(payload, chunks, scope).splitlines()
        self.assertTrue(lines[2].startswith("Range: "))
        self.assertFalse(any(line.startswith("Version:") for line in lines))

    def test_failed_ask_step_is_not_counted_as_questions(self):
        # Two ask calls failed, so no question exists: never "2 of 0
        # questions not answered".
        payload, chunks, scope = _payload(
            status="incomplete", hunt_mode="questions",
            hunt_failures=[{"chunk": 1}, {"chunk": 2}],
            probe_failures=[], probe_skipped=[], questions=[], chunks=None,
        )
        payload["chunks"] = [{"files": ["a.py"], "diff_lines": 1}] * 2
        self.assertEqual(
            output_mod.incomplete_warning(payload),
            "> INCOMPLETE REVIEW: the ask step failed on 2 of 2 chunks, so "
            "no questions were written for them (engine failures). "
            "This is not a clean result.",
        )
        self.assertNotIn("of 0 questions",
                         output_mod.render_markdown(payload, chunks, scope))

    def test_failed_ask_step_and_unanswered_questions(self):
        payload, _chunks, _scope = _payload(
            status="incomplete", hunt_mode="questions",
            hunt_failures=[{"chunk": 3}], hunt_skipped=[],
            probe_failures=[{"question": 1}], probe_skipped=[2],
            questions=[{"kept": True} for _ in range(5)], chunks=None,
        )
        payload["chunks"] = [{"files": ["a.py"], "diff_lines": 1}] * 3
        self.assertEqual(
            output_mod.incomplete_warning(payload),
            "> INCOMPLETE REVIEW: the ask step failed on 1 of 3 chunks, so "
            "no questions were written for it; 2 of 5 questions not answered "
            "(engine failures). This is not a clean result.",
        )

    def test_header_says_none_when_no_ask_call_succeeded(self):
        payload, chunks, scope = _payload(
            status="incomplete", hunt_mode="questions",
            hunt_failures=[{"chunk": 1}, {"chunk": 2}],
            probe_failures=[], probe_skipped=[], questions=[])
        payload["engines"]["ask"] = ""
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Engines: hunt=fake verify=fake ask=none ", text)
        payload["engines"]["ask"] = "opus+sonnet"
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Engines: hunt=fake verify=fake ask=opus+sonnet ", text)
        del payload["engines"]["ask"]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Engines: hunt=fake verify=fake Minutes", text)

    def test_ask_step_that_never_ran_is_named(self):
        # Skipped ask calls (budget) used to give no warning line at all.
        payload, _chunks, _scope = _payload(
            status="incomplete", hunt_mode="questions",
            hunt_failures=[], hunt_skipped=[2],
            probe_failures=[], probe_skipped=[], questions=[], chunks=None,
            budget_hit="max_minutes reached (30)",
        )
        payload["chunks"] = [{"files": ["a.py"], "diff_lines": 1}] * 2
        self.assertEqual(
            output_mod.incomplete_warning(payload),
            "> INCOMPLETE REVIEW: the ask step failed on 1 of 2 chunks, so "
            "no questions were written for it (max_minutes reached (30)). "
            "This is not a clean result.",
        )

    def test_warning_agrees_with_report_line(self):
        payload, chunks, _scope = self._questions_payload()
        self.assertEqual(
            output_mod.incomplete_warning(payload),
            output_mod.render_markdown(payload, chunks, _scope
                                       ).splitlines()[0],
        )

    def test_summary_tuple(self):
        payload, _chunks, _scope = self._questions_payload()
        self.assertEqual(
            output_mod.incomplete_summary(payload),
            (39, 510, "questions",
             "max_calls_per_review reached (400)", 0),
        )
        reviewed, _, _ = _payload(status="reviewed")
        self.assertIsNone(output_mod.incomplete_summary(reviewed))


class AskPrefixB15Test(unittest.TestCase):
    KEY_PHRASES = (
        "eligibility check",
        "only one branch",
        "reset the related selection",
        "different source or moment",
    )

    def test_prefix_holds_the_four_new_phrases(self):
        prefix = qmod.load_ask_prefix()
        for phrase in self.KEY_PHRASES:
            self.assertIn(phrase, prefix)
        positions = [prefix.index(phrase) for phrase in self.KEY_PHRASES]
        self.assertEqual(positions, sorted(positions))

    def test_lenses_hold_the_short_forms(self):
        lenses = hunt_mod.load_code_lenses()
        self.assertIn("contracts and siblings", lenses)
        for phrase in self.KEY_PHRASES:
            self.assertIn(phrase, lenses)

    def test_built_ask_task_contains_new_shapes(self):
        scope_files = [ChangedFile(path="a.py", added=2, deleted=0,
                                   status="M")]
        task = qmod.build_ask_task(["a.py"], "diff text", scope_files,
                                   per_chunk=6)
        for phrase in self.KEY_PHRASES:
            self.assertIn(phrase, task)


class ReviewInfoB15Test(unittest.TestCase):
    def _incomplete_repo(self):
        from radarhound.cli import main as cli_main
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine

        repo = _make_repo()
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertEqual(cli_main(["init"]), 0)
        _write_config(
            repo,
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n',
        )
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
        self.addCleanup(engines_mod.unregister, "fake")
        return repo

    def test_info_exposes_unanswered_asked_unit_reason(self):
        from radarhound.review import run_review

        self._incomplete_repo()
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                info = run_review()
        self.assertEqual(info["status"], "incomplete")
        self.assertGreater(info["unanswered"], 0)
        self.assertEqual(info["asked"], len(info["chunks"]))
        self.assertEqual(info["unit"], "hunt chunks")
        self.assertEqual(info["incomplete_reason"],
                         "engine failures; unreadable answers: %d"
                         % info["unanswered"])

    def test_the_report_names_the_kinds_of_the_failures(self):
        from radarhound import engines as engines_mod
        from radarhound.cli import main as cli_main
        from radarhound.engines.fake import FakeEngine
        from radarhound.output import incomplete_warning

        repo = self._incomplete_repo()
        engines_mod.register("fake", FakeEngine(responses={"*": ""}))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(cli_main(["review"]), 1)
        [report] = (Path(repo) / ".radarhound" / "reviews").glob("*.md")
        warning = report.read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(
            warning, r"not answered \(engine failures; failed calls: \d+ x "
            r"empty answer\)\. This is not a clean result\. Each failed call "
            r"is in \.radarhound/calls\.jsonl")
        # The terminal says the same as the report.
        self.assertIn(warning, err.getvalue().splitlines())
        payload = {"status": "incomplete", "hunt_failures": [1],
                   "chunks": [1], "failure_kinds": {"exit 2": 1,
                                                    "timed out": 3}}
        self.assertIn("(engine failures; failed calls: 3 x timed out, "
                      "1 x exit 2)", incomplete_warning(payload))
        for kinds in (None, {}, ["x"], {"exit 2": "many"}):
            self.assertIn("(engine failures). This is not a clean result.",
                          incomplete_warning(dict(payload,
                                                  failure_kinds=kinds)))
        self.assertIn("(calls)", incomplete_warning(
            dict(payload, budget_hit="calls")))
        # A call that was repeated is not the cause of an unreadable answer.
        rows = [{"reason": "unparsed"}, {"reason": "rc"}, 1]
        payload.update(hunt_failures=rows, probe_failures=rows,
                       failure_kinds={"timed out": 1})
        self.assertIn("(engine failures; unreadable answers: 2; failed "
                      "calls: 1 x timed out)", incomplete_warning(payload))

    def test_cli_warns_on_stderr_and_stays_exit_1(self):
        from radarhound.cli import main as cli_main

        self._incomplete_repo()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out):
            with redirect_stderr(err):
                code = cli_main(["review"])
        self.assertEqual(code, 1)
        warning = None
        for line in err.getvalue().splitlines():
            if line.startswith("> INCOMPLETE REVIEW:"):
                warning = line
        self.assertIsNotNone(warning)
        self.assertIn("hunt chunks not answered", warning)
        self.assertIn("This is not a clean result.", warning)

    def test_readme_lists_exit_codes(self):
        readme = Path(__file__).resolve().parent.parent / "README.md"
        self.assertTrue(readme.is_file())
        text = readme.read_text(encoding="utf-8")
        self.assertIn(
            "Exit codes: 0 reviewed, 1 incomplete or failed calls, "
            "2 refused (a scope of more than `max_scope_files` files, unless `--force`) "
            "or git error",
            text,
        )


class CallTimeoutTest(unittest.TestCase):
    def test_caps_a_call_near_the_end_of_the_budget(self):
        budget = budget_mod.Budget(
            40, 30, started=time.monotonic() - 29 * 60,
            overrun_grace_minutes=5.0)
        value = budget.call_timeout_s(1500)
        self.assertGreaterEqual(value, 330)
        self.assertLessEqual(value, 361)

    def test_fresh_budget_keeps_the_default(self):
        budget = budget_mod.Budget(
            40, 30, started=time.monotonic())
        self.assertEqual(budget.call_timeout_s(1500), 1500)

    def test_past_the_limit_gets_only_the_grace(self):
        budget = budget_mod.Budget(
            40, 30, started=time.monotonic() - 40 * 60)
        value = budget.call_timeout_s(1500)
        self.assertGreaterEqual(value, 299)
        self.assertLessEqual(value, 301)

    def test_grace_zero_turns_the_cap_off(self):
        budget = budget_mod.Budget(
            40, 30, started=time.monotonic() - 40 * 60,
            overrun_grace_minutes=0)
        self.assertEqual(budget.call_timeout_s(1500), 1500)

    def test_overrun_minutes(self):
        budget = budget_mod.Budget(
            40, 30, started=time.monotonic() - 37.8 * 60)
        value = budget.overrun_minutes()
        self.assertGreater(value, 7.7)
        self.assertLess(value, 7.9)
        fresh = budget_mod.Budget(40, 30, started=time.monotonic())
        self.assertEqual(fresh.overrun_minutes(), 0.0)


class EngineCallTimeoutTest(unittest.TestCase):
    def _engine(self):
        from radarhound.engines.template import TemplateEngine

        return TemplateEngine(
            "x", {"command": ["python"], "args": []}, timeout_s=1500)

    def test_call_timeout_is_capped_by_the_review_budget(self):
        from unittest import mock

        import radarhound.sleepwatch as sleepwatch_mod

        engine = self._engine()
        watch = sleepwatch_mod.SleepWatch()
        watch.budget = budget_mod.Budget(
            40, 30, started=time.monotonic() - 29 * 60)
        with mock.patch(
                "radarhound.sleepwatch.current",
                return_value=watch):
            self.assertLessEqual(engine._call_timeout(), 361)

    def test_call_timeout_without_a_watch_is_the_engine_timeout(self):
        from unittest import mock

        engine = self._engine()
        with mock.patch(
                "radarhound.sleepwatch.current",
                return_value=None):
            self.assertEqual(engine._call_timeout(), 1500)


class AttachBudgetTest(unittest.TestCase):
    def test_attach_sets_the_budget_on_the_running_watch(self):
        from unittest import mock

        watch = sleepwatch.SleepWatch()
        b = budget_mod.Budget(40, 30, started=time.monotonic())
        with mock.patch(
                "radarhound.sleepwatch.current",
                return_value=watch):
            self.assertTrue(sleepwatch.attach_budget(b))
        self.assertIs(watch.budget, b)

    def test_attach_without_a_watch_does_nothing(self):
        from unittest import mock

        b = budget_mod.Budget(40, 30, started=time.monotonic())
        with mock.patch(
                "radarhound.sleepwatch.current",
                return_value=None):
            self.assertFalse(sleepwatch.attach_budget(b))


class ResumedOverrunMergeTest(unittest.TestCase):
    def test_resumed_overrun_replaces_the_source_value(self):
        import pathlib

        path = pathlib.Path(__file__).resolve().parent.parent \
            / "radarhound" / "review.py"
        text = path.read_text(encoding="utf-8")
        start = text.index("resumed_partial = {")
        marker = '"budget_hit": budget.hit or budget.check(),'
        found = text.index(marker, start)
        line_end = text.index("\n", found)
        next_end = text.index("\n", line_end + 1)
        cut = text[start:next_end]
        self.assertIn('"budget_overrun_minutes"', cut)

    def test_a_zero_resumed_overrun_replaces_a_source_overrun(self):
        source = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "budget_overrun_minutes": 7.8,
        }
        resumed = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "budget_overrun_minutes": 0.0,
        }
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("budget_overrun_minutes"), 0.0)


class BudgetEdges288Test(unittest.TestCase):
    def test_nan_inputs_change_nothing(self):
        for args in ((float("nan"), 5, 240), (2.0, float("nan"), 240),
                     (2.0, 5, float("nan")), (float("inf"), 5, 240)):
            budget = budget_mod.Budget(40, 30)
            self.assertEqual(
                budget.scale_minutes_for_questions(*args), 30)
            self.assertEqual(budget.max_minutes, 30)
        self.assertEqual(
            budget_mod.Budget(40, 30).scale_minutes_for_questions(
                2.0, 5, float("inf")), 40.0)

    def test_bad_grace_warns_once_and_uses_five(self):
        budget_mod._GRACE_WARNED.clear()
        err = io.StringIO()
        with redirect_stderr(err):
            first = budget_mod.Budget(
                40, 30, overrun_grace_minutes=-1.0)
            second = budget_mod.Budget(
                40, 30, overrun_grace_minutes=-1.0)
        self.assertEqual(first.overrun_grace_minutes, 5.0)
        self.assertEqual(second.overrun_grace_minutes, 5.0)
        self.assertIn(
            "radarhound: warning: overrun_grace_minutes "
            "must be a number of 0 or more, got -1.0; "
            "using 5.0", err.getvalue())
        self.assertEqual(
            err.getvalue().count("overrun_grace_minutes must be"), 1)

    def test_valid_grace_prints_nothing(self):
        budget_mod._GRACE_WARNED.clear()
        err = io.StringIO()
        with redirect_stderr(err):
            first = budget_mod.Budget(
                40, 30, overrun_grace_minutes=0)
            budget_mod.Budget(40, 30)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(first.overrun_grace_minutes, 0.0)

    def test_merge_keeps_the_larger_minute_budget(self):
        source = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 74.5,
        }
        resumed = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 44.5,
        }
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("minute_budget"), 74.5)
        source["minute_budget"] = 30
        resumed["minute_budget"] = 60.0
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("minute_budget"), 60.0)

    def test_resumed_partial_writes_the_scaled_minutes(self):
        path = Path(__file__).resolve().parent.parent \
            / "radarhound" / "review.py"
        text = path.read_text(encoding="utf-8")
        start = text.index("resumed_partial = {")
        cut = text[start:text.index(
            '"budget_hit": budget.hit or budget.check(),', start)]
        self.assertIn('"minute_budget": budget.max_minutes,', cut)
        self.assertNotIn('"minute_budget": minute_budget,', cut)

    def test_resumed_budget_uses_the_sleep_watch(self):
        path = Path(__file__).resolve().parent.parent \
            / "radarhound" / "review.py"
        text = path.read_text(encoding="utf-8")
        start = text.index("def _run_resumed_review(")
        cut = text[start:text.index("def _remember_head(", start)]
        self.assertNotIn(
            "slept=None, clock=None, last_wake=None,", cut)
        self.assertIn(
            "_resume_watch = sleepwatch_mod.current()", cut)
        self.assertIn(
            'clock=getattr(_resume_watch, "clock", None),', cut)

    def test_scout_verify_skipped_counts_hidden_findings(self):
        payload, chunks, scope = \
            IncompleteWarningTest._questions_payload(self)
        payload["report_mode"] = "scout"
        payload["findings"] = [
            {"unsure_why": "verify skipped: max_minutes reached (30)"}]
        payload["mode_hidden"] = [
            {"unsure_why": "verify skipped: max_minutes reached (30)"},
            {"unsure_why": "low confidence"}]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Verify skipped: 2 of 3 findings were not checked "
            "(max_minutes reached (30))", text)

    def test_hound_verify_skipped_ignores_hidden_findings(self):
        payload, chunks, scope = \
            IncompleteWarningTest._questions_payload(self)
        payload["report_mode"] = "hound"
        payload["findings"] = [
            {"unsure_why": "verify skipped: max_minutes reached (30)"}]
        payload["mode_hidden"] = [
            {"unsure_why": "verify skipped: max_minutes reached (30)"},
            {"unsure_why": "low confidence"}]
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn(
            "Verify skipped: 1 of 1 findings were not checked "
            "(max_minutes reached (30))", text)

    def test_merge_keeps_the_resumed_budget_when_it_hit(self):
        source = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 74.5,
        }
        resumed = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 44.5,
        }
        resumed["budget_hit"] = "max_minutes reached (44.5)"
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("minute_budget"), 44.5)
        self.assertEqual(
            merged.get("budget_hit"), "max_minutes reached (44.5)")

    def test_merge_ignores_an_infinite_source_budget(self):
        source = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 74.5,
        }
        resumed = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [],
            "grouping": {},
            "findings": [],
            "questions": [],
            "probe_failures": [],
            "probe_skipped": [],
            "engines": {},
            "minute_budget": 44.5,
        }
        source["minute_budget"] = float("inf")
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("minute_budget"), 44.5)
        source["minute_budget"] = float("nan")
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        self.assertEqual(merged.get("minute_budget"), 44.5)

    def test_changelog_names_the_288_fixes(self):
        path = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn(
            "Time budget edge cases (#288): a NaN minutes_per_question "
            "or ceiling no longer makes the budget NaN",
            " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
