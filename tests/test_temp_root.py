"""The test process works in a temp folder of its own and removes it (#366)."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import tests
from radarhound import tempsweep

REPO = Path(__file__).resolve().parents[1]

# A test run in small: a folder with a read-only file, as git leaves them,
# made by the process itself and one made by a program it starts.
CHILD = """
import os, stat, subprocess, sys, tempfile
import tests
make = ("import os, stat, tempfile\\n"
        "path = os.path.join(tempfile.mkdtemp(), 'object')\\n"
        "open(path, 'w').close()\\n"
        "os.chmod(path, stat.S_IREAD)\\n"
        "print(path)\\n")
exec(make)
subprocess.run([sys.executable, "-c", make], check=True)
"""


class TempRootTest(unittest.TestCase):
    def test_this_process_uses_its_own_folder(self):
        self.assertTrue(
            os.path.basename(tests.TEMP_ROOT).startswith("rh-tests-"))
        self.assertEqual(tempfile.gettempdir(), tests.TEMP_ROOT)
        for name in ("TMPDIR", "TEMP", "TMP"):
            self.assertEqual(os.environ[name], tests.TEMP_ROOT)

    def test_the_folder_is_gone_when_the_process_ends(self):
        with tempfile.TemporaryDirectory() as outer:
            env = dict(os.environ, TMPDIR=outer, TEMP=outer, TMP=outer,
                       PYTHONPATH=str(REPO))
            done = subprocess.run(
                [sys.executable, "-c", CHILD], cwd=REPO, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            made = done.stdout.split("\n")[:2]
            for path in made:
                self.assertEqual(
                    Path(path).parents[2].resolve(), Path(outer).resolve())
                self.assertTrue(
                    Path(path).parents[1].name.startswith("rh-tests-"))
            self.assertEqual(os.listdir(outer), [])

    def test_a_later_review_sweeps_the_folder_of_a_killed_run(self):
        with tempfile.TemporaryDirectory() as outer:
            name = os.path.basename(tests.TEMP_ROOT)
            old = Path(outer) / name
            (old / "left").mkdir(parents=True)
            two_days_ago = time.time() - 2 * 24 * 3600
            os.utime(old, (two_days_ago, two_days_ago))
            self.assertEqual(tempsweep.sweep_stale(outer), 1)
            self.assertEqual(os.listdir(outer), [])


if __name__ == "__main__":
    unittest.main()
