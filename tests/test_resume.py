"""Round 244r member core: ``rh review --resume`` (Do 1-4, T1-T9).

Red on base: the ``radarhound.resume`` module does not exist (every
class below fails at import) and the CLI has no ``--resume`` flag
(``unknown argument --resume``). Only the standard library is used.
"""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import findings as findings_mod
from radarhound import resume as resume_mod


def _payload(rid, head="H" * 40, status="incomplete",
             hunt_mode="questions", scope_choice="auto",
             range_from="B" * 40, chunks=None, questions=None,
             **extra):
    payload = {
        "id": rid,
        "status": status,
        "hunt_mode": hunt_mode,
        "head_sha": head,
        "base_sha": "B" * 40,
        "range": "%s..%s" % (range_from, head),
        "range_from": range_from,
        "scope_choice": scope_choice,
        "chunks": chunks if chunks is not None else [],
        "questions": questions if questions is not None else [],
    }
    payload.update(extra)
    return payload


def _question(rank, probe_status, kept=True, chunk=1):
    return {
        "q": "claim %d" % rank,
        "file": "a.py",
        "line": rank,
        "risk": 3,
        "lens": "",
        "look_at": [],
        "rule": "",
        "chunk": chunk,
        "order": rank - 1,
        "kept": kept,
        "rank": rank,
        "dropped_reason": None,
        "probe_status": probe_status,
        "probe_findings": 0,
        "no_defect_why": None,
        "source": "ask",
        "guard": None,
    }


def _finding(fp, title="Defect %s" % "x"):
    return {
        "severity": "Major",
        "file": "a.py",
        "line_start": 1,
        "line_end": 2,
        "title": title,
        "body": "Body of %s." % title,
        "fp": fp,
    }


class SelectSourceTest(unittest.TestCase):
    """T1 (Do 2): newest matching incomplete source is selected."""

    HEAD = "H" * 40

    def test_newest_matching_incomplete_wins(self):
        old = _payload("20260101-000000-aaaaaaa", head=self.HEAD,
                       questions=[_question(1, "failed")])
        new = _payload("20260102-000000-aaaaaaa", head=self.HEAD,
                       questions=[_question(1, "skipped")])
        selected = resume_mod.select_source([old, new], self.HEAD, "auto")
        self.assertIsNotNone(selected)
        self.assertEqual(selected["id"], "20260102-000000-aaaaaaa")

    def test_reviewed_sweep_and_other_head_are_ignored(self):
        reviewed = _payload("20260103-000000-aaaaaaa", head=self.HEAD,
                            status="reviewed")
        sweep = _payload("20260104-000000-aaaaaaa", head=self.HEAD,
                         hunt_mode="sweep")
        other = _payload("20260105-000000-bbbbbbb", head="O" * 40)
        self.assertIsNone(
            resume_mod.select_source([reviewed, sweep, other],
                                     self.HEAD, "auto"))

    def test_scope_choice_must_match(self):
        mr_review = _payload("20260102-000000-aaaaaaa", head=self.HEAD,
                             scope_choice="mr")
        self.assertIsNone(
            resume_mod.select_source([mr_review], self.HEAD, "auto"))
        self.assertEqual(
            resume_mod.select_source(
                [mr_review], self.HEAD, "mr")["id"],
            "20260102-000000-aaaaaaa")


class RefusalTest(unittest.TestCase):
    """T2 (Do 2): refusals stop the resume and write nothing."""

    HEAD = "H" * 40

    def _source(self, **extra):
        return _payload("20260102-000000-aaaaaaa", head=self.HEAD,
                        chunks=[{"files": ["a.py"], "diff_lines": 3}],
                        **extra)

    def _assert_no_files_written(self, func, *args):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        before = set(os.listdir(tmp))
        func(*args)
        self.assertEqual(set(os.listdir(tmp)), before)

    def test_newer_reviewed_same_range_refuses(self):
        source = self._source()
        newer = _payload("20260103-000000-aaaaaaa", head=self.HEAD,
                         status="reviewed",
                         range_from=source["range_from"])
        reason = resume_mod.refusal_reason(source, [source, newer])
        self.assertTrue(reason is not None)
        self.assertTrue(bool(reason))

    def test_hunt_skipped_failures_and_verify_failures_refuse(self):
        for key, value in (("hunt_skipped", [1]),
                           ("hunt_failures", [{"chunk": 1}]),
                           ("verify_failures", [{"batch": 1, "rc": 1}])):
            with self.subTest(key=key):
                source = self._source(**{key: value})
                reason = resume_mod.refusal_reason(source, [source])
                self.assertTrue(reason is not None, key)

    def test_changed_chunk_file_sets_refuse(self):
        source = self._source()
        reason = resume_mod.refusal_reason(
            source, [source],
            current_chunk_files=[["a.py", "b.py"]])
        self.assertTrue(reason is not None)

    def test_clean_source_is_not_refused_and_writes_nothing(self):
        source = self._source(
            questions=[_question(1, "failed"), _question(2, "ok")])
        self._assert_no_files_written(
            resume_mod.refusal_reason, source, [source],
            [["a.py"]])
        self.assertIsNone(resume_mod.refusal_reason(
            source, [source], current_chunk_files=[["a.py"]]))


