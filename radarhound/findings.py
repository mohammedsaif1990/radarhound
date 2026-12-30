"""Findings store: fingerprints plus ``findings.jsonl`` (B1b, B2 lessons).

Fingerprint = sha1(file + "|" + normalised title (lowercase, words
only) + "|" + sha1 of the stripped text of ``line_start`` in the head
snapshot), first 16 hex. ``findings.jsonl`` holds one record per
fingerprint: ``{fp, status, first_review, last_review, severity, file,
line_start, title, body, anchor_text, anchor_sha1, history}`` and is
rewritten atomically.

A new finding with a known fp: ``declined`` -> suppressed (listed in
the review under ``suppressed``); ``open`` -> shown as "still open";
``accepted``/``fixed`` -> raised again as a regression. After a review,
every ``open`` finding in a file changed by this review whose
fingerprint did not recur and whose ``anchor_text`` no longer appears as
any stripped line of that file in the head snapshot -> ``fixed``.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import os
import re
from pathlib import Path

from .snapshot import is_network_path, read_path

from . import fsutil

STORE_FILE = ".radarhound/findings.jsonl"

STATUSES = ("open", "accepted", "declined", "fixed")


def normalize_title(title):
    """Lowercase a title down to its words (joined by one space)."""
    return " ".join(re.findall(r"[a-z0-9]+", str(title or "").lower()))


_SEVERITY_RANK = {"Minor": 0, "Major": 1, "Critical": 2}


#: The stakes that make a finding material: the failure costs money or
#: stock, damages data, or reaches users at scale (#99).
HARM_STAKES = ("money", "stock", "data", "users")


def propose_call(finding):
    """Return the triage call for a verified finding (B10, B35a).

    ``"note"`` for ``kind`` in (``"test"``, ``"doc"``), before the
    origin check (a pre-existing test or doc note is still a note);
    ``"separate task"`` when the defect predates the change;
    ``"fix now"`` for one of ``HARM_STAKES``; ``"lean"``
    for a rare, no-stakes finding whose fix is heavy (#44); ``"fix
    now"`` when the failure is silent; ``"lean"`` for a rare, visible,
    no-stakes finding. Any ``None`` input falls through to
    ``"fix now"`` (never guess lean).
    """
    try:
        kind = finding.get("kind") if isinstance(finding, dict) else None
    except Exception:
        kind = None
    if kind in ("test", "doc"):
        return "note"
    try:
        origin = finding.get("origin") if isinstance(finding, dict) else None
    except Exception:
        origin = None
    try:
        stakes = finding.get("stakes") if isinstance(finding, dict) else None
    except Exception:
        stakes = None
    try:
        visible = finding.get("visible") if isinstance(finding, dict) else None
    except Exception:
        visible = None
    try:
        likelihood = finding.get("likelihood") if isinstance(finding, dict) else None
    except Exception:
        likelihood = None
    try:
        cost = finding.get("cost") if isinstance(finding, dict) else None
    except Exception:
        cost = None
    if origin == "pre-existing":
        return "separate task"
    if stakes in HARM_STAKES:
        return "fix now"
    # A rare failure with nothing at stake whose fix is a redesign is not
    # worth holding this change for, silent or not (#44).
    if likelihood == "rare" and stakes == "none" and cost == "heavy":
        return "lean"
    if visible is False:
        return "fix now"
    if likelihood == "rare":
        return "lean"
    return "fix now"


def added_lines(diff_text):
    """Line numbers (new side) that a unified diff adds."""
    return set(_added_line_map(diff_text))


def _added_line_map(diff_text):
    """{line number (new side): text} of the lines a unified diff adds."""
    added = {}
    line_no = None
    # Split on newlines only: a form feed or a Unicode separator inside a
    # source line must not start a new one.
    for line in str(diff_text or "").split("\n"):
        line = line[:-1] if line.endswith("\r") else line
        if line.startswith("@@"):
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            line_no = int(match.group(1)) if match else None
            continue
        # File headers (+++/---) come before the first hunk; inside a hunk
        # "+++x" is an added line "++x".
        if line_no is None:
            continue
        if line.startswith("+"):
            added[line_no] = line[1:]
            line_no += 1
        elif line.startswith("-"):
            continue
        elif line.startswith("\\"):
            continue
        else:
            line_no += 1
    return added


def _rewritten_lines(diff_text):
    """New-side numbers of added lines in a run that follows removed
    lines: such a run may rewrite or move old code, and part of a line in
    it can be as old as the file (#69). Pure insertions are not in it."""
    rewritten = set()
    line_no = None
    removed = 0
    for line in str(diff_text or "").split(chr(10)):
        line = line[:-1] if line.endswith(chr(13)) else line
        if line.startswith("@@"):
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            line_no = int(match.group(1)) if match else None
            removed = 0
            continue
        if line_no is None:
            continue
        if line.startswith("+"):
            # Every added line in a run that follows removed lines may
            # carry old code (a rewrite, or old code moved down past an
            # insertion), so none of them proves the cited code is new.
            if removed > 0:
                rewritten.add(line_no)
            line_no += 1
        elif line.startswith("-"):
            removed += 1
        elif line.startswith("\\"):
            continue
        else:
            removed = 0
            line_no += 1
    return rewritten


def _diff_line_texts(diff_text, sign):
    """The stripped, non-blank texts of the lines a diff adds (``+``)
    or removes (``-``), file headers left out."""
    out = set()
    in_hunk = False
    for line in str(diff_text or "").split(chr(10)):
        line = line.rstrip(chr(13))
        if line.startswith("@@"):
            in_hunk = True
            continue
        if in_hunk and line.startswith(sign):
            text = line[1:].strip()
            if text:
                out.add(text)
    return out


def _uncaused(finding, files, incremental=False):
    """Why an ``introduced`` or ``worsened`` finding is old code, or None.

    The verifier names the changed line that causes the defect
    (``cause``: a strict ``path:line``, or "none"; anything else was
    dropped as no answer when it was read). It is old code only when the
    change does not touch the finding's own file, and the cause is
    "none" or a file the change does not touch either. A finding in a
    changed file keeps the verifier's word: a deleted guard has no added
    line to name. No answer leaves it alone too. An incremental scope
    lists only the latest push, so it is skipped.
    """
    cause = finding.get("cause")
    if not cause or not files or incremental:
        return None
    touched = set()
    for item in files:
        for name in (getattr(item, "path", None), getattr(item, "old_path", None)):
            if name:
                touched.add(_norm_path(name))
    if _is_touched(_norm_path(finding.get("file")), touched):
        return None
    if cause == "none":
        return ("the verifier named no changed line on its failing path, "
                "and the change does not touch this file")
    path = _norm_path(cause).rsplit(":", 1)[0]
    if _is_touched(path, touched):
        return None
    return ("its cause, %s, is in a file this change does not touch, nor "
            "is this one" % cause)


def _removed_lines(diff_text):
    """{line number (old side): text} of the lines a unified diff removes."""
    removed = {}
    line_no = None
    for line in str(diff_text or "").split("\n"):
        line = line[:-1] if line.endswith("\r") else line
        if line.startswith("@@"):
            match = re.match(r"^@@ -(\d+)", line)
            line_no = int(match.group(1)) if match else None
            continue
        if line_no is None or line.startswith("\\"):
            continue
        if line.startswith("-"):
            removed[line_no] = line[1:]
            line_no += 1
        elif not line.startswith("+"):
            line_no += 1
    return removed


def _added_line_numbers(diff_text):
    """New-side numbers of the lines a unified diff adds."""
    added = set()
    line_no = None
    for line in str(diff_text or "").split("\n"):
        line = line[:-1] if line.endswith("\r") else line
        if line.startswith("@@"):
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", line)
            line_no = int(match.group(1)) if match else None
            continue
        if line_no is None or line.startswith("\\"):
            continue
        if line.startswith("+"):
            added.add(line_no)
            line_no += 1
        elif not line.startswith("-"):
            line_no += 1
    return added


def _parse_base(base):
    """``(path, first, last)`` of a base ("path:N" or "path:N-M"), or
    None when its line part is not numbers."""
    path, _sep, numbers = base.rpartition(":")
    first, _dash, last = numbers.partition("-")
    try:
        first = int(first)
        last = int(last) if last else first
    except ValueError:
        return None
    return path, first, last


#: Words of a line of code that say nothing about which code it is, in any
#: case.
_CODE_WORDS = frozenset(
    "and async await bool boolean break case catch class const continue def "
    "elif else except export extends false final finally float for "
    "from fun function implements import int interface lambda let new none "
    "not null pass private protected public raise return self static str "
    "string super switch this throw true try undefined val var void "
    "while with yield".split())


def _code_names(line):
    """The names of three or more characters that a line of code uses, with
    case and underscores left out, so that a change of style still matches."""
    return {name.replace("_", "").lower()
            for name in re.findall(r"[A-Za-z_]\w{2,}", line)
            if name.lower() not in _CODE_WORDS}


def _code_parts(line):
    """The words and signs of a line of code, with case and underscores left
    out as in ``_code_names``."""
    return {part.replace("_", "").lower()
            for part in re.findall(r"\w+|[^\w\s]", line)}


def _reads_alike(old, new_lines):
    """Whether the removed line ``old`` reads like one of ``new_lines``, so
    that it is the same code moved or rewritten: one of them uses two of its
    names or more, and six of ten, or is the same line of some length. One
    name says too little, so a line with one also needs six of ten of its
    words and signs."""
    old = old.strip()
    names = _code_names(old)
    if len(names) == 1:
        need, parts = 1, _code_parts(old)
    else:
        need, parts = max(2, 0.6 * len(names)), set()
    return any(
        (len(old) >= 12 and new.strip() == old)
        or (len(names & _code_names(new)) >= need
            and len(parts & _code_parts(new)) >= 0.6 * len(parts))
        for new in new_lines)


def _base_rewritten(base, removed_of, cited):
    """Whether ``base`` (valid: ``_base_line_exists`` passed) reaches a
    line this change removed or rewrote, one line either side for a
    verifier that counts a line off (#238), and whether that line reads like
    one of the ``cited`` lines: a line that was rewritten but is other code
    is not their past (#454). ``removed_of(path)`` gives the removed lines
    of a base path by old-side number, or None when the diff cannot
    tell (a renamed file's path-limited diff shows every line as added):
    then the verifier keeps its word. A base line the change left alone is
    a sibling of the cited code, not its earlier version: new lines that
    copy its defect are a new instance of it."""
    path, first, last = _parse_base(base)
    removed = removed_of(path)
    if removed is None:
        return True
    return any(first - 1 <= number <= last + 1 and _reads_alike(text, cited)
               for number, text in removed.items())


def _base_line_exists(base, new_files, base_lines):
    """Whether ``base`` ("path:N" or "path:N-M") names a line of a file
    that existed before the change. Without ``base_lines`` only a file
    the change added is refused."""
    parsed = _parse_base(base)
    if parsed is None:
        return False
    path, first, last = parsed
    if (first < 1 or last < first
            or _is_touched(path, {_norm_path(n) for n in new_files})):
        return False
    if base_lines is None:
        return True
    total = base_lines(path)
    return total is not None and last <= total


def _norm_path(name):
    return str(name or "").replace(chr(92), "/").strip()


def _is_touched(path, touched):
    """Whether ``path`` names a changed file. A diff prefix ("a/", "b/",
    "./") or an absolute path to the clone still counts; a relative
    "pkg/utils.py" does not match a changed root "utils.py"."""
    if not path:
        return False
    absolute = path.startswith("/") or bool(re.match(r"^[A-Za-z]:/", path))
    for name in touched:
        if path == name or (absolute and path.endswith("/" + name)):
            return True
        for prefix in ("./", "a/", "b/"):
            if path.startswith(prefix) and path[len(prefix):] == name:
                return True
    return False


def base_line_counter(repo, base_sha):
    """``count(path)``: the number of lines of ``path`` at ``base_sha``,
    or None when it is not a file there (or git fails). Cached."""
    from . import gitutil

    cache = {}
    texts = {}

    def count(path):
        if not base_sha or not path:
            return None
        if path not in cache:
            try:
                # Only a regular file counts: a folder or submodule would
                # print a listing, a symlink its target path (#96 review).
                entry = gitutil.run(["ls-tree", base_sha, "--", path],
                                    cwd=repo).split(" ", 1)[0]
                if entry not in ("100644", "100755"):
                    cache[path] = None
                else:
                    text = gitutil.run(
                        ["show", "%s:%s" % (base_sha, path)], cwd=repo)
                    # Lines as git counts them: newlines, not form feeds
                    # or Unicode separators inside a line.
                    cache[path] = text.count("\n") + (
                        1 if text and not text.endswith("\n") else 0)
                    texts[path] = {line.strip() for line in text.split("\n")
                                   if line.strip()}
            except Exception:
                cache[path] = None
        return cache[path]

    def lines(path):
        """The stripped lines of ``path`` at the base, or None (#116)."""
        if count(path) is None:
            return None
        return texts.get(path)

    count.lines = lines
    return count


# A shorter added line ("}", "return None") says nothing about new code.
_TELLING_LINE = 12


def correct_origins(findings, scope, diff_text_by_file, base_lines=None):
    """A finding on code this change added is never pre-existing, and
    one whose cause the change does not touch is never introduced.

    The verifier judges ``origin``; this overrides ``pre-existing`` when
    the finding's file is new in the change, or when every line it cites
    was added by the change. It overrides ``introduced`` and ``worsened``
    when the verifier's ``cause`` is "none" or a file outside the change.
    A ``pre-existing`` whose verifier cites the same defect in
    pre-change code the change removed or rewrote (``base_cause``) keeps
    its word (#96, #238); ``base_lines``
    (``path -> line count at the base``, or None) checks that line exists.
    Returns the number of findings corrected.
    """
    files = list(getattr(scope, "files", None) or [])
    texts = diff_text_by_file or {}
    # Lines the change deleted with whole files: an "added" file that
    # carries many of them was moved (a rename below git's similarity
    # threshold), not written in this change.
    deleted_lines = set()
    for item in files:
        if str(getattr(item, "status", "") or "").upper().startswith("D"):
            deleted_lines |= _diff_line_texts(texts.get(str(item.path), ""), "-")
    new_files = set()
    moved = set()
    for item in files:
        status = str(getattr(item, "status", "") or "").upper()
        if getattr(item, "old_path", None) or status[:1] in ("R", "C"):
            # The path-limited diff of a renamed file shows every line as
            # added; its lines say nothing about what the change wrote.
            moved.add(str(item.path))
        elif status.startswith("A"):
            own = _diff_line_texts(texts.get(str(item.path), ""), "+")
            if own and deleted_lines and (
                    len(own & deleted_lines) >= 0.3 * len(own)):
                moved.add(str(item.path))
            else:
                new_files.add(str(item.path))
    added_by_file = {}
    corrected = 0
    removed_by_file = {}

    def _removed_elsewhere(path):
        """Lines the change removed from files other than ``path``."""
        if not removed_by_file:
            for other, text in texts.items():
                removed_by_file[str(other)] = _diff_line_texts(text, "-")
        out = set()
        for other, removed in removed_by_file.items():
            if other != path:
                out |= removed
        return out

    removed_numbers = {}

    def _removed_of(base_path):
        """The lines the change removed from ``base_path`` by old-side
        number, or None for the old path of a renamed or copied file, whose
        path-limited diff shows every line as added."""
        if not removed_numbers:
            for item in files:
                path = str(item.path)
                old = getattr(item, "old_path", None)
                status = str(getattr(item, "status", "") or "").upper()
                if old or status[:1] in ("R", "C"):
                    removed_numbers[_norm_path(old or path)] = None
                else:
                    removed_numbers.setdefault(
                        _norm_path(path),
                        _removed_lines(texts.get(path, "")))
        return removed_numbers.get(_norm_path(base_path), {})

    moves = []

    def _moves():
        """Removed runs and line counts of the change, read once."""
        if not moves:
            moves.append(_removed_runs(texts))
        return moves[0]

    def _cited(finding, path):
        """The cited line numbers, or None when they cannot be read."""
        try:
            start = int(finding.get("line_start") or 0)
            end = int(finding.get("line_end") or start)
        except (TypeError, ValueError):
            return None
        end = max(start, end)
        if path not in added_by_file:
            added_by_file[path] = _added_line_map(texts.get(path, ""))
        if start < 1 or end - start + 1 > max(len(added_by_file[path]), 1):
            return None
        return range(start, end + 1)

    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        if finding.get("origin") in ("introduced", "worsened"):
            why = _uncaused(finding, files,
                            bool(getattr(scope, "incremental", False)))
            if not why:
                why = _moved_unchanged(finding, _cited, added_by_file,
                                       texts, _moves())
            if why:
                finding["origin_was"] = finding["origin"]
                finding["origin"] = "pre-existing"
                finding["origin_corrected"] = why
                corrected += 1
            continue
        if finding.get("origin") != "pre-existing":
            continue
        path = str(finding.get("file") or "")
        if path in moved:
            continue
        cited = _cited(finding, path)
        added = added_by_file.get(path, {})
        # Code carried over from a file this change deleted is old code,
        # even in a file that is new: most of its cited lines (short ones
        # such as "return None" or "}" left out, unless every cited line is
        # short) were deleted with a file.
        if cited is not None and deleted_lines:
            lines = [added.get(number, "").strip() for number in cited]
            lines = [text for text in lines if text]
            telling = [text for text in lines if len(text) >= 12] or lines
            carried = sum(1 for text in telling if text in deleted_lines)
            if telling and carried * 2 > len(telling):
                continue
        if path in new_files:
            why = "the file is new in this change"
        elif cited is not None and _absent_from_base(
                finding, path, cited, added, base_lines,
                _removed_elsewhere(path)):
            # #116: the code the finding cites was not in the file before
            # the change, whatever the diff's shape (a rewrite, a move, a
            # mix of new and context lines): it cannot be older code.
            why = "the code it cites is not in this file before the change"
        else:
            if cited is None:
                continue
            if not all(number in added for number in cited):
                # The verifier's word stays: the defect may be older. The
                # report says that new code is cited too (#528).
                if any(len(added.get(number, "").strip()) >= _TELLING_LINE
                       for number in cited):
                    finding["cites_new_code"] = True
                continue
            # A rewritten line is not proof of new code: the cited part may
            # be the half the change kept.
            if any(number in _rewritten_lines(texts.get(path, ""))
                   for number in cited) and not _quotes_new_code(
                        finding, [added.get(n, "") for n in cited],
                        texts.values()):
                continue
            # Every cited line is new, but the verifier pointed at the same
            # defect in the pre-change code: the change rewrote the code and
            # kept the defect, so new lines are no proof of a new one (#96).
            # Only here, where it would otherwise be relabelled: a finding
            # on untouched lines needs no note, and one in a new file is new.
            # The base line must be one the change removed or rewrote: an
            # untouched line elsewhere only shows the same mistake exists
            # beside the new code (#238). And it must read like a cited
            # line, or it is other code (#454).
            base = _norm_path(finding.get("base_cause"))
            if base and base != "none" and _base_line_exists(
                    base, new_files, base_lines) and _base_rewritten(
                        base, _removed_of,
                        [added.get(number, "") for number in cited]):
                finding["origin_base"] = base
                continue
            why = "every line it cites was added by this change"
        finding["origin_was"] = "pre-existing"
        finding["origin"] = "introduced"
        finding["origin_corrected"] = why
        corrected += 1
    return corrected


# Cited lines this short together take their neighbours to tell them apart.
_TELLING_CHARS = 30
_NO_COPY = "no other file at the head holds the code it cites"

# A backup name: the live file's path, then a mark or a date.
_BACKUP_NAME = re.compile(
    r"^(.+?)(?:[._ -](?:bak|bkp|bk|orig|old|save|sav|backup|copy|prev|tmp)[._ 0-9-]*"
    r"|[._-](?:[0-9]{6,}|[0-9]{4}-[0-9]{2}-[0-9]{2})[0-9._-]*|~)$", re.I)
# The most files read in the search for one finding's live copy.
_COPY_FILES = 50


def settle_deleted_files(findings, scope, repo):
    """Old code in a file the change deletes is not in the reviewed tree
    (#474). Such a ``pre-existing`` finding moves to a file at the head
    that holds the lines it cites; with none it is refuted. A finding the
    change introduced stays: there the deletion is the defect. Returns
    ``(kept, refuted, merged)``."""
    from . import gitutil

    gone = {}
    for item in getattr(scope, "files", None) or []:
        if str(getattr(item, "status", "") or "").upper().startswith("D"):
            gone[_norm_path(item.path)] = str(item.path)
    kept, refuted, moved, merged = [], [], False, 0
    for finding in findings or []:
        old = None
        if (isinstance(finding, dict)
                and finding.get("origin") == "pre-existing"):
            old = gone.get(_norm_path(finding.get("file")))
        if old is None:
            kept.append(finding)
            continue
        try:
            place, others, why = _live_copy(finding, old, scope, repo)
        except (gitutil.GitError, OSError, TypeError, ValueError):
            # Not looked for is not "no copy": it stays as filed.
            place, why = None, None
        if place is None and why is None:
            kept.append(finding)
            continue
        if place is None:
            refuted.append({"finding": finding, "deleted_file": old,
                            "reason":
                            "this change deletes its file, and %s" % why})
            continue
        finding["moved_from"] = "%s:%s" % (old, finding.get("line_start"))
        finding["file"], finding["line_start"], finding["line_end"] = place
        _move_evidence(finding, old, scope, repo)
        note = ("Filed first against %s, which this change deletes; the "
                "same code is here." % old)
        if others:
            note += " Other places that hold it: %d." % others
        finding["body"] = ("%s\n\n%s"
                           % (finding.get("body") or "", note)).strip()
        kept.append(finding)
        moved = True
    if moved:
        # Moved ones go last, so none absorbs a finding already filed there.
        kept, merged = dedupe(sorted(kept, key=lambda f: "moved_from" in f))
    return kept, refuted, merged


def _move_evidence(finding, old, scope, repo):
    """Evidence that names the deleted file ``old`` would be read against
    the live one: the finding's new place stands for those entries. Its
    bare name counts only when no file at the head has that name."""
    from . import gitutil

    evidence = finding.get("evidence")
    if not isinstance(evidence, list):
        return
    named = [old]
    base = old.rpartition("/")[2]
    if base != old:
        try:
            listed = gitutil.run(
                ["ls-tree", "-r", "-z", "--name-only", scope.head_sha],
                cwd=repo)
        except gitutil.GitError:
            listed = base  # not known to be free, so it stays
        if base not in {path.rpartition("/")[2] for path in listed.split("\0")}:
            named.append(base)
    names = re.compile(r"(?<![\w./\\-])(?:%s)(?![\w-]|\.\w)"
                       % "|".join(map(re.escape, named)))
    def plain(entry):
        text = str(entry).replace("\\", "/")
        return re.sub(r"(?<![\w./-])(?:\./)+", "", text)

    rest = [entry for entry in evidence if not names.search(plain(entry))]
    if len(rest) != len(evidence):
        rest.insert(0, "%s:%d" % (finding["file"], finding["line_start"]))
    finding["evidence"] = rest


def _live_copy(finding, old, scope, repo):
    """``(place, others, why)`` for the lines ``finding`` cites in the
    deleted file ``old``: ``place`` is ``(path, line_start, line_end)`` in
    the best file at the head that holds them and ``others`` counts the
    other places; with no place, ``why`` says why there is none, or is
    None when the search was cut short. A search that fails raises."""
    from . import gitutil

    def read(rev, path):
        text = gitutil.run(["show", "%s:%s" % (rev, path)], cwd=repo)
        # The final newline is no line that a copy would have to match.
        if text.endswith("\n"):
            text = text[:-1]
        return [line.strip() for line in text.split("\n")]

    start = int(finding.get("line_start") or 0)
    end = max(start, int(finding.get("line_end") or start))
    lines = read(scope.start_of(old), old)
    if not 1 <= start <= len(lines):
        return None, 0, "it cites no line of that file to look for"
    end = min(end, len(lines))
    low, high = start - 1, end
    while (sum(map(len, lines[low:high])) < _TELLING_CHARS
           and (low > 0 or high < len(lines))):
        low, high = max(low - 1, 0), min(high + 1, len(lines))
    block = lines[low:high]
    probe = max(block, key=len)
    if not probe:
        return None, 0, _NO_COPY

    try:
        found = gitutil.run(
            ["grep", "-n", "-z", "-I", "-F", "-e", probe, scope.head_sha,
             "--"], cwd=repo)
    except gitutil.GitError as exc:
        if exc.returncode != 1:  # 1: no match
            raise
        found = ""
    # A file name may hold a newline, so a row is not one line.
    hits = [(path, int(number)) for path, number in re.findall(
        re.escape(scope.head_sha) + r":([^\0]+)\0(\d+)\0", found)]
    # A backup copy is named after its live file; then the same folder.
    named = _BACKUP_NAME.match(old)
    original = named.group(1) if named else None
    folder = old.rpartition("/")[0]
    hits.sort(key=lambda hit: (hit[0] != original,
                               hit[0].rpartition("/")[0] != folder, hit))
    offset = block.index(probe)
    texts, places, cut = {}, [], False
    for path, number in hits:
        if path not in texts:
            if len(texts) >= _COPY_FILES:
                cut = True
                continue
            texts[path] = read(scope.head_sha, path)
        first = number - 1 - offset
        if first >= 0 and texts[path][first:first + len(block)] == block:
            top = first + start - low
            places.append((path, top, top + end - start))
    why = _NO_COPY
    if places and sum(map(len, block)) < _TELLING_CHARS:
        # Too little to tell a copy by: only a backup's own file counts.
        places = [place for place in places if place[0] == original]
        why = "the code it cites is too short to tell a copy by"
    cited = lines[start - 1:end]
    if not places and original and any(cited) and len(cited) < len(block):
        # A neighbour may have changed: the cited lines, once, in its own file.
        try:
            live = read(scope.head_sha, original)
        except gitutil.GitError:
            live = []
        at = [first for first in range(len(live) - len(cited) + 1)
              if live[first:first + len(cited)] == cited]
        if len(at) == 1:
            places = [(original, at[0] + 1, at[0] + len(cited))]
    if not places:
        # A short block counts in the original alone, and that is read
        # first: only a telling one can be in a file left unread.
        telling = sum(map(len, block)) >= _TELLING_CHARS
        return None, 0, None if cut and telling else why
    return places[0], len(set(places)) - 1, None


def mark_changed_lines(findings, scope, diff_text_by_file):
    """Set ``in_diff`` on every finding that cites a line (#360): True when
    the change added one of the cited lines, False when it added none. No
    mark when the diff cannot tell: no cited line, or a file that was
    renamed, copied or deleted or has no diff text."""
    texts = diff_text_by_file or {}
    added = {}
    for item in getattr(scope, "files", None) or []:
        status = str(getattr(item, "status", "") or "").upper()
        text = texts.get(str(item.path))
        # The path-limited diff of a renamed file shows every line as added.
        known = text and not getattr(item, "old_path", None) and (
            status[:1] not in ("R", "C", "D"))
        added[_norm_path(item.path)] = added_lines(text) if known else None
    for finding in findings or []:
        path = _norm_path(finding.get("file"))
        try:
            first = int(finding.get("line_start") or 0)
            last = max(first, int(finding.get("line_end") or first))
        except (TypeError, ValueError):
            continue
        if not path or first < 1:
            continue
        lines = next((added[name] for name in added
                      if _is_touched(path, (name,))), set())
        if lines is not None:
            finding["in_diff"] = any(first <= n <= last for n in lines)


_MISSING_NAME_WORDS = (
    "import", "not defined", "undefined", "nameerror", "unresolved",
    "missing symbol", "missing name", "no such name", "cannot resolve",
    "can't resolve", "not imported")


def _removed_runs(texts):
    """``(runs, removed, added)`` of a change: each run of consecutive
    removed lines in a hunk (exact text, indentation kept, blanks left
    out), and how often each exact non-blank line is removed and added
    across the change (#175)."""
    from collections import Counter

    runs = []
    removed = Counter()
    added = Counter()
    for text in (texts or {}).values():
        in_hunk = False
        run = []
        for line in str(text or "").split(chr(10)):
            line = line.rstrip(chr(13))
            if line.startswith("@@"):
                in_hunk = True
                if run:
                    runs.append(run)
                run = []
                continue
            if not in_hunk:
                continue
            # Inside a hunk "--- x" is a removed "-- x" and "+++ x" an
            # added "++ x": headers come before the first "@@".
            if line.startswith("-"):
                body = line[1:].rstrip()
                if body.strip():
                    run.append(body)
                    removed[body] += 1
                continue
            if run:
                runs.append(run)
                run = []
            if line.startswith("+"):
                body = line[1:].rstrip()
                if body.strip():
                    added[body] += 1
            elif line.startswith("diff --git "):
                in_hunk = False
        if run:
            runs.append(run)
    return runs, removed, added


def _in_one_run(lines, runs):
    """Whether ``lines`` appear, in order and next to each other, in one
    removed run."""
    size = len(lines)
    for run in runs:
        for start in range(0, len(run) - size + 1):
            if run[start:start + size] == lines:
                return True
    return False


def _texts_key(path, texts):
    """The key of ``texts`` that a cited path names: exact, without an
    ``a/``, ``b/`` or ``./`` prefix, or as the tail of an absolute path."""
    raw = _norm_path(path)
    for key in texts:
        if _norm_path(key) == raw:
            return key
    path = _cite_path(raw)
    for key in texts:
        if _norm_path(key) == path:
            return key
    if not path.startswith("/"):
        # A relative "pkg/a.py" is not the root "a.py" (#200 review).
        return None
    # An absolute path (a snapshot path) is matched by its longest tail:
    # "/snap/pkg/a.py" is "pkg/a.py" before it is "a.py".
    best = None
    for key in texts:
        name = _norm_path(key)
        if path.endswith("/" + name) and (
                best is None or len(name) > len(_norm_path(best))):
            best = key
    return best


def _moved_unchanged(finding, cited_of, added_by_file, texts, moves):
    """Why an ``introduced`` finding is on code the change only moved, or
    None (#175, #200 review).

    Every non-blank cited line, indentation included, is added by the
    change; together they are one run of lines the change removed, in
    order; and no such line is added more often than it is removed (a
    common line written again in new places is new code). A finding that
    says a name or import is missing keeps its label: the move left the
    code without what it needs. So does one whose verifier ``cause`` has a
    line the change wrote, not moved."""
    runs, removed, added_count = moves
    if not runs:
        return None
    blob = " ".join(str(finding.get(key) or "")
                    for key in ("title", "body", "trigger")).lower()
    if any(word in blob for word in _MISSING_NAME_WORDS):
        return None
    path = str(finding.get("file") or "")
    cited = cited_of(finding, path)
    if cited is None:
        return None
    added = added_by_file.get(path, {})
    lines = []
    for number in cited:
        text = added.get(number)
        if text is None:
            return None
        text = text.rstrip()
        if text.strip():
            lines.append(text)
    if not lines or not _in_one_run(lines, runs):
        return None
    if any(added_count[text] > removed[text] for text in lines):
        return None
    cause = str(finding.get("cause") or "")
    if cause and cause != "none":
        cause_path, _sep, numbers = _norm_path(cause).rpartition(":")
        first, _dash, last = numbers.partition("-")
        if not first.isdigit() or (last and not last.isdigit()):
            return None
        first, last = int(first), int(last or first)
        # A reversed or huge range names no lines we can check: keep the
        # verifier's word (#200 review).
        if last < first or last - first > 1000:
            return None
        key = _texts_key(cause_path, texts)
        if key is None:
            # A cause in a file the change does not show cannot be a
            # moved line; leave the verifier's word.
            return None
        if key not in added_by_file:
            added_by_file[key] = _added_line_map(texts.get(key, ""))
        for number in range(first, last + 1):
            written = added_by_file[key].get(number)
            if written is None or not written.strip():
                continue
            text = written.rstrip()
            # A line the change wrote: never removed, or added more often
            # than removed (a common line written again).
            if removed[text] == 0 or added_count[text] > removed[text]:
                return None
    return ("every line it cites was moved unchanged from code the change "
            "removed")


def _absent_from_base(finding, path, cited, added, base_lines,
                     removed_elsewhere=frozenset()):
    """Whether the code a finding cites is new: most cited lines are
    added, none of the telling ones (12 characters or more) is a line of
    the file before the change, and most were not removed from another
    file (``removed_elsewhere``) (#116). The verifier's ``base_cause``
    still wins (#96). Needs ``base_lines.lines``; False without it."""
    lines_of = getattr(base_lines, "lines", None)
    if lines_of is None:
        return False
    base = _norm_path(finding.get("base_cause"))
    if base and base != "none":
        return False
    numbers = list(cited)
    new = [added[n].strip() for n in numbers if n in added]
    if not new or len(new) * 2 <= len(numbers):
        return False
    telling = [text for text in new if len(text) >= 12]
    if not telling:
        return False
    before = lines_of(path)
    if before is None:
        return False
    if any(text in before for text in telling):
        return False
    # Code moved here from another file of the change is old code (#158
    # review): most of its telling lines were removed elsewhere.
    moved_in = sum(1 for text in telling if text in removed_elsewhere)
    return moved_in * 2 <= len(telling)


def capped_severity(finding):
    """Return the shown severity after the rarity cap (B10).

    A ``Critical`` or ``Major`` that is ``rare``, has ``none`` stakes
    and is ``visible`` is shown as ``Minor``. Anything else (including
    test/doc kinds and any ``None`` input) is returned unchanged.
    """
    try:
        finding_map = finding if isinstance(finding, dict) else {}
        severity = finding_map.get("severity")
        kind = finding_map.get("kind")
        likelihood = finding_map.get("likelihood")
        stakes = finding_map.get("stakes")
        visible = finding_map.get("visible")
    except Exception:
        return finding.get("severity") if isinstance(finding, dict) else None
    if severity not in ("Critical", "Major"):
        return severity
    if kind in ("test", "doc"):
        return severity
    if likelihood == "rare" and stakes == "none" and visible is True:
        return "Minor"
    return severity


def annotate_calls(findings):
    """Set ``call``/``severity_raw``/``severity`` on each finding (B10).

    Runs once over ``kept`` right after ``run_verify`` returns, before
    ``apply_review`` and the group pass, so the folded findings already
    carry the fields.
    """
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        raw = finding.get("severity")
        finding["severity_raw"] = raw
        finding["severity"] = capped_severity(finding)
        finding["call"] = propose_call(finding)
    return findings


def dedupe(findings):
    """Merge duplicate findings; return ``(kept, merged_count)``.

    Two findings are duplicates when they cite the same file and (a)
    same ``line_start`` and same ``normalize_title``, or (b)
    ``|line_start| <= 2`` and the word sets of their normalised titles
    have Jaccard >= 0.6. The kept one is the first in hunt order; it
    takes the union of both evidence lists (order kept, no repeats)
    and the higher severity (Critical > Major > Minor).
    """
    kept = []
    merged = 0
    for finding in list(findings or []):
        try:
            line = int(finding.get("line_start", 0))
        except (TypeError, ValueError):
            line = 0
        words = set(normalize_title(finding.get("title", "")).split())
        match = None
        for existing in kept:
            if str(existing.get("file", "")) != str(finding.get("file", "")):
                continue
            try:
                eline = int(existing.get("line_start", 0))
            except (TypeError, ValueError):
                eline = 0
            ewords = set(
                normalize_title(existing.get("title", "")).split())
            if line == eline and words == ewords and words:
                # Same line and same title words (a); empty titles do
                # not merge unless the Jaccard path below agrees.
                match = existing
                break
            if not words and not ewords:
                if line == eline:
                    match = existing
                    break
                continue
            if abs(line - eline) <= 2:
                if not words or not ewords:
                    continue
                inter = len(words & ewords)
                union = len(words | ewords)
                if union and inter / union >= 0.6:
                    match = existing
                    break
                if line == eline and words == ewords:
                    match = existing
                    break
        if match is None:
            kept.append(dict(finding))
            continue
        merged += 1
        seen = set()
        union_ev = []
        for item in list(match.get("evidence") or []) + list(
                finding.get("evidence") or []):
            if item not in seen:
                seen.add(item)
                union_ev.append(item)
        match["evidence"] = union_ev
        # Keep the record of cites mapped from the diff (#114) when the
        # kept copy had none of its own.
        moved = list(match.get("cites_relocated") or [])
        for item in finding.get("cites_relocated") or []:
            if item not in moved:
                moved.append(item)
        if moved:
            match["cites_relocated"] = moved
        try:
            rank_old = _SEVERITY_RANK.get(
                str(match.get("severity", "")), 0)
        except Exception:
            rank_old = 0
        try:
            rank_new = _SEVERITY_RANK.get(
                str(finding.get("severity", "")), 0)
        except Exception:
            rank_new = 0
        if rank_new > rank_old:
            match["severity"] = finding.get("severity")
    return kept, merged


def anchor_for(snapshot_dir, file_path, line_start):
    """Return ``(anchor_text, anchor_sha1)`` for a finding location.

    The stripped text of ``line_start`` (1-based) in the head snapshot;
    ``("", sha1(""))`` when the file or line cannot be read.
    """
    try:
        number = int(line_start)
    except (TypeError, ValueError):
        number = 0
    text = ""
    if number >= 1:
        try:
            lines = read_path(snapshot_dir, file_path).read_text(
                encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        if 1 <= number <= len(lines):
            text = lines[number - 1].strip()
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
    return text, digest


def fingerprint(file_path, title, anchor_text):
    """Return the 16-hex fingerprint for a finding."""
    anchor_sha1 = hashlib.sha1(
        str(anchor_text or "").encode("utf-8")).hexdigest()
    base = "%s|%s|%s" % (file_path, normalize_title(title), anchor_sha1)
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def load_store(path):
    """Load the findings store ({} when missing). Damaged lines skipped.

    A merge can leave two lines of one finding. The later one counts, but
    an open one never over one that was settled: a verdict stays (#415)."""
    store = {}
    for record in fsutil.load_json_lines(path, "fp"):
        known = store.get(record["fp"], record)
        if (known.get("status", "open") == "open"
                or record.get("status", "open") != "open"):
            store[record["fp"]] = record
    return store


def save_store(path, store):
    """Rewrite the store atomically (one JSON record per line)."""
    fsutil.write_json_lines(
        path, [store[fp] for fp in sorted(store)], "fp")


def store_lock(store_path, wait_s=None):
    """Hold this from the read to the write of the findings store (#448)."""
    return fsutil.file_lock(str(store_path) + ".lock", wait_s)


def _with_store_lock(function):
    """``function(store_path, ...)`` with the store locked, for the writes of
    a review: its engine calls are paid for."""
    @functools.wraps(function)
    def locked(store_path, *args, **kwargs):
        with store_lock(store_path, fsutil.PAID_WAIT_S):
            return function(store_path, *args, **kwargs)
    return locked


@_with_store_lock
def settle_carried(store_path, review_id, gone):
    """Mark the open findings fixed that the code no longer has (#268)."""
    if not gone:
        return
    store = load_store(store_path)
    for item in gone:
        record = store.get(item["fp"])
        if record is None or record.get("status") != "open":
            continue
        record["status"] = "fixed"
        record["last_review"] = review_id
        record.setdefault("history", []).append(
            {"review": review_id, "event": "fixed",
             "why": item.get("reason")})
    save_store(store_path, store)


@_with_store_lock
def record_groups(store_path, findings, review_id):
    """Store each group's other members on its head.

    The group pass runs after ``apply_review``; this keeps its result in
    the store so that one verdict on the head covers the group its report
    showed. ``group_members`` is ``{"review": review_id, "members": [...]}``;
    a verdict uses it only while the head's ``last_review`` is still that
    review, so a later review that did not group the head (the group pass
    was off or failed, or the head joined another group) ends it.
    Returns the number of groups stored.
    """
    groups = {}
    for finding in findings or []:
        if (isinstance(finding, dict) and "group" in finding
                and finding.get("fp")):
            groups.setdefault(finding["group"], []).append(finding)
    store = load_store(store_path)
    stored = 0
    for members in groups.values():
        heads = [item for item in members if item.get("group_head")]
        if not heads:
            continue
        head_fp = heads[0]["fp"]
        record = store.get(head_fp)
        if record is None:
            continue
        others = [item["fp"] for item in members
                  if item["fp"] != head_fp and item["fp"] in store]
        if others:
            record["group_members"] = {"review": review_id,
                                       "members": others}
            stored += 1
        else:
            record.pop("group_members", None)
    if groups:
        save_store(store_path, store)
    return stored


def current_group_members(record):
    """The members a verdict on ``record`` covers ([] when none).

    Only the group the head's latest review showed counts.
    """
    group = (record or {}).get("group_members")
    if not isinstance(group, dict):
        return []
    if group.get("review") != record.get("last_review"):
        return []
    return [fp for fp in group.get("members") or [] if isinstance(fp, str)]


# A cited "path:line" (or "path:12-15") in a finding's text or evidence.
_CITE_RE = re.compile(
    r"(?<![\w/.\\-])((?:[\w.-]+[/\\])*[\w.-]+\.[A-Za-z0-9]{1,10})"
    r":(\d+)(?:-(\d+))?")


def _cite_path(text):
    path = str(text or "").replace("\\", "/")
    for prefix in ("a/", "b/", "./"):
        if path.startswith(prefix):
            path = path[len(prefix):]
    return path


_CITE_PATH = r"(?:[\w.-]+[/\\])*[\w.-]+\.[A-Za-z0-9]{1,10}"
_TO = r"(?:\s*(?:-|\u2013|to\b|through\b)\s*\d+)?"
# A line cite in words (#325): "line 12", "lines 12-15", with the file
# before ("app.py, lines 12-15") or after ("line 12 of app.py"), or none.
# "lines" may head a list ("lines 12, 15 and 20-22"), but a number that
# counts something is no line: "lines 12-15, 500 rows", "lines 12 and 500
# rows". "line 12 of the CSV" is not a line of a file in the tree.
_MORE = (r"(?:\s*(?:,\s*(?:and|or)\b|,|and\b|or\b|&)\s*\d+" + _TO
         + r"(?!\w|\.\d|\s*(?:-|\u2013)\s*\d))*")
# What a number may count ("lines 12 and 500 rows"): it ends the list.
_COUNTED = re.compile(
    r"\s+(?:rows?|items?|entries|entry|bytes?|chars?|characters?|words?|"
    r"times|files?|records?|columns?|cells?|tokens?|elements?|calls?|"
    r"errors?|matches|hits?|results?|bugs?|lines|samples?|requests?|"
    r"users?|tests?|cases?)\b", re.IGNORECASE)
# A cite with more lines of its file: "path:12 and 40" (#397).
_CITE_LIST_RE = re.compile(_CITE_RE.pattern + "(" + _MORE + ")")
_PROSE_CITE_RE = re.compile(
    r"(?:(?<![\w/.\\-])(?P<before>" + _CITE_PATH + r")`?"
    r"(?:,|:|\s+at|\s+on)?\s+)?"
    r"(?P<other>\b(?:old|base|diff|removed|deleted)\s+)?"
    r"\bline(?:\s+(?P<one>\d+" + _TO + r")|s\s+(?P<many>\d+" + _TO
    + _MORE + r"))"
    r"(?!\w|\.\d)"
    r"(?:\s+(?:of|in)\s+(?:(?P<outside>(?:the|an?)\s+(?!(?:(?:same|new|"
    r"changed)\s+)?(?:file|script|module|class|function|method)\b)\w)"
    r"|`?(?P<after>" + _CITE_PATH + r")))?", re.IGNORECASE)
_NAMED_RE = re.compile(
    r"(?P<tick>`)?[\w.-]+(?:[/\\][\w.-]+)*(?P<call>\()?")
_FILE_SUFFIXES = frozenset(
    "bat c cc cfg conf cpp cs css csv dart go gradle h hpp htm html ini ipynb"
    " java js json jsx kt kts less log lua md mjs php pl proto ps1"
    " py pyi rb rs rst scala scss sh sql svg swift tf toml ts tsv tsx txt vue"
    " xml yaml yml".split())
# "console.log" and "response.json" are code names: these suffixes count
# only when the tree has files like them. "Node.js" is a product.
_CODE_SUFFIXES = frozenset(("log", "json"))
_BARE_FILES = frozenset(
    "justfile gradlew mvnw configure makefile dockerfile procfile rakefile"
    " gemfile vagrantfile jenkinsfile brewfile".split())
_PRODUCTS = frozenset(
    "node.js vue.js next.js nuxt.js express.js three.js d3.js react.js"
    " angular.js ember.js backbone.js".split())


def _is_file_name(name, written=False):
    """Whether ``name`` ends like a file ("data.csv"), in the tree or not;
    "obj.method" and "self.log" are code names. One that is written as a
    file ("line 9 of data.json") may end in log or json too."""
    suffix = name.rpartition(".")[2].lower()
    return (not name.startswith(("self.", "this.", "cls."))
            and name.lower() not in _PRODUCTS
            and suffix in (_FILE_SUFFIXES if written
                           else _FILE_SUFFIXES - _CODE_SUFFIXES))


def _prose_numbers(match):
    """``[(number, start, end)]`` of a cite in words, in text order."""
    start, end = match.span("many" if match.group("many") else "one")
    out = []
    for found in re.compile(r"\d+(?:\s*(?:-|\u2013|to\b|through\b)\s*\d+)?"
                            ).finditer(match.string, start, end):
        # A number that counts something ("500 rows") ends the list.
        if out and _COUNTED.match(match.string, found.end()):
            break
        out.extend((int(num.group()), found.start() + num.start(),
                    found.start() + num.end())
                   for num in re.finditer(r"\d+", found.group()))
        if _COUNTED.match(match.string, found.end()):
            break
    return out


class _CiteReader:
    """Which file a cite in a finding's text means, in one snapshot."""

    def __init__(self, root, line_count):
        self.root = root
        self.line_count = line_count
        self._names = None
        self._kinds = None
        self._stems = {}

    def names(self):
        """``{file name: [paths]}`` of the tree, walked once. A symlink is
        not a second file of that name."""
        if self._names is None:
            self._names = {}
            for top, dirs, names in os.walk(self.root):
                dirs[:] = [x for x in dirs if x != ".git"
                           and not os.path.islink(os.path.join(top, x))]
                rel = os.path.relpath(top, self.root).replace(os.sep, "/")
                for entry in names:
                    if os.path.islink(os.path.join(top, entry)):
                        continue
                    path = entry if rel == "." else "%s/%s" % (rel, entry)
                    self._names.setdefault(entry, []).append(path)
                    self._stems.setdefault(entry.partition(".")[0],
                                           []).append(path)
        return self._names

    def resolve(self, path, own):
        """A path as written: a bare name is the finding's own file, else
        the only file of that name in the tree, else None (#150)."""
        path = _cite_path(path)
        if "/" in path:
            return path
        if path == own.rsplit("/", 1)[-1]:
            return own
        found = self.names().get(path) or []
        return found[0] if len(found) == 1 else None

    def _is_source(self, name, written=False):
        """Whether ``name`` ends like a file, or like one of the tree
        ("x.test.py"), so it is no code name ("self.total")."""
        if _is_file_name(name, written):
            return True
        if self._kinds is None:
            self._kinds = {entry.rsplit(".", 1)[-1] for entry in self.names()
                           if "." in entry.lstrip(".")}
        return name.rsplit(".", 1)[-1] in self._kinds

    def _may_mean_another(self, context, own, number):
        """Whether ``context`` (see `_cite_context`) names a file other
        than ``own`` that has line ``number``, or a source file the tree
        does not have."""
        names = self.names()

        def near(cite):
            first = int(cite.group(2))
            last = int(cite.group(3) or first)
            return (cite.group(0) if first - NEAR_LINES <= number
                    <= last + NEAR_LINES else " ")

        said, evidence = context
        for match in _NAMED_RE.finditer(
                said + " " + _CITE_RE.sub(near, evidence)):
            raw = match.group(0).strip("`").rstrip(".(")
            written = _cite_path(raw)
            if not written or ("/" + own).endswith("/" + written):
                continue
            # "we run the test" names no file called run or test; "./run"
            # and "justfile" do.
            if (not match.group("tick") and re.fullmatch("[a-z]+", raw)
                    and raw not in _BARE_FILES):
                continue
            name = written.rsplit("/", 1)[-1]
            found = [path for path in names.get(name) or []
                     if ("/" + path).endswith("/" + written)]
            if not found and "." in name.lstrip("."):
                if self._is_source(name) and not match.group("call"):
                    return True
                # `module.function` names module's file too.
                found = self._stems.get(name.partition(".")[0]) or []
            if any((self.line_count(path) or 0) >= number
                   for path in found if path != own):
                return True
        return False

    def _own_position(self, numbers, past, context, own):
        """Whether the cite in words of ``numbers`` is one the finding made
        of its own file: every line of it is in ``past``, lines the file
        does not have, and no other file that has them is named without a
        line or cited near them (#527)."""
        lines = [cite[0] for cite in numbers]
        # Every text is read as evidence is: a cite far from the line says
        # nothing about it.
        return all(line in past for line in lines) and not (
            self._may_mean_another(
                ("", " ".join(context)), own, max(lines)))

    def prose(self, text, own, context, past=()):
        """The cites in words of ``text``: ``[(path, numbers)]``, numbers
        as `_prose_numbers` gives them. One with no file is the finding's
        own file, unless ``context`` (the finding's texts) names another
        file it may mean (#325). "old line 6" and "line 6 of the diff" are
        not lines of the file. ``past`` are lines past the end of ``own``
        that the finding cites as its own (see `_own_position`)."""
        out = []
        for match in _PROSE_CITE_RE.finditer(text):
            if match.group("other") or match.group("outside"):
                continue
            numbers = _prose_numbers(match)
            written = match.group("after") or match.group("before")
            path = self.resolve(written, own) if written else None
            if not path and own and not (
                    written and self._is_source(
                        written, bool(match.group("after")))) and (
                    self._own_position(numbers, past, context, own)
                    or not self._may_mean_another(
                        context, own, max(cite[0] for cite in numbers))):
                path = own
            if path:
                out.append((path, numbers))
        return out

    def cites(self, text, own, context, words=True):
        """Every ``(path, line)`` that ``text`` cites, in any form, or as
        path:line only."""
        out = []
        for match in _CITE_RE.finditer(text):
            path = self.resolve(match.group(1), own)
            if path is not None:
                out.extend((path, int(number)) for number in match.group(2, 3)
                           if number)
        for path, numbers in (self.prose(text, own, context)
                              if words else ()):
            out.extend((path, cite[0]) for cite in numbers)
        return out


def _cite_context(finding, text):
    """``(said, evidence)``: the texts that say which file a cite with no
    file in ``text`` means (#325). A path:line in the evidence speaks only
    for lines near its own: one of line 12 does not explain "line 90"."""
    said = [str(finding.get(key) or "")
            for key in ("title", "body", "why_call")]
    return (" ".join(said),
            str(finding.get("evidence") or "") + " " + str(text))


def _tree_line_count(root, path):
    """How many lines ``path`` has, a regular file inside ``root``
    (resolved, no symlink), or None when it is no such file."""
    try:
        parts = path.split("/")
        own = str(read_path(root, path))
        target = os.path.realpath(own)
        if (".." in parts or os.path.isabs(path)
                or os.path.commonpath([root, target]) != root
                or os.path.islink(own)
                or not os.path.isfile(target)):
            return None
        with open(target, "rb") as handle:
            data = handle.read()
        return len(data.splitlines())
    except (OSError, ValueError):
        return None


def opens_a_cite(evidence, snapshot_dir, read_dirs=()):
    """Whether an entry of ``evidence`` names a line ("path:12") that a
    file of the reviewed tree has (#91). The pre-change files under
    ``.rh-base/`` count, so does an absolute path into the tree or one
    from its top ("/src/a.py"), and a bare file name is any file of that
    name. A file in one of ``read_dirs`` counts by its full path (#204)."""
    try:
        root = os.path.realpath(str(snapshot_dir))
        roots = [root] + [os.path.realpath(str(item)) for item in read_dirs]
    except (OSError, ValueError):
        return False
    reader = _CiteReader(root, None)
    for item in evidence or []:
        text = str(item).replace("\\", "/")
        for match in re.finditer(r":(\d{1,9})(?!\d)", text):
            head = text[:match.start()].strip("`'\" ")
            word = re.split(r"\s", head)[-1]
            # A name may hold brackets itself: "app/(group)/[id].tsx".
            for path in (head, word, word.lstrip("([<`'\""),
                         re.split(r"[(\[<`'\"]", word)[-1]):
                tried = [(root, name) for name in (
                    path, _cite_path(path), path.lstrip("/"))]
                for top in (roots if os.path.isabs(path)
                              and not is_network_path(path) else ()):
                    try:
                        tried.append((top, os.path.relpath(
                            os.path.realpath(path), top).replace(
                                os.sep, "/")))
                    except (OSError, ValueError):
                        pass  # another drive
                if "/" not in path:
                    tried += [(root, name)
                              for name in reader.names().get(path) or []]
                if any(1 <= int(match.group(1))
                       <= (_tree_line_count(top, name) or 0)
                       for top, name in tried):
                    return True
    return False


def flag_bad_citations(findings, snapshot_dir, diff_text_by_file=None):
    """Give each finding ``bad_cites``: every line it cites (its location,
    evidence, body, reason), as ``path:line`` or in words ("lines 5-9 of
    app.py", #325), that is past the end of that file in the reviewed
    tree, as ``"path:N (the file has M lines)"`` (#59).
    The trigger is not read: its scenarios are often made up. A
    path that is not a regular file inside the tree (``..``, a symlink, a
    URL) is left alone. A bare file name is the finding's own file, or
    the one file of that name in the tree (#150); a name two files share
    is left alone. ``diff_text_by_file`` (``{path: unified diff}``) lets a
    finding whose own line is past the end move to the verifier's cause
    when that is a line the change added (#248). Returns the number of
    findings flagged."""
    counts = {}
    added_by_path = {}
    for diff_path, diff_text in (diff_text_by_file or {}).items():
        added_by_path[_norm_path(diff_path)] = _added_line_numbers(diff_text)
    try:
        root = os.path.realpath(str(snapshot_dir))
    except (OSError, ValueError):
        return 0

    def line_count(path):
        if path not in counts:
            counts[path] = _tree_line_count(root, path)
        return counts[path]

    reader = _CiteReader(root, line_count)

    flagged = 0
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        cites = []
        file_path = _cite_path(finding.get("file"))
        for key in ("line_start", "line_end"):
            try:
                number = int(finding.get(key) or 0)
            except (TypeError, ValueError):
                number = 0
            if file_path and number:
                cites.append((file_path, number))
        texts = []
        evidence = finding.get("evidence")
        if isinstance(evidence, list):
            texts.extend(str(item) for item in evidence)
        elif evidence:
            texts.append(str(evidence))
        for key in ("body", "why_call"):
            if finding.get(key):
                texts.append(str(finding.get(key)))
        for text in texts:
            cites.extend(reader.cites(text, file_path,
                                      _cite_context(finding, text)))
        bad = []
        for path, number in cites:
            total = line_count(path)
            if total is None or number <= total:
                continue
            entry = "%s:%d (the file has %d lines)" % (path, number, total)
            if entry not in bad:
                bad.append(entry)
        if bad:
            finding["bad_cites"] = bad
            flagged += 1
            _drop_bad_evidence(finding, file_path, line_count,
                               reader, added_by_path)
        else:
            finding.pop("bad_cites", None)
    return flagged

def flag_question_citations(questions, snapshot_dir):
    """Give each question ``bad_cites`` when the reason that closed it
    cites a line past the end of a file, as :func:`flag_bad_citations`
    does for a finding (#434)."""
    closed = [(item, {"file": item.get("file"),
                      "body": item.get("no_defect_why")})
              for item in questions or []
              if isinstance(item, dict) and item.get("no_defect_why")]
    flag_bad_citations([reason for _item, reason in closed], snapshot_dir)
    for item, reason in closed:
        if reason.get("bad_cites"):
            item["bad_cites"] = reason["bad_cites"]


def _drop_bad_evidence(finding, file_path, line_count, reader,
                       added_by_path=None):
    """Act on cites past the end of their file (#105): an Evidence entry
    that cites one is removed (listed in ``evidence_dropped``), and a
    finding whose own location is one becomes UNSURE. The warning line
    still names them."""

    def past_end(path, number):
        total = line_count(path)
        return total is not None and number > total

    evidence = finding.get("evidence")
    if isinstance(evidence, list):
        kept, dropped = [], []
        for item in evidence:
            # A path:line cite says what the entry rests on; a bad cite in
            # words next to it is only marked (#325).
            exact = _CITE_RE.search(str(item))
            bad_here = any(past_end(path, number) for path, number
                           in reader.cites(str(item), file_path,
                                           _cite_context(finding, item),
                                           words=not exact))
            (dropped if bad_here else kept).append(item)
        if dropped:
            finding["evidence"] = kept
            finding["evidence_dropped"] = dropped
    try:
        start = int(finding.get("line_start") or 0)
    except (TypeError, ValueError):
        start = 0
    if file_path and start and past_end(file_path, start):
        if _anchor_at_cause(finding, file_path, line_count,
                            (added_by_path or {}).get(
                                _norm_path(file_path))):
            return
        # The finding points at a line that does not exist: it cannot be
        # settled from the code it names.
        finding["verdict"] = "UNSURE"
        finding["unsure"] = True
        finding["unsure_why"] = (
            "its own location, %s:%d, is past the end of the file (%d "
            "lines)" % (file_path, start, line_count(file_path)))


_CAUSE_LINES_RE = re.compile(r"^(.+):(\d+)(?:-(\d+))?$")


def _anchor_at_cause(finding, file_path, line_count, added=None):
    """Move a finding whose own line is past the end of its file to the
    line the verifier gave as its cause, when that names lines of the same
    file that exist and that the change added (``added``, new-side line
    numbers) (#248). A cause on a removed line is in the base file's
    numbering, not a head line, so the finding stays put. The move is
    kept in ``anchored_at_cause`` and the own location leaves
    ``bad_cites``. Returns whether it moved."""
    match = _CAUSE_LINES_RE.match(_cite_path(finding.get("cause")).strip())
    if not match or _cite_path(match.group(1)) != file_path:
        return False
    first = int(match.group(2))
    last = int(match.group(3) or first)
    total = line_count(file_path)
    if total is None or not 1 <= first <= last <= total:
        return False
    if not added or not any(number in added
                            for number in range(first, last + 1)):
        return False
    old = []
    for key in ("line_start", "line_end"):
        try:
            old.append(int(finding.get(key) or 0))
        except (TypeError, ValueError):
            pass
    finding["anchored_at_cause"] = "%s:%d -> %s" % (
        file_path, old[0] if old else 0,
        first if first == last else "%d-%d" % (first, last))
    finding["line_start"] = first
    finding["line_end"] = last
    own = {"%s:%d" % (file_path, number) for number in old if number}
    kept = [item for item in finding.get("bad_cites") or []
            if str(item).split(" (", 1)[0] not in own]
    if kept:
        finding["bad_cites"] = kept
    else:
        finding.pop("bad_cites", None)
    return True


def snapshot_lines(snapshot_dir, file_path):
    """Stripped lines of a snapshot file ([] when unreadable)."""
    try:
        text = read_path(snapshot_dir, file_path).read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [line.strip() for line in text.splitlines()]


_HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_QUOTED_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12,
                   "r": 13, '"': 34, "\\": 92}


def _diff_header_path(target):
    """The path of a ``+++`` header, with git's C-style quoting undone
    (``"b/caf\303\251.py"``) and a trailing tab note dropped."""
    target = str(target or "").rstrip("\r")
    if len(target) >= 2 and target.startswith('"') and target.endswith('"'):
        body = target[1:-1]
        out = bytearray()
        index = 0
        while index < len(body):
            char = body[index]
            if char == "\\" and index + 1 < len(body):
                nxt = body[index + 1]
                digits = body[index + 1:index + 4]
                if len(digits) == 3 and all(c in "01234567" for c in digits):
                    out.append(int(digits, 8) & 0xFF)
                    index += 4
                    continue
                if nxt in _QUOTED_ESCAPES:
                    out.append(_QUOTED_ESCAPES[nxt])
                    index += 2
                    continue
            out.extend(char.encode("utf-8"))
            index += 1
        target = out.decode("utf-8", errors="replace")
    else:
        target = target.split("\t", 1)[0].strip()
    return target


def _diff_positions(diff_text):
    """``({position: (path, line)}, {position: hunk})`` for a diff text.

    Inside a hunk the header counts say how many lines are left, so an
    added line that starts ``++ `` or ``-- `` is a line, not a header."""
    out = {}
    hunk_of = {}
    path = None
    line = None
    old_left = new_left = 0
    hunk = 0
    for position, raw in enumerate(str(diff_text or "").split("\n"), 1):
        raw = raw.rstrip("\r")
        if path is not None and line is not None and (old_left > 0
                                                       or new_left > 0):
            if raw.startswith("+"):
                out[position] = (path, line)
                hunk_of[position] = hunk
                line += 1
                new_left -= 1
                continue
            if raw.startswith(" ") or raw == "":
                out[position] = (path, line)
                hunk_of[position] = hunk
                line += 1
                new_left -= 1
                old_left -= 1
                continue
            if raw.startswith("-"):
                hunk_of[position] = hunk
                old_left -= 1
                continue
            if raw.startswith("\\"):
                hunk_of[position] = hunk
                continue
            # Anything else ends the hunk early; read it as a header.
            old_left = new_left = 0
        elif raw.startswith("\\") and line is not None:
            hunk_of[position] = hunk
            continue
        if raw.startswith("diff --git "):
            path, line = None, None
            continue
        if raw.startswith("+++ "):
            target = _diff_header_path(raw[4:])
            path = None if target == "/dev/null" else _cite_path(target)
            line = None
            continue
        match = _HUNK_RE.match(raw)
        if match:
            old_left = int(match.group(1)) if match.group(1) else 1
            line = int(match.group(2))
            new_left = int(match.group(3)) if match.group(3) else 1
            hunk += 1
            continue
        line = None
    return out, hunk_of


def diff_position_map(diff_text):
    """``{position: (path, line)}`` for a diff text: the 1-based line
    position of each added or context line in the text, and the file and
    new-file line it shows (#114)."""
    return _diff_positions(diff_text)[0]


# Every backtick span first, then the long ones: a short span like `i`
# must not pair its closing tick with the next opening one (#218 review).
_QUOTED_RE = re.compile(r"`([^`\n]+)`")


def _quoted_code(finding):
    """The code a finding quotes in backticks (four characters or more,
    not a ``path:line`` cite), stripped (#211)."""
    out = []
    for key in ("title", "body", "trigger", "why_call"):
        for match in _QUOTED_RE.finditer(str(finding.get(key) or "")):
            text = match.group(1).strip()
            if 4 <= len(text) <= 200 and not _CITE_RE.fullmatch(text):
                out.append(text)
    return out


def _holds(text, hay):
    """Whether ``hay`` holds ``text`` as a whole token: a quote `size` is
    not found in `resize` (#218 review)."""
    head = r"(?<!\w)" if re.match(r"\w", text) else ""
    tail = r"(?!\w)" if re.search(r"\w$", text) else ""
    return re.search(head + re.escape(text) + tail, hay) is not None


def _tokens(text):
    """The words and punctuation marks of ``text``, white space left
    out, so a reformat such as ``f(a,b)`` to ``f(a, b)`` reads as the
    same code and a quote is matched as whole tokens (#219 review)."""
    return re.findall(r"\w+|[^\w\s]", str(text or ""))


def _has_tokens(hay, needle):
    """Whether the token list ``needle`` is a run inside ``hay``."""
    size = len(needle)
    return bool(size) and any(hay[i:i + size] == needle
                              for i in range(len(hay) - size + 1))


def _removed_runs_text(diff_texts):
    """The tokens of each run of removed lines in ``diff_texts``, a run
    joined so a quote over two old lines is found; header lines are told
    from removed lines by the hunk they are in (#219 review)."""
    out = []
    for diff_text in diff_texts:
        run = []
        in_hunk = False
        for line in str(diff_text or "").split(chr(10)) + [""]:
            line = line.rstrip(chr(13))
            if line.startswith("@@"):
                in_hunk = True
            if in_hunk and line.startswith("-"):
                run.extend(_tokens(line[1:]))
            elif run:
                out.append(run)
                run = []
            if line.startswith("diff --git"):
                in_hunk = False
    return out


def _quotes_new_code(finding, cited_texts, diff_texts):
    """Whether the code a finding quotes is on its cited lines and on no
    line the change removed (#215), from any file, white space aside
    (#219 review): the part the finding is about was written by the
    change, even in a rewritten line."""
    shown = _tokens(" ".join(str(text or "") for text in cited_texts))
    hits = [_tokens(text) for text in _quoted_code(finding)]
    hits = [hit for hit in hits if _has_tokens(shown, hit)]
    if not hits:
        return False
    removed = _removed_runs_text(diff_texts)
    return not any(_has_tokens(run, hit) for hit in hits for run in removed)


def _shows_quoted(snapshot_dir, finding, own, mapping, quoted):
    """Whether the finding's own cited lines, after ``mapping``, hold any
    of the ``quoted`` code."""
    try:
        start = int(finding.get("line_start") or 0)
        end = int(finding.get("line_end") or start)
    except (TypeError, ValueError):
        return False
    if not start or not own:
        return False
    start = mapping.get((own, start), start)
    end = max(start, mapping.get((own, end), end))
    lines = snapshot_lines(snapshot_dir, own)
    if not lines or end - start > 200:
        return False
    shown = " ".join(lines[max(start - 1, 0):end])
    if not mapping:
        return any(_holds(text, shown) for text in quoted)
    # After a move, a quote counts only when the file has it on the mapped
    # lines and nowhere else: a name used in several places says nothing
    # about which line is meant. The rest of the file is joined the same
    # way, so a quote over two lines is found there too (#218 review).
    before = " ".join(lines[:max(start - 1, 0)])
    after = " ".join(lines[end:])
    return any(_holds(text, shown) and not _holds(text, before)
               and not _holds(text, after) for text in quoted)


def relocate_diff_positions(findings, files_by_chunk, diff_text_by_file,
                            snapshot_dir):
    """Map cited lines that are positions in the diff the hunter was given
    back to lines of the file (#114).

    A hunter that counts lines in its chunk's diff cites ``path:328`` in a
    67-line file when it means line 50. A cite past the end of its file is
    looked up in the task the hunter read, whose diff starts after
    ``diff_offset`` lines (#397; the key is removed here), then in that
    chunk's diff text and in the file's own diff; it
    is rewritten only when every such cite of the finding lands on a line
    of that same file there. Two of them that give different lines settle
    nothing: only the code the finding quotes can then say which one is
    meant. A cite in words ("lines 574-576") moves with
    them, or alone when it is itself past the end (#325).
    The rewrites are listed in
    ``cites_relocated``. Returns the number of findings changed."""
    counts = {}

    def line_count(path):
        if path not in counts:
            lines = snapshot_lines(snapshot_dir, path) if path else []
            counts[path] = len(lines) if lines else None
        return counts[path]

    reader = _CiteReader(str(snapshot_dir), line_count)
    maps = {}

    def position_maps(finding, offset):
        """The maps to try: the hunter's task, the chunk's diff, then the
        file's own diff."""
        out = []
        files = (files_by_chunk or {}).get(finding.get("chunk"))
        if files:
            key = ("chunk", finding.get("chunk"))
            if key not in maps:
                parts = [str((diff_text_by_file or {}).get(path) or "")
                         for path in files]
                maps[key] = _diff_positions(
                    "\n".join(part for part in parts if part))
            if offset:
                out.append(tuple(
                    {position + offset: value
                     for position, value in found.items()}
                    for found in maps[key]))
            out.append(maps[key])
        own = _cite_path(finding.get("file"))
        if own and (diff_text_by_file or {}).get(own):
            key = ("file", own)
            if key not in maps:
                maps[key] = _diff_positions(diff_text_by_file[own])
            out.append(maps[key])
        return out

    def map_number(maps_pair, path, number):
        position_map, hunk_of = maps_pair
        hit = position_map.get(number)
        if hit:
            return hit[1] if hit[0] == path else None
        # One off is forgiven only inside the hunk the position is in:
        # never across a hunk or file header (#198 review).
        hunk = hunk_of.get(number)
        if hunk is None:
            return None
        for candidate in (number - 1, number + 1):
            hit = position_map.get(candidate)
            if hit and hit[0] == path and hunk_of.get(candidate) == hunk:
                return hit[1]
        return None

    changed = 0
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        offset = finding.pop("diff_offset", None)
        own = _cite_path(finding.get("file"))
        cites = set()
        for key in ("line_start", "line_end"):
            try:
                number = int(finding.get(key) or 0)
            except (TypeError, ValueError):
                number = 0
            if own and number:
                cites.add((own, number))
        texts = []
        evidence = finding.get("evidence")
        if isinstance(evidence, list):
            texts.extend(str(item) for item in evidence)
        elif evidence:
            texts.append(str(evidence))
        for key in ("body", "why_call", "trigger"):
            if finding.get(key):
                texts.append(str(finding.get(key)))
        said = None
        for index, text in enumerate(texts):
            if finding.get("trigger") and index == len(texts) - 1:
                said = set(cites)  # what is cited outside the trigger
            for match in _CITE_RE.finditer(text):
                path = _cite_path(match.group(1))
                if "/" not in path and path == own.rsplit("/", 1)[-1]:
                    path = own
                for group in (2, 3):
                    if match.group(group):
                        cites.add((path, int(match.group(group))))
        past = sorted((path, number) for path, number in cites
                      if line_count(path) is not None
                      and number > line_count(path))
        # Cites in words (#325). The trigger's are often made up.
        own_past = {number for path, number in past if path == own
                    and (said is None or (path, number) in said)}
        prose = {text: reader.prose(text, own, _cite_context(finding, text),
                                    own_past)
                 for text in
                 (texts[:-1] if finding.get("trigger") else texts)}
        worded = [[(path, cite[0]) for cite in numbers]
                  for found in prose.values() for path, numbers in found]
        strays = [group for group in worded
                  if any(number > (line_count(path) or number)
                         for path, number in group)]
        if not past and not strays and not _quoted_code(finding):
            continue

        def attempt(maps_pair, wanted):
            tried = {}
            for path, number in wanted:
                new = map_number(maps_pair, path, number)
                if (new is None or line_count(path) is None
                        or new > line_count(path)):
                    return None
                tried[(path, number)] = new
            return tried

        def ranges():
            """``(path, first, last)`` of every range the finding cites."""
            pairs = []
            try:
                pairs.append((own, int(finding.get("line_start") or 0),
                              int(finding.get("line_end") or 0)))
            except (TypeError, ValueError):
                pass
            for text in texts:
                for match in _CITE_RE.finditer(text):
                    if match.group(3):
                        path = _cite_path(match.group(1))
                        if "/" not in path and path == own.rsplit("/", 1)[-1]:
                            path = own
                        pairs.append((path, int(match.group(2)),
                                      int(match.group(3))))
            return [pair for pair in pairs if pair[1] and pair[2]]

        def ordered(mapping):
            """Every cited range still runs forwards once mapped."""
            for path, first, last in ranges():
                first = mapping.get((path, first), first)
                last = mapping.get((path, last), last)
                if first > last:
                    return False
            return True

        # A cite inside the file may still be a diff position: the
        # hunter counted every line the same way. Map all of a finding's
        # cites together when they all land on file lines; map only the
        # past-end ones when that keeps every range forwards (#198).
        everything = sorted(cites)
        # The hunter may have opened one file and know another only from
        # the diff, so a range past the end can move alone, both ends
        # together (#397).
        whole = set(past)
        for path, first, last in ranges():
            if {(path, first), (path, last)} & set(past):
                whole.update([(path, first), (path, last)])
        candidates = position_maps(finding, offset)
        mapping = None
        used = None
        if past:
            fits = []
            for maps_pair in candidates:
                for rank, wanted in enumerate((
                        sorted(cites.union(*worded)), everything,
                        sorted(whole), past)):
                    tried = attempt(maps_pair, wanted)
                    if tried and ordered(tried):
                        fits.append((rank, tried, maps_pair))
                        break
            # The map that fits most of the cites first.
            fits.sort(key=lambda fit: fit[0])

            def agree():
                return all(fit[1][cite] == fits[0][1][cite]
                           for fit in fits for cite in past)

            if not agree():
                quoted = _quoted_code(finding)
                fits = [fit for fit in fits if _shows_quoted(
                    snapshot_dir, finding, own, fit[1], quoted)]
            if fits and agree():
                _rank, mapping, used = fits[0]
        else:
            # #211: every cite is inside its file, yet it may still be a
            # diff position. Take the mapping only when the code the
            # finding quotes is not on the cited lines and is on the
            # mapped ones.
            quoted = _quoted_code(finding)
            # Only the finding's own-file cites move: the quote speaks
            # for its own location, not for a cite of another file.
            mine = [cite for cite in everything if cite[0] == own]
            for maps_pair in candidates:
                # No one-off here: an in-file move needs an exact hit.
                tried = {}
                for path, number in mine:
                    hit = maps_pair[0].get(number)
                    if not hit or hit[0] != path:
                        tried = None
                        break
                    tried[(path, number)] = hit[1]
                if not tried or not ordered(tried):
                    continue
                if any(new != old for (_p, old), new in tried.items()) and (
                        not _shows_quoted(snapshot_dir, finding, own, {},
                                          quoted)
                        and _shows_quoted(snapshot_dir, finding, own, tried,
                                          quoted)):
                    mapping = tried
                    used = maps_pair
                    break
        mapping = mapping or {}
        # A cite in words past the end moves by itself: one that cannot be
        # mapped does not hold back the others, and it moves no other cite
        # of the same line (#325). A map that disagrees with ``mapping``
        # is not used: no line gets two new numbers.
        loose = {}

        def rising(group, found):
            """The new numbers of ``group``, or None when one is missing
            or a rising list would no longer rise."""
            new = [found.get(cite) for cite in group]
            if not all(new) or (sorted(group) == group
                                and sorted(new) != new):
                return None
            return new

        agreed = dict(mapping)
        for group in strays:
            fits = []
            for maps_pair in candidates:
                tried = attempt(maps_pair, group)
                if tried and rising(group, tried) and all(
                        agreed.get(cite, new) == new
                        for cite, new in tried.items()):
                    if maps_pair is used:
                        # Counted like the finding's other cites.
                        fits = [tried]
                        break
                    fits.append(tried)
            if fits and all(tried == fits[0] for tried in fits):
                loose[tuple(group)] = fits[0]
                agreed.update(fits[0])
        if not mapping and not loose:
            continue
        for key in ("line_start", "line_end"):
            try:
                number = int(finding.get(key) or 0)
            except (TypeError, ValueError):
                number = 0
            if (own, number) in mapping:
                finding[key] = mapping[(own, number)]

        moved = dict(mapping)
        in_words = set()

        def fix(text):
            # Last to first, so the spans before stay right.
            for path, numbers in reversed(prose.get(text) or []):
                group = [(path, cite[0]) for cite in numbers]
                new = rising(group, loose.get(tuple(group)) or mapping)
                if not new:
                    continue
                moved.update(zip(group, new))
                in_words.update(cite for cite in group
                                if cite not in mapping)
                for (_old, start, end), number in reversed(
                        list(zip(numbers, new))):
                    text = "%s%d%s" % (text[:start], number, text[end:])

            def repl(match):
                path = _cite_path(match.group(1))
                if "/" not in path and path == own.rsplit("/", 1)[-1]:
                    path = own
                first = mapping.get((path, int(match.group(2))))
                second = (mapping.get((path, int(match.group(3))))
                          if match.group(3) else None)
                if first is None and second is None:
                    return match.group(0)

                def more(number):
                    # Only a line that the file does not have, and no
                    # count ("app.py:12, 500 rows").
                    old = int(number.group(0))
                    new = None
                    if used and old > line_count(path) and not (
                            _COUNTED.match(text, match.start(4)
                                           + number.end())):
                        new = map_number(used, path, old)
                    if new:
                        moved[(path, old)] = new
                    return str(new or old)

                out = "%s:%d" % (match.group(1),
                                 first if first is not None
                                 else int(match.group(2)))
                if match.group(3):
                    out += "-%d" % (second if second is not None
                                    else int(match.group(3)))
                return out + re.sub(r"\d+", more, match.group(4))
            return _CITE_LIST_RE.sub(repl, text)

        if isinstance(evidence, list):
            finding["evidence"] = [fix(str(item)) for item in evidence]
        elif evidence:
            finding["evidence"] = fix(str(evidence))
        for key in ("body", "why_call", "trigger"):
            if finding.get(key):
                finding[key] = fix(str(finding[key]))
        finding["cites_relocated"] = [
            "%s:%d -> %d%s" % (path, number, new, " (the cite in words)"
                                 if (path, number) in in_words else "")
            for (path, number), new in sorted(moved.items())
            if number != new]
        changed += 1
    return changed


NEAR_LINES = 20
EARLIER_LIMIT = 5


def _line_today(old, lines):
    """The number of the line that the record ``old`` is about in
    ``lines``, the file as it is now: code above it may have moved it
    (#47). The stored number when that line is gone or stands there more
    than once."""
    text = old.get("anchor_text")
    if text and lines.count(text) == 1:
        return lines.index(text) + 1
    return int(old.get("line_start", 0))


def nearby_earlier(store, file_path, line_start, earlier_reviews,
                   snapshot_dir, exclude_fp=None):
    """Records of ``file_path`` within NEAR_LINES of ``line_start``, by
    their stored line or by where that line stands in the snapshot, that
    an earlier review in ``earlier_reviews`` saw, nearest first, each with
    the line number of today:
    ``[(fp, record, review), ...]``, where ``review`` is the latest of
    those earlier reviews in the record's history (not ``last_review``,
    which a review of another branch may have set). [] without earlier
    reviews. The status does not matter: a finding whose fix is under
    review now is still open here (#285).
    """
    try:
        earlier = set(earlier_reviews) if earlier_reviews is not None else None
    except TypeError:
        earlier = None
    if not earlier:
        return []
    lines = snapshot_lines(snapshot_dir, file_path)
    out = []
    for old_fp, old in (store or {}).items():
        try:
            if old_fp == exclude_fp:
                continue
            if str(old.get("file", "")) != str(file_path):
                continue
            today = _line_today(old, lines)
            distance = min(abs(number - int(line_start or 0)) for number
                           in (int(old.get("line_start", 0)), today))
            if distance > NEAR_LINES:
                continue
            matched = [item.get("review")
                       for item in (old.get("history") or [])
                       if isinstance(item, dict)
                       and item.get("review") in earlier]
            if not matched:
                continue
        except Exception:
            continue
        out.append((distance, old_fp, dict(old, line_start=today),
                    matched[-1]))
    out.sort(key=lambda item: (item[0], item[1]))
    return [(old_fp, old, review)
            for _distance, old_fp, old, review in out]


def attach_earlier(store_path, findings, snapshot_dir, earlier_reviews,
                   limit=EARLIER_LIMIT):
    """Give each finding ``earlier``: up to ``limit`` nearby fixed or
    declined findings of earlier reviews and up to ``limit`` others, so
    that neither push the other out, for the verifier to judge (#43).
    Findings without any get no key."""
    try:
        store = load_store(store_path)
    except Exception:
        return
    if not store:
        return
    for finding in findings or []:
        try:
            file_path = str(finding.get("file", ""))
            try:
                line_start = int(finding.get("line_start", 0))
            except (TypeError, ValueError):
                line_start = 0
            anchor_text, _sha1 = anchor_for(
                snapshot_dir, file_path, line_start)
            own_fp = fingerprint(
                file_path, finding.get("title", ""), anchor_text)
            near = nearby_earlier(store, file_path, line_start,
                                  earlier_reviews, snapshot_dir,
                                  exclude_fp=own_fp)
            settled = [item for item in near
                         if item[1].get("status") in ("fixed", "declined")]
            others = [item for item in near if item not in settled]
        except Exception:
            continue
        if near:
            finding["earlier"] = [{
                "fp": old_fp,
                "title": old.get("title"),
                "body": old.get("body"),
                "status": old.get("status"),
                "line_start": old.get("line_start"),
            } for old_fp, old, _review
                in settled[:limit] + others[:limit]]


def _earlier_links(store, relation, file_path, line_start,
                   earlier_reviews, snapshot_dir, fp):
    """``(reverses, repeats, undoes)``: the earlier findings that the
    verifier's ``relation`` links to the finding ``fp``, and whether its
    ask undoes one that was not declined (#285)."""
    reverses = []
    repeats = []
    undoes = False
    if not isinstance(relation, dict) or not relation:
        return reverses, repeats, undoes
    for old_fp, old, old_review in nearby_earlier(
            store, file_path, line_start, earlier_reviews, snapshot_dir,
            exclude_fp=fp):
        kind = relation.get(old_fp)
        entry = {
            "fp": old_fp,
            "title": old.get("title"),
            "review": old_review,
        }
        if kind == "reverses":
            reverses.append(entry)
            undoes = undoes or old.get("status") != "declined"
        elif kind == "repeats":
            entry["status"] = old.get("status")
            repeats.append(entry)
    return reverses, repeats, undoes


RULED_OUT_LIMIT = 3


def _int_line(finding):
    try:
        return int(finding.get("line_start") or 0)
    except (TypeError, ValueError):
        return 0


def _claim_key(finding):
    return (_norm_path(finding.get("file")),
            normalize_title(finding.get("title")))


def _stored_rows(stored, key):
    """The list under ``key`` of a stored review, empty when it is none."""
    rows = stored.get(key)
    return rows if isinstance(rows, list) else []


def attach_ruled_out(findings, reviews, limit=RULED_OUT_LIMIT):
    """Give each finding ``ruled_out``: up to ``limit`` claims in its file
    that earlier reviews of the branch refuted, nearest line first, each
    with the reason, for the verifier to check against the code of today
    (#355). ``reviews`` maps a review id to the stored review, oldest
    first. The newest answer to a claim counts: of two reasons the later
    one, and a claim that a later review confirmed is not ruled out.
    Findings without any get no key."""
    claims = {}
    for stored in (reviews or {}).values():
        for old in _stored_rows(stored, "findings"):
            if isinstance(old, dict) and old.get("verdict") == "CONFIRMED":
                claims.pop(_claim_key(old), None)
        for entry in _stored_rows(stored, "refuted"):
            old = entry.get("finding") if isinstance(entry, dict) else None
            if not isinstance(old, dict) or not entry.get("reason"):
                continue
            if entry.get("decided") or entry.get("deleted_file"):
                continue  # not settled by reading the code
            claims[_claim_key(old)] = {
                "file": _norm_path(old.get("file")),
                "line_start": _int_line(old),
                "title": old.get("title"),
                "why": str(entry["reason"]),
            }
    for finding in findings or []:
        line = _int_line(finding)
        near = sorted(
            (claim for claim in claims.values()
             if claim["file"] == _norm_path(finding.get("file"))),
            key=lambda claim: abs(claim["line_start"] - line))
        if near:
            finding["ruled_out"] = near[:limit]


@_with_store_lock
def apply_review(store_path, review_id, findings, scope_paths, snapshot_dir, carry_from=None, earlier_reviews=None):
    """Fold one review's findings into the store.

    Returns ``{"findings": shown, "suppressed": [...],
    "still_open": [...]}`` where ``shown`` are the findings to report
    (each with its ``fp``; regressions carry ``"regression": True``),
    ``suppressed`` the declined ones (also a new finding the verifier
    said repeats a declined one: ``repeat_of_declined``), and
    ``still_open`` the recurring
    open ones. Persists the updated store atomically. When carry_from (a set of earlier review ids) is given, also returns carried open records this run did not see.
    A finding carries ``reverses`` for each earlier record near it that
    the verifier said its ask undoes, and a new one ``repeats`` for each
    whose ask it makes again: ``earlier_relation`` maps the earlier fp
    to ``reverses|repeats|unrelated`` (B31, #43). Nearness alone links
    nothing. A ``fix now`` that undoes an ask which was not declined
    becomes ``your choice`` (#285).
    """
    store = load_store(store_path)
    # The earlier findings as the verifier saw them: the loop below moves
    # and reopens records.
    before = copy.deepcopy(store)
    scope_set = {str(path) for path in scope_paths}
    shown = []
    suppressed = []
    still_open = []
    seen = set()

    def clean_lessons(value):
        if not isinstance(value, list):
            return []
        return sorted({
            str(item).strip() for item in value
            if isinstance(item, str) and str(item).strip()
        })

    for finding in findings or []:
        file_path = str(finding.get("file", ""))
        try:
            line_start = int(finding.get("line_start", 0))
        except (TypeError, ValueError):
            line_start = 0
        anchor_text, anchor_sha1 = anchor_for(
            snapshot_dir, file_path, line_start)
        fp = fingerprint(file_path, finding.get("title", ""), anchor_text)
        seen.add(fp)
        incoming_lessons = clean_lessons(finding.get("lessons"))
        # The verifier's word on each nearby earlier finding (#43); it
        # stays out of the report and the store.
        _reverses, _repeats, _undoes = _earlier_links(
            before, finding.pop("earlier_relation", None), file_path,
            line_start, earlier_reviews, snapshot_dir, fp)
        finding.pop("earlier", None)
        if _undoes and finding.get("call") == "fix now":
            finding["call"] = "your choice"
        record = store.get(fp)
        if record is None:
            record = {
                "fp": fp,
                "status": "open",
                "first_review": review_id,
                "last_review": review_id,
                "severity": finding.get("severity"),
                "severity_raw": finding.get("severity_raw", finding.get("severity")),
                "file": file_path,
                "line_start": line_start,
                "title": finding.get("title"),
                "body": finding.get("body"),
                "anchor_text": anchor_text,
                "anchor_sha1": anchor_sha1,
                "lessons": incoming_lessons,
                "history": [{"review": review_id, "event": "raised"}],
                "origin": finding.get("origin"),
                "stakes": finding.get("stakes"),
                "visible": finding.get("visible"),
                "likelihood": finding.get("likelihood"),
                "cost": finding.get("cost"),
                "why_call": finding.get("why_call"),
                "call": finding.get("call"),
            }
            if finding.get("no_model"):
                record["no_model"] = True
            store[fp] = record
            reported = dict(finding)
            reported["fp"] = fp
            reported["lessons"] = incoming_lessons
            if _reverses:
                reported["reverses"] = _reverses
                record["reverses"] = [entry["fp"] for entry in _reverses]
            if _repeats:
                reported["repeats"] = _repeats
                record["repeats"] = [entry["fp"] for entry in _repeats]
            _declined = [entry for entry in _repeats
                         if entry.get("status") == "declined"]
            if _declined:
                # The same ask as a finding declined earlier in this
                # history, reworded or at another severity: the decline
                # holds, and this record is declined with it (#57).
                record["status"] = "declined"
                record["repeat_of_declined"] = dict(_declined[0])
                record["history"].append({
                    "review": review_id, "event": "suppressed",
                    "repeat_of": _declined[0]["fp"]})
                reported["repeat_of_declined"] = _declined[0]
                suppressed.append(reported)
                continue
            shown.append(reported)
            continue
        record["last_review"] = review_id
        record["severity"] = finding.get("severity")
        record["severity_raw"] = finding.get("severity_raw", finding.get("severity"))
        record["file"] = file_path
        record["line_start"] = line_start
        record["title"] = finding.get("title")
        record["body"] = finding.get("body")
        record["anchor_text"] = anchor_text
        record["anchor_sha1"] = anchor_sha1
        record["origin"] = finding.get("origin")
        record["stakes"] = finding.get("stakes")
        record["visible"] = finding.get("visible")
        record["likelihood"] = finding.get("likelihood")
        record["cost"] = finding.get("cost")
        record["why_call"] = finding.get("why_call")
        record["call"] = finding.get("call")
        if finding.get("no_model"):
            record["no_model"] = True
        else:
            record.pop("no_model", None)
        merged = sorted(set(record.get("lessons") or []) | set(incoming_lessons))
        record["lessons"] = merged
        status = record.get("status", "open")
        reported = dict(finding)
        reported["fp"] = fp
        reported["lessons"] = merged
        record.pop("reverses", None)
        if _reverses:
            reported["reverses"] = _reverses
            record["reverses"] = [entry["fp"] for entry in _reverses]
        _parent = record.get("repeat_of_declined")
        if status == "declined" and isinstance(_parent, dict):
            # Declined only as a repeat of another finding: the decline
            # holds while that one stays declined (#57).
            _parent_record = store.get(_parent.get("fp"))
            if (isinstance(_parent_record, dict)
                    and _parent_record.get("status") == "declined"):
                reported["repeat_of_declined"] = dict(_parent)
            else:
                record["status"] = status = "open"
                record.pop("repeat_of_declined", None)
                record["history"].append(
                    {"review": review_id, "event": "reopened",
                     "repeat_of": _parent.get("fp")})
        if status == "declined":
            record["history"].append(
                {"review": review_id, "event": "suppressed"})
            suppressed.append(reported)
        elif status == "open":
            record["history"].append(
                {"review": review_id, "event": "still open"})
            still_open.append(reported)
            shown.append(reported)
        else:  # accepted | fixed -> raised again as a regression
            record["history"].append(
                {"review": review_id, "event": "regression"})
            reported["regression"] = True
            shown.append(reported)

    # Fixed detection: an open or accepted finding in a file changed by
    # this review that did not recur and whose anchor is gone from it.
    for fp, record in store.items():
        if fp in seen or record.get("status") not in ("open", "accepted"):
            continue
        if str(record.get("file")) not in scope_set:
            continue
        anchor_text = record.get("anchor_text") or ""
        if anchor_text == "":
            continue
        if anchor_text not in snapshot_lines(snapshot_dir, record.get("file")):
            record["status"] = "fixed"
            record["last_review"] = review_id
            record["history"].append(
                {"review": review_id, "event": "fixed"})

    carried = []
    if carry_from is not None:
        want = set(carry_from)
        for fp, record in store.items():
            if fp in seen or record.get("status") not in (
                    "open", "accepted"):
                continue
            hist = record.get("history") or []
            for item in hist:
                if isinstance(item, dict) and item.get("review") in want:
                    entry = dict(record)
                    # Its file changed in this range but the finding was
                    # not raised again: it may be fixed (#119).
                    # No engine is asked about a finding none raised.
                    entry["touched"] = (str(record.get("file")) in scope_set
                                        and not record.get("no_model"))
                    carried.append(entry)
                    break

    save_store(store_path, store)
    return {"findings": shown, "suppressed": suppressed,
            "still_open": still_open, "carried": carried}
