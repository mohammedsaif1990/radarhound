"""#336: a data file under a docs folder is not prose."""

import unittest

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import router as router_mod
from radarhound.scope import ChangedFile, Scope


def _scope(*paths):
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path=path, added=1, deleted=1, status="M")
               for path in paths])


class DataFileTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config_mod.default_config()

    def test_a_json_file_under_docs_is_not_a_docs_file(self):
        for path in ("docs/fingerprint.json", "docs/ci.yaml",
                     "docs/ci.YML", "docs/pack.toml"):
            self.assertFalse(router_mod.is_docs_file(path, self.cfg), path)
        self.assertTrue(router_mod.is_docs_file("docs/guide.html", self.cfg))
        self.assertTrue(router_mod.is_docs_file("README.md", self.cfg))

    def test_a_changed_json_file_is_reviewed_not_skipped(self):
        decision = router_mod.decide(
            _scope("docs/fingerprint.json"), self.cfg)
        self.assertTrue(decision.review)
        self.assertNotIn("prose document", decision.reason)

    def test_a_docs_glob_that_names_the_extension_keeps_it_docs(self):
        self.cfg.docs_globs = list(self.cfg.docs_globs) + ["**/*.json"]
        self.assertTrue(
            router_mod.is_docs_file("docs/fingerprint.json", self.cfg))

    def test_a_docs_glob_for_one_file_keeps_only_that_file_docs(self):
        self.cfg.docs_globs = (list(self.cfg.docs_globs)
                               + ["docs/openapi.json"])
        self.assertTrue(
            router_mod.is_docs_file("docs/openapi.json", self.cfg))
        self.assertFalse(
            router_mod.is_docs_file("docs/fingerprint.json", self.cfg))


class NothingReviewedTest(unittest.TestCase):
    def test_the_header_says_nothing_was_reviewed(self):
        payload = {"findings": [], "decision": {"review": False}}
        self.assertEqual(
            output_mod.findings_breakdown(payload),
            "Findings: 0 (nothing reviewed, see Reason)")
        payload = {"findings": [], "decision": {"review": True}}
        self.assertEqual(output_mod.findings_breakdown(payload),
                         "Findings: 0")


if __name__ == "__main__":
    unittest.main()