class UnansweredRanksTest(unittest.TestCase):
    """T3 (Do 2): only unanswered kept ranks are resumed."""

    def test_unanswered_ranks(self):
        questions = [
            _question(1, "ok"),
            _question(2, "skipped"),
            _question(3, "ok"),
            _question(4, "ok"),
            _question(5, None),
            _question(6, "failed", kept=False),
        ]
        self.assertEqual(resume_mod.unanswered_ranks(questions), [2, 5])

    def test_failed_and_unparsed_are_unanswered(self):
        questions = [_question(1, "failed"), _question(2, "unparsed"),
                     _question(3, "ok")]
        self.assertEqual(resume_mod.unanswered_ranks(questions), [1, 2])


class ProbeMappingTest(unittest.TestCase):
    """T4 (Do 3): sparse saved ranks map at the output edges."""

    def test_finding_carries_the_saved_rank(self):
        findings = resume_mod.with_rank_labels(
            [{"chunk": 2, "title": "t"}], rank=5, source_chunk=1)
        self.assertEqual(findings[0]["question"], 5)
        self.assertEqual(findings[0]["chunk"], 1)

    def test_position_to_rank_map(self):
        self.assertEqual(resume_mod.position_to_rank_map([2, 5]),
                         {1: 2, 2: 5})

    def test_raw_files_named_by_rank(self):
        self.assertEqual(resume_mod.raw_name_for_rank(5), "probe-5.txt")
        path = resume_mod.recheck_raw_path("/tmp/raw", 5)
        self.assertTrue(path.replace("\\", "/").endswith(
            "recheck/probe-5.txt"))

    def test_sparse_probe_run_maps_positions_to_ranks(self):
        from radarhound.chunking import Chunk

        raw_dir = Path(
            tempfile.mkdtemp(prefix="rh-test-resume-raw-")).resolve()
        self.addCleanup(shutil.rmtree, str(raw_dir), True)

        def fake_runner(chunks, diff_text_by_file, scope, engine,
                        engine_name, cfg, snapshot, budget, calls_file,
                        review_id, **kwargs):
            target = Path(kwargs.get("raw_dir"))
            target.mkdir(parents=True, exist_ok=True)
            (target / "probe-1.txt").write_text(
                "answer one", encoding="utf-8")
            (target / "probe-2.txt").write_text(
                "answer two", encoding="utf-8")
            recheck = target / "recheck"
            recheck.mkdir(parents=True, exist_ok=True)
            (recheck / "probe-1.txt").write_text(
                "recheck one", encoding="utf-8")
            (recheck / "probe-2.txt").write_text(
                "recheck two", encoding="utf-8")
            return ([{"chunk": 1, "title": "one"},
                     {"chunk": 2, "title": "two"}],
                    [{"engine": "fake"}])

        chunks = [Chunk(files=["a.py"], diff_lines=3),
                  Chunk(files=["b.py"], diff_lines=1)]
        findings, _records, _probe = resume_mod.run_probe_stage(
            [{"rank": 2}, {"rank": 5}], chunks, {}, None, None, "fake",
            None, None, None, None, "r9", raw_dir=str(raw_dir),
            rank_map={1: 2, 2: 5}, runner=fake_runner)
        # The sparse saved rank, not the probe position: the old code
        # put the position (2) here instead of the rank (5).
        self.assertEqual(
            sorted(item["question"] for item in findings), [2, 5])
        self.assertEqual(
            (raw_dir / "probe-2.txt").read_text(encoding="utf-8"),
            "answer one")
        self.assertEqual(
            (raw_dir / "probe-5.txt").read_text(encoding="utf-8"),
            "answer two")
        self.assertEqual(
            (raw_dir / "recheck" / "probe-2.txt").read_text(
                encoding="utf-8"),
            "recheck one")
        self.assertEqual(
            (raw_dir / "recheck" / "probe-5.txt").read_text(
                encoding="utf-8"),
            "recheck two")


