"""An infinite number in an engine's answer does not end the run."""

import json
import unittest

from radarhound import distill as distill_mod
from radarhound import eval as eval_mod
from radarhound import gitlab as gitlab_mod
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
        for line in ('{"key": 9.5, "rh": 0, "match": "same"}',
                     '{"key": 0, "rh": 9.5, "match": "same"}'):
            self._each(line, lambda text: eval_mod.parse_eval_matches(
                text, 1, 1), {0: (None, "miss")})

    def test_a_match_of_a_bot_comment_is_left_out(self):
        for line in ('{"cr": 9.5, "rh": 0}', '{"cr": 0, "rh": 9.5}'):
            self._each(line, lambda text: gitlab_mod.parse_matches(
                text, 1, 1), {})

    def test_a_distilled_index_is_refused(self):
        self._each("[9.5]", lambda text: distill_mod._valid_indexes(
            json.loads(text), 1), None)


if __name__ == "__main__":
    unittest.main()
