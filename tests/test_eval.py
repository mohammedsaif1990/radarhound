"""Eval: title regex, leakage, denominator, matcher, side effects (B3)."""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import eval as eval_mod
from radarhound import gitutil
from radarhound import lessons as lessons_mod
from radarhound import snapshot as snapshot_mod
from radarhound.cli import main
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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-eval-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "head change")
    head = _git(repo, "rev-parse", "HEAD").strip()
    return repo, base, head


def _setup_reviewable(repo):
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    (repo / ".radarhound" / "config.toml").write_text(
        'hunt_engines = ["fake"]\nverify_engine = "fake"\n',
        encoding="utf-8")
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [],
            "seconds": 0.1, "help_excerpt": "",
            "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}}),
        encoding="utf-8")


def _hunt_verify_engine(hunt_text, matcher_text=None):
    verify_answer = json.dumps({
        "index": 0, "verdict": "CONFIRMED",
        "why": "yes", "evidence": ["app.py:1"]})

    def respond(task, workdir, tools, model, effort):
        if "Match each key finding" in task:
            return matcher_text or ""
        if task.startswith("## Findings under review"):
            # Confirm every finding index present in the task.
            lines = []
            for match in re.finditer(r'"index":\s*(\d+)', task):
                lines.append(json.dumps({
                    "index": int(match.group(1)), "verdict": "CONFIRMED",
                    "why": "yes", "evidence": ["app.py:1"]}))
            return "\n".join(lines) if lines else verify_answer
        return hunt_text

    return FakeEngine(responses=respond)


def _hunt_one():
    return "\n".join([
        json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": "app.py", "line_start": 1, "line_end": 1,
            "title": "Wrong print", "body": "Prints the wrong number.",
            "trigger": "Run it.", "evidence": ["app.py:1"],
        }),
        '{"done": true, "files_read": 1}',
    ])


def _key_entry(base, head, findings):
    return {"base": base, "head": head, "from_mr_base": base,
            "review_note": "note", "findings": findings}


def _key_finding(sev, title, body, replies=None, line=1):
    return {"sev": sev, "file": "app.py", "line": line,
            "body": body, "replies": list(replies or [])}


class EvalUnitTest(unittest.TestCase):
    def test_title_regex_skips_category_line(self):
        body = ("**Functional Correctness** | **Major** | x\n\n"
                "**Real title for this finding here**\n\nDetail.")
        self.assertEqual(
            eval_mod.key_title(body), "Real title for this finding here")

    def test_title_fallback_first_120_chars(self):
        body = "plain body without bold"
        self.assertEqual(eval_mod.key_title(body), body[:120])

    def test_denominator_two_majors_one_declined_one_minor(self):
        decline = eval_mod._decline_re()
        findings = [
            _key_finding("Major", "A", "**A title here**\n\nDetail.",
                         replies=[]),
            _key_finding("Major", "B", "**B title here**\n\nDetail.",
                         replies=["Declined. by design"]),
            _key_finding("Minor", "C", "**C title here**\n\nDetail.",
                         replies=[]),
        ]
        denom = eval_mod.denominator_findings(findings, decline)
        self.assertEqual(len(denom), 1)

    def test_matcher_lines_scored(self):
        mapping = eval_mod.parse_eval_matches(
            "\n".join([
                json.dumps({"key": 0, "rh": 0, "match": "same"}),
                json.dumps({"key": 1, "rh": 1, "match": "half"}),
                json.dumps({"key": 2, "rh": None, "match": "miss"}),
                "not json",
            ]), 4, 2)
        # key 3 missing -> miss; invalid line -> ignored (miss by default).
        self.assertEqual(mapping[0], (0, "same"))
        self.assertEqual(mapping[1], (1, "half"))
        self.assertEqual(mapping[2], (None, "miss"))
        self.assertEqual(mapping[3], (None, "miss"))

    def test_an_answer_without_a_match_line_is_no_match_at_all(self):
        for text in ("", "I cannot do that.", '{"key": 7, "rh": 0}'):
            self.assertEqual(eval_mod.parse_eval_matches(text, 2, 1), {})