class ExclusionTest(unittest.TestCase):
    """T5 (Do 4): settled fingerprints never reach verify again."""

    def test_matching_new_findings_are_dropped(self):
        saved = [_finding("saved-1")]
        refuted = [_finding("refuted-1")]
        suppressed = [_finding("suppressed-1")]
        tracked = [_finding("tracked-1")]
        still_open = [_finding("still-1")]
        mode_hidden = [_finding("hidden-1")]
        exclusion = resume_mod.computed_exclusion_set(
            saved, refuted, suppressed, tracked, still_open,
            mode_hidden)
        new = [_finding("saved-1"), _finding("refuted-1"),
               _finding("suppressed-1"), _finding("tracked-1"),
               _finding("still-1"), _finding("hidden-1"),
               _finding("fresh-1")]
        kept, dropped = resume_mod.filter_new_findings(new, exclusion)
        self.assertEqual([item["fp"] for item in kept], ["fresh-1"])
        self.assertEqual(len(dropped), 6)

    def test_saved_findings_need_no_verify_call(self):
        saved = [_finding("saved-1"), _finding("saved-2")]
        exclusion = resume_mod.computed_exclusion_set(
            saved, [], [], [], [], [])
        kept, _dropped = resume_mod.filter_new_findings(saved, exclusion)
        # Nothing saved reaches verify, so its verify call count is 0.
        self.assertEqual(kept, [])


class GroupingTest(unittest.TestCase):
    """T6 (Do 4): saved keys stripped, carried still_open deduped."""

    def test_group_keys_stripped_from_saved(self):
        saved = [dict(_finding("s1"), group="g", group_head=True)]
        stripped = resume_mod.strip_group_keys(saved)
        self.assertEqual(len(stripped), 1)
        self.assertNotIn("group", stripped[0])
        self.assertNotIn("group_head", stripped[0])

    def test_carried_and_still_open_hold_no_saved_fp_twice(self):
        saved = [_finding("s1")]
        ids = resume_mod.saved_fingerprints(saved, [], [], [], [], [])
        carried = resume_mod.filter_saved_duplicates(
            [_finding("s1"), _finding("c2")], ids)
        still_open = resume_mod.filter_saved_duplicates(
            [_finding("s1"), _finding("o3")], ids)
        self.assertEqual([item["fp"] for item in carried], ["c2"])
        self.assertEqual([item["fp"] for item in still_open], ["o3"])

    def test_new_findings_grouped_under_new_review_id(self):
        from radarhound import output as output_mod
        from radarhound.chunking import Chunk
        from radarhound.router import Decision
        from radarhound.scope import ChangedFile, Scope

        scope = Scope(
            base_sha="B" * 40, head_sha="H" * 40,
            range_from="B" * 40,
            files=[ChangedFile(path="a.py", added=1, deleted=0,
                               status="M")])
        chunks = [Chunk(files=["a.py"], diff_lines=1)]
        decision = Decision(review=True, depth=2, reason="r")
        # Wiring order (Do 4 step 6): group keys leave the saved
        # findings before the merge, so the merge never reintroduces
        # them; only new findings go to grouping under the new id.
        saved = resume_mod.strip_group_keys(
            [dict(_finding("s1"), group="old-group",
                  group_head=True)])
        new = [_finding("fresh-1")]
        self.assertEqual(
            {item["fp"] for item in saved} & {
                item["fp"] for item in new}, set())
        source = output_mod.build_payload(
            "src", scope, decision, chunks, saved, [], [], [], [],
            None, {"hunt": "e", "verify": "e"}, 1.0,
            status="incomplete", hunt_mode="questions", questions=[])
        resumed = {
            "calls": {"count": 0, "seconds": 0.0},
            "time_by_pass": [], "grouping": {},
            "findings": new,
            "questions": [], "probe_failures": [], "probe_skipped": [],
            "engines": {},
        }
        merged = resume_mod.merge_payload(
            source, resumed, "new-id", "0.0.0", [],
            resumed_ran_probe=True)
        kept_saved = [item for item in merged["findings"]
                      if item.get("fp") == "s1"]
        self.assertEqual(len(kept_saved), 1)
        self.assertNotIn("group", kept_saved[0])
        self.assertNotIn("group_head", kept_saved[0])
        fresh = [item for item in merged["findings"]
                 if item.get("fp") == "fresh-1"]
        self.assertEqual(len(fresh), 1)


