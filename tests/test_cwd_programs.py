"""Nothing of the folder under review runs in place of the real program: not
in a snapshot, and not from the npm launcher."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from radarhound.snapshot import Snapshot

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "npm" / "bin" / "radarhound.js"
NODE = shutil.which("node")


def _temp(case):
    path = Path(tempfile.mkdtemp(prefix="rh-test-programs-")).resolve()
    case.addCleanup(shutil.rmtree, str(path), True)
    return path


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo)] + list(args), check=True,
                   capture_output=True)


@unittest.skipUnless(os.name == "nt", "only Windows looks in the current folder")
class SnapshotProgramsTest(unittest.TestCase):
    def test_a_program_of_the_commit_cannot_run_in_the_snapshot(self):
        repo = _temp(self)
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "t")
        (repo / "sub").mkdir()
        for name in ("git.exe", "sub/tool.COM", "a.py"):
            (repo / name).write_bytes(b"x\n")
        _git(repo, "add", "-f", ".")
        _git(repo, "commit", "-qm", "programs")
        with Snapshot(repo, head="HEAD") as snap:
            for name in ("git.exe", "sub/tool.COM"):
                self.assertFalse((snap / name).exists(), name)
                self.assertTrue((snap / (name + ".rh-program")).is_file(), name)
            self.assertTrue((snap / "a.py").is_file())


@unittest.skipUnless(NODE, "node is not installed")
class LauncherTest(unittest.TestCase):
    def _launch(self, folder, path):
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in ("PATH", "PYTHONPATH")}
        env["PATH"] = str(path)
        return subprocess.run(
            [NODE, str(LAUNCHER), "--version"], cwd=str(folder), env=env,
            capture_output=True, text=True, timeout=120)

    @unittest.skipUnless(os.name == "nt", "only Windows looks there")
    def test_a_program_of_the_current_folder_is_not_run(self):
        folder, empty = _temp(self), _temp(self)
        shutil.copy(
            os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"),
            str(folder / "uvx.exe"))
        done = self._launch(folder, empty)
        self.assertIn("no way to run the Python package", done.stderr)

    def test_a_package_of_the_current_folder_is_not_imported(self):
        folder, programs = _temp(self), _temp(self)
        (folder / "radarhound").mkdir()
        (folder / "radarhound" / "__init__.py").write_text("", encoding="utf-8")
        (folder / "radarhound" / "cli.py").write_text(
            "print('LOCAL')\n", encoding="utf-8")
        if os.name == "nt":
            programs = Path(sys.executable).parent
        else:
            shim = programs / "python3"
            shim.write_text(
                "#!/bin/sh\nexec '%s' \"$@\"\n" % sys.executable,
                encoding="utf-8")
            shim.chmod(0o755)
        done = self._launch(folder, programs)
        self.assertNotIn("LOCAL", done.stdout)


if __name__ == "__main__":
    unittest.main()
