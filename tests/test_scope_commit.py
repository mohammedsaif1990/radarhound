"""--scope commit (#286): review only the head commit."""

import io
import os
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from tests.test_fetch_scope_timing import _commit, _git, _make_repo


class ScopeCommitTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        old = os.getcwd()
        os.chdir(str(self.repo))
        self.addCleanup(os.chdir, old)

    def _cli(self, *argv):
        from radarhound.cli import main as cli_main

        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
                "radarhound.review.run_review",
                return_value={}) as run:
            try:
                code = cli_main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, run, err.getvalue()

    def test_parser_accepts_scope_commit(self):
        from radarhound.cli import build_parser

        self.assertEqual(
            build_parser().parse_args(
                ["review", "--scope", "commit"]).scope, "commit")

    def test_scope_commit_reviews_only_the_head_commit(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "f = 1\n")
        parent = _commit(self.repo, "g.py", "g = 1\n")
        head = _commit(self.repo, "h.py", "h = 1\n")
        code, run, err = self._cli(
            "review", "--scope", "commit", "--head", "feat")
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["base"], parent)
        self.assertIs(run.call_args.kwargs["full"], True)
        self.assertIsNone(run.call_args.kwargs["scope_choice"])
        self.assertEqual(run.call_args.kwargs["head"], "feat")
        self.assertIn(
            "radarhound: --scope commit reviews %s against its parent %s"
            % (head[:7], parent[:7]), err)

    def test_scope_commit_refuses_another_range(self):
        _commit(self.repo, "f.py", "f = 1\n")
        for argv in (("--base", "main"), ("--mr", "5"), ("--pr", "7")):
            code, run, err = self._cli(
                "review", "--scope", "commit", *argv)
            self.assertEqual(code, 2)
            self.assertEqual(run.call_count, 0)
            self.assertIn(
                "--scope commit cannot be used with %s" % argv[0], err)

    def test_scope_commit_on_a_root_commit_exits_2(self):
        code, run, err = self._cli("review", "--scope", "commit")
        self.assertEqual(code, 2)
        self.assertEqual(run.call_count, 0)
        self.assertIn(
            "radarhound: --scope commit needs a head commit with a parent",
            err)
        code, run, err = self._cli("review", "--scope", "latest")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            run.call_args.kwargs["scope_choice"], "latest")
        self.assertIsNone(run.call_args.kwargs["base"])

    def test_docs_name_scope_commit(self):
        root = Path(__file__).resolve().parent.parent
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn(
            "rh review --scope commit reviews only the head commit, "
            "against its first parent",
            " ".join(changelog.split()))
        self.assertIn("rh review --scope commit", readme)


if __name__ == "__main__":
    unittest.main()