class EvalRunTest(unittest.TestCase):
    def setUp(self):
        self.repo, self.base, self.head = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        _setup_reviewable(self.repo)

    def _write_key(self, findings, mr="316"):
        key = {mr: _key_entry(self.base, self.head, findings)}
        path = self.repo / "key.json"
        path.write_text(json.dumps(key), encoding="utf-8")
        return path

    def test_leakage_gate_exits_3_and_no_memory_passes(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        lessons_mod.add_lesson(
            self.repo, "check", [], "Leaky rule.", source="app!400#1")
        key_path = self._write_key([], mr="316")
        with self.assertRaises(SystemExit) as raised:
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, mrs="316",
                no_memory=False, repeat=1, engines={})
        self.assertEqual(raised.exception.code, 3)
        # --no-memory runs with an empty lesson set.
        engine = _hunt_verify_engine(_hunt_one(), json.dumps(
            {"key": 0, "rh": None, "match": "miss"}))
        run_id, recalls = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="316",
            no_memory=True, repeat=1,
            engines={"fake": engine})
        self.assertEqual(len(recalls), 1)

    def test_unverifiable_exits_3_passes_with_flag(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        lessons_mod.add_lesson(
            self.repo, "check", [], "Manual rule.", source="manual")
        key_path = self._write_key([], mr="316")
        with self.assertRaises(SystemExit) as raised:
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, mrs="316",
                no_memory=False, repeat=1, engines={})
        self.assertEqual(raised.exception.code, 3)
        engine = _hunt_verify_engine(_hunt_one())
        run_id, _recalls = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="316",
            no_memory=False, repeat=1, allow_unverifiable=True,
            engines={"fake": engine})
        self.assertTrue(run_id)

    def test_missing_sha_exits_2(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        key = {"316": _key_entry("0" * 40, self.head, [])}
        path = self.repo / "key-missing.json"
        path.write_text(json.dumps(key), encoding="utf-8")
        with self.assertRaises(SystemExit) as raised:
            eval_mod.run_eval(
                self.repo, str(path), cfg, mrs="316",
                no_memory=True, repeat=1,
                engines={"fake": FakeEngine(responses="")})
        self.assertEqual(raised.exception.code, 2)

    def test_eval_leaves_state_findings_lessons_untouched(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        findings = [
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.",
                         replies=[]),
        ]
        key_path = self._write_key(findings, mr="316")
        matcher = json.dumps({"key": 0, "rh": 0, "match": "same"})
        engine = _hunt_verify_engine(_hunt_one(), matcher)
        state_before = (self.repo / ".radarhound" / "state.json"
                        ).read_bytes()
        findings_before = (self.repo / ".radarhound" / "findings.jsonl"
                           ).read_bytes()
        lessons_mod.add_lesson(
            self.repo, "check", [], "Eval memory rule.",
            source="app!100#0", memory_dir=".radarhound/memory-eval")
        eval_lessons_before = (
            self.repo / ".radarhound" / "memory-eval" / "lessons.jsonl"
        ).read_bytes()
        md_files = [self.repo / ".radarhound" / name / "lessons.md"
                    for name in ("memory", "memory-eval")]
        md_before = [md.read_bytes() if md.exists() else None
                     for md in md_files]
        eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="316",
            no_memory=True, repeat=1,
            engines={"fake": engine})
        self.assertEqual(
            [md.read_bytes() if md.exists() else None for md in md_files],
            md_before)
        self.assertEqual(
            (self.repo / ".radarhound" / "state.json").read_bytes(),
            state_before)
        self.assertEqual(
            (self.repo / ".radarhound" / "findings.jsonl").read_bytes(),
            findings_before)
        self.assertTrue(
            (self.repo / ".radarhound" / "memory-eval" / "lessons.jsonl"
             ).read_bytes() == eval_lessons_before)

    def test_a_write_made_while_the_eval_runs_stays(self):
        # #452: an eval must not put the stores back to how it found them.
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        key_path = self._write_key([_key_finding("Major", "A", "Wrong.")])
        engine = _hunt_verify_engine(_hunt_one(), json.dumps(
            {"key": 0, "rh": 0, "match": "same"}))
        store = self.repo / ".radarhound" / "findings.jsonl"
        line = b'{"fp": "meanwhile", "status": "declined"}\n'
        real = eval_mod.build_eval_matcher_task

        def meanwhile(*args):
            with open(store, "ab") as handle:
                handle.write(line)
            lessons_mod.add_lesson(
                self.repo, "check", [], "Added meanwhile.", source="manual")
            return real(*args)

        with mock.patch.object(
                eval_mod, "build_eval_matcher_task", meanwhile), \
                redirect_stdout(io.StringIO()):
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, mrs="316",
                no_memory=True, repeat=1, engines={"fake": engine})
        self.assertTrue(store.read_bytes().endswith(line))
        self.assertEqual(
            [item["text"] for item in lessons_mod.load_lessons(self.repo)],
            ["Added meanwhile."])

    def test_repeat_2_writes_two_lines_and_prints_mean_spread(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        findings = [
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.",
                         replies=[]),
        ]
        key_path = self._write_key(findings, mr="316")
        matcher = json.dumps({"key": 0, "rh": 0, "match": "same"})
        engine = _hunt_verify_engine(_hunt_one(), matcher)
        out = io.StringIO()
        with redirect_stdout(out):
            run_id, recalls = eval_mod.run_eval(
                self.repo, str(key_path), cfg, mrs="316",
                no_memory=True, repeat=2, seed=1,
                engines={"fake": engine})
        self.assertEqual(len(recalls), 2)
        lines = (self.repo / ".radarhound" / "eval.jsonl"
                 ).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        text = out.getvalue()
        self.assertIn("mean", text)
        self.assertIn("spread", text)
        self.assertIn("MR 316", text)
        # No engine was chosen for this run.
        self.assertNotIn("--engine", text)
        self.assertEqual([json.loads(line)["engines"] for line in lines],
                         [{}, {}])
        eval_dir = self.repo / ".radarhound" / "eval" / run_id
        self.assertTrue((eval_dir / "316-r1.json").is_file())
        self.assertTrue((eval_dir / "316-r2.json").is_file())
        self.assertTrue((eval_dir / "extras.md").is_file())

    def _canary(self, *names):
        path = self.repo / ".radarhound" / "canary.json"
        entry = json.loads(path.read_text(encoding="utf-8"))["fake"]
        path.write_text(json.dumps({name: entry for name in names}),
                        encoding="utf-8")

    def test_another_verify_engine_is_scored_by_the_same_matcher(self):
        self._canary("fake", "other")
        key_path = self._write_key([_key_finding("Major", "A", "Wrong.")])
        matcher = json.dumps({"key": 0, "rh": 0, "match": "same"})
        engines = {name: _hunt_verify_engine(_hunt_one(), matcher)
                   for name in ("fake", "other")}
        out = io.StringIO()
        with redirect_stdout(out):
            _run_id, recalls = eval_mod.run_eval(
                self.repo, str(key_path), no_memory=True, repeat=1,
                engines=engines, hunt_mode="sweep",
                engine_choice={"verify": "other"})
        self.assertEqual(recalls, [1.0])
        self.assertIn("chosen on the command line for this run: verify=other",
                      out.getvalue())
        asked = [call["task"] for call in engines["other"].calls]
        self.assertEqual(len(asked), 1)
        self.assertTrue(asked[0].startswith("## Findings under review"))
        self.assertTrue(any("Match each key finding" in call["task"]
                            for call in engines["fake"].calls))
        line = (self.repo / ".radarhound" / "eval.jsonl").read_text(
            encoding="utf-8")
        self.assertEqual(json.loads(line)["engines"], {"verify": "other"})

    def test_the_result_says_once_that_an_engine_was_replaced(self):
        from radarhound import review as review_mod
        from radarhound.config import load as load_config

        run_review = review_mod.run_eval_review

        def replaced_only_in_316(*args, **kwargs):
            result = run_review(*args, **kwargs)
            if kwargs["review_id"].startswith("317"):
                del result["payload"]["engine_notes"]
            return result

        self._canary("fake")
        cfg = load_config(self.repo)
        cfg.ask_engine = "other"
        entry = _key_entry(self.base, self.head, [])
        key_path = self.repo / "key.json"
        key_path.write_text(json.dumps({"316": entry, "317": entry}),
                            encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), \
                mock.patch.object(review_mod, "run_eval_review",
                                  replaced_only_in_316):
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, no_memory=True, repeat=2,
                engines={name: FakeEngine(responses="[]")
                         for name in ("fake", "other")},
                hunt_mode="questions")
        said = [line for line in out.getvalue().splitlines()
                if "ask_engine 'other' not usable" in line]
        self.assertEqual(len(said), 1, out.getvalue())
        self.assertTrue(said[0].startswith("engine note (2 of 4 reviews): "))
        lines = (self.repo / ".radarhound" / "eval.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            per_mr = json.loads(line)["per_mr"]
            self.assertIn("ask_engine 'other' not usable",
                          per_mr["316"]["engine_notes"][0])
            self.assertEqual(per_mr["317"]["engine_notes"], [])

    def test_source_that_was_not_read_is_no_engine_note(self):
        from radarhound.config import load as load_config

        self._canary("fake")
        engine = _hunt_verify_engine(_hunt_one())
        answer = engine.responses
        engine.responses = lambda *args: answer(*args).replace(
            '"why": "yes"', '"why": "yes", "unread": ["/opt/lib/db.py"]')
        key_path = self._write_key([], mr="316")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_id, _recalls = eval_mod.run_eval(
                self.repo, str(key_path), load_config(self.repo),
                no_memory=True, repeat=1, engines={"fake": engine},
                hunt_mode="sweep")
        folder = self.repo / ".radarhound" / "eval" / run_id
        self.assertIn("could not read source it wanted",
                      (folder / "316-r1.md").read_text(encoding="utf-8"))
        self.assertNotIn("engine note", out.getvalue())
        line = (self.repo / ".radarhound" / "eval.jsonl").read_text(
            encoding="utf-8")
        self.assertEqual(
            json.loads(line)["per_mr"]["316"]["engine_notes"], [])

    def test_an_engine_without_a_canary_ends_the_eval_at_once(self):
        key_path = self._write_key([_key_finding("Major", "A", "Wrong.")])
        for choice, code in (("verify=codex", 3), ("codex", 2)):
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(main(["eval", str(key_path), "--no-memory",
                                       "--engine", choice]), code)
            self.assertIn("radarhound: --engine: ", err.getvalue())
        self.assertFalse((self.repo / ".radarhound" / "eval").exists())

    def _failing_eval(self, fails, streak, repeat=2, parallel_mrs=1):
        """Run the eval over three MRs; ``fails(kind, count)`` says if the
        count-th call of its kind ("match" or "review") fails; a text is
        what that call answers instead."""
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        cfg.engine_fail_streak = streak
        entry = _key_entry(self.base, self.head, [
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.")])
        key_path = self.repo / "key.json"
        key_path.write_text(json.dumps(
            {"316": entry, "317": entry, "318": entry}), encoding="utf-8")
        good = _hunt_verify_engine(
            _hunt_one(), json.dumps({"key": 0, "rh": 0, "match": "same"}))
        counts = {"match": 0, "review": 0}

        class Engine(FakeEngine):
            def run(self, task, *args, **kwargs):
                kind = ("match" if "Match each key finding" in task
                        else "review")
                counts[kind] += 1
                failed = fails(kind, counts[kind])
                result = super().run(task, *args, **kwargs)
                if isinstance(failed, str):
                    result.text = failed
                elif failed:
                    result.text, result.rc = "", 1
                return result

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                eval_mod.run_eval(
                    self.repo, str(key_path), cfg, no_memory=True,
                    repeat=repeat, engines={"fake": Engine(good.responses)},
                    parallel_mrs=parallel_mrs, hunt_mode="sweep")
        self.assertEqual(caught.exception.code, 1)
        eval_file = self.repo / ".radarhound" / "eval.jsonl"
        lines = (eval_file.read_text(encoding="utf-8").splitlines()
                 if eval_file.exists() else [])
        return counts, lines, out.getvalue(), err.getvalue()

    def test_a_failing_review_engine_stops_the_eval(self):
        counts, lines, out, err = self._failing_eval(
            lambda kind, count: kind == "review", streak=1)
        self.assertEqual(counts["match"], 0)
        self.assertEqual(lines, [])
        self.assertNotIn("mean recall", out)
        self.assertIn("eval stopped (MR 316: engine failing: ", err)
        self.assertIn("; 0 of 2 repeats finished", err)

    def test_a_git_error_stops_the_eval(self):
        real = snapshot_mod.Snapshot.__enter__
        seen = []

        def full_disk(snapshot):
            seen.append(snapshot)
            if len(seen) == 5:
                raise gitutil.GitError("cannot add the worktree")
            return real(snapshot)

        with mock.patch.object(snapshot_mod.Snapshot, "__enter__", full_disk):
            _counts, lines, _out, err = self._failing_eval(
                lambda kind, count: False, streak=1)
        self.assertEqual(len(lines), 1)
        self.assertIn("eval stopped (MR 317: git error: cannot add the "
                      "worktree); 1 of 2 repeats finished", err)

    def test_a_failing_matcher_stops_the_eval(self):
        counts, lines, _out, err = self._failing_eval(
            lambda kind, count: kind == "match", streak=2)
        self.assertEqual(counts["match"], 2)
        self.assertEqual(lines, [])
        self.assertIn("eval stopped (MR 316, matcher: engine failing: "
                      "2 calls in a row failed; last: exit 1)", err)

    def test_a_failed_matcher_call_is_made_again(self):
        counts, lines, _out, err = self._failing_eval(
            lambda kind, count: kind == "match" and (
                count in (1, 2) or count > 5), streak=9)
        self.assertEqual(counts["match"], 8)
        line, = [json.loads(line) for line in lines]
        self.assertEqual(line["recall"], 1.0)
        self.assertIn("eval stopped (MR 316, matcher: 3 calls failed; "
                      "last: exit 1); 1 of 2 repeats finished", err)

    def test_an_answer_without_a_match_line_is_never_scored(self):
        counts, lines, _out, err = self._failing_eval(
            lambda kind, count: kind == "match" and "I cannot do that.",
            streak=9)
        self.assertEqual(counts["match"], 3)
        self.assertEqual(lines, [])
        self.assertIn("matcher: 3 calls failed; last: no line with a match)",
                      err)
        log = (self.repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8")
        self.assertEqual(
            [entry.get("parsed") for entry in map(json.loads, log.splitlines())
             if entry["pass"] == "match"], [False] * 3)

    def test_unreadable_answers_count_as_failed_calls_in_a_row(self):
        counts, _lines, _out, err = self._failing_eval(
            lambda kind, count: kind == "match" and "I cannot do that.",
            streak=2)
        self.assertEqual(counts["match"], 2)
        self.assertIn("2 calls in a row failed; last: no line with a match",
                      err)

    def test_a_review_without_findings_is_scored_without_a_matcher(self):
        from radarhound.config import load as load_config

        key_path = self._write_key([
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.")],
            mr="316")
        engine = _hunt_verify_engine(
            '{"done": true, "files_read": 1}', "There is nothing to match.")
        _run_id, recalls = eval_mod.run_eval(
            self.repo, str(key_path), load_config(self.repo), no_memory=True,
            repeat=1, engines={"fake": engine})
        self.assertEqual(list(recalls), [0.0])
        self.assertFalse([call for call in engine.calls
                          if "Match each key finding" in call["task"]])

    def test_an_eval_that_stops_keeps_the_finished_repeats(self):
        counts, lines, out, err = self._failing_eval(
            lambda kind, count: kind == "match" and count > 4, streak=1)
        self.assertEqual(counts["match"], 5)
        self.assertEqual(len(lines), 1)
        self.assertIn("MR 318: real 1 ", out)
        self.assertIn(" over 1 repeats", out)
        self.assertIn("eval stopped (MR 317, matcher: ", err)
        self.assertIn("; 1 of 2 repeats finished", err)

    def test_a_failing_matcher_stops_mrs_that_run_side_by_side(self):
        counts, lines, _out, err = self._failing_eval(
            lambda kind, count: kind == "match", streak=1, parallel_mrs=2)
        self.assertLessEqual(counts["match"], 2)
        self.assertEqual(lines, [])
        self.assertIn("; 0 of 2 repeats finished", err)

    def test_a_wait_before_the_matcher_call_is_not_its_time(self):
        import time
        from unittest import mock

        from radarhound import budget as budget_mod
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        key_path = self._write_key([
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.")],
            mr="316")
        good = _hunt_verify_engine(
            _hunt_one(), json.dumps({"key": 0, "rh": 0, "match": "same"}))
        ended = []

        class Engine(FakeEngine):
            def run(self, task, *args, **kwargs):
                result = super().run(task, *args, **kwargs)
                if "Match each key finding" in task:
                    time.sleep(0.3)  # the engine's start gap
                    result.seconds = 0.015
                    ended.append(time.perf_counter())
                return result

        noted = []
        real = budget_mod.Budget.note_outcome

        def note(self, rc, answer_chars, error=None, seconds=None,
                 started=None):
            noted.append((seconds, started))
            return real(self, rc, answer_chars, error=error,
                        seconds=seconds, started=started)

        with mock.patch.object(budget_mod.Budget, "note_outcome", note):
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, no_memory=True, repeat=1,
                engines={"fake": Engine(good.responses)}, hunt_mode="sweep")
        (seconds, started), = [item for item in noted if item[0] == 0.015]
        self.assertGreaterEqual(started + seconds, ended[0] - 0.001)

    def _noted_matcher_call(self, matcher_run):
        import time
        from unittest import mock

        from radarhound import budget as budget_mod
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        key_path = self._write_key([
            _key_finding("Major", "A", "**Kept major title**\n\nDetail.")],
            mr="316")
        good = _hunt_verify_engine(
            _hunt_one(), json.dumps({"key": 0, "rh": 0, "match": "same"}))
        ended = []

        class Engine(FakeEngine):
            def run(self, task, *args, **kwargs):
                if "Match each key finding" in task and not ended:
                    time.sleep(0.3)  # the engine's start gap
                    ended.append(time.perf_counter())
                    return matcher_run()
                return super().run(task, *args, **kwargs)

        noted = []
        real = budget_mod.Budget.note_outcome

        def note(self, rc, answer_chars, error=None, seconds=None,
                 started=None):
            noted.append((seconds, started))
            return real(self, rc, answer_chars, error=error,
                        seconds=seconds, started=started)

        with mock.patch.object(budget_mod.Budget, "note_outcome", note):
            eval_mod.run_eval(
                self.repo, str(key_path), cfg, no_memory=True, repeat=1,
                engines={"fake": Engine(good.responses)}, hunt_mode="sweep")
        # The last one is the second try, which got its answer.
        return noted[-2], ended[0]

    def test_a_raised_matcher_call_keeps_its_start(self):
        def raise_it():
            raise OSError("ECONNRESET")

        (_seconds, started), ended = self._noted_matcher_call(raise_it)
        self.assertLess(started, ended - 0.2)

    def test_matcher_seconds_that_are_not_a_number_keep_the_start(self):
        from radarhound.engines import EngineResult

        (_seconds, started), ended = self._noted_matcher_call(
            lambda: EngineResult(text="", seconds="n/a", rc=0))
        self.assertLess(started, ended - 0.2)

    def test_extras_sampled_to_at_most_10_and_stable(self):
        from radarhound.config import load as load_config

        cfg = load_config(self.repo)
        key_path = self._write_key([], mr="316")
        parts = []
        for idx in range(15):
            parts.append(json.dumps({
                "severity": "Minor", "category": "x",
                "file": "app.py", "line_start": 1, "line_end": 1,
                "title": "Extra %d" % idx, "body": "body %d" % idx,
                "trigger": "t", "evidence": ["app.py:1"],
            }))
        parts.append('{"done": true, "files_read": 1}')
        hunt_many = "\n".join(parts)
        engine = _hunt_verify_engine(hunt_many, "")
        run_id, _recalls = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="316",
            no_memory=True, repeat=1, seed=7,
            engines={"fake": engine})
        extras = (self.repo / ".radarhound" / "eval" / run_id
                  / "extras.md").read_text(encoding="utf-8")
        self.assertLessEqual(extras.count("## MR"), 10)
        # Nothing to match without key findings.
        self.assertFalse([call for call in engine.calls
                          if "Match each key finding" in call["task"]])
        # Stable with the seed: rerun in a fresh repo state for eval
        # output and compare the sampled titles.
        (self.repo / ".radarhound" / "eval.jsonl").unlink()
        shutil.rmtree(
            str(self.repo / ".radarhound" / "eval"), ignore_errors=True)
        engine2 = _hunt_verify_engine(hunt_many, "")
        run_id2, _recalls2 = eval_mod.run_eval(
            self.repo, str(key_path), cfg, mrs="316",
            no_memory=True, repeat=1, seed=7,
            engines={"fake": engine2})
        extras2 = (self.repo / ".radarhound" / "eval" / run_id2
                   / "extras.md").read_text(encoding="utf-8")
        titles = re.findall(r"Extra \d+", extras)
        titles2 = re.findall(r"Extra \d+", extras2)
        self.assertEqual(titles, titles2)


if __name__ == "__main__":
    unittest.main()
