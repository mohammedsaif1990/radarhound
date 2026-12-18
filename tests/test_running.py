"""#173: reviews running on this machine, for upgrade steps."""

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import running as running_mod


class RunningTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rh-test-running-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        patcher = mock.patch.dict(
            os.environ, {running_mod.ENV_DIR: str(self.dir)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_registered_review_is_listed_until_it_ends(self):
        path = running_mod.register(Path("/repo"), "--pr 7")
        out = io.StringIO()
        self.assertEqual(running_mod.main(out=out), 1)
        self.assertIn("1 radarhound run in progress:", out.getvalue())
        self.assertIn("pid %d since" % os.getpid(), out.getvalue())
        self.assertIn("(--pr 7)", out.getvalue())
        running_mod.unregister(path)
        out = io.StringIO()
        self.assertEqual(running_mod.main(out=out), 0)
        self.assertIn("no radarhound review or distillation is running",
                      out.getvalue())

    def test_a_dead_review_is_removed_and_not_listed(self):
        from radarhound.review import _lock_host

        dead = self.dir / "1-1.json"
        dead.write_text(json.dumps({"pid": 1, "host": _lock_host(),
                                    "started": 0, "repo": "/r"}),
                        encoding="utf-8")
        with mock.patch("radarhound.review._pid_running",
                        return_value=False):
            self.assertEqual(running_mod.live(), [])
        self.assertFalse(dead.exists())

    def test_an_old_or_malformed_file_does_not_block_for_good(self):
        # #191 review: a reboot changes the host id, so the pid check
        # cannot remove the file; its age limit does.
        old = self.dir / "2-2.json"
        old.write_text(json.dumps({"pid": 2, "host": "another boot",
                                   "started": 1000.0, "limit_s": 60,
                                   "repo": "/r"}), encoding="utf-8")
        odd = self.dir / "3-3.json"
        odd.write_text(json.dumps({"pid": 3, "host": "elsewhere",
                                   "started": "yesterday", "repo": "/r"}),
                       encoding="utf-8")
        running_mod.register(Path("/repo"))
        items = running_mod.live()
        self.assertFalse(old.exists())
        self.assertFalse(odd.exists())
        self.assertEqual([item["pid"] for item in items], [os.getpid()])

    def test_a_distillation_is_listed_while_it_runs(self):
        from radarhound import distill as distill_mod

        seen = {}

        def _impl(*a, **k):
            seen["targets"] = [item["target"] for item in running_mod.live()]
            return {}

        with mock.patch.object(distill_mod, "_run_distillation", _impl):
            distill_mod.run_distillation(Path("."))
        self.assertEqual(seen["targets"], ["distilling lessons"])
        self.assertEqual(running_mod.live(), [])

    def test_the_cli_exits_1_while_a_run_is_listed_and_checks_timeout(self):
        from contextlib import redirect_stderr, redirect_stdout

        from radarhound.cli import main

        path = running_mod.register(Path("/repo"))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["running"]), 1)
        running_mod.unregister(path)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["running"]), 0)
        for bad in ("nan", "inf", "-5"):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as raised:
                main(["running", "--wait", "--timeout", bad])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("is not a number of minutes", err.getvalue())

    def test_wait_returns_when_the_review_ends_or_times_out(self):
        path = running_mod.register(Path("/repo"))
        calls = []

        def _sleep(seconds):
            calls.append(seconds)
            running_mod.unregister(path)

        out = io.StringIO()
        with mock.patch("time.sleep", _sleep):
            self.assertEqual(running_mod.main(wait=True, out=out,
                                              poll_s=1), 0)
        self.assertEqual(calls, [1])
        running_mod.register(Path("/repo"))
        out = io.StringIO()
        self.assertEqual(running_mod.main(wait=True, timeout_min=0,
                                          out=out), 1)
        self.assertIn("still running after 0 min", out.getvalue())

    def test_a_review_registers_while_it_runs(self):
        from radarhound import review as review_mod

        seen = {}

        def _impl(**kwargs):
            seen["live"] = running_mod.live()
            return {}

        repo = Path(tempfile.mkdtemp(prefix="rh-test-running-repo-"))
        self.addCleanup(shutil.rmtree, str(repo), True)
        (repo / ".git").mkdir()
        with mock.patch.object(review_mod, "_run_review_impl", _impl), \
                mock.patch("radarhound.project.find_root",
                           return_value=repo):
            review_mod.run_review(repo=repo)
        self.assertEqual(len(seen["live"]), 1)
        self.assertEqual(running_mod.live(), [])

    def test_a_run_in_a_temp_repo_does_not_hold_back_a_real_review(self):
        # #341: a test suite registers its temp repos in the shared folder.
        temp = Path(tempfile.gettempdir())
        temp_repo = temp / "rh-test-some-repo"
        real_repo = Path(temp.anchor) / "rh-real-repo"
        running_mod.register(temp_repo).rename(self.dir / "1-1.json")
        running_mod.register(real_repo)
        self.assertEqual(len(running_mod.live()), 2)
        with mock.patch.dict(os.environ):
            del os.environ[running_mod.ENV_DIR]
            with mock.patch.object(running_mod, "folder",
                                   return_value=self.dir):
                repos = [item["repo"] for item in running_mod.live()]
        self.assertEqual(repos, [str(real_repo)])
        self.assertTrue((self.dir / "1-1.json").exists())


if __name__ == "__main__":
    unittest.main()
