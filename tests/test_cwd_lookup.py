"""A program committed in a checkout is not run in place of the real one."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import radarhound

VARIABLE = "NODEFAULTCURRENTDIRECTORYINEXEPATH"
PROBE = (
    "import shutil, subprocess\n"
    "import radarhound\n"
    "print(shutil.which('rhzzprog'))\n"
    "try:\n"
    "    subprocess.run(['rhzzprog', '/?'], capture_output=True)\n"
    "    print('ran')\n"
    "except FileNotFoundError:\n"
    "    print('not found')\n")


@unittest.skipUnless(os.name == "nt", "only Windows looks in the current folder")
class CurrentFolderTest(unittest.TestCase):
    def test_a_program_of_the_current_folder_is_not_run(self):
        folder = Path(tempfile.mkdtemp(prefix="rh-test-cwd-")).resolve()
        self.addCleanup(shutil.rmtree, str(folder), True)
        shutil.copy(
            os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"),
            str(folder / "rhzzprog.exe"))
        # A shell may have set the variable already; a user's often has not.
        env = {key: value for key, value in os.environ.items()
               if key.upper() != VARIABLE}
        env["PYTHONPATH"] = str(
            Path(radarhound.__file__).resolve().parent.parent)
        done = subprocess.run(
            [sys.executable, "-c", PROBE], cwd=str(folder), env=env,
            capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.split("\n")[:2], ["None", "not found"],
                         done.stderr)


if __name__ == "__main__":
    unittest.main()
