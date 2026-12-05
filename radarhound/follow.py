"""Follow one branch: fetch, notice a new head, run the incremental review.

One follower per branch fetches ``source``, notices a new head, and runs
the same incremental review ``rh review`` runs (``run_review`` with
``head=<branch>`` and ``branch=<branch>``), one at a time.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path


def _read_state(state_file):
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _emit(out, line):
    print(line, file=out, flush=True)


def _one_line(text, limit=300):
    flat = " | ".join(
        part for part in
        (line.strip() for line in str(text).splitlines())
        if part
    )
    return flat[:limit]


def run_follow(repo, source, branch, base=None, interval_s=120, hours=8.0,
               once=False, review_fn=None, sleep_fn=None, now_fn=None,
               out=None, report_mode=None):
    """Fetch ``branch`` from ``source`` and review every new push.

    Returns an exit code (0 ok, 1 the ``once`` review failed, 2 the
    follower cannot run here, for example a ``base`` that names nothing).
    """
    from . import gitutil

    if out is None:
        out = sys.stdout
    if sleep_fn is None:
        sleep_fn = time.sleep
    if now_fn is None:
        now_fn = time.monotonic
    if review_fn is None:
        from .review import run_review as review_fn

    root = Path(repo) if repo is not None else Path.cwd()
    rh_dir = root / ".radarhound"
    rh_dir.mkdir(parents=True, exist_ok=True)
    lock_path = rh_dir / ("follow-%s.lock" % branch.replace("/", "_"))
    from . import review as review_mod
    payload = json.dumps({"pid": os.getpid(), "host": review_mod._lock_host(),
                          "started": time.time()})
    fd = None
    for _attempt in (1, 2):
        try:
            fd = os.open(str(lock_path),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            # A follower that was killed leaves its lock; replace it when
            # its process is gone (#121). An old bare-pid lock stays.
            data, _readable = review_mod._read_review_lock_info(lock_path)
            if _attempt == 1 and review_mod._lock_holder_dead(data):
                _emit(out, "radarhound: replacing the lock of a follower "
                           "for %s that is no longer running (pid %s)"
                      % (branch, data.get("pid")))
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                continue
            _emit(out, "radarhound: a follower for %s is already running "
                       "(%s); if it died, delete that file"
                  % (branch, lock_path))
            return 2
    try:
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        try:
            current = gitutil.run(
                ["symbolic-ref", "-q", "--short", "HEAD"],
                cwd=str(root),
            ).strip()
        except Exception:
            current = ""
        if current == branch:
            _emit(out, "radarhound: %s is checked out here; "
                       "check out another branch first" % branch)
            return 2

        if base is not None:
            # A typo would fail every tick until `hours` ran out (#118).
            try:
                gitutil.run(["rev-parse", "--verify", "--quiet",
                             "%s^{commit}" % base], cwd=str(root))
            except Exception:
                from . import config as config_mod
                _emit(out, "radarhound: --base %r is not a branch, tag or "
                           "commit in this clone; branches: %s"
                      % (base, config_mod.branch_list(root)))
                return 2

        start = now_fn()

        def _tick():
            try:
                gitutil.run(
                    ["fetch", str(source),
                     "+refs/heads/%s:refs/heads/%s" % (branch, branch)],
                    cwd=str(root),
                )
            except Exception as exc:
                _emit(out, "radarhound: fetch failed for %s: %s"
                      % (branch, _one_line(exc)))
                return None
            try:
                head = gitutil.run(
                    ["rev-parse", branch], cwd=str(root)).strip()
            except Exception as exc:
                _emit(out, "radarhound: cannot resolve %s: %s"
                      % (branch, _one_line(exc)))
                return None
            if base is not None:
                try:
                    gitutil.run(
                        ["merge-base", "--is-ancestor", head, base],
                        cwd=str(root),
                    )
                except Exception:
                    pass
                else:
                    _emit(out, "%s is merged into %s; stopping"
                          % (branch, base))
                    return "stopped"
            state = _read_state(rh_dir / "state.json")
            if state.get(branch) == head:
                return None
            try:
                kwargs = dict(
                    repo=root, base=base, head=branch, branch=branch)
                if report_mode is not None:
                    kwargs["report_mode"] = report_mode
                info = review_fn(**kwargs)
            except SystemExit as exc:
                _emit(out, "radarhound: review failed for %s %s: "
                           "exit %s" % (branch, head[:7],
                                        _one_line(exc.code)))
                return "failed"
            except Exception as exc:
                _emit(out, "radarhound: review failed for %s %s: %s"
                      % (branch, head[:7], _one_line(exc)))
                return "failed"
            if not isinstance(info, dict):
                info = {}
            if info.get("already_reviewed"):
                stamp = datetime.now().strftime("%H:%M")
                _emit(out, "%s %s already reviewed in %s %s"
                      % (stamp, head[:7], info.get("id"),
                         info.get("md") or "-"))
                return None
            status = info.get("status", "?")
            try:
                _items = list(info.get("findings") or [])
            except Exception:
                _items = []
            try:
                docs = sum(
                    1 for _item in _items
                    if isinstance(_item, dict)
                    and _item.get("kind") == "doc")
            except Exception:
                docs = 0
            try:
                total = len(_items)
            except Exception:
                total = 0
            count = total - docs
            md_path = info.get("md") or "-"
            stamp = datetime.now().strftime("%H:%M")
            _emit(out, "%s %s %s findings=%d docs=%d %s"
                  % (stamp, head[:7], status, count, docs, md_path))
            return None

        first = _tick()
        if first == "stopped":
            return 0
        if once:
            return 1 if first == "failed" else 0
        while True:
            if now_fn() - start >= hours * 3600:
                return 0
            sleep_fn(interval_s)
            if _tick() == "stopped":
                return 0
    finally:
        try:
            os.unlink(lock_path)
        except OSError:
            pass