class FlagsTest(unittest.TestCase):
    """T7 (Do 1): flag rejections, and --dry-run writes nothing."""

    def _main(self, argv):
        from radarhound import cli as cli_mod

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            cli_mod.main(argv)
        return err.getvalue()

    def test_parser_accepts_resume(self):
        from radarhound import cli as cli_mod

        args = cli_mod.build_parser().parse_args(["review", "--resume"])
        self.assertTrue(args.resume)

    def test_resume_rejects_conflicting_flags(self):
        bad = [
            ["review", "--resume", "--full"],
            ["review", "--resume", "--base", "main"],
            ["review", "--resume", "--head", "HEAD"],
            ["review", "--resume", "--branch", "feat"],
            ["review", "--resume", "--scope", "mr"],
            ["review", "--resume", "--hunt-mode", "sweep"],
            ["review", "--resume", "--again"],
        ]
        for argv in bad:
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                self._main(argv)

    def test_resume_rejects_differing_pre_existing(self):
        with self.assertRaises(SystemExit):
            resume_mod.validate_resume_args(
                {"resume": True, "pre_existing": "on"},
                source_pre_existing="off")
        self.assertIsNone(resume_mod.validate_resume_args(
            {"resume": True, "pre_existing": "on"},
            source_pre_existing="on"))
        self.assertIsNone(resume_mod.validate_resume_args(
            {"resume": True}))

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        return repo

    def test_dry_run_writes_no_file(self):
        from radarhound.review import run_review

        repo = self._make_repo()
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from=head_sha, chunks=[],
            questions=[_question(1, "failed")])
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        before = sorted(path.name for path in reviews_dir.iterdir())
        state_path = repo / ".radarhound" / "state.json"
        state_before = (state_path.read_text(encoding="utf-8")
                        if state_path.is_file() else None)

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(repo=repo, dry_run=True, resume=True,
                              engines={"fake": FakeEngine(
                                  responses=respond)})
        self.assertIsNone(info["json"])
        self.assertIsNone(info["md"])
        # A dry run writes nothing: no new review files, no state.
        self.assertEqual(
            sorted(path.name for path in reviews_dir.iterdir()), before)
        state_after = (state_path.read_text(encoding="utf-8")
                       if state_path.is_file() else None)
        self.assertEqual(state_after, state_before)


