"""#244: an engine call that failed while the computer slept is run again."""

import contextlib
import io
import unittest

from radarhound import sleepwatch
from radarhound.engines import EngineResult
from radarhound.engines.template import TemplateEngine, shipped_default


class _Watch:
    """A sleep watch whose total the test engine grows."""

    def __init__(self):
        self.slept = 0.0
        self.budget = None

    def slept_seconds(self):
        return self.slept


class _Engine(TemplateEngine):
    """A template engine whose single runs come from a list."""

    def __init__(self, results, watch=None, sleep_on=()):
        super().__init__("claude", shipped_default("claude"))
        self.results = list(results)
        self.watch = watch
        self.sleep_on = set(sleep_on)
        self.runs = 0

    def _run_once(self, task, workdir, tools, model=None, effort=None,
                  task_name=None):
        self.runs += 1
        if self.watch is not None and self.runs in self.sleep_on:
            self.watch.slept += 900.0
        return self.results.pop(0)


_TIMEOUT = EngineResult(text="", rc=124, stderr_tail="secret detail")
_OK = EngineResult(text="answer", rc=0)


class _WatchCase(unittest.TestCase):
    def setUp(self):
        self._saved = sleepwatch._ACTIVE
        self.watch = _Watch()
        sleepwatch._ACTIVE = self.watch

    def tearDown(self):
        sleepwatch._ACTIVE = self._saved

    def _run(self, engine):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = engine.run("task", ".", tools=False)
        return result, err.getvalue()


class SleepRetryTest(_WatchCase):
    def test_a_call_that_timed_out_across_a_sleep_is_run_again(self):
        engine = _Engine([_TIMEOUT, _OK], self.watch, sleep_on={1})
        result, err = self._run(engine)
        self.assertEqual(engine.runs, 2)
        self.assertIs(result, _OK)
        self.assertIn("a call to engine 'claude' failed (timed out) after "
                      "the computer slept while it ran; running it again",
                      err)
        self.assertNotIn("secret detail", err)

    def test_an_empty_answer_across_a_sleep_is_run_again(self):
        empty = EngineResult(text="  ", rc=0)
        engine = _Engine([empty, _OK], self.watch, sleep_on={1})
        result, _ = self._run(engine)
        self.assertEqual(engine.runs, 2)
        self.assertIs(result, _OK)

    def test_a_failure_without_a_sleep_is_not_run_again(self):
        engine = _Engine([_TIMEOUT, _OK], self.watch)
        result, err = self._run(engine)
        self.assertEqual(engine.runs, 1)
        self.assertIs(result, _TIMEOUT)
        self.assertEqual(err, "")

    def test_a_sleep_before_the_call_is_not_the_call_s(self):
        self.watch.slept = 900.0
        engine = _Engine([_TIMEOUT, _OK], self.watch)
        _, _ = self._run(engine)
        self.assertEqual(engine.runs, 1)

    def test_an_answer_across_a_sleep_is_kept(self):
        engine = _Engine([_OK, _OK], self.watch, sleep_on={1})
        result, _ = self._run(engine)
        self.assertEqual(engine.runs, 1)
        self.assertIs(result, _OK)

    def test_it_is_run_again_once_only(self):
        engine = _Engine([_TIMEOUT, _TIMEOUT, _OK], self.watch,
                         sleep_on={1, 2})
        result, _ = self._run(engine)
        self.assertEqual(engine.runs, 2)
        self.assertEqual(result.rc, 124)

    def test_without_a_watch_nothing_is_run_again(self):
        sleepwatch._ACTIVE = None
        engine = _Engine([_TIMEOUT, _OK])
        result, _ = self._run(engine)
        self.assertEqual(engine.runs, 1)
        self.assertIs(result, _TIMEOUT)


class RetryBudgetTest(_WatchCase):
    """#244 review: the run again is held to the budget and counted, and
    the first try's usage is kept."""

    def test_the_run_again_is_counted_in_the_budget(self):
        from radarhound.budget import Budget

        self.watch.budget = Budget(10, 30)
        engine = _Engine([_TIMEOUT, _OK], self.watch, sleep_on={1})
        result, _ = self._run(engine)
        self.assertIs(result, _OK)
        self.assertEqual(self.watch.budget.calls_made, 1)

    def test_a_spent_budget_stops_the_run_again(self):
        from radarhound.budget import Budget

        budget = Budget(1, 30)
        budget.note_call()
        self.watch.budget = budget
        engine = _Engine([_TIMEOUT, _OK], self.watch, sleep_on={1})
        result, err = self._run(engine)
        self.assertEqual(engine.runs, 1)
        self.assertIs(result, _TIMEOUT)
        self.assertIn("not run again: max_calls_per_review reached (1)", err)
        self.assertEqual(budget.calls_made, 1)

    def test_the_first_try_s_usage_is_added_to_the_second(self):
        first = EngineResult(text="", rc=2,
                             usage={"input": 10, "cost_usd": 0.5,
                                    "cache_read": 4})
        second = EngineResult(text="answer", rc=0,
                              usage={"input": 1, "output": 7,
                                     "cost_usd": 0.25})
        engine = _Engine([first, second], self.watch, sleep_on={1})
        result, _ = self._run(engine)
        self.assertEqual(result.usage, {"input": 11, "output": 7,
                                        "cost_usd": 0.75, "cache_read": 4})

    def test_usage_from_the_first_try_only_is_kept(self):
        first = EngineResult(text="", rc=2, usage={"input": 10})
        second = EngineResult(text="answer", rc=0)
        engine = _Engine([first, second], self.watch, sleep_on={1})
        result, _ = self._run(engine)
        self.assertEqual(result.usage, {"input": 10})


class CurrentWatchTest(unittest.TestCase):
    def test_the_running_watch_is_current_and_cleared_after(self):
        saved = sleepwatch._ACTIVE
        sleepwatch._ACTIVE = None
        try:
            with sleepwatch.SleepWatch(interval=0.01) as watch:
                self.assertIs(sleepwatch.current(), watch)
            self.assertIsNone(sleepwatch.current())
        finally:
            sleepwatch._ACTIVE = saved


if __name__ == "__main__":
    unittest.main()
