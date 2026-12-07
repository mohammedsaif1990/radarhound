"""#165: without the classifier only strong-signal docs are decisions."""

import dataclasses
import unittest

from radarhound import config as config_mod
from radarhound import doctype as doctype_mod
from tests.test_classifier_timeout import DECISION_TEXT, _StubEngine

# Normative wording only: some signal, but not a spec.
WEAK_TEXT = chr(10).join([
    "# Notes from the audit",
    "",
    "The judge must read the brief first.",
    "Each step must be logged.",
    "It shall not skip a file.",
    "Totals are required.",
    "",
])

# A spec that shares no lines with DECISION_TEXT.
OTHER_TEXT = chr(10).join([
    "# Spec: export",
    "",
    "## Requirements",
    "",
    "The export must include every invoice.",
    "The file shall be UTF-8.",
    "A failed export is required to be retried.",
    "",
    "- FR-1 Export invoices",
    "- FR-2 Retry failed exports",
    "",
])


class FallbackTest(unittest.TestCase):
    def _cfg(self):
        return dataclasses.replace(config_mod.default_config(),
                                   doc_classify_max_chars=10)

    def test_weak_signal_docs_fall_open_to_prose(self):
        score, _names = doctype_mod.signals("w.md", WEAK_TEXT)
        self.assertTrue(0 < score < doctype_mod.FAIL_OPEN_MIN_SCORE, score)
        engine = _StubEngine(name="stubc", fail_rc=True)
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("w.md", WEAK_TEXT)], self._cfg(),
            lambda: engine)
        self.assertEqual(out["a.md"].kind, "decision")
        self.assertEqual(out["w.md"].kind, "prose")
        self.assertEqual(out["w.md"].by, "fail-open")
        self.assertIn("1 doc was reviewed as decisions without it (strong "
                      "signals), 1 doc with weaker signals left out as "
                      "prose", doctype_mod.LAST_NOTE)

    def test_a_doc_the_model_left_out_is_still_reviewed(self):
        class _Omits(_StubEngine):
            def run(self, task, *args, **kwargs):
                # Answer only for a.md, as a model that skipped w.md.
                kept = [line for line in task.splitlines()
                        if '"w.md"' not in line]
                return _StubEngine.run(self, chr(10).join(kept), *args,
                                       **kwargs)
        engine = _Omits(name="stubc", answers={"a.md": "decision"})
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("w.md", WEAK_TEXT)],
            dataclasses.replace(config_mod.default_config()),
            lambda: engine)
        self.assertEqual(out["w.md"].kind, "decision")
        self.assertEqual(out["w.md"].why, "missing from model answer")

    def test_fail_open_rule(self):
        cases = [(3, "decision"), (5, "decision"), (2, "prose"),
                 (None, "decision"), ("x", "decision")]
        for score, kind in cases:
            verdict = doctype_mod._fail_open(score, ["normative"], "why")
            self.assertEqual(verdict.kind, kind, score)
            self.assertEqual(verdict.by, "fail-open")

if __name__ == "__main__":
    unittest.main()