class MergeTest(unittest.TestCase):
    """T8 (Do 4): merged payload keeps one budget set and sums counts."""

    def _four_file_scope(self):
        from radarhound.scope import ChangedFile, Scope

        return Scope(
            base_sha="B" * 40, head_sha="H" * 40,
            range_from="B" * 40,
            files=[ChangedFile(path="f%d.py" % index, added=1,
                               deleted=0, status="M")
                   for index in range(4)])

    def _merged(self):
        from radarhound import output as output_mod
        from radarhound.chunking import Chunk
        from radarhound.router import Decision

        scope = self._four_file_scope()
        chunks = [Chunk(files=["f0.py", "f1.py"], diff_lines=2),
                  Chunk(files=["f2.py", "f3.py"], diff_lines=2)]
        decision = Decision(review=True, depth=2, reason="r")
        unread = dict(_finding("U1", title="Unread dep"),
                      source_unread=True, unread=["dep.py"])
        source = output_mod.build_payload(
            "20260102-000000-aaaaaaa", scope, decision, chunks,
            [unread, _finding("S1")], [_finding("R1")],
            [_finding("D1")], [_finding("O1")],
            [{"engine": "fake", "seconds": 1.5},
             {"engine": "fake", "seconds": 2.5}],
            None, {"hunt": "h", "verify": "v"}, 2.0,
            status="incomplete", hunt_mode="questions",
            questions=[_question(1, "ok"), _question(2, "failed")],
            time_by_pass=[{"pass": "probe", "calls": 2,
                           "seconds": 10.0, "minutes": 0.2}],
            grouping={"ran": True, "findings": 2, "groups": 1},
            call_budget=200, minute_budget=30,
            call_budget_base=80, calls_per_file=8,
            max_calls_ceiling=1500, minute_budget_base=30,
            minutes_per_file=0.5, max_minutes_ceiling=240,
            history_dropped=1)
        source["calls"]["seconds"] = None
        source["minutes"] = None
        source["engines"]["ask"] = "asker"
        source["classifier_status"] = ["fake", "pass"]
        source["structure_pins"] = 7
        source["mode_hidden"] = [_finding("M1")]
        resumed = {
            "calls": {"count": 3, "seconds": 5.0},
            "minutes": 1.5,
            "deduped": 1,
            "history_dropped": 0,
            "pre_existing_repeats": 0,
            "slept_seconds": 0,
            "tokens": None,
            "time_by_pass": [
                {"pass": "probe", "calls": 1, "seconds": 5.0,
                 "minutes": 0.1},
                {"pass": "verify", "calls": 1, "seconds": 1.0,
                 "minutes": 0.0}],
            "grouping": {"ran": False, "findings": 3, "groups": 2},
            "call_budget": 100,
            "minute_budget": 30,
            "call_budget_base": 40,
            "calls_per_file": 4,
            "max_calls_ceiling": 1500,
            "minute_budget_base": 30,
            "minutes_per_file": 0.5,
            "max_minutes_ceiling": 240,
            "budget_hit": None,
            "findings": [_finding("N1")],
            "refuted": [],
            "suppressed": [],
            "still_open": [],
            "carried": [],
            "tracked": [],
            "mode_hidden": [],
            "hunt_failures": [],
            "verify_failures": [],
            "rules_errors": [],
            "questions": [_question(1, "ok"), _question(2, "ok")],
            "probe_failures": [],
            "probe_skipped": [],
            "engine_notes": [],
            "engines": {"hunt": "h2", "verify": "v2",
                        "probe": "h2"},
        }
        merged = resume_mod.merge_payload(
            source, resumed, "20260103-000000-aaaaaaa", "9.9.9", [],
            resumed_ran_probe=True)
        return merged, chunks, scope

    def test_counts_summed_with_none_as_zero(self):
        merged, _chunks, _scope = self._merged()
        self.assertEqual(merged["calls"]["count"], 5)
        self.assertEqual(merged["calls"]["seconds"], 5.0)
        self.assertEqual(merged["minutes"], 1.5)
        self.assertEqual(merged["deduped"], 1)

    def test_the_failure_kinds_are_those_of_the_newer_run(self):
        old, new = {"timed out": 2}, {"exit 1": 1}
        for resumed, expected in ((new, new), ({}, old), (None, old)):
            merged = resume_mod.merge_payload(
                {"failure_kinds": old}, {"failure_kinds": resumed},
                "20260103-000000-aaaaaaa", "9.9.9", [],
                resumed_ran_probe=True)
            self.assertEqual(merged["failure_kinds"], expected)

    def test_time_by_pass_and_grouping_merged(self):
        merged, _chunks, _scope = self._merged()
        by_pass = {row["pass"]: row
                   for row in merged["time_by_pass"]}
        self.assertEqual(by_pass["probe"]["calls"], 3)
        self.assertEqual(by_pass["verify"]["calls"], 1)
        self.assertEqual(merged["grouping"]["findings"], 5)
        self.assertEqual(merged["grouping"]["groups"], 3)
        self.assertTrue(merged["grouping"]["ran"])

    def test_budget_set_taken_from_resumed_run(self):
        from radarhound import output as output_mod

        merged, chunks, scope = self._merged()
        self.assertEqual(merged["calls_per_file"], 4)
        text = output_mod.render_markdown(merged, chunks, scope)
        # One set only: the resumed run's 4/file, not the source 8.
        self.assertIn("4/file", text)
        self.assertNotIn("8/file", text)

    def test_source_pins_ask_and_classifier_kept(self):
        merged, _chunks, _scope = self._merged()
        self.assertEqual(merged["structure_pins"], 7)
        self.assertEqual(merged["engines"]["ask"], "asker")
        self.assertEqual(merged["classifier_status"], ["fake", "pass"])
        self.assertEqual(
            [item["fp"] for item in merged["mode_hidden"]].count("M1"), 1)
        notes = " ".join(merged.get("engine_notes") or [])
        self.assertIn("could not read source", notes)

    def test_lists_unioned(self):
        merged, _chunks, _scope = self._merged()
        fps = [item["fp"] for item in merged["findings"]]
        for fp in ("U1", "S1", "N1"):
            self.assertIn(fp, fps)
        self.assertEqual(len(fps), len(set(fps)))
        self.assertEqual(
            [item["fp"] for item in merged["refuted"]], ["R1"])


