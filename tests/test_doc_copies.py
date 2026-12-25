"""#165: a changed doc whose changes are all made in another changed doc
too is reviewed once, through that doc."""

import dataclasses
import shutil
import unittest
from unittest import mock
from types import SimpleNamespace

from radarhound import config as config_mod
from radarhound import doctype as doctype_mod
from radarhound import review as review_mod
from tests.test_classifier_timeout import DECISION_TEXT, _StubEngine
from tests.test_fetch_scope_timing import _commit, _git, _make_repo

NL = chr(10)
SPEC = ["# Spec: sync", "## Requirements", "The worker must retry.",
        "Stock is required to match.", "- FR-1 Retry", "- FR-2 Match"]


class CopiesTest(unittest.TestCase):
    def test_a_doc_adding_only_lines_another_adds_is_a_copy(self):
        added = {"brief.md": SPEC, "judge_prompt.md": SPEC + ["Answer in JSON."]}
        self.assertEqual(doctype_mod.copies(added, list(added)),
                         {"brief.md": "judge_prompt.md"})

    def test_identical_docs_keep_the_first_path(self):
        added = {"b.md": SPEC, "a.md": SPEC}
        self.assertEqual(doctype_mod.copies(added, ["b.md", "a.md"]),
                         {"b.md": "a.md"})

    def test_templated_docs_with_their_own_new_line_are_not_copies(self):
        # The #172 review case: two ADRs share their template, and the new
        # one adds its own decision line.
        template = ["# ADR", "## Status", "Accepted", "## Context",
                    "## Decision", "## Consequences"]
        added = {"adr-3.md": template + ["We use Postgres.", "Old detail."],
                 "adr-7.md": template + ["We add a queue."]}
        self.assertEqual(doctype_mod.copies(added, list(added)), {})

    def test_a_copy_that_also_removes_a_line_the_other_keeps_is_reviewed(self):
        # The #178 review case: both add the spec, but brief.md also drops
        # a requirement that judge_prompt.md keeps.
        changed = {"brief.md": (SPEC, ["Orders must be signed."]),
                   "judge_prompt.md": (SPEC + ["Answer in JSON."], [])}
        self.assertEqual(doctype_mod.copies(changed, list(changed)), {})
        changed["judge_prompt.md"] = (SPEC + ["Answer in JSON."],
                                      ["Orders must be signed."])
        self.assertEqual(doctype_mod.copies(changed, list(changed)),
                         {"brief.md": "judge_prompt.md"})

    def test_short_or_unread_docs_are_never_copies(self):
        short = ["# A", "must do x"]
        added = {"a.md": short, "b.md": short + ["more"]}
        self.assertEqual(doctype_mod.copies(added, list(added)), {})
        self.assertEqual(doctype_mod.copies({"a.md": SPEC},
                                            ["a.md", "b.md"]), {})
        self.assertEqual(doctype_mod.copies(None, ["a.md"]), {})


class DecideCopiesTest(unittest.TestCase):
    def test_a_copy_is_not_classified_and_is_not_reviewed(self):
        engine = _StubEngine(name="stubc")
        cfg = dataclasses.replace(config_mod.default_config(),
                                  doc_classify_max_chars=10)
        docs = [("brief.md", DECISION_TEXT),
                ("judge_prompt.md", DECISION_TEXT + "Answer in JSON." + NL)]
        added = {"brief.md": DECISION_TEXT.splitlines(),
                 "judge_prompt.md": (DECISION_TEXT + "Answer in JSON."
                                     ).splitlines()}
        out = doctype_mod.decide(docs, cfg, lambda: engine,
                                 changed_by_path=added)
        self.assertEqual(out["judge_prompt.md"].kind, "decision")
        self.assertEqual(out["brief.md"].kind, "prose")
        self.assertEqual(out["brief.md"].by, "copy")
        self.assertTrue(out["brief.md"].why.startswith(
            "copy of judge_prompt.md"))
        self.assertEqual(len(engine.calls), 1)
        self.assertNotIn("brief.md", engine.calls[0])

    def test_without_added_lines_or_in_all_mode_nothing_is_a_copy(self):
        docs = [("a.md", DECISION_TEXT), ("b.md", DECISION_TEXT)]
        out = doctype_mod.decide(docs, config_mod.default_config(),
                                 lambda: _StubEngine(name="stubc"))
        self.assertEqual({v.kind for v in out.values()}, {"decision"})
        cfg = dataclasses.replace(config_mod.default_config(),
                                  review_docs="all")
        added = {path: DECISION_TEXT.splitlines() for path, _t in docs}
        out = doctype_mod.decide(docs, cfg, lambda: None,
                                 changed_by_path=added)
        self.assertEqual({v.kind for v in out.values()}, {"decision"})


class ChangedLinesTest(unittest.TestCase):
    def test_reads_the_lines_the_range_added_and_removed(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        base = _git(repo, "rev-parse", "HEAD").strip()
        _commit(repo, "a.md", "# Old" + NL)
        start = _git(repo, "rev-parse", "HEAD").strip()
        head = _commit(repo, "a.md", "# New" + NL + "New line" + NL)
        scope = SimpleNamespace(range_from=start, base_sha=base,
                                head_sha=head)
        out = review_mod._doc_changed_lines(repo, scope,
                                            ["a.md", "gone.md"])
        self.assertEqual(out["a.md"], ({"# New", "New line"}, {"# Old"}))
        self.assertEqual(out["gone.md"], (set(), set()))
        # A file can have a start of its own (#201).
        scope.starts = {"a.md": head}
        self.assertEqual(review_mod._doc_changed_lines(
            repo, scope, ["a.md"]), {"a.md": (set(), set())})

    def test_no_range_or_an_unreadable_diff_reads_nothing(self):
        scope = SimpleNamespace(range_from=None, base_sha=None,
                                head_sha="0" * 40)
        self.assertEqual(review_mod._doc_changed_lines(".", scope,
                                                       ["a.md"]), {})
        scope = SimpleNamespace(range_from="1" * 40, head_sha="0" * 40)
        with mock.patch("radarhound.gitutil.run",
                        side_effect=RuntimeError("bad diff")):
            self.assertEqual(review_mod._doc_changed_lines(
                ".", scope, ["a.md"]), {})


class ClassifyChangedDocsCopyTest(unittest.TestCase):
    def test_the_review_marks_a_copied_doc_from_the_git_range(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        start = _git(repo, "rev-parse", "HEAD").strip()
        _commit(repo, "brief.md", DECISION_TEXT)
        head = _commit(repo, "judge_prompt.md",
                       DECISION_TEXT + "Answer in JSON." + NL)
        scope = SimpleNamespace(
            files=[SimpleNamespace(path="brief.md"),
                   SimpleNamespace(path="judge_prompt.md")],
            range_from=start, base_sha=start, head_sha=head)
        cfg = config_mod.default_config()
        out = review_mod._classify_changed_docs(
            repo, scope, cfg, {}, None, "rid", classifier=None)
        self.assertEqual(out["brief.md"].by, "copy")
        self.assertNotEqual(out["judge_prompt.md"].by, "copy")


if __name__ == "__main__":
    unittest.main()
