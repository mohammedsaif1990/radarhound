"""Reviews running on this machine, for upgrade steps (#173).

Every ``rh review`` writes one small file in a per-user folder while it
runs and removes it at the end. ``rh running`` lists the live ones, and
``rh running --wait`` waits until there are none, so a script can upgrade
radarhound without pulling its files out from under a review. A file
whose process is gone (a review that was killed) is removed when read.
"""

import json
import os
import sys
import time
from pathlib import Path

ENV_DIR = "RADARHOUND_RUNNING_DIR"


def folder():
    """The folder the running reviews are listed in."""
    configured = os.environ.get(ENV_DIR)
    if configured:
        return Path(configured)
    return Path.home() / ".radarhound" / "running"


def register(root, target=""):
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


def live():
    """The running reviews, oldest first; files of finished processes are
    removed."""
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
        out.append(data)
    out.sort(key=lambda item: item.get("started") or 0)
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
    deadline = time.time() + max(0.0, float(timeout_min)) * 60.0
    said = None
    while True:
        items = live()
        if not items:
            print("no radarhound review is running", file=out)
            return 0
        lines = [describe(item) for item in items]
        if lines != said:
            print("%d radarhound review%s running:" % (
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
