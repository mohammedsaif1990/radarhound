"""Snapshots: read-only worktrees of a commit (B1a).

Head form ``with Snapshot(repo, head="<ref>") as path:`` runs
``git worktree add --detach <tmp> <sha>`` under the system temp dir and
removes the worktree on exit. Uncommitted form
``Snapshot(repo, uncommitted=True)`` builds a snapshot commit out of HEAD
plus the working tree, index and untracked (non-ignored) files without
touching the user's real index or working tree.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import fsutil

# The config and instruction files that a coding agent loads by itself from
# the folder it runs in, or from one below it (#92). ``.env`` is one too:
# Gemini CLI reads it, and it can point the CLI at another server.
AGENT_NAMES = {name.lower(): name for name in (
    ".agent", ".agents", ".claude", ".codex", ".cursor", ".gemini", ".kilo",
    ".kilocode", ".opencode", ".qwen",
    ".cursorrules", ".env", ".mcp.json", "AGENTS.md", "AGENTS.override.md",
    "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md", "QWEN.md", "kilo.json",
    "kilo.jsonc", "opencode.json", "opencode.jsonc")}
# Where strip_agent_files puts them: ``<this>/<path>.txt``. No agent loads
# a file of that name, and an engine can still read it as text.
AGENT_COPIES = ".rh-agent-files"

# ``git worktree add`` reads the bookkeeping files of every other worktree
# of the repository, and can find one that another ``add`` or ``remove``
# is writing at that moment ("failed to read .git/worktrees/<name>/
# commondir"). So only one worktree command runs at a time per repository
# in this process, and the same error from another process is retried.
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _worktree_lock(repo):
    """The lock that serialises worktree commands for ``repo``."""
    import os

    key = os.path.normcase(os.path.realpath(str(repo)))
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _LOCKS[key] = threading.Lock()
        return lock


def _is_transient(exc):
    """A worktree error that goes away when the command is run again."""
    text = ("%s %s" % (exc, getattr(exc, "stderr", ""))).lower()
    return "lock" in text or "commondir" in text


def _drop(path):
    """Remove a file, a symlink (never what it points to) or a folder.
    Raises OSError when it is still there after a few tries."""
    for _attempt in range(5):
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                fsutil.remove_tree(path)
            elif os.path.lexists(path):
                os.unlink(path)
        except OSError:
            pass
        if not os.path.lexists(path):
            return
        time.sleep(0.05)
    raise OSError("cannot remove %s" % path)


def _walk_error(exc):
    raise exc


def strip_agent_files(snap, cfg=None):
    """Take the agent config of the reviewed commit out of the way before
    an engine runs in the snapshot ``snap`` (#92): the change under review
    could configure its own reviewer. Every file or folder with a name of
    ``AGENT_NAMES``, at any depth and in any case, moves to
    ``.rh-agent-files/<path>.txt``; a symlink is removed. With
    ``keep_agent_files`` in ``cfg`` they stay.

    The folders radarhound itself writes in a snapshot always start empty:
    a commit could carry one as a symlink to a folder outside.

    Returns ``{name: files moved}``. Raises OSError when a file cannot be
    moved, and ValueError for a folder that is no snapshot.
    """
    snap = Path(snap)
    if not snap.parent.name.startswith("rh-snap-"):
        raise ValueError("%s is no snapshot" % snap)
    for name in (".rh", ".rh-base", AGENT_COPIES):
        _drop(snap / name)
    if bool(getattr(cfg, "keep_agent_files", False)):
        return {}
    found = []
    for top, dirs, names in os.walk(snap, onerror=_walk_error):
        found.extend(os.path.join(top, name) for name in dirs + names
                     if name.lower() in AGENT_NAMES)
        dirs[:] = [name for name in dirs if name.lower() not in AGENT_NAMES]
    counts = {}
    for path in found:
        if os.path.isdir(path) and not os.path.islink(path):
            files = [os.path.join(top, name)
                     for top, _dirs, names in os.walk(path)
                     for name in names]
        else:
            files = [path]
        for name in files:
            if os.path.islink(name):
                continue
            copy = snap / AGENT_COPIES / (os.path.relpath(name, snap) + ".txt")
            copy.parent.mkdir(parents=True, exist_ok=True)
            fsutil.replace_retry(name, copy)
        _drop(path)
        shown = AGENT_NAMES[os.path.basename(path).lower()]
        counts[shown] = counts.get(shown, 0) + max(1, len(files))
    return counts


def is_network_path(path):
    """Whether ``path`` names a place on another machine (two slashes or
    backslashes in front): looking it up opens a connection to it."""
    return str(path).replace("\\", "/").startswith("//")


def leaves_tree(root, path):
    """Whether ``path``, taken from ``root``, names a place outside it. Only
    the text is read: nothing is looked up."""
    top = os.path.normcase(os.path.abspath(str(root)))
    full = os.path.normcase(os.path.abspath(os.path.join(top, str(path))))
    return full != top and not full.startswith(os.path.join(top, ""))


def plain_path(root, path):
    """Whether ``path`` is a relative path below ``root`` with no ``..`` and
    no link on the way. Only such a path is looked up in a checkout: a link
    there can point to another machine."""
    text = str(path).replace("\\", "/")
    parts = text.split("/")
    if (text.startswith("/") or ".." in parts or os.path.isabs(text)
            or os.path.splitdrive(text)[0]):
        return False
    step = str(root)
    for part in parts:
        step = os.path.join(step, part)
        if os.path.islink(step):
            return False
    return True


def read_path(snap, file_path):
    """Where to read ``file_path`` of a snapshot: its own place, or the
    copy that :func:`strip_agent_files` left. A network path and a path that
    leaves the snapshot are no paths of it: they get a place there that is
    never a file."""
    if is_network_path(file_path) or leaves_tree(snap, file_path):
        # No tree has a ".git" entry. The text is not reused: without its
        # slashes it can still be a drive or ".." path.
        return Path(snap) / ".git" / "network-path"
    own = Path(snap) / str(file_path)
    parts = str(file_path).replace("\\", "/").split("/")
    if (".." in parts or Path(str(file_path)).is_absolute()
            or not any(part.lower() in AGENT_NAMES for part in parts)
            or os.path.lexists(own)):
        return own
    copy = Path(snap) / AGENT_COPIES / (str(file_path) + ".txt")
    return copy if copy.is_file() else own


def _disarm_programs(folder):
    """Give each program under ``folder`` a name that does not run. Windows
    can take a ``git.exe`` of the folder a program works in before the one of
    ``PATH``, and an engine works in the snapshot. Node does so whatever
    ``NoDefaultCurrentDirectoryInExePath`` says."""
    for top, _dirs, names in os.walk(folder, onerror=_walk_error):
        for name in names:
            if name.lower().endswith((".exe", ".com")):
                path = os.path.join(top, name)
                if _is_program(path):
                    _rename_program(path)


def _is_program(path):
    """Whether ``path`` starts like a Windows program: ``docs/example.com``
    is text. A link, and a file that cannot be read, are taken for one."""
    if os.path.islink(path):
        return True
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return True


def _rename_program(path):
    """Rename ``path`` to a free ``<path>.rh-program`` name: the commit can
    hold that name too. Where no new name can be made, as when the path gets
    too long, ``path`` is removed."""
    target = path + ".rh-program"
    number = 1
    while os.path.lexists(target):
        number += 1
        target = "%s.rh-program-%d" % (path, number)
    try:
        fsutil.replace_retry(path, target)
    except OSError:
        os.remove(path)


class Snapshot:
    """Context manager yielding the path of a throw-away worktree."""

    def __init__(self, repo=None, head=None, uncommitted=False):
        self.repo = Path(repo) if repo is not None else Path.cwd()
        self.head = head
        self.uncommitted = bool(uncommitted)
        self._tmpdir = None
        self._worktree = None
        self._indexdir = None
        self.path = None

    def __enter__(self):
        import os
        import time

        from . import gitutil

        self._tmpdir = Path(
            os.path.realpath(tempfile.mkdtemp(prefix="rh-snap-")))
        try:
            # git registers a worktree under its folder name
            # (.git/worktrees/<name>). One shared name makes snapshots
            # opened at the same time race for it, so each gets its own.
            self._worktree = self._tmpdir / (
                "wt-" + self._tmpdir.name[len("rh-snap-"):])
            if self.uncommitted:
                commit = self._commit_uncommitted()
            else:
                ref = self.head if self.head is not None else "HEAD"
                commit = gitutil.run(["rev-parse", ref], cwd=self.repo).strip()
            attempts = 0
            while True:
                try:
                    with _worktree_lock(self.repo):
                        gitutil.run(
                            ["worktree", "add", "--detach",
                             str(self._worktree), commit],
                            cwd=self.repo,
                            # A link of the commit is checked out as a
                            # small file that holds its target, so no
                            # engine and no lookup can follow it out of
                            # the snapshot.
                            config=("core.symlinks=false",),
                        )
                    break
                except gitutil.GitError as exc:
                    if _is_transient(exc) and attempts < 3:
                        attempts += 1
                        # A failed add can leave its folder behind; the
                        # next try needs the path free again.
                        shutil.rmtree(str(self._worktree),
                                      ignore_errors=True)
                        time.sleep(1)
                        continue
                    raise
            if os.name == "nt":
                _disarm_programs(self._worktree)
        except Exception:
            # ``__exit__`` never runs when ``__enter__`` raises, so clean
            # up the temp dirs created above before re-raising (no
            # ``rh-snap-*`` / ``rh-idx-*`` dir is left behind).
            if self._tmpdir is not None:
                shutil.rmtree(str(self._tmpdir), ignore_errors=True)
            if self._indexdir is not None:
                shutil.rmtree(str(self._indexdir), ignore_errors=True)
            self._tmpdir = None
            self._indexdir = None
            self._worktree = None
            raise
        self.path = self._worktree
        return self._worktree

    def __exit__(self, exc_type, exc, tb):
        from . import gitutil

        try:
            if self._worktree is not None:
                with _worktree_lock(self.repo):
                    try:
                        gitutil.run(
                            ["worktree", "remove", "--force",
                             str(self._worktree)],
                            cwd=self.repo,
                        )
                    except Exception:
                        pass
                    try:
                        gitutil.run(["worktree", "prune"], cwd=self.repo)
                    except Exception:
                        pass
        finally:
            if self._tmpdir is not None:
                shutil.rmtree(str(self._tmpdir), ignore_errors=True)
            if self._indexdir is not None:
                shutil.rmtree(str(self._indexdir), ignore_errors=True)
        return False

    def _commit_uncommitted(self):
        """Build a commit of HEAD + working tree + index + untracked files."""
        import os

        from . import gitutil

        # A directory that is fresh (so the index path inside it cannot
        # exist yet); never a pre-created empty file.
        self._indexdir = Path(
            os.path.realpath(tempfile.mkdtemp(prefix="rh-idx-")))
        index_file = self._indexdir / "index"
        env = {"GIT_INDEX_FILE": str(index_file)}
        gitutil.run(["read-tree", "HEAD"], cwd=self.repo, env=env)
        gitutil.run(["add", "-A"], cwd=self.repo, env=env)
        tree = gitutil.run(["write-tree"], cwd=self.repo, env=env).strip()
        parent = gitutil.run(["rev-parse", "HEAD"], cwd=self.repo).strip()
        commit = gitutil.run(
            [
                "-c",
                "user.name=rh",
                "-c",
                "user.email=rh@localhost",
                "commit-tree",
                tree,
                "-p",
                parent,
                "-m",
                "rh snapshot",
            ],
            cwd=self.repo,
        ).strip()
        return commit
