"""#165: without the classifier only strong-signal docs are decisions, and
a near-copy of another changed doc is reviewed once."""

import dataclasses
import unittest

from radarhound import config as config_mod
from radarhound import doctype as doctype_mod
from tests.test_classifier_timeout import DECISION_TEXT, _StubEngine, _doc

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
            [("a.md", _doc("a")), ("w.md", WEAK_TEXT)], self._cfg(),
            lambda: engine)
        self.assertEqual(out["a.md"].kind, "decision")
        self.assertEqual(out["w.md"].kind, "prose")
        self.assertEqual(out["w.md"].by, "fail-open")
        self.assertIn("1 doc was reviewed as decisions without it (strong "
                      "signals), 1 doc with weaker signals left out as "
                      "prose", doctype_mod.LAST_NOTE)

    def test_a_near_copy_is_reviewed_once(self):
        engine = _StubEngine(name="stubc", answers={
            "brief.md": "decision", "judge_prompt.md": "decision",
            "other.md": "decision"})
        copy = DECISION_TEXT + "Answer in JSON." + chr(10)
        out = doctype_mod.decide(
            [("judge_prompt.md", copy), ("brief.md", DECISION_TEXT),
             ("other.md", OTHER_TEXT)], self._cfg(), lambda: engine)
        # The longer one is kept; the shorter near-copy of it is not.
        self.assertEqual(out["judge_prompt.md"].kind, "decision")
        self.assertEqual(out["brief.md"].kind, "prose")
        self.assertEqual(out["brief.md"].why, "copy of judge_prompt.md")
        self.assertEqual(out["other.md"].kind, "decision")
        asked = " ".join(str(call) for call in engine.calls)
        self.assertNotIn("brief.md", asked)

    def test_short_docs_and_review_docs_all_are_left_alone(self):
        short = "# A" + chr(10) + "must do x" + chr(10)
        verdicts = {}
        pending = [("a.md", 2, "", 3, [], short), ("b.md", 2, "", 3, [], short)]
        self.assertEqual(len(doctype_mod._drop_copies(pending, verdicts)), 2)
        cfg = dataclasses.replace(self._cfg(), review_docs="all")
        out = doctype_mod.decide(
            [("a.md", DECISION_TEXT), ("b.md", DECISION_TEXT)], cfg,
            lambda: None)
        self.assertEqual({v.kind for v in out.values()}, {"decision"})


if __name__ == "__main__":
    unittest.main()
