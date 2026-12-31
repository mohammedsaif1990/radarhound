"""The severity headings count only what the change introduced."""

import unittest

from radarhound import output as output_mod
from radarhound.chunking import Chunk
from radarhound.router import Decision
from radarhound.scope import ChangedFile, Scope


def _finding(title, kind, origin, severity, **extra):
    finding = {
        "title": title, "kind": kind, "origin": origin,
        "severity": severity, "severity_raw": severity,
        "file": "tests/test_app.py" if kind == "test" else "app.py",
        "line_start": 7, "line_end": 7, "body": "Body.",
        "verdict": "CONFIRMED", "fp": "fp-" + title.replace(" ", "-"),
        "call": "separate task" if origin == "pre-existing" else "fix now",
    }
    finding.update(extra)
    return finding


def _render(findings, pre_existing="on"):
    scope = Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path="app.py", added=5, deleted=0, status="M")],
    )
    chunks = [Chunk(files=["app.py"], diff_lines=5)]
    payload = output_mod.build_payload(
        "r1", scope, Decision(review=True, depth="deep", reason="review: x"),
        chunks, findings, [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 1.0,
        status="reviewed", hunt_mode="sweep",
        pre_existing=pre_existing, pre_existing_config="mr",
    )
    return output_mod.render_markdown(payload, chunks, scope)


def _section(text, heading, until):
    return text.split(heading, 1)[1].split(until, 1)[0]


class PreExistingHeadingsTest(unittest.TestCase):
    def test_a_serious_pre_existing_test_finding_is_not_under_major(self):
        text = _render([
            _finding("Old cleanup leak", "test", "pre-existing", "Major"),
            _finding("Old code bug", "code", "pre-existing", "Major"),
        ])
        major = _section(text, "## Major", "## Minor")
        self.assertEqual(major.strip(), "(none)")
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("- Major: Old cleanup leak (tests/test_app.py:7)", pre)
        self.assertIn("- Major: Old code bug (app.py:7)", pre)

    def test_pre_existing_findings_are_ranked_by_severity(self):
        # #230: the one Major came after two Minor ones.
        text = _render([
            _finding("Old minor one", "code", "pre-existing", "Minor"),
            _finding("Old minor two", "code", "pre-existing", "Minor"),
            _finding("Old major", "code", "pre-existing", "Major"),
            _finding("Old critical", "code", "pre-existing", "Critical"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        order = [pre.index(title) for title in (
            "Old critical", "Old major", "Old minor one", "Old minor two")]
        self.assertEqual(order, sorted(order))

    def test_a_serious_pre_existing_finding_is_shown_in_full(self):
        text = _render([
            _finding("Old major", "code", "pre-existing", "Major",
                     body="It drops the last row.",
                     trigger="Save two rows."),
            _finding("Old critical", "code", "pre-existing", "Critical",
                     body="It deletes the table."),
            _finding("Old minor", "code", "pre-existing", "Minor",
                     body="A slow loop."),
            _finding("Old known", "code", "pre-existing", "Major",
                     body="Seen before.", repeat_of="r0"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        block = pre.split("### Major: Old major", 1)[1]
        self.assertIn("It drops the last row.", block)
        self.assertIn("Trigger: Save two rows.", block)
        self.assertIn("Verdict: CONFIRMED", block)
        worst = pre.split("### Critical: Old critical", 1)[1]
        self.assertIn("It deletes the table.", worst)
        self.assertEqual(pre.count("### "), 2)
        self.assertNotIn("A slow loop.", pre)
        self.assertNotIn("Seen before.", pre)
        self.assertIn("- Minor: Old minor (app.py:7)", pre)

    def test_the_older_copy_line_stands_once(self):
        text = _render([
            _finding("Old major", "code", "pre-existing", "Major",
                     other_age=["src/a.js:2"]),
            _finding("Old minor", "code", "pre-existing", "Minor",
                     other_age=["src/b.js:3"]),
        ])
        line = "An older copy of the new defect at: `src/%s`."
        self.assertEqual(text.count(line % "a.js:2"), 1)
        self.assertIn(line % "a.js:2",
                      text.split("### Major: Old major", 1)[1])
        self.assertIn("- Minor: Old minor (app.py:7)\n  - "
                      + line % "b.js:3" + "\n", text)

    def test_an_unknown_pre_existing_severity_trails_last(self):
        text = _render([
            _finding("Odd one", "code", "pre-existing", "Info"),
            _finding("Old minor", "code", "pre-existing", "Minor"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertLess(pre.index("Old minor"), pre.index("Odd one"))

    def test_an_introduced_test_finding_stays_under_major(self):
        text = _render([
            _finding("New test never asserts", "test", "introduced", "Major"),
        ])
        self.assertIn("New test never asserts",
                      _section(text, "## Major", "## Minor"))

    def test_a_group_with_one_introduced_member_stays_under_major(self):
        head = _finding("Leak in three tests", "test", "pre-existing", "Major",
                        group=1, group_head=True, group_severity="Major",
                        also=[{"title": "New leak", "origin": "introduced",
                               "severity": "Major",
                               "file": "tests/test_new.py", "line_start": 3}])
        text = _render([head])
        self.assertIn("Leak in three tests",
                      _section(text, "## Major", "## Minor"))

    def test_a_minor_pre_existing_test_finding_stays_in_tests_and_docs(self):
        text = _render([
            _finding("Weak assertion", "test", "pre-existing", "Minor"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        # #61: the empty section points at the one it would contradict.
        self.assertEqual(
            pre.strip(), "None among the findings above; 1 more under "
            "Tests and docs, marked (pre-existing).")
        self.assertIn("Weak assertion (pre-existing)",
                      _section(text, "## Tests and docs", "## Still open"))

    def test_section_counts_the_ones_under_tests_and_docs(self):
        text = _render([
            _finding("Old code bug", "code", "pre-existing", "Major"),
            _finding("Weak assertion", "test", "pre-existing", "Minor"),
            _finding("Stale doc line", "doc", "pre-existing", "Minor"),
            _finding("New weak test", "test", "introduced", "Minor"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("- Major: Old code bug (app.py:7)", pre)
        self.assertIn("2 more under Tests and docs, marked (pre-existing).",
                      pre)

    def test_note_follows_full_blocks_when_pre_existing_is_off(self):
        text = _render([
            _finding("Old cleanup leak", "test", "pre-existing", "Major"),
            _finding("Weak assertion", "test", "pre-existing", "Minor"),
        ], pre_existing="off")
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("### Major: Old cleanup leak", pre)
        self.assertIn("1 more under Tests and docs, marked (pre-existing).",
                      pre)
        self.assertLess(pre.index("Old cleanup leak"),
                        pre.index("1 more under Tests and docs"))

    def test_note_does_not_count_a_major_test_finding_twice(self):
        # A Major pre-existing test finding is listed in this section,
        # not under Tests and docs, so the note leaves it out.
        text = _render([
            _finding("Old cleanup leak", "test", "pre-existing", "Major"),
            _finding("Weak assertion", "test", "pre-existing", "Minor"),
        ])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("- Major: Old cleanup leak (tests/test_app.py:7)", pre)
        self.assertIn("1 more under Tests and docs", pre)
        td = _section(text, "## Tests and docs", "## Still open")
        self.assertNotIn("Old cleanup leak", td)

    def test_no_pointer_without_pre_existing_tests_or_docs(self):
        text = _render([
            _finding("New weak test", "test", "introduced", "Minor")])
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertEqual(pre.strip(), "(none)")

    def test_mixed_group_call_line_says_why_it_stays(self):
        # #61: the head says pre-existing, but a member is new, so the
        # group stays among the change's findings; its Call line says so.
        head = _finding("Old guard missing", "code", "pre-existing", "Major",
                        group=1, group_head=True, group_severity="Major",
                        also=[{"title": "New guard missing",
                               "origin": "introduced", "severity": "Major",
                               "file": "app.py", "line_start": 30}])
        text = _render([head])
        major = _section(text, "## Major", "## Minor")
        self.assertIn("Old guard missing", major)
        self.assertIn("pre-existing (1 similar is from this change)", major)
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertEqual(pre.strip(), "(none)")

    def test_mixed_group_in_tests_and_docs_is_not_marked_pre_existing(self):
        head = _finding("Weak assertions", "test", "pre-existing", "Minor",
                        group=1, group_head=True, group_severity="Minor",
                        also=[{"title": "New weak one",
                               "origin": "introduced", "severity": "Minor",
                               "file": "tests/test_new.py", "line_start": 3}])
        text = _render([head])
        td = _section(text, "## Tests and docs", "## Still open")
        self.assertIn("Weak assertions", td)
        self.assertNotIn("(pre-existing)", td)

    def test_with_pre_existing_off_the_block_is_shown_in_full(self):
        text = _render(
            [_finding("Old cleanup leak", "test", "pre-existing", "Major")],
            pre_existing="off")
        self.assertEqual(_section(text, "## Major", "## Minor").strip(),
                         "(none)")
        pre = _section(text, "## Pre-existing (not from this change)",
                       "## Tests and docs")
        self.assertIn("### Major: Old cleanup leak (tests, pre-existing)", pre)


if __name__ == "__main__":
    unittest.main()
