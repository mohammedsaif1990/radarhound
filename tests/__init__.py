"""Importing this package gives the test process a temp folder of its own.

The tests make more than a thousand temporary folders a run. On Windows
their own cleanup leaves each one with a git repository in it behind,
because git writes read-only files (#366). So this process, and every
program it starts, uses one new folder, which is removed at the end.

``python -m unittest discover -s tests`` imports the package before the
first test runs: discovery loads all test modules, and many of them import
from ``tests``.
"""

import atexit
import os
import sys
import tempfile

from radarhound.fsutil import remove_tree


def _use_own_temp_folder():
    root = tempfile.mkdtemp(prefix="rh-tests-")
    tempfile.tempdir = root
    for name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[name] = root
    atexit.register(_remove, root)
    return root


def _remove(root):
    if not remove_tree(root):
        print("tests: could not remove %s" % root, file=sys.stderr)


TEMP_ROOT = _use_own_temp_folder()
