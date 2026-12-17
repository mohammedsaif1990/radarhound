"""#321: an incomplete review does not move the last-reviewed head."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout

from radarhound.engines import EngineResult
from radarhound.engines.fake import FakeEngine
from tests.test_fetch_scope_timing import (_chdir_init, _commit,
                                           _empty_engines, _git,
                                           _make_repo,
                                           _write_config_canary)


class _FailingEngine(FakeEngine):
    def run(self, task, workdir, tools, model=None, effort=None,
            task_name=None):
        return EngineResult(text="", seconds=0.0, rc=1)


class IncompleteStateTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.head = _commit(self.repo, "f.py", "feat = 1\n")
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def _review(self, engines):
        from radarhound.review import run_review

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return run_review(repo=self.repo, base="main", head="feat",
                              engines=engines)

    def _state(self):
        path = self.repo / ".radarhound" / "state.json"
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def test_an_incomplete_review_does_not_store_the_head(self):
        info = self._review({"fake": _FailingEngine()})
        self.assertEqual(info["status"], "incomplete")
        self.assertNotIn(self.head, self._state().values())

    def test_the_plain_rerun_after_an_incomplete_review_runs(self):
        self._review({"fake": _FailingEngine()})
        try:
            info = self._review(_empty_engines())
        except SystemExit as exc:
            self.fail("the re-run was refused: %s" % (exc,))
        self.assertEqual(info["status"], "reviewed")
        self.assertIn(self.head, self._state().values())

    def test_a_reviewed_run_still_stores_the_head(self):
        info = self._review(_empty_engines())
        self.assertEqual(info["status"], "reviewed")
        self.assertIn(self.head, self._state().values())


if __name__ == "__main__":
    unittest.main()