class StatusTest(unittest.TestCase):
    """T9 (Do 4): reviewed only when nothing fails; state follows."""

    def _merged(self, **extra):
        source = _payload("20260102-000000-aaaaaaa")
        resumed = {"calls": {"count": 0, "seconds": 0.0},
                   "time_by_pass": [], "grouping": {},
                   "findings": [], "questions": [],
                   "probe_failures": [], "probe_skipped": [],
                   "engines": {}}
        resumed.update(extra)
        return resume_mod.merge_payload(
            source, resumed, "20260103-000000-aaaaaaa", "9.9.9", [],
            resumed_ran_probe=True)

    def test_the_versions_of_kept_answers_are_recorded(self):
        def merged(**source_extra):
            source = _payload("20260102-000000-aaaaaaa", **source_extra)
            return resume_mod.merge_payload(
                source, {}, "20260103-000000-aaaaaaa", "9.9.9", [],
                resumed_ran_probe=True)["kept_versions"]

        self.assertEqual(merged(rh_version="9.9.8"), ["9.9.8"])
        self.assertEqual(
            merged(rh_version="9.9.8", kept_versions=["9.9.7"]),
            ["9.9.7", "9.9.8"])
        self.assertEqual(merged(rh_version="9.9.9"), [])

    def test_reviewed_only_when_no_failures_remain(self):
        merged = self._merged()
        self.assertEqual(merged["status"], "reviewed")
        self.assertTrue(resume_mod.should_advance_state(merged))
        failing = self._merged(
            probe_failures=[{"question": 2, "engine": "e", "rc": 1,
                             "reason": "rc"}])
        self.assertEqual(failing["status"], "incomplete")
        self.assertFalse(resume_mod.should_advance_state(failing))
        verify_failing = self._merged(
            verify_failures=[{"batch": 1, "rc": 1}])
        self.assertEqual(verify_failing["status"], "incomplete")
        self.assertFalse(resume_mod.should_advance_state(verify_failing))

    def test_state_advances_only_on_completion(self):
        head = "H" * 40
        state = {}
        merged = self._merged()
        if resume_mod.should_advance_state(merged):
            state[head] = head
        self.assertEqual(state.get(head), head)
        state = {}
        failing = self._merged(probe_skipped=[2])
        if resume_mod.should_advance_state(failing):
            state[head] = head
        # Status stays incomplete, so state[head] is never set.
        self.assertNotIn(head, state)
        self.assertEqual(failing["status"], "incomplete")


class ResumeDryRunAfterStateAdvancedTest(unittest.TestCase):
    """T1 (Do 1): a dry-run resume still resumes after state advanced."""

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo_two_commits(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "change")
        return repo

    def test_resume_dry_run_after_state_advanced(self):
        from radarhound.review import run_review

        repo = self._make_repo_two_commits()
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        range_from = self._git(
            repo, "merge-base", "HEAD~1", "HEAD").strip()
        self.assertTrue(range_from)
        self.assertNotEqual(range_from, head_sha)
        from radarhound import scope as scope_mod
        key = scope_mod.state_key(repo, "HEAD", head_sha)
        (repo / ".radarhound" / "state.json").write_text(
            json.dumps({key: head_sha}), encoding="utf-8")
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from=range_from, base_sha=range_from,
            chunks=[{"files": ["a.py"], "diff_lines": 1}],
            questions=[_question(1, "failed")])
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            info = run_review(repo=repo, dry_run=True, resume=True,
                              engines={"fake": FakeEngine(
                                  responses=respond)})
        self.assertIsNone(info["json"])
        self.assertIn("would resume", out.getvalue())

        # a stored base that git would read as an option
        source["base_sha"] = "--output=x"
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        with redirect_stdout(out), redirect_stderr(err), \
                self.assertRaises(SystemExit) as refused:
            run_review(repo=repo, dry_run=True, resume=True,
                       engines={"fake": FakeEngine(responses=respond)})
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("cannot rebuild the scope of the source review",
                      err.getvalue())


class ResumeSourceRangeMissingTest(unittest.TestCase):
    """T2 (Do 1): an empty source range_from refuses with a rebuild note."""

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        return repo

    def test_resume_refuses_when_source_range_missing(self):
        from radarhound.review import run_review

        repo = self._make_repo()
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from="", chunks=[],
            questions=[_question(1, "failed")])
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                run_review(repo=repo, dry_run=True, resume=True,
                           engines={"fake": FakeEngine(
                               responses=respond)})
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(
            "cannot rebuild the scope of the source review",
            err.getvalue())


class ResumedVerifyFailureStatusTest(unittest.TestCase):
    """T3 (Do 2): a resumed verify failure keeps the status incomplete."""

    def test_resumed_verify_failure_keeps_status_incomplete(self):
        from radarhound import review as review_mod

        rows = [{"batch": 1, "rc": 1, "failed": True}]
        self.assertEqual(review_mod._review_status([], rows)[0],
                         "incomplete")


class ResumedKeepsSourceModeHiddenTest(unittest.TestCase):
    """T4 (Do 3): a resumed review keeps the source mode_hidden entry."""

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo_two_commits(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "change")
        return repo

    def test_resumed_review_keeps_source_mode_hidden(self):
        from radarhound.review import run_review

        repo = self._make_repo_two_commits()
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        range_from = self._git(
            repo, "merge-base", "HEAD~1", "HEAD").strip()
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from=range_from, base_sha=range_from,
            incremental=False,
            files=[],
            decision={"depth": "deep", "reason": "test"},
            calls={"count": 0},
            chunks=[{"files": ["a.py"], "diff_lines": 1}],
            questions=[_question(1, "ok"), _question(2, "failed")],
            findings=[], mode_hidden=[
                dict(_finding("H1"), group=1, group_head=True)])
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()), mock.patch.object(
                    findings_mod, "mark_changed_lines") as mark:
            info = run_review(repo=repo, resume=True,
                              engines={"fake": FakeEngine(
                                  responses=respond)})
        self.assertEqual(mark.call_count, 1)  # #360
        self.assertIsNotNone(info["json"])
        data = json.loads(
            Path(info["json"]).read_text(encoding="utf-8"))
        fps = [item.get("fp") for item in (data.get("mode_hidden") or [])
               if isinstance(item, dict)]
        self.assertEqual(fps.count("H1"), 1)
        # The groups of the first run are numbered on their own.
        self.assertNotIn("group", data["mode_hidden"][0])
        self.assertNotIn("group_head", data["mode_hidden"][0])


