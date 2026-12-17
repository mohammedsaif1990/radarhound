"""Thin subprocess wrapper for git calls.

Only this module talks to git: ``run(args, cwd)`` returns stdout and
raises :class:`GitError` (carrying stderr) on a non-zero exit.
"""

from __future__ import annotations

import os
import subprocess


class GitError(Exception):
    """A git subprocess failed. The raw stderr is kept on ``.stderr``."""

    def __init__(self, message, stderr="", returncode=None):
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode


def run(args, cwd=None, env=None, timeout=None):
    """Run ``git <args>`` in ``cwd`` and return stdout as text.

    ``env`` (a dict) is merged over the current environment when given,
    so callers can set ``GIT_INDEX_FILE`` without touching the process
    environment.
    """
    cmd = ["git"] + [str(a) for a in args]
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
        )
    return completed.stdout


def checked_out_branch(cwd):
    """The name of the branch checked out in ``cwd``; raises
    :class:`GitError` when the checkout is detached. Git's ``--short``
    name is ``heads/<name>`` when a tag has the same name (#316), so the
    full ref is read and its ``refs/heads/`` removed."""
    ref = run(["symbolic-ref", "-q", "HEAD"], cwd=str(cwd)).strip()
    prefix = "refs/heads/"
    return ref[len(prefix):] if ref.startswith(prefix) else ref
