"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import os
import time


# Only Windows refuses to replace a file because a program holds it open.
_WINDOWS = os.name == "nt"


def is_lock_error(exc):
    """True when ``exc`` says that a program holds the file open: marked by
    :func:`replace_retry`, or a Windows sharing violation (error 32 or 33),
    which opening a file raises too."""
    return bool(getattr(exc, "rh_locked", False)
                or getattr(exc, "winerror", None) in (32, 33))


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
