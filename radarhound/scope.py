"""Scope: merge-base, incremental range, and changed files (B1a).

``resolve(repo, base, head, full, state)`` returns a
:class:`Scope(base_sha, head_sha, range_from, files, incremental)` where
``files`` is a list of ``ChangedFile(path, added, deleted, status,
old_path)`` parsed from NUL-separated ``git diff --numstat`` and
``--name-status`` output, joined on the new path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ChangedFile:
    path: str
    added: int = 0
    deleted: int = 0
    status: str = "M"
    old_path: str | None = None


@dataclass
class Scope:
    base_sha: str
    head_sha: str
    range_from: str
    files: list = field(default_factory=list)
    incremental: bool = False
    # Files an incremental range left out because only a merge of the
    # base into the branch changed them since the last review (#187).
    base_only: list = field(default_factory=list)
    # What to say about the start of the range: a stored baseline that was
    # not used (#66), or what a merge of the base makes the review read
    # (#201). "" when there is nothing to say.
    baseline_note: str = ""
    # After a merge of the base: what the diff of a file starts from, so
    # that it shows only the branch's own lines (#201).
    starts: dict = field(default_factory=dict)

    def start_of(self, path):
        """The commit or tree that the diff of ``path`` starts from."""
        return self.starts.get(path, self.range_from)


STALE_BASELINE_NOTE = (
    "the last review's commit is already in the base (a reused branch "
    "name, or the base moved past it), so the whole range")


MERGE_UNREAD_NOTE = (
    "git could not tell what merging the base brought into the branch (git "
    "before 2.38 cannot, and a shallow clone may lack a commit); the review "
    "may also show changes of the base")


def baseline_in_base(repo, candidate, merge_base, head_sha):
    """True when the stored baseline ``candidate`` is a commit of the base
    itself: a strict ancestor of the merge-base (#66). The range
    ``candidate..head`` would then take in base commits; the merge-base
    range covers all the branch's own work. A base merged into the
    branch later (the merge-base then is not behind ``candidate``) is
    #187's case and is left alone, and so is a head on the base itself
    (reviewing the base branch: its merge-base is the head)."""
    from . import gitutil

    if (not candidate or not merge_base or candidate == merge_base
            or merge_base == head_sha):
        return False
    try:
        gitutil.run(["merge-base", "--is-ancestor", candidate, merge_base],
                    cwd=str(repo))
        return True
    except gitutil.GitError:
        return False


def _merged_tree(repo, last_sha, base_sha):
    """``(tree, conflicts)``: ``last_sha`` with ``base_sha`` merged in, and
    the paths where that merge conflicts. Git makes the tree without the
    index and the checkout; one that cannot (before 2.38) gives ``""``."""
    from . import gitutil

    try:
        out = gitutil.run(["merge-tree", "--write-tree", "--name-only",
                           "--no-messages", "-z", last_sha, base_sha],
                          cwd=str(repo))
    except gitutil.GitError as exc:
        if exc.returncode != 1:  # 1: conflicts
            return "", []
        out = exc.stdout
    tree, *conflicts = out.split("\0")
    return tree, [path for path in conflicts if path]


def drop_base_only(repo, files, base_sha, last_sha, head_sha):
    """``(kept, left_out, starts, note)``: when the base was merged into the
    branch after the review that ended at ``last_sha`` (the merge-base is
    not an ancestor of it), the range ``last_sha..head`` takes in all that
    the base changed. The branch's own work is what differs between
    ``last_sha`` with the base merged in and the head. A file without such
    a difference is left out (#187), and ``starts`` names what the diffs
    of the others start from (#201). In a file where that merge conflicts
    this is the base: its diff shows all of the branch's lines, also those
    from before ``last_sha``. A git that cannot merge like this leaves out
    the files that are the same as in the base, and on any other git error
    the files are kept. ``note`` names the files that start from the base,
    or says that git could not tell the changes of the base apart."""
    from . import gitutil

    if not base_sha or base_sha == head_sha:
        # The head is on the base itself: nothing to tell apart.
        return list(files), [], {}, ""
    try:
        gitutil.run(["merge-base", "--is-ancestor", base_sha, last_sha],
                    cwd=str(repo))
        return list(files), [], {}, ""
    except gitutil.GitError:
        pass
    tree, conflicts = _merged_tree(repo, last_sha, base_sha)
    starts, note = {}, MERGE_UNREAD_NOTE
    try:
        own = changed_files(repo, base_sha, head_sha)
        if tree:
            kept = changed_files(repo, tree, head_sha)
            # A file with a conflict may have a new name in the head.
            clash = set(conflicts)
            clash |= {item.path for item in kept if item.old_path in clash}
            again = [item for item in own
                       if item.path in clash or item.old_path in clash]
            clash |= {item.path for item in again}
            kept = [item for item in kept if item.path not in clash]
            starts = {item.path: tree for item in kept}
            starts.update((item.path, base_sha) for item in again)
            kept = sorted(kept + again, key=lambda item: item.path)
            note = ""
            if again:
                note = ("%d file%s read from the base on, because merging "
                        "the base into the last reviewed commit conflicts "
                        "there: %s" % (
                            len(again), "" if len(again) == 1 else "s",
                            ", ".join(item.path for item in again[:5])
                            + (", ..." if len(again) > 5 else "")))
        else:
            names = {item.path for item in own}
            kept = [item for item in files
                    if item.path in names or item.old_path in names]
    except gitutil.GitError:
        return list(files), [], {}, MERGE_UNREAD_NOTE
    paths = {item.path for item in kept}
    return kept, [item.path for item in files
                    if item.path not in paths], starts, note


def state_key(repo, head, head_sha):
    """Return the ``state.json`` key for a head ref.

    The branch name of ``head``, the same with and without a tag of that
    name (#316), or the full head sha when the checkout is detached. A bare
    sha (or a lookup that errors) falls back to the branches pointing at
    the head sha: exactly one branch name wins, otherwise the full head
    sha (never ``""``). An explicit ``--branch`` still wins because
    callers pass it instead of calling this.
    """
    from . import gitutil

    try:
        out = gitutil.short_name(gitutil.run(
            ["rev-parse", "--symbolic-full-name", head], cwd=repo).strip())
    except gitutil.GitError:
        out = ""
    if out != "" and out != "HEAD":
        return out
    try:
        refs = gitutil.run(
            ["for-each-ref", "--points-at", head_sha,
             "--format=%(refname)", "refs/heads", "refs/remotes"],
            cwd=repo,
        )
    except gitutil.GitError:
        return head_sha
    names = []
    for line in refs.splitlines():
        ref = line.strip()
        if not ref:
            continue
        if ref.startswith("refs/heads/"):
            name = ref[len("refs/heads/"):]
        elif ref.startswith("refs/remotes/"):
            rest = ref[len("refs/remotes/"):]
            parts = rest.split("/", 1)
            if len(parts) != 2:
                continue
            name = parts[1]
        else:
            continue
        if name == "HEAD" or name.endswith("/HEAD"):
            continue
        if name and name not in names:
            names.append(name)
    if len(names) == 1:
        return names[0]
    return head_sha


def _parse_numstat(raw):
    """Parse ``git diff -z --numstat`` into {new_path: (added, deleted, old)}."""
    result = {}
    if not raw:
        return result
    parts = raw.split("\0")
    index = 0
    while index < len(parts):
        part = parts[index]
        if part == "":
            index += 1
            continue
        if "\t" not in part:
            # A bare path: only valid as a rename target consumed below.
            index += 1
            continue
        fields = part.split("\t")
        if len(fields) < 3:
            index += 1
            continue
        added_raw, deleted_raw = fields[0], fields[1]
        first = "\t".join(fields[2:])
        added = 0 if added_raw == "-" else int(added_raw)
        deleted = 0 if deleted_raw == "-" else int(deleted_raw)
        if first == "":
            # Rename/copy with -z: empty path field, then old and new
            # as their own NUL-terminated fields.
            old = parts[index + 1] if index + 1 < len(parts) else ""
            new = parts[index + 2] if index + 2 < len(parts) else ""
            if new != "":
                result[new] = (added, deleted, old if old != "" else None)
            elif old != "":
                result[old] = (added, deleted, None)
            index += 3
            continue
        nxt = parts[index + 1] if index + 1 < len(parts) else None
        if nxt is not None and nxt != "" and "\t" not in nxt:
            # Rename (or copy): old path in this record, new path next.
            result[nxt] = (added, deleted, first)
            index += 2
        else:
            result[first] = (added, deleted, None)
            index += 1
    return result


def _parse_name_status(raw):
    """Parse ``git diff -z --name-status`` into {new_path: (status, old)}."""
    result = {}
    if not raw:
        return result
    parts = raw.split("\0")
    index = 0
    while index < len(parts):
        part = parts[index]
        if part == "":
            index += 1
            continue
        if "\t" in part:
            fields = part.split("\t")
            code = fields[0]
            if code[:1] in ("R", "C"):
                old = "\t".join(fields[1:])
                new = parts[index + 1] if index + 1 < len(parts) else old
                result[new] = (code[:1], old)
                index += 2
            else:
                result["\t".join(fields[1:])] = (code[:1], None)
                index += 1
        else:
            code = part
            if code[:1] in ("R", "C"):
                old = parts[index + 1] if index + 1 < len(parts) else ""
                new = parts[index + 2] if index + 2 < len(parts) else old
                result[new] = (code[:1], old)
                index += 3
            elif len(code) == 1 and index + 1 < len(parts):
                result[parts[index + 1]] = (code, None)
                index += 2
            else:
                index += 1
    return result


def changed_files(repo, start, head_sha):
    """The :class:`ChangedFile` list of ``start..head_sha``, by path."""
    from . import gitutil

    diff_range = "%s..%s" % (start, head_sha)
    numbers = _parse_numstat(gitutil.run(
        ["diff", "-z", "--numstat", "-M", diff_range], cwd=str(repo)))
    statuses = _parse_name_status(gitutil.run(
        ["diff", "-z", "--name-status", "-M", diff_range], cwd=str(repo)))
    files = []
    for new_path, (added, deleted, old) in numbers.items():
        status, old_from_status = statuses.get(new_path, ("M", None))
        old_path = old if old is not None else old_from_status
        files.append(
            ChangedFile(
                path=new_path,
                added=added,
                deleted=deleted,
                status=status,
                old_path=old_path,
            )
        )
    for new_path, (status, old_path) in statuses.items():
        if new_path not in numbers:
            files.append(
                ChangedFile(
                    path=new_path,
                    added=0,
                    deleted=0,
                    status=status,
                    old_path=old_path,
                )
            )
    files.sort(key=lambda item: item.path)
    return files


def refuse_option(what, name):
    """Raise GitError when git would read ``name`` as an option.

    No branch, tag or commit id starts with "-"; ``what`` is the flag or
    setting that gave the name.
    """
    from . import gitutil

    if str(name).startswith("-"):
        raise gitutil.GitError(
            "%s %r reads as an option, not as a branch, tag or commit"
            % (what, name))


def resolve(repo, base=None, head=None, full=False, state=None, key=None):
    """Resolve the diff scope for ``head`` against ``base`` (or state).

    ``head`` defaults to ``HEAD`` and ``base`` to
    ``config.target_branch``. When ``state`` holds a sha for this head's
    key that is an ancestor of head (and ``full`` is false), the diff
    range is ``<state-sha>..<head>`` (incremental); otherwise it is
    ``<merge-base>..<head>``.
    """
    from . import config as config_mod
    from . import gitutil

    repo = Path(repo)
    head_ref = head if head is not None else "HEAD"
    refuse_option("--head", head_ref)
    head_sha = gitutil.run(["rev-parse", head_ref], cwd=repo).strip()
    from_config = base is None
    if from_config:
        base = config_mod.load(repo).target_branch
    # merge-base would take it for an option and answer without a base
    refuse_option("target_branch" if from_config else "--base", base)
    try:
        merge_base = gitutil.run(
            ["merge-base", base, head_ref], cwd=repo).strip()
    except gitutil.GitError as exc:
        try:
            gitutil.run(["rev-parse", "--verify", "--quiet",
                         "%s^{commit}" % base], cwd=repo)
        except gitutil.GitError:
            # #88: say which setting names nothing, not git's exit 128.
            what = ("target_branch %r" % base if from_config
                    else "--base %r" % base)
            fix = ("set it with `rh config set target_branch <name>` or pass "
                   "--base" if from_config else "pass a branch that exists")
            from .review import _source_tracking_hint

            tail = _source_tracking_hint(repo, base) or "branches: %s; %s" % (
                config_mod.branch_list(repo), fix)
            raise gitutil.GitError(
                "%s is not a branch, tag or commit in this clone; %s"
                % (what, tail),
                stderr=exc.stderr, returncode=exc.returncode) from exc
        if exc.returncode != 1:
            raise
        # git exits 1, with no text, when the two share no commit (#473).
        complete = gitutil.run(["rev-parse", "--is-shallow-repository"],
                               cwd=repo).strip() == "false"
        hint = ("this clone is not shallow, so the two may share no history: "
                "check that the base is the branch the head was cut from"
                if complete else
                "a shallow clone may not reach it: run git fetch --unshallow, "
                "then the review again")
        what = ("target_branch %r" % base if from_config
                else "--base %r" % base)
        raise gitutil.GitError(
            "git found no merge base of %s and the head %s (%s); %s"
            % (what, head_ref, head_sha[:7], hint),
            stderr=exc.stderr, returncode=exc.returncode) from exc

    stored = state or {}
    if key is None:
        key = state_key(repo, head_ref, head_sha)
    range_from = merge_base
    incremental = False
    baseline_note = ""
    candidate = stored.get(key)
    if not full and isinstance(candidate, str) and candidate:
        try:
            gitutil.run(["merge-base", "--is-ancestor", candidate, head_sha], cwd=repo)
            range_from = candidate
            incremental = True
        except gitutil.GitError:
            range_from = merge_base
            incremental = False
        if incremental and baseline_in_base(
                repo, candidate, merge_base, head_sha):
            range_from = merge_base
            incremental = False
            baseline_note = STALE_BASELINE_NOTE

    files = changed_files(repo, range_from, head_sha)
    base_only, starts = [], {}
    if incremental:
        files, base_only, starts, baseline_note = drop_base_only(
            repo, files, merge_base, range_from, head_sha)
    return Scope(
        base_sha=merge_base,
        head_sha=head_sha,
        range_from=range_from,
        files=files,
        incremental=incremental,
        base_only=base_only,
        baseline_note=baseline_note,
        starts=starts,
    )
