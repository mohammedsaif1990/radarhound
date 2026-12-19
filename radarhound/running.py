"""Reviews and distillations running on this machine, for upgrade steps
(#173).

Every ``rh review`` and every distillation writes one small file in a
per-user folder while it runs and removes it at the end. ``rh running``
lists the live ones, and ``rh running --wait`` waits until there are
none, so a script can upgrade radarhound without pulling its files out
from under a run. A file whose process is gone (a run that was killed),
or that is older than the limit it was written with (a reboot, another
machine sharing the folder), is removed when read. A run on a repository
in the system temp folder is left out of the list, unless the folder is set
with RADARHOUND_RUNNING_DIR, so a test suite never holds back a real review
(#341).
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ENV_DIR = "RADARHOUND_RUNNING_DIR"
DEFAULT_LIMIT_S = 6 * 3600.0


def folder():
    """The folder the running reviews are listed in."""
    configured = os.environ.get(ENV_DIR)
    if configured:
        return Path(configured)
    return Path.home() / ".radarhound" / "running"


def _number(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if number == number and abs(number) != float("inf") \
        else default


def register(root, target="", limit_s=None):
    """List this process as running a review of ``root``; returns the file
    to pass to :func:`unregister`, or None when it could not be written
    (a review never fails for this)."""
    from .review import _lock_host

    try:
        where = folder()
        where.mkdir(parents=True, exist_ok=True)
        path = where / ("%d-%d.json" % (os.getpid(), int(time.time() * 1000)))
        path.write_text(json.dumps({
            "pid": os.getpid(), "host": _lock_host(),
            "started": time.time(), "repo": str(root),
            "target": str(target or ""),
            "limit_s": _number(limit_s, DEFAULT_LIMIT_S) or DEFAULT_LIMIT_S,
        }) + "\n", encoding="utf-8")
        return path
    except Exception:
        return None


def unregister(path):
    if path is None:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


def _under_temp(repo):
    """True when ``repo`` lies in the system temp folder (#341)."""
    if not repo:
        return False
    try:
        base = Path(tempfile.gettempdir()).resolve()
        Path(str(repo)).resolve().relative_to(base)
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def live():
    """The running reviews, oldest first; files of finished processes, and
    files older than their limit, are removed."""
    from .review import _lock_host, _pid_running

    out = []
    try:
        paths = sorted(folder().glob("*.json"))
    except OSError:
        return out
    host = _lock_host()
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("host") == host and _pid_running(data.get("pid")) is False:
            unregister(path)
            continue
        started = _number(data.get("started"))
        limit = _number(data.get("limit_s"), DEFAULT_LIMIT_S) or DEFAULT_LIMIT_S
        if time.time() - started > limit:
            unregister(path)
            continue
        if _under_temp(data.get("repo")) and not os.environ.get(ENV_DIR):
            continue
        out.append(data)
    out.sort(key=lambda item: _number(item.get("started")))
    return out


def describe(item):
    from .engines import mask_home

    started = item.get("started")
    try:
        since = time.strftime("%H:%M", time.localtime(float(started)))
    except (TypeError, ValueError, OverflowError):
        since = "?"
    target = item.get("target") or ""
    return "pid %s since %s in %s%s" % (
        item.get("pid"), since, mask_home(str(item.get("repo") or "?")),
        (" (%s)" % target) if target else "")


def main(wait=False, timeout_min=60.0, poll_s=10.0, out=None):
    """``rh running``: exit 0 when no review runs, 1 when one does (after
    ``timeout_min`` minutes with ``wait``)."""
    out = out or sys.stdout
    timeout_min = max(0.0, _number(timeout_min))
    deadline = time.time() + timeout_min * 60.0
    said = None
    while True:
        items = live()
        if not items:
            print("no radarhound review or distillation is running",
                  file=out)
            return 0
        lines = [describe(item) for item in items]
        if lines != said:
            print("%d radarhound run%s in progress:" % (
                len(items), "" if len(items) == 1 else "s"), file=out)
            for line in lines:
                print("  " + line, file=out)
            said = lines
        if not wait or time.time() >= deadline:
            if wait:
                print("still running after %g min" % float(timeout_min),
                      file=out)
            return 1
        time.sleep(poll_s)
