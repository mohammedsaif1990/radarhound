"""Remove temporary folders an earlier run left behind (#366)."""

from __future__ import annotations

import os
import tempfile
import time

from . import fsutil
from . import running

# The folders radarhound itself makes in the temporary folder, and the one
# its test suite works in, which stays behind when a test run is killed.
PREFIXES = ("rh-env-", "rh-canary-", "rh-learn-", "rh-doctype-",
            "rh-eval-", "rh-snap-", "rh-idx-", "rh-tests-",
            "rh-router-", "rh-parse-")
MAX_AGE_S = 24 * 3600
LIMIT = 500
STAMP = "rh-sweep-stamp"
EVERY_S = 3600


def sweep_stale(base=None, max_age_s=MAX_AGE_S, limit=LIMIT):
    """Remove folders in ``base`` (the temporary folder) that start with a
    prefix radarhound uses and were last changed over ``max_age_s``
    seconds ago, at most ``limit`` of them per call. Returns how many
    were removed. Never raises; a folder it cannot remove stays and does
    not count toward ``limit``, so it never keeps the others from going.
    """
    removed = 0
    try:
        base = str(base or tempfile.gettempdir())
        cutoff = time.time() - max_age_s
        found = []
        with os.scandir(base) as entries:
            for entry in entries:
                if not entry.name.startswith(PREFIXES):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.stat(follow_symlinks=False).st_mtime > cutoff:
                        continue
                except OSError:
                    continue
                found.append(entry.path)
        for path in found:
            if removed >= limit:
                break
            if fsutil.remove_tree(path):
                removed += 1
    except OSError:
        pass
    return removed


def sweep_if_due(base=None, every_s=EVERY_S, limit=LIMIT):
    """``sweep_stale``, but at most once per ``every_s`` seconds: a file
    records the last sweep, so a huge folder is not read again by every
    run. It is in the user's own folder of running reviews, because the
    temporary folder can be shared with other users. When a sweep hit its
    ``limit`` the file is dropped, so the next run goes on with the rest.
    Returns how many were removed (0 when a sweep is not due yet). Never
    raises.
    """
    try:
        where = running.folder()
        where.mkdir(parents=True, exist_ok=True)
        stamp = os.path.join(str(where), STAMP)
        try:
            if time.time() - os.stat(stamp).st_mtime < every_s:
                return 0
        except OSError:
            pass
        with open(stamp, "a"):
            pass
        os.utime(stamp, None)
    except (OSError, RuntimeError):
        return 0
    removed = sweep_stale(base, limit=limit)
    if removed >= limit:
        try:
            os.remove(stamp)
        except OSError:
            pass
    return removed
