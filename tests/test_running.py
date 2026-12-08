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
        self.assertIn("1 radarhound review running:", out.getvalue())
        self.assertIn("pid %d since" % os.getpid(), out.getvalue())
        self.assertIn("(--pr 7)", out.getvalue())
        running_mod.unregister(path)
        out = io.StringIO()
        self.assertEqual(running_mod.main(out=out), 0)
        self.assertIn("no radarhound review is running", out.getvalue())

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


if __name__ == "__main__":
    unittest.main()
