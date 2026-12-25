"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import codecs
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path


# Only Windows refuses to replace a file because a program holds it open.
_WINDOWS = os.name == "nt"

_NAMED = set()  # store files whose damaged lines were named on stderr


def read_json_lines(path, key=None):
    """``(records, damaged)`` of a file with one JSON object per line, both
    empty when it is missing. ``damaged`` has the bytes of each line that is
    no JSON object, such as a merge marker or a line that was cut short, or
    that has no text under ``key``, the name its store knows it by."""
    try:
        data = _retry(Path(path).read_bytes)
    except (FileNotFoundError, NotADirectoryError):
        return [], []
    records, damaged = [], []
    for raw in data.removeprefix(codecs.BOM_UTF8).splitlines():
        if not raw.strip():
            continue
        try:
            record = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            record = None
        if isinstance(record, dict) and (key is None or (
                record.get(key) and isinstance(record[key], str))):
            records.append(record)
        else:
            damaged.append(raw)
    return records, damaged


def load_json_lines(path, key=None):
    """The records of a store file. A damaged line is skipped and named
    once on stderr: it must not end a review whose engine calls are paid
    (#415)."""
    records, damaged = read_json_lines(path, key)
    if damaged and str(path) not in _NAMED:
        _NAMED.add(str(path))
        print("radarhound: %s: skipped %d damaged line(s); they stay in the "
              "file, at its end after the next save, until you repair or "
              "delete them" % (path, len(damaged)), file=sys.stderr)
    return records


def write_json_lines(path, records, key=None):
    """Rewrite a store file atomically, one record per line. The damaged
    lines of the current file are kept, at the end (#415)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    damaged = read_json_lines(path, key)[1]
    tmp = path.with_name(path.name + ".tmp")
    end = os.linesep.encode("ascii")
    with open(tmp, "wb") as handle:
        for record in records:
            handle.write(json.dumps(record).encode("ascii") + end)
        for raw in damaged:
            handle.write(raw + end)
    replace_retry(tmp, path)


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


def _retry(action, attempts=5, delay=0.05):
    """What ``action()`` returns; see :func:`replace_retry`."""
    total = max(1, attempts)
    for i in range(total):
        try:
            return action()
        except PermissionError as exc:
            if i == total - 1:
                if _WINDOWS:
                    exc.rh_locked = True
                raise
            time.sleep(delay)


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
    _retry(lambda: os.replace(src, dst), attempts, delay)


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
