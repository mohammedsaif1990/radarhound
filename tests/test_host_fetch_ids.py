"""#195: commit ids from the host API are checked before git sees them,
and the host fetch cannot prompt and has a time limit."""

import io
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import github as github_mod
from radarhound import gitlab as gitlab_mod

SHA = "a" * 40


class HostFetchIdsTest(unittest.TestCase):
    def test_a_bad_commit_id_exits_2_before_any_git_call(self):
        cases = [(bad, SHA) for bad in ("--upload-pack=x", "main", "", None)]
        cases.append((SHA, "--upload-pack=x"))
        for base, head in cases:
            err = io.StringIO()
            with mock.patch("radarhound.gitutil.run") as run, \
                    redirect_stderr(err), \
                    self.assertRaises(SystemExit) as raised:
                github_mod.ensure_commits(Path("."), 7, base, head)
            self.assertEqual(raised.exception.code, 2)
            run.assert_not_called()
            self.assertIn("is not a commit id", err.getvalue())

    def test_the_fetch_puts_dash_dash_first_and_cannot_prompt(self):
        calls = []

        def _run(args, cwd=None, env=None, timeout=None):
            calls.append((list(args), env, timeout))
            if args[0] == "config":
                from radarhound.gitutil import GitError
                raise GitError("unset")
            return ""

        have = {"n": 0}

        def _has(root, sha):
            have["n"] += 1
            return have["n"] > 2

        with mock.patch("radarhound.gitutil.run", _run), \
                mock.patch.object(github_mod, "_has_commit", _has):
            github_mod.ensure_commits(Path("."), 7, "b" * 40, SHA)
        fetches = [call for call in calls if call[0][0] == "fetch"]
        self.assertEqual(len(fetches), 1)
        args, env, timeout = fetches[0]
        self.assertEqual(args[:5], ["fetch", "--quiet", "--no-tags", "--",
                                    "origin"])
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(timeout, github_mod.HOST_FETCH_TIMEOUT_S)

    def test_gitlab_fetches_the_same_way(self):
        calls = []

        def _run(args, cwd=None, env=None, timeout=None):
            calls.append((list(args), env, timeout))
            if args[0] == "config":
                from radarhound.gitutil import GitError
                raise GitError("unset")
            return ""

        with mock.patch("radarhound.gitutil.run", _run), \
                mock.patch.object(gitlab_mod, "_has_commit",
                                  side_effect=[False, False, False, True,
                                               True]), \
                mock.patch.object(gitlab_mod, "_fetch_remote",
                                  return_value="origin"):
            gitlab_mod.ensure_mr_commits(Path("."), "g/p", 3, "b" * 40, SHA)
        fetches = [call for call in calls if call[0][0] == "fetch"]
        # The merge request ref, then the base by id (#196 review).
        self.assertEqual([args[-1] for args, _e, _t in fetches],
                         ["refs/merge-requests/3/head", "b" * 40])
        for args, env, timeout in fetches:
            self.assertEqual(args[3], "--")
            self.assertEqual(env["GCM_INTERACTIVE"], "never")
            self.assertEqual(timeout, github_mod.HOST_FETCH_TIMEOUT_S)


if __name__ == "__main__":
    unittest.main()
