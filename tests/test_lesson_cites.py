"""Lesson ids a report cites are listed with their text (#226)."""

import os
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound import resume as resume_mod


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

    def test_ids_after_a_newline_or_joined_by_a_slash_or_dash(self):
        # #233 review: the payload was scanned as JSON, where a newline is
        # "\\n", so an id starting a line was missed; "L29/L108" and
        # "L29-L30" were missed by the lookarounds.
        payload, _scope_ = _payload("First line.\nL29 class")
        payload["findings"][0]["body"] = "see L108/L12 and L7-L29"
        self.assertEqual(sorted(output_mod.cited_lessons(payload, LESSONS)),
                         ["L108", "L12", "L29", "L7"])

    def test_line_anchors_are_not_lesson_ids(self):
        self.assertEqual(output_mod.lesson_ids_in(
            "a.py:L7, x.py#L12-L29, x.py#L12-29, the L108 class, L7x, "
            "v1.L29"), {"L108"})

    def test_the_report_leaves_out_ids_shown_only_as_line_anchors(self):
        payload, scope = _payload("matches the L29 class, see a.py:L7")
        payload["lesson_texts"] = {"L29": "t29", "L7": "t7"}
        section = output_mod.render_markdown(payload, [], scope).split(
            "## Lessons cited", 1)[1]
        self.assertIn("- L29: t29", section)
        self.assertNotIn("L7", section)

    def test_a_bad_lesson_texts_value_is_ignored(self):
        payload, scope = _payload("matches the L29 class")
        for bad in (["L29"], "L29", None):
            payload["lesson_texts"] = bad
            self.assertNotIn("## Lessons cited",
                             output_mod.render_markdown(payload, [], scope))

    def test_no_section_without_a_cited_id(self):
        payload, scope = _payload("a plain title")
        self.assertEqual(output_mod.cited_lessons(payload, LESSONS), {})
        payload["lesson_texts"] = {"L29": "unused"}
        md = output_mod.render_markdown(payload, [], scope)
        self.assertNotIn("## Lessons cited", md)

    def test_a_fact_shows_its_day_at_the_finding_and_in_the_list(self):
        lessons = [
            {"id": "L29", "kind": "fact", "text": "Required everywhere.",
             "created": "2026-11-02T10:00:00"},
            {"id": "L30", "kind": "fact", "text": "No day."},
            {"id": "L31", "kind": "check", "text": "A check.",
             "created": "2026-11-02T10:00:00"},
            {"id": "L32", "kind": "fact", "text": "Not cited."}]
        payload, scope = _payload("contradicts L29, L30 and L31")
        texts = output_mod.cited_lessons(payload, lessons)
        payload["lesson_texts"] = texts
        payload["lesson_facts"] = output_mod.fact_dates(
            texts, lessons + ["L29"])
        finding, section = output_mod.render_markdown(
            payload, [], scope).split("## Lessons cited", 1)
        self.assertIn(
            "\nCites: L29, a fact of 2026-11-02: Required everywhere.\n"
            "Cites: L30, a fact of an unknown day: No day.\n\n", finding)
        self.assertEqual(finding.count("Cites: "), 2)
        self.assertIn("- L29 (fact of 2026-11-02): Required everywhere.\n"
                      "- L30 (fact of an unknown day): No day.\n"
                      "- L31: A check.\n", section)
        self.assertIn("rh lessons replace <id>", section)

    def test_the_day_is_the_day_of_the_reader(self):
        for clock in ((0, 30), (23, 30)):
            here = datetime(2026, 11, 2, *clock).astimezone()
            stamp = here.astimezone(timezone.utc).isoformat()
            self.assertEqual(output_mod.local_day(stamp), "2026-11-02")
        for stamp in (None, "", "soon", 7):
            self.assertEqual(output_mod.local_day(stamp), "")

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_the_day_west_of_utc_is_the_day_before(self):
        old = os.environ.get("TZ")

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

        self.addCleanup(restore)
        os.environ["TZ"] = "EST+5"
        time.tzset()
        # 02:00 UTC is 21:00 of the day before, five hours west.
        self.assertEqual(output_mod.local_day("2026-11-02T02:00:00+00:00"),
                         "2026-11-01")

    def test_a_retired_fact_or_an_odd_id_breaks_nothing(self):
        facts = [{"id": lesson_id, "kind": "fact", "retired": retired,
                  "created": "2026-11-02"}
                 for lesson_id, retired in (
                     ("L1", False), ("L2", "replaced by L3"), (["L4"], False),
                     (None, False))]
        self.assertEqual(
            output_mod.fact_dates({"L1": "a", "L2": "b"}, facts),
            {"L1": "2026-11-02"})

    def test_a_resumed_review_shows_the_day_too(self):
        source = _payload("contradicts L29")[0]
        source["lesson_facts"] = {"L7": "2020-01-01"}
        merged = resume_mod.merge_payload(
            source, {}, "rid2", "9.9.9",
            [{"id": "L29", "kind": "fact", "text": "t29",
              "created": "2026-11-02T10:00:00"}])
        self.assertEqual(merged["lesson_texts"], {"L29": "t29"})
        self.assertEqual(merged["lesson_facts"], {"L29": "2026-11-02"})

    def test_a_resumed_review_shows_no_day_of_a_retired_fact(self):
        source, scope = _payload("contradicts L29")
        source["lesson_facts"] = {"L29": "2026-11-02"}
        merged = resume_mod.merge_payload(
            source, {}, "rid2", "9.9.9",
            [{"id": "L29", "kind": "fact", "text": "t29",
              "retired": "replaced by L30",
              "created": "2026-11-02T10:00:00"}])
        self.assertEqual(merged["lesson_texts"], {"L29": "t29"})
        self.assertEqual(merged["lesson_facts"], {})
        text = output_mod.render_markdown(merged, [], scope)
        self.assertIn("- L29: t29", text)
        self.assertNotIn("Cites: ", text)
        self.assertNotIn("rh lessons replace", text)

    def test_no_hint_without_a_fact(self):
        payload, scope = _payload("matches the L29 class")
        payload["lesson_texts"] = {"L29": "t29"}
        for facts in ({}, None, ["L29"], {"L30": "2026-11-02"}):
            payload["lesson_facts"] = facts
            text = output_mod.render_markdown(payload, [], scope)
            self.assertIn("- L29: t29", text)
            self.assertNotIn("rh lessons replace", text)
            self.assertNotIn("Cites: ", text)

    def test_the_posted_comment_names_the_day_but_not_the_words(self):
        payload = _payload("contradicts L108 and L29")[0]
        payload["findings"][0]["trigger"] = "as L7 says, see L40"
        payload["lesson_texts"] = {
            "L7": "t7", "L29": "t29", "L30": "t30", "L108": "t108"}
        payload["lesson_facts"] = {"L29": "2026-11-02", "L108": ""}
        body = github_mod.comment_body(payload, "o/r", "a" * 40)
        self.assertIn(
            "\n\n_Cites lessons that the reviewer keeps for this project: "
            "L7, L29 (a fact of 2026-11-02), L108 (a fact of an unknown "
            "day)._", body)
        for words in ("t7", "t29", "t108", "L30"):
            self.assertNotIn(words, body)
        for texts, facts in ((None, {}), (["L29"], {}), ({}, None),
                             ({"L30": "t30"}, ["L30"])):
            payload["lesson_texts"], payload["lesson_facts"] = texts, facts
            self.assertNotIn("Cites lessons", github_mod.comment_body(payload))
        payload["lesson_texts"], payload["lesson_facts"] = {"L29": ""}, ["L29"]
        self.assertIn("for this project: L29._",
                      github_mod.comment_body(payload))

    def test_bad_lessons_are_skipped(self):
        payload, _scope_ = _payload("the L29 class")
        self.assertEqual(output_mod.cited_lessons(
            payload, [None, "L29", {"id": None}, {"id": "L29"}]),
            {"L29": ""})


