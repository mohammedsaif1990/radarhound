"""Paths cited in changed docs that do not exist at head (#148).

Model-free: every changed document, prose or decision, is read for
repository paths on the lines this change adds, and each path is looked up
in the head commit's tree. A path that is not there is listed in the
report, so a doc that names hundreds of files is not passed over silently.
A path whose first folder is not a folder at head or at the base, and is not
one letter or two off one, is not listed: it is most likely a runtime or
example path a doc describes, not a repository path (#224). A path that a
sentence gives as an example is listed last and marked, and one with a
placeholder name ("foo", "path/to") is not listed (#368).
"""

from __future__ import annotations

import difflib
import re
import subprocess

# A path with at least one "/" and a file extension, optionally with
# ":line" or ":start-end". Not preceded by a word character, "/", ".", ":"
# or "-", so URLs ("https://host/a.py") and absolute paths ("/usr/x.py")
# are skipped. A systemd optional-file prefix makes "-/etc/x.env" match as
# "-/etc/x.env"; cited_paths drops it as the absolute path it is (#242).
_PATH_RE = re.compile(
    r"(?<![\w/.:-])((?:[\w.-]+/)+[\w.-]*\.[A-Za-z0-9]{1,8})"
    r"(?::\d+(?:-\d+)?)?(?![\w/])")
_GLOB_CHARS = set("*?[]{}<>$")
# A first segment like "example.com" or "www.host": a domain, not a folder.
_DOMAIN_RE = re.compile(r"^(?:www\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
                        r"\.[A-Za-z]{2,}$")
