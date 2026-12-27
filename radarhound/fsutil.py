"""Small file helpers shared by every state writer (#333)."""

from __future__ import annotations

import codecs
import contextlib
import errno
import json
import os
import shutil
import stat
import sys
import threading
import time
from pathlib import Path


# Only Windows refuses to replace a file because a program holds it open.
_WINDOWS = os.name == "nt"

_NAMED = set()  # store files whose damaged lines were named on stderr

#: How long a command waits for one that is writing the same store.
LOCK_WAIT_S = 30

#: The wait of a write that saves what engine calls were paid for: giving
#: up loses them.
PAID_WAIT_S = 600

#: How long Windows may refuse to open a lock file that is being removed. A
#: refusal that lasts longer is about permissions.
DENIED_WAIT_S = 2

#: What a lock call raises while another holds the file, or while its holder
#: removes it.
_CONTENDED = (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK,
              errno.ESTALE)
#: What a lock call raises on a file system that keeps no locks, such as a
#: network share without a lock service.
_NO_LOCKS = (errno.ENOLCK, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP)

_UNLOCKED = set()  # lock files named on stderr as not lockable

_HELD = threading.local()


class LockTimeout(TimeoutError):
    """Another command held a store for longer than the wait."""


if os.name == "nt":
    import msvcrt

    def _lock_now(fd):
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _release(fd, path):
        # An open file cannot be removed here, so close first. The remove
        # fails while a waiter has the file open, and the waiter keeps it.
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(path)
else:
    import fcntl

    def _lock_now(fd):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release(fd, path):
        # Removed while still locked: a waiter that opened this file sees
        # after its lock that the name is gone, and starts again.
        with contextlib.suppress(OSError):
            os.unlink(path)
        os.close(fd)


def _open_locked(path):
    """The descriptor of the locked file ``path``, or None while another
    holder has it. Where the file system keeps no locks the descriptor is
    returned unlocked and stderr says so. Any other error is raised."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        try:
            _lock_now(fd)
        except OSError as exc:
            if exc.errno not in _NO_LOCKS:
                raise
            if path not in _UNLOCKED:
                _UNLOCKED.add(path)
                print("radarhound: %s cannot be locked (%s); do not run two "
                      "commands at once here" % (path, exc.strerror),
                      file=sys.stderr)
            return fd
        if os.path.samestat(os.fstat(fd), os.stat(path)):
            return fd
    except FileNotFoundError:
        pass  # its holder removed it
    except OSError as exc:
        if exc.errno not in _CONTENDED:
            os.close(fd)
            raise
    os.close(fd)
    return None


@contextlib.contextmanager
def file_lock(path, wait_s=None):
    """Hold the lock file ``path`` while the block runs, so that two
    commands do not read, change and write one store at the same time
    (#448). The system drops the lock when the process ends, so a killed
    command blocks nobody. The thread that holds it may take it again."""
    path = os.path.abspath(path)
    held = _HELD.__dict__.setdefault("paths", set())
    key = os.path.normcase(path)
    if key in held:
        yield
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wait_s = LOCK_WAIT_S if wait_s is None else wait_s
    deadline = time.monotonic() + wait_s
    denied = None  # since when the file could not be opened
    while True:
        try:
            fd = _open_locked(path)
            denied = None
        except PermissionError:
            now = time.monotonic()
            denied = now if denied is None else denied
            if not _WINDOWS or now - denied >= DENIED_WAIT_S:
                raise
            fd = None
        if fd is not None:
            break
        if time.monotonic() >= deadline:
            raise LockTimeout(
                "radarhound: another command holds %s; run this one again "
                "when it has ended" % path)
        time.sleep(0.05)
    held.add(key)
    try:
        yield
    finally:
        held.discard(key)
        _release(fd, path)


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
    # A name of its own: two writers must not share a temporary file.
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    end = os.linesep.encode("ascii")
    try:
        with open(tmp, "wb") as handle:
            for record in records:
                handle.write(json.dumps(record).encode("ascii") + end)
            for raw in damaged:
                handle.write(raw + end)
        replace_retry(tmp, path)
    except BaseException:
        # The name holds the process id: no later write would replace it.
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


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