class ReviewStoresLessonTextsTest(unittest.TestCase):
    def test_a_review_whose_verdict_cites_a_lesson_lists_it(self):
        import io
        import json
        import os
        import shutil
        from contextlib import redirect_stderr, redirect_stdout
        from pathlib import Path

        from radarhound import engines as engines_mod
        from radarhound import lessons as lessons_mod
        from radarhound import review as review_mod
        from radarhound.cli import main
        from radarhound.engines.fake import FakeEngine
        from tests.test_init_discovery import (
            ASK_JSONL, _commit, _git, _make_repo, _pass_entry)

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})
        probe = "\n".join([
            json.dumps({"no_defect": True,
                        "why": "guarded;\nL1 covers this retry",
                        "evidence": ["a.py:3"]}),
            json.dumps({"done": True, "files_read": 1}),
        ])

        def _hunt_respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            return probe

        opus = FakeEngine(responses={"*": ASK_JSONL})
        hunt = FakeEngine(responses=_hunt_respond)
        engines_mod.register("claude-opus", opus)
        self.addCleanup(engines_mod.unregister, "claude-opus")
        engines_mod.register("fake", hunt)
        self.addCleanup(engines_mod.unregister, "fake")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\ntriage_engine = ""\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", hunt),
                        "claude-opus": _pass_entry("claude-opus", opus)}),
            encoding="utf-8")
        lesson = lessons_mod.add_lesson(
            repo, "fact", [], "A retry must not re-send a row.")
        self.assertEqual(lesson["id"], "L1")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=repo, engines={"fake": hunt, "claude-opus": opus})
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload.get("lesson_texts"),
                         {"L1": "A retry must not re-send a row."})
        day = output_mod.local_day(lesson["created"])
        self.assertEqual(payload.get("lesson_facts"), {"L1": day})
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("- L1 (fact of %s): A retry must not re-send a row."
                      % day, md)


if __name__ == "__main__":
    unittest.main()