class FilterNewFindingsMissingFpTest(unittest.TestCase):
    """T1 (Do 1): new findings without fp are fingerprinted for dedupe."""

    def _tmp_with_a_py(self):
        tmp = Path(
            tempfile.mkdtemp(prefix="rh-test-resume-fp-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        (tmp / "a.py").write_text(
            "line one\nline two\nline three\n", encoding="utf-8")
        return tmp

    def test_filter_new_findings_computes_missing_fp(self):
        from radarhound import findings as findings_mod

        tmp = self._tmp_with_a_py()
        store_path = tmp / "findings.jsonl"
        finding = {
            "severity": "Major",
            "file": "a.py",
            "line_start": 2,
            "line_end": 2,
            "title": "Title one",
            "body": "Body.",
        }
        out = findings_mod.apply_review(
            store_path, "r1", [finding], ["a.py"], str(tmp))
        exclusion = {out["findings"][0]["fp"]}
        items = [
            {"file": "a.py", "title": "Title one", "line_start": 2},
            {"file": "a.py", "title": "Title two", "line_start": 2},
        ]
        kept, dropped = resume_mod.filter_new_findings(
            items, exclusion, snapshot_dir=str(tmp))
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(dropped), 1)
        # The computed fp is used for the dedupe only.
        for item in items:
            self.assertNotIn("fp", item)

    def test_missing_fp_kept_when_snapshot_dir_is_none(self):
        from radarhound import findings as findings_mod

        tmp = self._tmp_with_a_py()
        store_path = tmp / "findings.jsonl"
        finding = {
            "severity": "Major",
            "file": "a.py",
            "line_start": 2,
            "line_end": 2,
            "title": "Title one",
            "body": "Body.",
        }
        out = findings_mod.apply_review(
            store_path, "r1", [finding], ["a.py"], str(tmp))
        exclusion = {out["findings"][0]["fp"]}
        items = [
            {"file": "a.py", "title": "Title one", "line_start": 2},
        ]
        kept, dropped = resume_mod.filter_new_findings(items, exclusion)
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, [])
        items = [
            {"file": "a.py", "title": "Title one", "line_start": 2},
        ]
        kept, dropped = resume_mod.filter_new_findings(
            items, exclusion, snapshot_dir=None)
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, [])

    def test_missing_fp_with_unreadable_file_uses_the_empty_anchor(self):
        from radarhound import findings as findings_mod

        tmp = self._tmp_with_a_py()
        exclusion = {
            findings_mod.fingerprint("gone.py", "Title one", "")}
        items = [
            {"file": "gone.py", "title": "Title one", "line_start": 2},
        ]
        kept, dropped = resume_mod.filter_new_findings(
            items, exclusion, snapshot_dir=str(tmp))
        self.assertEqual(len(dropped), 1)
        self.assertEqual(kept, [])

    def test_missing_fp_exception_fallback_keeps_the_item(self):
        tmp = self._tmp_with_a_py()
        items = [
            {"file": "a.py", "title": "Title one",
             "line_start": "not a number"},
        ]
        kept, dropped = resume_mod.filter_new_findings(
            items, {"anything"}, snapshot_dir=str(tmp))
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, [])


