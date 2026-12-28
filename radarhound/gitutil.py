"""Thin subprocess wrapper for git calls.

Only this module talks to git: ``run(args, cwd)`` returns stdout and
raises :class:`GitError` (carrying stderr) on a non-zero exit.
"""

from __future__ import annotations

import os
import subprocess


class GitError(Exception):
    """A git subprocess failed. The raw stderr is kept on ``.stderr``, and
    what it printed before on ``.stdout``."""

    def __init__(self, message, stderr="", returncode=None, stdout=""):
        super().__init__(message)
        self.stderr = stderr
        self.stdout = stdout
        self.returncode = returncode


def run(args, cwd=None, env=None, timeout=None, config=()):
    """Run ``git <args>`` in ``cwd`` and return stdout as text.

    ``env`` (a dict) is merged over the current environment when given,
    so callers can set ``GIT_INDEX_FILE`` without touching the process
    environment. Each ``config`` entry (``"name=value"``) holds for this
    command only.
    """
    cmd = ["git"]
    for item in config:
        cmd += ["-c", str(item)]
    cmd += [str(a) for a in args]
    merged = None
    if env is not None:
        merged = dict(os.environ)
        for key, value in env.items():
            merged[str(key)] = str(value)
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            encoding="utf-8", errors="replace",
            env=merged,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found: %s" % exc)
    except OSError as exc:
        raise GitError("git could not be started: %s" % exc)
    except subprocess.TimeoutExpired as exc:
        raise GitError(
            "git %s timed out after %s s" % (" ".join(cmd[1:]), timeout),
            stderr="", returncode=-1)
    if completed.returncode != 0:
        err = (completed.stderr or "").strip()
        raise GitError(
            "git %s failed (exit %d): %s"
            % (" ".join(cmd[1:]), completed.returncode, err),
            stderr=completed.stderr or "",
            returncode=completed.returncode,
            stdout=completed.stdout or "",
        )
    return completed.stdout


def short_name(ref):
    """The short name of a full ref: ``refs/heads/a/b`` gives ``a/b``,
    ``refs/remotes/origin/a`` gives ``origin/a`` and ``refs/tags/v1`` gives
    ``tags/v1``, so a tag never has the name of a branch. Git's own short
    name changes when a tag has the same name (``heads/a/b``,
    ``remotes/origin/a``), this one does not (#316). Any other text comes
    back unchanged."""
    for prefix in ("refs/heads/", "refs/remotes/", "refs/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def checked_out_branch(cwd):
    """The name of the branch checked out in ``cwd``, also when a tag has
    the same name; raises :class:`GitError` when the checkout is
    detached."""
    return short_name(
        run(["symbolic-ref", "-q", "HEAD"], cwd=str(cwd)).strip())
