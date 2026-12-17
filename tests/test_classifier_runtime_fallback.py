"""#184: a classifier engine whose canary passes but whose calls fail at
run time is replaced by the next engine whose canary passes."""

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

from radarhound import config as config_mod
from radarhound import doctype as doctype_mod
from radarhound import review as review_mod
from tests.test_classifier_timeout import DECISION_TEXT, _StubEngine


class ClassifyOnAnotherEngineTest(unittest.TestCase):
    def setUp(self):
        self.cfg = dataclasses.replace(
            config_mod.default_config(), classifier_engine="bad",
            hunt_engines=["bad", "good"], verify_engine="bad")
        self.pairs = [("plan.md", DECISION_TEXT)]
        self.bad = _StubEngine(name="bad", fail_rc=True,
                               stderr="credit balance too low")
        self.good = _StubEngine(name="good")
        self.engines = {"bad": self.bad, "good": self.good}
        self.addCleanup(setattr, doctype_mod, "LAST_STATUS", None)
        self.addCleanup(setattr, doctype_mod, "LAST_NOTE", None)
        self.addCleanup(setattr, doctype_mod, "LAST_WHY", None)

    def _run(self, passing):
        first = doctype_mod.decide(self.pairs, self.cfg, lambda: self.bad)
        with mock.patch("radarhound.canary.read_canary", return_value={}), \
                mock.patch("radarhound.canary.engine_ok",
                           side_effect=lambda entries, name, *a, **k:
                           (name in passing, "")):
            return first, review_mod._classify_on_another_engine(
                Path("."), self.pairs, self.cfg, self.engines, None, "rid",
                None, first)

    def test_a_failing_classifier_is_replaced_by_one_that_passes(self):
        first, out = self._run({"bad", "good"})
        self.assertEqual(first["plan.md"].by, "fail-open")
        self.assertEqual(out["plan.md"].by, "model")
        self.assertEqual(len(self.good.calls), 1)
        self.assertEqual(doctype_mod.LAST_STATUS, ("good", "ok"))
        self.assertIn("classifier bad failed (", doctype_mod.LAST_NOTE)
        self.assertIn("; classified on good instead", doctype_mod.LAST_NOTE)

    def test_the_fallback_note_says_why_the_first_engine_failed(self):
        _first, _out = self._run({"bad", "good"})
        note = doctype_mod.LAST_NOTE
        self.assertIn("credit balance too low", note)
        self.assertLess(note.index("credit balance too low"),
                        note.index("classified on good instead"))

    def test_a_raised_first_call_points_to_the_call_log(self):
        self.bad = _StubEngine(name="bad", fail=True)
        self.engines["bad"] = self.bad
        self._run({"bad", "good"})
        self.assertIn(
            "classifier bad failed (the call raised before the engine "
            "answered; its error is in .radarhound/calls.jsonl); "
            "classified on good instead",
            doctype_mod.LAST_NOTE)
        self.assertNotIn("(error)", doctype_mod.LAST_NOTE)
        self.assertNotIn("model down", doctype_mod.LAST_NOTE)

    def test_a_failure_without_a_cause_points_to_the_call_log(self):
        first = doctype_mod.decide(self.pairs, self.cfg, lambda: self.bad)
        doctype_mod.LAST_WHY = None
        with mock.patch("radarhound.canary.read_canary", return_value={}), \
                mock.patch("radarhound.canary.engine_ok",
                           return_value=(True, "")):
            review_mod._classify_on_another_engine(
                Path("."), self.pairs, self.cfg, self.engines, None, "rid",
                None, first)
        self.assertIn("classifier bad failed (the call raised before the "
                      "engine answered; its error is in "
                      ".radarhound/calls.jsonl); classified on good instead",
                      doctype_mod.LAST_NOTE)
        self.assertNotIn("(None)", doctype_mod.LAST_NOTE)

    def test_a_real_cause_is_kept_without_the_raised_wording(self):
        self._run({"bad", "good"})
        self.assertNotIn("the call raised", doctype_mod.LAST_NOTE)
        self.assertIn("credit balance too low", doctype_mod.LAST_NOTE)

    def test_changelog_names_the_raised_call_note(self):
        text = (Path(__file__).resolve().parent.parent
                / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("points to .radarhound/calls.jsonl instead of a bare",
                      " ".join(text.split()))

    def test_a_skipped_classifier_says_why_in_the_fallback_note(self):
        with mock.patch.object(doctype_mod, "recent_classifier_failures",
                               return_value=3):
            first, out = self._run_with_calls_file({"bad", "good"})
        self.assertIn("classifier bad was skipped (its last 3 calls "
                      "failed); classified on good instead",
                      doctype_mod.LAST_NOTE)

    def _run_with_calls_file(self, passing):
        first = doctype_mod.decide(self.pairs, self.cfg, lambda: self.bad,
                                   calls_file=Path("calls.jsonl"))
        with mock.patch("radarhound.canary.read_canary", return_value={}), \
                mock.patch("radarhound.canary.engine_ok",
                           side_effect=lambda entries, name, *a, **k:
                           (name in passing, "")):
            return first, review_mod._classify_on_another_engine(
                Path("."), self.pairs, self.cfg, self.engines, None, "rid",
                None, first)

    def test_with_no_other_passing_engine_the_failure_stands(self):
        first, out = self._run({"bad"})
        self.assertIs(out, first)
        self.assertEqual(doctype_mod.LAST_STATUS, ("bad", "failed"))
        self.assertIn("credit balance too low", doctype_mod.LAST_NOTE)
        self.assertIn("credit balance too low", doctype_mod.LAST_WHY)
        self.assertEqual(self.good.calls, [])

    def test_a_working_classifier_is_not_run_again(self):
        first = doctype_mod.decide(self.pairs, self.cfg, lambda: self.good)
        out = review_mod._classify_on_another_engine(
            Path("."), self.pairs, self.cfg, self.engines, None, "rid",
            None, first)
        self.assertIs(out, first)
        self.assertEqual(len(self.good.calls), 1)


class ClassifyChangedDocsWiringTest(unittest.TestCase):
    def test_the_review_uses_the_verdicts_of_the_second_engine(self):
        # #188 review: _classify_changed_docs calls the fallback and keeps
        # what it returns.
        from types import SimpleNamespace

        second = {"plan.md": doctype_mod.Verdict(
            kind="decision", score=3, signals=[], by="model", why="w")}
        seen = {}

        def _again(root, pairs, cfg, engines, calls_file, review_id,
                   changed, verdicts):
            seen["first"] = verdicts
            return second

        scope = SimpleNamespace(
            files=[SimpleNamespace(path="plan.md")], head_sha="0" * 40,
            range_from=None, base_sha=None)
        with mock.patch("radarhound.doctype.decide",
                        return_value={"plan.md": "first"}), \
                mock.patch.object(review_mod, "_classify_on_another_engine",
                                  _again), \
                mock.patch("radarhound.gitutil.run",
                           return_value="# Plan\n"):
            out = review_mod._classify_changed_docs(
                Path("."), scope, SimpleNamespace(
                    review_agent_docs=False, review_docs="auto",
                    docs_globs=["*.md"], history_globs=[]),
                {}, None, "rid", classifier=lambda: "x")
        self.assertEqual(seen["first"], {"plan.md": "first"})
        self.assertIs(out["plan.md"], second["plan.md"])


if __name__ == "__main__":
    unittest.main()
