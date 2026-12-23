"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import os
import shutil
import stat
import time


def replace_retry(src, dst, attempts=5, delay=0.05):
    """Move ``src`` to ``dst``, retrying briefly on a Windows file lock.

    Calls ``os.replace``; on ``PermissionError`` sleeps ``delay`` seconds
    and tries again, up to ``attempts`` calls in total. The last
    ``PermissionError`` propagates as it is, marked ``rh_locked = True``
    so ``main`` can tell a file a program holds open from any other
    refusal (#349); any other error propagates at once without a retry.
    ``attempts`` below 1 still makes one call.
    """
    total = max(1, attempts)
    for i in range(total):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if i == total - 1:
                exc.rh_locked = True
                raise
            time.sleep(delay)


def remove_tree(path):
    """Remove the folder ``path`` and all in it. Returns True when it is
    gone. Never raises; what cannot be removed stays.

    Windows refuses to delete a read-only file, and git writes its
    objects read-only, so ``shutil.rmtree(ignore_errors=True)`` left every
    folder with a git repo in it behind without a word (#366). Such a
    file is made writable and deleted again.
    """
    def retry(func, name, _exc):
        if os.name != "nt" or func not in (os.unlink, os.rmdir):
            return
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except OSError:
            pass

    shutil.rmtree(path, onexc=retry)
    return not os.path.lexists(path)
