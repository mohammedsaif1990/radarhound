"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import os
import shutil
import stat
import time


# Only Windows refuses to replace a file because a program holds it open.
_WINDOWS = os.name == "nt"


def is_lock_error(exc):
    """True when ``exc`` says that a program holds the file open: marked by
    :func:`replace_retry`, or a Windows sharing violation (error 32 or 33),
    which a rename or a delete raises. Opening a file does not tell: see
    :func:`held_hint`."""
    return bool(getattr(exc, "rh_locked", False)
                or getattr(exc, "winerror", None) in (32, 33))


def held_hint():
    """The end of a message that tells the user to check the permissions.
    On Windows, Python reports a file that a program holds open as error 13
    when it opens the file, the same as a denied permission (#316)."""
    return " and that no other program holds it open" if _WINDOWS else ""


def replace_retry(src, dst, attempts=5, delay=0.05):
    """Move ``src`` to ``dst``, retrying briefly on a Windows file lock.

    Calls ``os.replace``; on ``PermissionError`` sleeps ``delay`` seconds
    and tries again, up to ``attempts`` calls in total. The last
    ``PermissionError`` propagates as it is. On Windows it is marked
    ``rh_locked = True`` for :func:`is_lock_error` (#349); on any other
    system it is about permissions, never about an open file (#316). Any
    other error propagates at once without a retry.
    ``attempts`` below 1 still makes one call.
    """
    total = max(1, attempts)
    for i in range(total):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if i == total - 1:
                if _WINDOWS:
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
