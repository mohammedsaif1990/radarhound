"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import os
import time


def replace_retry(src, dst, attempts=5, delay=0.05):
    """Move ``src`` to ``dst``, retrying briefly on a Windows file lock.

    Calls ``os.replace``; on ``PermissionError`` sleeps ``delay`` seconds
    and tries again, up to ``attempts`` calls in total. The last
    ``PermissionError`` propagates unchanged; any other error propagates
    at once without a retry. ``attempts`` below 1 still makes one call.
    """
    total = max(1, attempts)
    for i in range(total):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == total - 1:
                raise
            time.sleep(delay)
