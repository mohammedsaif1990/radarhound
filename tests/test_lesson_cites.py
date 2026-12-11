"""Lesson ids a report cites are listed with their text (#226)."""

import unittest
from types import SimpleNamespace

from radarhound import output as output_mod


def _scope():
    return SimpleNamespace(
        files=[SimpleNamespace(path="a.py", added=3, deleted=0,
                               status="modified", old_path="")],
        head_sha="h" * 40, base_sha="b" * 40, range_from="b" * 40,
        incremental=False)


def _payload(title):
    scope = _scope()
    decision = SimpleNamespace(review=True, depth="light", reason="r")
    finding = {"fp": "f" * 16, "severity": "major", "file": "a.py",
               "line": 2, "title": title, "body": title,
               "confidence": "high"}
    payload = output_mod.build_payload(
        "rid1", scope, decision, [], [finding], [], [], [], [], None,
        {"hunt": "?", "verify": "?"}, 1.0)
    return payload, scope


LESSONS = [
    {"id": "L29", "text": "Check  every\nexit path closes the handle."},
    {"id": "L108", "text": "x" * 400},
    {"id": "L12", "text": "never cited"},
    {"id": "L7", "text": "only a line anchor cites it"},
]


class CitedLessonsTest(unittest.TestCase):
    def test_only_ids_the_payload_cites(self):
        payload, _scope_ = _payload(
            "This matches the L29 class, which L108 suppresses; "
            "see a.py:L7 and x.py#L7")
        texts = output_mod.cited_lessons(payload, LESSONS)
        self.assertEqual(sorted(texts), ["L108", "L29"])
        self.assertEqual(texts["L29"],
                         "Check every exit path closes the handle.")
        self.assertEqual(len(texts["L108"]), output_mod.LESSON_TEXT_CHARS)
        self.assertTrue(texts["L108"].endswith("..."))

    def test_the_report_lists_them_in_id_order(self):
        payload, scope = _payload("matches the L29 class, see L108")
        payload["lesson_texts"] = output_mod.cited_lessons(payload, LESSONS)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn("## Lessons cited", md)
        section = md.split("## Lessons cited", 1)[1]
        self.assertLess(section.index("- L29: Check every exit path"),
                        section.index("- L108: xxx"))
        self.assertNotIn("L12", section)

    def test_no_section_without_a_cited_id(self):
        payload, scope = _payload("a plain title")
        self.assertEqual(output_mod.cited_lessons(payload, LESSONS), {})
        payload["lesson_texts"] = {"L29": "unused"}
        md = output_mod.render_markdown(payload, [], scope)
        self.assertNotIn("## Lessons cited", md)

    def test_bad_lessons_are_skipped(self):
        payload, _scope_ = _payload("the L29 class")
        self.assertEqual(output_mod.cited_lessons(
            payload, [None, "L29", {"id": None}, {"id": "L29"}]),
            {"L29": ""})


if __name__ == "__main__":
    unittest.main()
