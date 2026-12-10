"""#220: a scope of far more files than max_scope_files is refused before
any engine call, unless --force."""

import io
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from tests.test_fetch_scope_timing import (_chdir_init, _commit,
                                           _empty_engines, _git, _make_repo,
                                           _write_config_canary)


class ScopeSizeGuardTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        for number in range(1, 5):
            _commit(self.repo, "f%d.py" % number, "feat = %d\n" % number)
        _chdir_init(self.repo)

    def _review(self, limit, **kwargs):
        from radarhound.review import run_review

        _write_config_canary(self.repo, "max_scope_files = %d\n" % limit)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines(), **kwargs)
        return info, err.getvalue()

    def test_more_files_than_the_limit_is_refused_with_exit_2(self):
        with self.assertRaises(SystemExit) as raised:
            self._review(3)
        self.assertEqual(raised.exception.code, 2)

    def test_the_refusal_says_the_size_and_the_ways_out(self):
        from radarhound.review import run_review

        _write_config_canary(self.repo, "max_scope_files = 3\n")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                self.assertRaises(SystemExit):
            run_review(repo=self.repo, base="main", head="feat",
                       engines=_empty_engines())
        text = err.getvalue()
        self.assertIn("4 files", text)
        self.assertIn("max_scope_files (3)", text)
        self.assertIn("--force", text)

    def test_force_reviews_it(self):
        info, _err = self._review(3, force=True)
        self.assertTrue(info["json"])

    def test_the_limit_itself_is_allowed(self):
        info, _err = self._review(4)
        self.assertTrue(info["json"])

    def test_zero_turns_the_guard_off(self):
        info, _err = self._review(0)
        self.assertTrue(info["json"])

    def test_a_dry_run_is_never_refused(self):
        info, _err = self._review(3, dry_run=True)
        self.assertIsNotNone(info)

    def test_a_refusal_makes_no_engine_call(self):
        engines = _empty_engines()
        _write_config_canary(self.repo, "max_scope_files = 3\n")
        from radarhound.review import run_review

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                run_review(repo=self.repo, base="main", head="feat",
                           engines=engines)
        self.assertEqual(engines["fake"].calls, [])

    def test_the_refusal_offers_base_for_a_local_review(self):
        from radarhound.review import run_review

        _write_config_canary(self.repo, "max_scope_files = 3\n")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            with self.assertRaises(SystemExit):
                run_review(repo=self.repo, base="main", head="feat",
                           engines=_empty_engines())
        self.assertIn("--base", err.getvalue())

    def test_a_saved_review_of_a_large_range_is_still_returned(self):
        first, _err = self._review(3, force=True)
        self.assertTrue(first["json"])
        info, _err = self._review(3, full=True)
        self.assertTrue(info.get("already_reviewed"))

    def test_the_default_limit_is_500_and_the_template_shows_it(self):
        from radarhound import config as config_mod

        self.assertEqual(config_mod.default_config().max_scope_files, 500)
        self.assertRegex(config_mod.DEFAULT_TOML,
                         r"(?m)^\s*#?\s*max_scope_files\s*=\s*500")

    def test_the_cli_passes_force_on(self):
        from radarhound import cli

        for argv, expected in ((["review"], False),
                               (["review", "--force"], True)):
            with mock.patch("radarhound.review.run_review",
                            return_value={}) as run:
                with redirect_stdout(io.StringIO()):
                    with redirect_stderr(io.StringIO()):
                        cli.main(argv)
            self.assertIs(run.call_args.kwargs["force"], expected)


if __name__ == "__main__":
    unittest.main()
