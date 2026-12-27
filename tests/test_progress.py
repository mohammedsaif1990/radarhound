"""#437: a long review prints a line every few minutes while it runs."""

import io
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

from radarhound import progress
from tests import test_rerun_command as rerun


class _Out(io.StringIO):
    """A stderr that says when a line came, and can fail like a closed
    one."""

    def __init__(self, error=None):
        super().__init__()
        self.error = error
        self.came = threading.Event()

    def write(self, text):
        self.came.set()
        if self.error is not None:
            raise self.error
        return super().write(text)


class ProgressTest(unittest.TestCase):
    def test_the_line_names_the_time_and_the_step(self):
        with mock.patch.object(progress.time, "monotonic",
                               side_effect=[100.0, 160.0, 500.0]):
            with progress.Progress() as running:
                self.assertEqual(
                    running.line(),
                    "radarhound: still running after 1 minute")
                progress.note("hunt", 3, 9)
                self.assertEqual(
                    running.line(), "radarhound: still running after 6 "
                    "minutes (hunt: 3 of 9 engine calls done)")

    def test_the_line_comes_by_itself_until_the_review_ends(self):
        err = _Out()
        with redirect_stderr(err):
            with progress.Progress(interval=0.01) as running:
                self.assertTrue(err.came.wait(20))
                thread = running._thread
            self.assertFalse(thread.is_alive())
        self.assertIn("radarhound: still running after 0 minutes\n",
                      err.getvalue())

    def test_a_closed_stderr_ends_only_the_lines(self):
        for error in (ValueError("I/O operation on closed file"),
                      OSError("broken pipe")):
            with self.subTest(error):
                err = _Out(error)
                with redirect_stderr(err), \
                        mock.patch("threading.excepthook") as crashed:
                    with progress.Progress(interval=0.01) as running:
                        self.assertTrue(err.came.wait(20))
                        running._thread.join(20)
                        self.assertFalse(running._thread.is_alive())
                self.assertFalse(crashed.called)

    def test_a_review_counts_the_calls_of_each_step(self):
        seen = []

        def reached(state):
            """Whether the count gets there while this call still runs."""
            until = time.monotonic() + 20
            while progress._ACTIVE.state != state:
                if time.monotonic() > until:
                    return
                time.sleep(0.01)
            seen.append(state)

        def answer(task, *_):
            if "lines plus the last one" in task:
                seen.append(progress._ACTIVE.state)
                return "".join(
                    '{"q": "it prints", "file": "code.py", "line": %d, '
                    '"risk": 5, "lens": "state", "look_at": []}\n' % line
                    for line in (1, 9)) + '{"done": true}'
            if task.startswith("## Findings under review"):
                if "It ends" in task:
                    reached(("verify", 1, 2))
                return '{"index": 0, "verdict": "CONFIRMED", "why": "yes"}'
            last = "At: code.py:9" in task
            if last:
                reached(("probe", 1, 2))
            return ('{"severity": "Major", "category": "%s", "file": '
                    '"code.py", "line_start": %d, "line_end": %d, "title": '
                    '"%s", "body": "b", "trigger": "t", "evidence": '
                    '["code.py:1"]}\n'
                    '{"done": true, "files_read": 1}' % (
                        ("logic", 9, 9, "It ends") if last
                        else ("tests", 1, 1, "It prints")))

        case = rerun.ReportCommandTest()
        self.addCleanup(case.doCleanups)
        repo = case._repo()
        (repo / "code.py").write_text("print('hi')\n" * 9, encoding="utf-8")
        rerun._git(repo, "commit", "-am", "print more")
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'ask_engine = "fake"\nhunt_mode = "questions"\n'
            'triage_engine = ""\nparallel = 2\nprobe_group_max = 1\n'
            'code_lines_deep = 1\n', encoding="utf-8")
        ended = []
        real = progress.clear

        def clear():
            ended.append(progress._ACTIVE.state)
            real()
            ended.append(progress._ACTIVE.state)

        with mock.patch.object(progress, "clear", clear):
            info, _text = case._review(repo, answer=answer)
        self.assertEqual(info["status"], "reviewed")
        self.assertEqual(seen, [("ask", 0, 1), ("probe", 1, 2),
                                ("verify", 1, 2)])
        self.assertEqual(ended, [("ask", 1, 1), None, ("probe", 2, 2), None,
                                 ("verify", 1, 2), None])
        self.assertIsNone(progress._ACTIVE)


if __name__ == "__main__":
    unittest.main()