_NUMBERS_RE = re.compile(r"^[\d./]+$")
_PLACEHOLDER_RE = re.compile(r"(?:^|/)(?:foo|bar|baz|path/to)(?=[/.])")
_EXAMPLE_RE = re.compile(
    r"\b(?:for\s+(?:example|instance)|such\s+as|e\.g\.|an?\s+example"
    r"|(?:example|sample)\s+(?:file|path)s?)(?![\w/-])", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(
    r"(?<!e\.g)(?<!i\.e)[.!?][\"')*_`]*\s", re.IGNORECASE)
# A line that starts a new paragraph: blank, or a list item, a heading, a
# table row, a quote or a fence.
_BLOCK_RE = re.compile(r"\s*(?:$|[-*+]\s|\d+[.)]\s|[#|>]|```|~~~)")
# Of these, a line that is a block of its own: the next one starts anew.
_ONE_LINE_RE = re.compile(r"\s*(?:[#|]|```|~~~)")
MAX_PER_REVIEW = 50


def head_tree(root, head_sha):
    """Every file path at ``head_sha`` and every folder above one."""
    from . import gitutil as gitutil_mod

    # -z: names with non-ASCII characters come out as they are, not
    # C-quoted (#151 review).
    out = gitutil_mod.run(
        ["ls-tree", "-r", "-z", "--name-only", head_sha], cwd=str(root))
    files = set()
    folders = set()
    for path in out.split("\0"):
        if not path:
            continue
        files.add(path)
        parts = path.split("/")
        for end in range(1, len(parts)):
            folders.add("/".join(parts[:end]))
    return files, folders


def cited_paths(text):
    """``[path, ...]`` cited in ``text``, in order, each once."""
    return list(_citations(text))


def _citations(text, before=""):
    """``{path: whether text gives it only as an example}``, in order.

    ``before`` is the part of the paragraph above ``text``."""
    text = str(text or "")
    seen = {}
    for match in _PATH_RE.finditer(text):
        path = match.group(1).rstrip(".")
        if path.startswith("./"):
            path = path[2:]
        if not path or set(path) & _GLOB_CHARS:
            continue
        first = path.split("/", 1)[0]
        if first and not first.strip("-"):
            # EnvironmentFile=-/etc/app/x.env: "-" is systemd's optional-file
            # prefix before an absolute path, not a repository folder (#242).
            continue
        if _DOMAIN_RE.match(first) or _NUMBERS_RE.match(path):
            # example.com/a.md, github.com/u/r.git, 1/2.5
            continue
        if _PLACEHOLDER_RE.search(path):
            continue
        sentence = _SENTENCE_END_RE.split(
            "%s %s" % (before, text[:match.start()]))[-1]
        seen[path] = (bool(_EXAMPLE_RE.search(sentence))
                      and seen.get(path, True))
    return seen


def missing_refs(added_by_doc, files, folders, limit=MAX_PER_REVIEW,
                 ignored=None, base_folders=None):
    """``([{"doc", "line", "ref"}], total)`` for cited paths not in the
    head tree: the first ``limit`` entries and how many there were in all.

    ``added_by_doc`` maps a doc path to ``{line number: added text}``. A
    path is resolved from the repository root and from the doc's own
    folder; it exists when either names a file or a folder at head. It is
    listed only when, from the root or the doc's folder, its first folder
    is a repository folder: one at head, one in ``base_folders`` (a folder
    the change renamed or removed), or a near miss of a folder beside it
    (a typo). ``data/cache/run.json`` with none of these is a runtime or
    example path, not a repository path (#224).
    ``ignored(paths)`` returns the ones git ignores (runtime or generated
    files a doc may rightly name); those are not listed. A path given as
    an example has ``"example": True`` and stands after the others.
    """
    pending = []
    for doc in sorted(added_by_doc):
        doc_dir = doc.rsplit("/", 1)[0] if "/" in doc else ""
        before = ""
        for line_no in sorted(added_by_doc[doc]):
            text = str(added_by_doc[doc][line_no] or "")
            if line_no - 1 not in added_by_doc[doc] or _BLOCK_RE.match(text):
                before = ""
            citations = _citations(text, before)
            before = ("" if _ONE_LINE_RE.match(text)
                      else "%s %s" % (before, text))
            for ref, example in citations.items():
                candidates = [ref]
                if doc_dir:
                    candidates.append(_join(doc_dir, ref))
                if any(c in files or c in folders for c in candidates):
                    continue
                anchors = [_anchor("", ref)]
                if doc_dir:
                    anchors.append(_anchor(doc_dir, ref))
                if not any(_is_repo_folder(a, folders, base_folders)
                           for a in anchors):
                    continue
                entry = {"doc": doc, "line": line_no, "ref": ref}
                if example:
                    entry["example"] = True
                pending.append((entry, candidates))
    if pending and ignored is not None:
        skip = set(ignored(sorted({c for _e, cands in pending
                                   for c in cands})))
        pending = [(entry, cands) for entry, cands in pending
                   if not any(c in skip for c in cands)]
    entries = sorted((entry for entry, _cands in pending),
                     key=lambda entry: "example" in entry)
    return entries[:limit], len(entries)


def _is_repo_folder(anchor, folders, base_folders):
    """Whether ``anchor`` is the root, a folder at head or at the base,
    or a near miss of a folder beside it at head ("radarhoud" for
    "radarhound")."""
    if anchor == "" or anchor in folders or anchor in (base_folders or ()):
        return True
    parent, _sep, name = anchor.rpartition("/")
    siblings = [f.rpartition("/")[2] for f in folders
                if f.rpartition("/")[0] == parent]
    return bool(difflib.get_close_matches(name, siblings, n=1, cutoff=0.8))


def _anchor(folder, ref):
    """The folder ``ref`` names first, resolved from ``folder``: for
    ``../src/x.py`` from ``docs`` it is ``src``, and for ``../a.md`` it is
    ``""``, the root, which always exists."""
    pieces = []
    for piece in ref.split("/")[:-1]:
        if piece == "." or not piece:
            continue
        pieces.append(piece)
        if piece != "..":
            break
    return _join(folder, "/".join(pieces))


def _join(folder, ref):
    parts = folder.split("/") if folder else []
    for piece in ref.split("/"):
        if piece == "..":
            if parts:
                parts.pop()
        elif piece and piece != ".":
            parts.append(piece)
    return "/".join(parts)


def git_ignored(root):
    """A function returning the paths git ignores in ``root``."""

    def ignored(paths):
        if not paths:
            return []
        try:
            done = subprocess.run(
                ["git", "check-ignore", "--no-index", "--stdin", "-z"],
                cwd=str(root), input="\0".join(paths) + "\0",
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30)
        except (OSError, subprocess.SubprocessError):
            return []
        # Exit 1 means none is ignored; anything else but 0 is an error.
        if done.returncode not in (0, 1):
            return []
        return [p for p in done.stdout.split("\0") if p]

    return ignored


def find(root, head_sha, doc_paths, diff_text_by_file, base_sha=None):
    """``(entries, total)`` of missing cited paths for the changed
    ``doc_paths``; ``base_sha``'s folders count as repository folders too.
    Never raises: a failure returns ``([], 0)``."""
    from . import findings as findings_mod

    try:
        added_by_doc = {}
        for path in doc_paths:
            added = findings_mod._added_line_map(
                diff_text_by_file.get(path) or "")
            if added:
                added_by_doc[path] = added
        if not added_by_doc:
            return [], 0
        files, folders = head_tree(root, head_sha)
        base_folders = set()
        if base_sha:
            try:
                base_folders = head_tree(root, base_sha)[1]
            except Exception:
                base_folders = set()
        return missing_refs(added_by_doc, files, folders,
                            ignored=git_ignored(root),
                            base_folders=base_folders)
    except Exception:
        return [], 0
