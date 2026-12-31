"""B16: the doc classifier never stalls a review (temp files only)."""

import dataclasses
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import router as router_mod
from radarhound.chunking import Chunk
from radarhound.scope import ChangedFile, Scope


DECISION_TEXT = """\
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


class _StubEngine:
    """Classifier stub: answers per path, or fails every call (B16)."""

    def __init__(self, name="stubc", answers=None, fail=False, fail_rc=False,
                 stderr=""):
        self.name = name
        self.stderr = stderr
        self.spec = {"model": "stub-model"}
        self.answers = dict(answers or {})
        self.fail = fail
        self.fail_rc = fail_rc
        self.calls = []

    def run(self, task, workdir, tools, model, effort, task_name=None):
        from radarhound.engines import EngineResult

        self.calls.append(task)
        if self.fail:
            raise RuntimeError("model down")
        if self.fail_rc:
            return EngineResult(text="", seconds=0.1, rc=1,
                                stderr_tail=self.stderr)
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
            kind = self.answers.get(doc_path, "decision")
            out.append(json.dumps({
                "path": doc_path, "kind": kind, "why": "states build plan",
            }))
        return EngineResult(text="\n".join(out), seconds=0.1, rc=0)


def _doctype_entry(engine, rc, ts, review_id="t"):
    return {
        "ts": ts,
        "engine": engine,
        "model": "m",
        "effort": "low",
        "tools": "none",
        "seconds": 25.0,
        "rc": rc,
        "task_chars": 10,
        "answer_chars": 0,
        "review_id": review_id,
        "pass": "doctype",
    }


def _write_lines(path, lines):
    path.write_text(
        "".join(line + "\n" for line in lines), encoding="utf-8")


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


class EngineTimeoutTest(unittest.TestCase):
    def test_timeout_s_overrides_engine_timeout(self):
        from radarhound import engines as engines_mod

        cfg = config_mod.default_config()
        self.assertEqual(cfg.engine_timeout_s, 1500)
        plain = engines_mod.get_engine("claude", cfg)
        self.assertEqual(plain.timeout_s, 1500)
        quick = engines_mod.get_engine("claude", cfg, timeout_s=180)
        self.assertEqual(quick.timeout_s, 180)
        self.assertEqual(cfg.engine_timeout_s, 1500)


class ConfigTest(unittest.TestCase):
    def test_classifier_defaults(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.classifier_timeout_s, 180)
        self.assertTrue(cfg.classifier_breaker)

    def test_classifier_keys_load_from_toml(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-cfg-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        conf_dir = tmpdir / ".radarhound"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "config.toml").write_text(
            "classifier_timeout_s = 90\nclassifier_breaker = false\n",
            encoding="utf-8",
        )
        cfg = config_mod.load(tmpdir)
        self.assertEqual(cfg.classifier_timeout_s, 90)
        self.assertFalse(cfg.classifier_breaker)


class RecentFailuresTest(unittest.TestCase):
    def test_three_recent_failures(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-rec-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        now = _now_iso()
        _write_lines(calls_path, [
            json.dumps(_doctype_entry("opencode", 1, now)),
            json.dumps(_doctype_entry("opencode", 124, now)),
            json.dumps(_doctype_entry("opencode", 1, now)),
        ])
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 3)

    def test_an_exit_code_that_is_no_number_is_a_failed_call(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-inf-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        _write_lines(calls_path, [
            json.dumps(_doctype_entry("opencode", rc, _now_iso()))
            for rc in (0, "x", float("inf"))])
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 2)

    def test_records_older_than_24h_do_not_count(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-old-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        old = (datetime.now(timezone.utc)
               - timedelta(hours=25)).isoformat()
        _write_lines(calls_path, [
            json.dumps(_doctype_entry("opencode", 1, old)),
            json.dumps(_doctype_entry("opencode", 124, old)),
            json.dumps(_doctype_entry("opencode", 1, old)),
        ])
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 0)

    def test_one_success_among_last_three(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-mix-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        now = _now_iso()
        _write_lines(calls_path, [
            json.dumps(_doctype_entry("opencode", 1, now)),
            json.dumps(_doctype_entry("opencode", 1, now)),
            json.dumps(_doctype_entry("opencode", 0, now)),
            json.dumps(_doctype_entry("opencode", 1, now)),
        ])
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 2)

    def test_other_passes_and_engines_ignored(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-ign-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        now = _now_iso()
        hunt_entry = dict(_doctype_entry("opencode", 1, now))
        hunt_entry["pass"] = "hunt"
        other_entry = dict(_doctype_entry("claude", 1, now))
        _write_lines(calls_path, [
            json.dumps(hunt_entry),
            json.dumps(other_entry),
            json.dumps(_doctype_entry("opencode", 1, now)),
        ])
        # The hunt record for opencode is ignored (opencode counts 1, not 2),
        # and each engine counts only its own doctype records.
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 1)
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "claude"), 1)

    def test_missing_file_is_zero(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-miss-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                tmpdir / "no-such.jsonl", "opencode"), 0)

    def test_garbage_line_skipped(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-garb-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls_path = tmpdir / "calls.jsonl"
        now = _now_iso()
        _write_lines(calls_path, [
            "this is not json",
            json.dumps(_doctype_entry("opencode", 1, now)),
            json.dumps(_doctype_entry("opencode", 1, now)),
            json.dumps(_doctype_entry("opencode", 1, now)),
        ])
        self.assertEqual(
            doctype_mod.recent_classifier_failures(
                calls_path, "opencode"), 3)


class BreakerDecideTest(unittest.TestCase):
    def _calls_with_three_failures(self, tmpdir, engine):
        calls_path = tmpdir / "calls.jsonl"
        now = _now_iso()
        _write_lines(calls_path, [
            json.dumps(_doctype_entry(engine, 1, now)),
            json.dumps(_doctype_entry(engine, 124, now)),
            json.dumps(_doctype_entry(engine, 1, now)),
        ])
        return calls_path

    def test_three_failures_skip_engine(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-skip-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        cfg = config_mod.default_config()
        calls_path = self._calls_with_three_failures(tmpdir, "stubc")
        engine = _StubEngine(name="stubc", answers={
            "a.md": "decision", "b.md": "decision"})
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("b.md", DECISION_TEXT)],
            cfg, lambda: engine, calls_file=calls_path)
        self.assertEqual(len(engine.calls), 0)
        self.assertEqual(set(out), {"a.md", "b.md"})
        for verdict in out.values():
            self.assertEqual(verdict.by, "fail-open")
            self.assertTrue(
                verdict.why.startswith("classifier skipped"),
                verdict.why)
        self.assertEqual(
            doctype_mod.LAST_STATUS, ("stubc", "skipped"))

    def test_breaker_off_calls_engine(self):
        from radarhound import doctype as doctype_mod

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-b16-off-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        cfg = dataclasses.replace(
            config_mod.default_config(),
            doc_classify_max_chars=10, classifier_breaker=False)
        calls_path = self._calls_with_three_failures(tmpdir, "stubc")
        engine = _StubEngine(name="stubc", answers={
            "a.md": "decision", "b.md": "decision", "c.md": "decision"})
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("b.md", DECISION_TEXT),
             ("c.md", DECISION_TEXT)],
            cfg, lambda: engine, calls_file=calls_path)
        self.assertEqual(len(engine.calls), 3)
        self.assertEqual(out["a.md"].by, "model")
        self.assertEqual(doctype_mod.LAST_STATUS, ("stubc", "ok"))


class InRunStopTest(unittest.TestCase):
    def test_first_failed_batch_stops_run(self):
        from radarhound import doctype as doctype_mod

        cfg = dataclasses.replace(
            config_mod.default_config(), doc_classify_max_chars=10)
        engine = _StubEngine(name="stubc", fail_rc=True)
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("b.md", DECISION_TEXT),
             ("c.md", DECISION_TEXT)],
            cfg, lambda: engine)
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(out["a.md"].by, "fail-open")
        self.assertEqual(out["b.md"].by, "fail-open")
        self.assertEqual(out["c.md"].by, "fail-open")
        self.assertEqual(
            out["b.md"].why, "classifier stopped after a failed batch")
        self.assertEqual(
            out["c.md"].why, "classifier stopped after a failed batch")
        self.assertEqual(doctype_mod.LAST_STATUS, ("stubc", "failed"))


class ClassifierNoteTest(unittest.TestCase):
    """#45: a classifier that did not finish says why and what it cost."""

    def _decide(self, engine, getter=None, calls_file=None, docs=3):
        from radarhound import doctype as doctype_mod
        cfg = dataclasses.replace(
            config_mod.default_config(), doc_classify_max_chars=10)
        paths = [("%s.md" % name, DECISION_TEXT) for name in "abc"[:docs]]
        doctype_mod.decide(paths, cfg, getter or (lambda: engine),
                           calls_file=calls_file)
        return doctype_mod.LAST_NOTE

    def test_failed_batch_names_kind_and_cost(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-45-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls = tmpdir / "calls.jsonl"
        note = self._decide(_StubEngine(name="stubc", fail_rc=True),
                            calls_file=calls)
        self.assertEqual(
            note, "the doc classifier (stubc) failed (exit 1; run `rh canary "
            "stubc` to check it; the call is in .radarhound/calls.jsonl); 3 "
            "docs were reviewed as decisions without it")
        record = json.loads(calls.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(record["error"], "exit 1")

    def test_an_empty_answer_is_a_failed_call(self):
        from radarhound import doctype as doctype_mod
        from radarhound.engines import EngineResult

        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-empty-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls = tmpdir / "calls.jsonl"
        engine = _StubEngine(name="stubc")
        engine.run = lambda *args: EngineResult(text=" \n", rc=0)
        out = doctype_mod.decide([("a.md", DECISION_TEXT)],
                                 config_mod.default_config(), lambda: engine,
                                 calls_file=calls)
        self.assertEqual(doctype_mod.LAST_STATUS, ("stubc", "failed"))
        self.assertEqual(out["a.md"].why, "model call failed (empty answer)")
        self.assertIn("(stubc) failed (empty answer; run `rh canary stubc`",
                      doctype_mod.LAST_NOTE)
        self.assertEqual(
            doctype_mod.recent_classifier_failures(calls, "stubc"), 1)

    def test_a_failed_exit_shows_the_engine_s_last_line_scrubbed(self):
        # #95: "failed (exit 1)" alone gave no reason and no fix.
        nl = chr(10)
        note = self._decide(_StubEngine(
            name="stubc", fail_rc=True,
            stderr="starting" + nl + "Error: model not found "
                   "(api_key=sk-abcdefgh12345)" + nl), docs=1)
        self.assertIn("failed (exit 1: Error: model not found (api_key=***",
                      note)
        self.assertNotIn("sk-abcdefgh12345", note)
        self.assertIn("run `rh canary stubc` to check it", note)

    def test_markdown_in_the_engine_s_line_is_kept_out(self):
        # #95 review: a stray backtick paired with the `rh canary` span.
        note = self._decide(_StubEngine(
            name="stubc", fail_rc=True,
            stderr="Error: bad `--model see [docs](http://x.example) "
                   "<b> | #12" + chr(10)), docs=1)
        self.assertIn("Error: bad '--model see (docs)(http://x.example) "
                      "‹b› / #​12", note)
        self.assertEqual(note.count("`"), 2)

    def test_raised_call_is_an_error_and_its_text_stays_local(self):
        note = self._decide(_StubEngine(name="stubc", fail=True), docs=1)
        self.assertIn("failed (error; run `rh canary stubc`", note)
        self.assertNotIn("model down", note)
        self.assertIn("1 doc was reviewed as decisions", note)

    def test_skipped_and_unstartable(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="rh-test-45s-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), True)
        calls = BreakerDecideTest()._calls_with_three_failures(tmpdir, "stubc")
        note = self._decide(_StubEngine(name="stubc"), calls_file=calls)
        self.assertIn("was skipped because its last 3 calls failed (run "
                      "`rh canary stubc`)", note)

        def broken():
            raise RuntimeError("not installed")

        note = self._decide(None, getter=broken)
        self.assertIn("could not start; 3 docs were reviewed", note)

    def test_doc_left_out_of_an_answer_is_not_counted(self):
        # Batch 1 answers but leaves out its doc; batch 2 fails; batch 3
        # is stopped. The failure cost two docs, not three.
        from radarhound.engines import EngineResult

        class _Second(_StubEngine):
            def run(self, task, workdir, tools, model, effort,
                    task_name=None):
                self.calls.append(task)
                if len(self.calls) == 1:
                    return EngineResult(text="{}", seconds=0.1, rc=0)
                return EngineResult(text="", seconds=0.1, rc=1)

        note = self._decide(_Second(name="stubc"))
        self.assertIn("; 2 docs were reviewed as decisions", note)

    def test_every_payload_path_gets_the_note(self):
        from radarhound import doctype as doctype_mod
        from radarhound import review as review_mod
        self.addCleanup(setattr, doctype_mod, "LAST_NOTE", None)
        doctype_mod.LAST_NOTE = "the doc classifier (x) failed (exit 1)"
        notes = review_mod._add_classifier_note(["other"])
        self.assertEqual(notes, ["other", doctype_mod.LAST_NOTE])
        review_mod._add_classifier_note(notes)
        self.assertEqual(notes, ["other", doctype_mod.LAST_NOTE])
        doctype_mod.LAST_NOTE = None
        self.assertEqual(review_mod._add_classifier_note([]), [])
        source = Path(review_mod.__file__).read_text(encoding="utf-8")
        for notes_name in ("_engine_notes", "_early_engine_notes",
                           "_eval_notes"):
            self.assertIn("_add_classifier_note(%s)" % notes_name, source)

    def test_success_has_no_note(self):
        engine = _StubEngine(name="stubc", answers={
            "a.md": "decision", "b.md": "prose", "c.md": "decision"})
        self.assertIsNone(self._decide(engine))


class ClassifierStatusHeaderTest(unittest.TestCase):
    def _case(self, classifier_status):
        from radarhound import doctype as doctype_mod

        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[ChangedFile(path="specs/a.md", added=3, deleted=0,
                               status="M")],
            incremental=False)
        chunks = [Chunk(files=["specs/a.md"], diff_lines=3)]
        verdicts = {
            "specs/a.md": doctype_mod.Verdict(
                kind="decision", score=4,
                signals=["normative", "requirements"], by="model",
                why="states build steps"),
        }
        decision = router_mod.decide(
            scope, config_mod.default_config(), verdicts)
        kwargs = dict(
            branch="feat", context=None, doc_verdicts=verdicts)
        if classifier_status is not None:
            kwargs["classifier_status"] = classifier_status
        payload = output_mod.build_payload(
            "r1", scope, decision, chunks, [], [], [], [], [],
            None, {"hunt": "muse", "verify": "opencode"}, 1.0, **kwargs)
        return payload, chunks, scope

    def test_skipped_status_in_header(self):
        payload, chunks, scope = self._case(("opencode", "skipped"))
        self.assertEqual(
            payload["classifier_status"], ("opencode", "skipped"))
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertIn("Classifier: opencode skipped", text)

    def test_absent_status_not_in_header(self):
        payload, chunks, scope = self._case(None)
        self.assertNotIn("classifier_status", payload)
        text = output_mod.render_markdown(payload, chunks, scope)
        self.assertNotIn("Classifier:", text)


if __name__ == "__main__":
    unittest.main()
