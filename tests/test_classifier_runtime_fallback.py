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
        self.assertIn("classifier bad failed; classified on good instead",
                      doctype_mod.LAST_NOTE)

    def test_with_no_other_passing_engine_the_failure_stands(self):
        first, out = self._run({"bad"})
        self.assertIs(out, first)
        self.assertEqual(doctype_mod.LAST_STATUS, ("bad", "failed"))
        self.assertIn("credit balance too low", doctype_mod.LAST_NOTE)
        self.assertEqual(self.good.calls, [])

    def test_a_working_classifier_is_not_run_again(self):
        first = doctype_mod.decide(self.pairs, self.cfg, lambda: self.good)
        out = review_mod._classify_on_another_engine(
            Path("."), self.pairs, self.cfg, self.engines, None, "rid",
            None, first)
        self.assertIs(out, first)
        self.assertEqual(len(self.good.calls), 1)


if __name__ == "__main__":
    unittest.main()
