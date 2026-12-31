"""An infinite number in an engine's answer does not end the run."""

import json
import tempfile
import unittest
from pathlib import Path

from radarhound import distill as distill_mod
from radarhound import eval as eval_mod
from radarhound import gitlab as gitlab_mod
from radarhound import lessons as lessons_mod
from radarhound import review as review_mod
from radarhound.passes import hunt as hunt_mod
from radarhound.passes import questions as questions_mod
from radarhound.passes import verify as verify_mod


class InfiniteNumberTest(unittest.TestCase):
    """json.loads reads 1e999 and Infinity as an infinite float."""

    def _each(self, line, read, expected):
        for number in ("1e999", "-1e999", "Infinity"):
            with self.subTest(number=number):
                self.assertEqual(read(line.replace("9.5", number)), expected)

    def test_a_finding_is_left_out(self):
        finding = dict.fromkeys(hunt_mod.REQUIRED_KEYS, "x")
        finding.update(file="a.py", line_start=3, line_end=3,
                       evidence=["a.py:3"], severity="Major")
        good = json.dumps(finding)
        for key in ("line_start", "line_end"):
            bad = json.dumps(dict(finding, **{key: 9.5}))
            self._each(bad + "\n" + good, lambda text: len(
                hunt_mod.parse_findings(text, ["a.py"])), 1)

    def test_the_number_of_files_read_is_zero(self):
        self._each('{"done": true, "files_read": 9.5}',
                   hunt_mod.files_read_from_output, 0)

    def test_a_question_is_left_out(self):
        line = json.dumps({"file": "a.py", "line": 9.5, "q": "Why?",
                           "risk": 3})
        good = line.replace("9.5", "4")
        self._each(line + "\n" + good, lambda text: [
            item["line"] for item in
            questions_mod.parse_questions(text, ["a.py"], 6)], [4])

    def test_a_verdict_is_left_out(self):
        self._each('{"index": 9.5, "verdict": "REFUTED", "why": "no"}',
                   lambda text: verify_mod.parse_verdicts(text, 1)[0][
                       "verdict"], "UNSURE")

    def test_a_match_of_the_answer_key_is_a_miss(self):
        # A line about no key of the list is no match line at all.
        for line, found in (
                ('{"key": 9.5, "rh": 0, "match": "same"}', {}),
                ('{"key": 0, "rh": 9.5, "match": "same"}',
                 {0: (None, "miss")})):
            self._each(line, lambda text: eval_mod.parse_eval_matches(
                text, 1, 1), found)

    def test_a_match_of_a_bot_comment_is_left_out(self):
        for line in ('{"cr": 9.5, "rh": 0}', '{"cr": 0, "rh": 9.5}'):
            self._each(line, lambda text: gitlab_mod.parse_matches(
                text, 1, 1), {})

    def test_a_distilled_index_is_refused(self):
        self._each("[9.5]", lambda text: distill_mod._valid_indexes(
            json.loads(text), 1), None)

    def test_the_count_of_a_lesson_starts_again(self):
        with tempfile.TemporaryDirectory(prefix="rh-test-infinite-") as folder:
            path = lessons_mod.lessons_path(folder)
            path.parent.mkdir(parents=True)
            names = ("hits", "accepted", "declined", "miss_catches")
            for number in ("1e999", "-1e999", "Infinity"):
                with self.subTest(number=number):
                    path.write_text(
                        '{"id": "L1", "kind": "check", "text": "x", %s}' % (
                            ", ".join('"%s": %s' % (name, number)
                                      for name in names)), encoding="utf-8")
                    lessons_mod.regenerate_md(folder)
                    lessons_mod.count_with(
                        folder, {("L1", "accepted"): 1,
                                 ("L1", "declined"): -1}, list)
                    [lesson] = lessons_mod.load_lessons(folder)
                    self.assertEqual(
                        [lesson[name] for name in names], [0, 1, 0, 0])

    def test_a_token_count_or_a_cost_counts_as_zero(self):
        with tempfile.TemporaryDirectory(prefix="rh-test-infinite-") as folder:
            calls = Path(folder) / "calls.jsonl"
            rows = ['{"review_id": "r", "in_tokens": %s, "cost_usd": %s}' % (
                number, number) for number in ("1e999", "NaN", "7.0")]
            calls.write_text("\n".join(rows), encoding="utf-8")
            totals = review_mod._token_totals(calls, "r")
        self.assertEqual((totals["in"], totals["cost_usd"]), (7, 7.0))


if __name__ == "__main__":
    unittest.main()