class ResumeSourceDocVerdictsTest(unittest.TestCase):
    """T2 (Do 2): the resumed chunks reuse the source doc verdicts."""

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo_two_commits(self, with_doc=False):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        if with_doc:
            (repo / "docs" / "x.md").parent.mkdir(
                parents=True, exist_ok=True)
            (repo / "docs" / "x.md").write_text(
                "x = 1\n", encoding="utf-8")
            self._git(repo, "add", "a.py", "docs/x.md")
        else:
            self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        if with_doc:
            (repo / "docs" / "x.md").write_text(
                "x = 2\n", encoding="utf-8")
            self._git(repo, "add", "a.py", "docs/x.md")
        else:
            self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "change")
        return repo

    def _prepare(self, repo, source_kwargs):
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        range_from = self._git(
            repo, "merge-base", "HEAD~1", "HEAD").strip()
        self.assertTrue(range_from)
        self.assertNotEqual(range_from, head_sha)
        from radarhound import scope as scope_mod
        key = scope_mod.state_key(repo, "HEAD", head_sha)
        (repo / ".radarhound" / "state.json").write_text(
            json.dumps({key: head_sha}), encoding="utf-8")
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from=range_from, base_sha=range_from,
            **source_kwargs)
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")

    def test_resume_passes_source_doc_verdicts_to_make_chunks(self):
        from unittest import mock

        from radarhound import chunking as chunking_mod
        from radarhound.engines.fake import FakeEngine
        from radarhound.review import run_review

        repo = self._make_repo_two_commits()
        self._prepare(repo, {
            "doc_verdicts": {
                "docs/x.md": {"kind": "decision", "score": 3}},
            "chunks": [{"files": ["a.py"], "diff_lines": 1}],
            "questions": [_question(1, "failed")],
        })

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        with mock.patch.object(
                chunking_mod, "make_chunks",
                wraps=chunking_mod.make_chunks) as mocked:
            with redirect_stdout(io.StringIO()), redirect_stderr(
                    io.StringIO()):
                info = run_review(repo=repo, dry_run=True, resume=True,
                                  engines={"fake": FakeEngine(
                                      responses=respond)})
        self.assertIsNone(info["json"])
        self.assertEqual(mocked.call_args[0][3],
                         {"docs/x.md": {"kind": "decision", "score": 3}})

    def test_resume_with_decision_doc_in_source_chunks_is_not_refused(self):
        from radarhound.engines.fake import FakeEngine
        from radarhound.review import run_review

        repo = self._make_repo_two_commits(with_doc=True)
        self._prepare(repo, {
            "doc_verdicts": {
                "docs/x.md": {"kind": "decision", "score": 3}},
            "chunks": [{"files": ["a.py"], "diff_lines": 1},
                       {"files": ["docs/x.md"], "diff_lines": 1}],
            "questions": [_question(1, "failed")],
        })

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            info = run_review(repo=repo, dry_run=True, resume=True,
                              engines={"fake": FakeEngine(
                                  responses=respond)})
        self.assertIsNone(info["json"])
        self.assertIn("chunks: 2", buf.getvalue())


class ResumeRangeFromMovedTest(unittest.TestCase):
    """T3 (Do 3): a rebuilt range_from that moved refuses the resume."""

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True,
            text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(
                "git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout

    def _make_repo_two_commits(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-resume-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.name", "RH Test")
        self._git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "base")
        (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        self._git(repo, "add", "a.py")
        self._git(repo, "commit", "-m", "change")
        return repo

    def test_resume_refuses_when_range_from_moved(self):
        import dataclasses
        from unittest import mock

        from radarhound import scope as scope_mod
        from radarhound.review import run_review

        repo = self._make_repo_two_commits()
        old = Path.cwd()
        os.chdir(repo)
        try:
            from radarhound.cli import main as _main

            _main(["init"])
        finally:
            os.chdir(old)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n', encoding="utf-8")
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine
        entry = {"engine": "fake", "find": True, "write_blocked": True,
                 "shell_blocked": True, "effort_names": [],
                 "seconds": 0.1, "help_excerpt": "",
                 "ts": "2026-01-01T00:00:00+00:00",
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": entry}), encoding="utf-8")
        head_sha = self._git(repo, "rev-parse", "HEAD").strip()
        range_from = self._git(
            repo, "merge-base", "HEAD~1", "HEAD").strip()
        self.assertTrue(range_from)
        self.assertNotEqual(range_from, head_sha)
        from radarhound.scope import state_key
        key = state_key(repo, "HEAD", head_sha)
        (repo / ".radarhound" / "state.json").write_text(
            json.dumps({key: head_sha}), encoding="utf-8")
        reviews_dir = repo / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        source = _payload(
            "20260102-000000-%s" % head_sha[:7], head=head_sha,
            range_from=range_from, base_sha=range_from,
            chunks=[{"files": ["a.py"], "diff_lines": 1}],
            questions=[_question(1, "failed")])
        (reviews_dir / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            return '{"done": true, "files_read": 0}\n'

        real_resolve = scope_mod.resolve

        def fake_resolve(*args, **kwargs):
            scope = real_resolve(*args, **kwargs)
            return dataclasses.replace(scope, range_from="0" * 40)

        err = io.StringIO()
        with mock.patch.object(scope_mod, "resolve",
                               side_effect=fake_resolve):
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    run_review(repo=repo, dry_run=True, resume=True,
                               engines={"fake": FakeEngine(
                                   responses=respond)})
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(
            "the range of the source review no longer resolves",
            err.getvalue())


if __name__ == "__main__":
    unittest.main()
