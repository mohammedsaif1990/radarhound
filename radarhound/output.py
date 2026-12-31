"""Output: ``reviews/<id>.json`` and ``reviews/<id>.md`` (B1b).

The json holds scope, decision, chunks, findings (with verdicts),
refuted, suppressed, still_open, calls (count, seconds) and
``budget_hit``. The md holds a header (range, files, depth, engines,
minutes, calls), a walk-through table (file, +/-, chunk), findings
grouped Critical/Major/Minor, then "Still open",
"Suppressed (declined before)" and "Refuted by the verifier".
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

SEVERITY_ORDER = ("Critical", "Major", "Minor")


def _rh_version():
    try:
        from . import __version__

        return str(__version__)
    except Exception:
        return ""


def _is_code_finding(finding):
    """Return True for code findings (missing kind counts as code)."""
    try:
        kind = finding.get("kind")
    except Exception:
        return True
    if kind is None:
        return True
    return kind == "code"


def _shown_severity(finding):
    """Return the severity to display for a finding head.

    Code findings use ``group_severity`` when grouped, else
    ``severity`` (already rarity-capped by B10). Test/doc findings
    are never capped: their ``severity_raw`` wins when present.
    """
    try:
        kind = finding.get("kind")
    except Exception:
        kind = None
    if kind in ("test", "doc"):
        try:
            raw = finding.get("severity_raw")
        except Exception:
            raw = None
        if raw in ("Critical", "Major", "Minor"):
            return raw
    try:
        if "group_severity" in finding:
            return finding.get("group_severity")
    except Exception:
        pass
    try:
        return finding.get("severity")
    except Exception:
        return None


#: Why findings were not grouped, when that is nothing to tell the reader.
QUIET_GROUPING = ("", "off", "fewer than 2")


def _one_line(text):
    """``text`` on one line: the verdict block is pasted into a shell,
    so a newline in an engine-written title must not start a command."""
    return " ".join(str(text or "").split())


def _code(text):
    """``text`` as Markdown code. A file name can hold a backquote or a line
    break, and the rest of it must not become Markdown in a comment."""
    return "`%s`" % _one_line(text).replace("`", "'")


def findings_breakdown(payload):
    """One line whose parts add up to every finding in the JSON (#123):
    `Proposed:` counts code findings with a heading of their own; the
    rest are pre-existing, tests and docs, or grouped under another
    finding. With nothing to explain it is only the count (#209), so the
    header always says how many findings the review has."""
    items = [item for item in (payload.get("findings") or [])
             if isinstance(item, dict)]
    grouped = sum(1 for item in items
                  if "group" in item and not item.get("group_head"))
    heads = [item for item in items
             if "group" not in item or item.get("group_head")]
    code = [item for item in heads if _is_code_finding(item)]
    old = sum(1 for item in code if _head_is_preexisting(item))
    other = len(heads) - len(code)
    if not items and (payload.get("decision") or {}).get("review") is False:
        return "Findings: 0 (nothing reviewed, see Reason)"
    if not grouped and not old and not other:
        return "Findings: %d" % len(items)
    parts = ["%d code" % len(code)
             + (" (%d of them pre-existing)" % old if old else "")]
    if other:
        parts.append("%d tests and docs" % other)
    if grouped:
        parts.append("%d grouped with another finding" % grouped)
    return "Findings: %d in all: %s" % (len(items), ", ".join(parts))


def _is_live_head(item):
    if "group" in item and not item.get("group_head"):
        return False
    if _head_is_preexisting(item):
        return False
    return True


def next_step_line(payload):
    """The merge next-step header line for a ``merge_policy`` review."""
    try:
        if payload.get("merge_policy") != "clean":
            return None
        status = payload.get("status")
        seen_serious = set()
        seen_unsure = set()
        n_crit = 0
        n_unsure = 0
        for name in ("findings", "mode_hidden", "carried", "still_open"):
            entries = payload.get(name) or []
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict) or not _is_live_head(item):
                    continue
                serious = _shown_severity(item) in ("Critical", "Major")
                unsure = _is_unsure(item)
                if not (serious or unsure):
                    continue
                key = str((item.get("file"), item.get("line_start"),
                           item.get("title")))
                if serious and key not in seen_serious:
                    seen_serious.add(key)
                    n_crit += 1
                if unsure and key not in seen_unsure:
                    seen_unsure.add(key)
                    n_unsure += 1
        if status == "reviewed" and n_crit == 0 and n_unsure == 0:
            if payload.get("incremental"):
                return ("Next: owner step needed: only the range since "
                        "the last review was checked.")
            return ("Next: clean review under merge_policy = clean, so the "
                    "merge needs no owner step. It still stops for a schema "
                    "or migration change, a database write, a deploy, an "
                    "unresolved Major finding in a high-risk area, and a "
                    "test failure not proven to exist before the change.")
        if status != "reviewed":
            reason = "the review is incomplete"
        elif n_crit > 0:
            reason = "%d Critical or Major finding%s" % (
                n_crit, "" if n_crit == 1 else "s")
        else:
            reason = "%d unsure finding%s" % (
                n_unsure, "" if n_unsure == 1 else "s")
        return "Next: owner step needed: %s." % reason
    except Exception:
        return None


def carried_note(finding):
    """Why a carried finding is listed and what it means (#119)."""
    parts = ["carried from %s" % (
        "review %s" % finding["first_review"]
        if finding.get("first_review") else "an earlier review")]
    if finding.get("origin") == "pre-existing":
        parts.append("pre-existing, outside this change")
    if finding.get("status") == "accepted":
        parts.append("accepted, not fixed yet")
    recheck = {
        "there": "checked again: still there",
        "unsettled": "checked again, but not settled",
        "stated": "checked again: settled by a statement you gave",
        "skipped": "its file changed in this range, but it was not "
                   "checked again",
    }.get(finding.get("recheck"))
    if recheck:
        why = _one_line(finding.get("recheck_why"))
        parts.append(recheck + (" (%s)" % why if why else ""))
    elif finding.get("touched"):
        parts.append("its file changed in this range and it was not "
                     "raised again, so it may be fixed; a full review "
                     "re-checks it")
    else:
        parts.append("not re-checked in this range")
    return "; ".join(parts)


def recheck_line(payload):
    """What became of the earlier findings whose file this range changed
    (#268), or None when there are none."""
    gone = len(payload.get("carried_gone") or [])
    checked = [item.get("recheck") for item in payload.get("carried") or []
               if item.get("recheck")]
    if not gone and not checked:
        return None
    there = checked.count("there")
    stated = checked.count("stated")
    return ("Earlier findings in files this range changed: %d. No longer in "
            "the code: %d, still there: %d, not settled: %d%s."
            % (gone + len(checked), gone, there,
               len(checked) - there - stated,
               ", settled by a statement: %d" % stated if stated else ""))


def _refuted_pairs(payload):
    """``(entry, finding)`` of each refuted claim that can be shown. A stored
    review that a resumed one continues may hold something else (#355)."""
    return [(entry, entry.get("finding", entry))
            for entry in payload.get("refuted") or []
            if isinstance(entry, dict)
            and isinstance(entry.get("finding", entry), dict)]


def statement_lines(payload):
    """One line for each finding that a statement of ``--decided`` settled,
    with the statement (#25)."""
    return ["- %s: %s (%s): \"%s\"; %s" % (
                _shown_severity(finding), _one_line(finding.get("title")),
                _where(finding), _one_line(entry["decided"]),
                _one_line(entry.get("reason")) or "no reason given")
            for entry, finding in _refuted_pairs(payload)
            if entry.get("decided")]


def _cite_in_text(path, number, text):
    """Whether ``text`` cites line ``number`` of ``path``: the path or a
    tail of it (down to the bare name, never a same-named file in another
    folder), then ``:number``, or a range that starts or ends there."""
    parts = path.split("/")
    tails = "|".join(re.escape("/".join(parts[i:]))
                     for i in range(len(parts)))
    pattern = (r"(?<![\w.\\/-])(?:%s):(?:0*%s(?:-\d+)?|\d+-0*%s)(?!\d)"
               % (tails, re.escape(number), re.escape(number)))
    return re.search(pattern, text.replace("\\", "/")) is not None


def _prose_cite_in_text(path, number, text):
    """Whether ``text`` cites line ``number`` of ``path`` in words (#325):
    "lines 5-9 of app.py", or "line 9" with no file. A code name
    ("self.total at line 9") says nothing of the file."""
    from .findings import (_PROSE_CITE_RE, _cite_path, _is_file_name,
                           _prose_numbers)

    for match in _PROSE_CITE_RE.finditer(text):
        if (match.group("other") or match.group("outside")
                or int(number) not in [cite[0] for cite in
                                       _prose_numbers(match)]):
            continue
        written = _cite_path(match.group("after") or match.group("before"))
        if (not written or ("/" + path).endswith("/" + written)
                or not (_is_file_name(written, bool(match.group("after")))
                        or written.rpartition(".")[2]
                        == path.rpartition(".")[2])):
            return True
    return False


#: One entry of ``cites_relocated``: path, position in the diff, line, remark.
_MOVED_CITE = re.compile(r"(.+):(\d+) -> (\d+)( \(.*\))?$")


def _moved_cite(item):
    """``item`` of ``cites_relocated`` for a reader: the line of the file
    first, so that the position in the diff is not taken for a line (#498)."""
    match = _MOVED_CITE.match(str(item))
    if not match:
        return str(item)
    path, position, line, remark = match.groups()
    return "%s:%s (was diff position %s)%s" % (path, line, position,
                                               remark or "")


def relocated_cites_line(finding):
    """The note for cites mapped from diff positions to file lines
    (#114) and for a finding moved to its verifier's cause (#248), or
    None."""
    if not isinstance(finding, dict):
        return None
    moved = finding.get("cites_relocated")
    notes = []
    if isinstance(moved, list) and moved:
        notes.append("Cited lines mapped from the diff to the file: %s."
                     % ", ".join(_moved_cite(item) for item in moved))
    anchored = finding.get("anchored_at_cause")
    if anchored:
        # #248: the finding's own line was past the end of its file.
        notes.append("Its own line was past the end of the file; it is "
                     "shown at the verifier's cause (%s)." % anchored)
    return " ".join(notes) or None


def _group_members(payload, head):
    """The other findings of ``head``'s group, in report order (#206)."""
    if not isinstance(head, dict) or not head.get("group_head"):
        return []
    number = head.get("group")
    if number is None:
        return []
    return [item for item in (payload.get("findings") or [])
            if isinstance(item, dict) and item is not head
            and item.get("group") == number
            and not item.get("group_head")]


def _note_path(path):
    """A path for a one-line Markdown note (#251): whitespace runs (a
    newline too) become one space, secrets and the home folder are
    masked, and ``_`` and ``*`` are escaped, so ``__init__.py`` is not
    read as bold."""
    from .engines import _scrub

    text = _scrub(" ".join(str(path or "").split()))
    return text.replace("_", "\\_").replace("*", "\\*")


def _unread_name(path):
    """A path the verifier says it could not read, as a note names it. The
    token mask hides a long path of a file that is not there (#482): the
    note then keeps the leading folders that are in the checkout and says
    the file is not."""
    from .project import find_root

    name = _note_path(path)
    file = re.sub(r"(:\d+(-\d+)?)+$", "", str(path).strip())
    parts = file.split("/")
    # Only a plain relative path is looked up: a network path would open a
    # connection.
    if (r"\*\*\*" not in name or "\\" in file or ":" in file
            or any(part in ("", ".", "..") for part in parts)):
        return name
    try:
        root = str(find_root())
    except Exception:
        root = "."
    step, here = root, 0
    for part in parts:
        step = os.path.join(step, part)
        # A link can point to another machine: none is followed.
        if os.path.islink(step):
            return name
        if not os.path.isdir(step):
            break
        here += 1
    if here >= len(parts) - 1 and os.path.exists(step):
        return name
    # Nothing more of the path is printed than the folders on disk: any
    # other part could be a secret. A mask that stops before a later "/"
    # (at a "." in a folder name) already names what follows it.
    tail = name.rsplit(r"\*\*\*", 1)[1]
    if here and "/" not in tail:
        name = "/".join([_note_path(part) for part in parts[:here]]
                        + [r"\*\*\*" + tail])
    return name + " (not in this checkout)"


def _unread_paths(finding, most=3):
    """What the verifier says it could not read, masked for a posted
    comment (#251): up to ``most`` paths and "N more", or "" when it named
    none (the words of its "why" said so)."""
    paths = finding.get("unread") if isinstance(finding, dict) else None
    if not isinstance(paths, list):
        return ""
    names = [_unread_name(path) for path in paths if str(path or "").strip()]
    if not names:
        return ""
    text = ", ".join(names[:most])
    if len(names) > most:
        text += " and %d more" % (len(names) - most)
    return text


def source_unread_line(finding):
    """The note for a verdict whose verifier could not read source it
    wanted (#207), naming what it could not read (#251), or None."""
    if not (isinstance(finding, dict) and finding.get("source_unread")):
        return None
    paths = _unread_paths(finding)
    return ("The verifier could not read some source it wanted (%s); this "
            "verdict rests partly on what it remembers of that code." % (
                paths or "a dependency, or a path outside the reviewed "
                "tree"))


def same_at_line(finding):
    """The other places with the same line and the same defect (#56), or
    None."""
    places = finding.get("same_at") if isinstance(finding, dict) else None
    if not isinstance(places, list) or not places:
        return None
    return "Same defect at: %s (the same line stands there)." % ", ".join(
        _code(place) for place in places)


def other_age_line(finding, most=5):
    """The older copies of a new defect, or the new copy of an older one
    (#56), or None. Each age has its own verdict (#94)."""
    places = finding.get("other_age") if isinstance(finding, dict) else None
    if not isinstance(places, list) or not places:
        return None
    text = ", ".join(_code(place) for place in places[:most])
    if len(places) > most:
        text += " and %d more" % (len(places) - most)
    return "%s at: %s." % (
        "An older copy of the new defect"
        if finding.get("origin") == "pre-existing"
        else "Older copies of this defect", text)


# #528: said wherever a pre-existing finding is listed.
CITES_NEW_CODE = ("it also cites lines this change added or rewrote: check "
                  "that they handle it")


def new_code_note(finding):
    """What to say when a pre-existing finding, or a member of its group,
    cites new code too; None when none does."""
    also = finding.get("also")
    members = [item for item in (also if isinstance(also, list) else [])
               if isinstance(item, dict) and item.get("cites_new_code")]
    head = bool(finding.get("cites_new_code"))
    if not members:
        return CITES_NEW_CODE if head else None
    # The note stands under the head: say whose lines these are.
    named = [_where(item) for item in members if item.get("file")]
    unnamed = len(members) - len(named)
    who = ["it"] if head else []
    if named:
        who.append("the %s at %s" % (
            "finding" if len(named) == 1 else "findings", ", ".join(named)))
    if unnamed:
        who.append("%d %s with no file location" % (
            unnamed, "finding" if unnamed == 1 else "findings"))
    return ("%s grouped under it %s lines this change added or rewrote: "
            "check that they handle it" % (
                " and ".join(who),
                "cite" if head or len(members) > 1 else "cites"))


def source_unread_run_note(findings, most=3):
    """The run note for checked findings whose verifier could not read
    source it wanted (#207), naming them and what it wanted (#251), or
    None. Give it the findings the report lists (the payload's), so it
    never names one a later step dropped or moved out."""
    from .engines import _scrub

    hit = [item for item in (findings or [])
           if isinstance(item, dict) and item.get("source_unread")]
    if not hit:
        return None
    named = []
    for item in hit[:most]:
        title = _scrub(" ".join(str(item.get("title") or "").split()))
        if len(title) > 60:
            title = title[:57].rstrip() + "..."
        where = item.get("file") or "?"
        if item.get("line_start"):
            where = "%s:%s" % (where, item.get("line_start"))
        named.append('"%s" at %s, wanted %s' % (
            title or "untitled", _note_path(where),
            _unread_paths(item, 2) or "a dependency"))
    if len(hit) > most:
        named.append("%d more" % (len(hit) - most))
    return ("the verifier could not read source it wanted for %d checked "
            "finding%s (%s); %s partly on memory. The setting `read_dirs` "
            "names folders outside the repository that it may read" % (
                len(hit), "" if len(hit) == 1 else "s", "; ".join(named),
                "that verdict rests" if len(hit) == 1
                else "those verdicts rest"))


def bad_cites_line(finding):
    """The warning for cited lines past the end of their file (#59), or
    None."""
    bad = finding.get("bad_cites") if isinstance(finding, dict) else None
    if not isinstance(bad, list) or not bad:
        return None
    # #155: a bad cite that was only in Evidence, and is removed from it,
    # no longer reaches the reader; saying so only casts doubt on a
    # finding that may be right. Warn about the ones still in view: the
    # body, the reason, or the finding's own location.
    visible = " ".join(_one_line(finding.get(key) or "")
                       for key in ("body", "why_call"))
    own = set()
    for key in ("line_start", "line_end"):
        try:
            own.add(int(finding.get(key) or 0))
        except (TypeError, ValueError, OverflowError):
            pass
    own_file = str(finding.get("file") or "").replace("\\", "/")
    shown = []
    for item in bad:
        cite, sep, rest = _one_line(item).rpartition(" (the file has ")
        if not sep:
            cite, rest = _one_line(item), ""
        path, _colon, number = cite.rpartition(":")
        if number.isdigit():
            number = number.lstrip("0") or "0"
        in_view = (
            (path and number.isdigit()
             and (_cite_in_text(path, number, visible)
                  or _prose_cite_in_text(path, number, visible)))
            or (path == own_file and number.isdigit()
                and int(number) in own))
        if not in_view:
            continue
        shown.append("`%s`%s" % (cite.replace("`", ""),
                                 sep + rest if sep else ""))
    if not shown:
        return None
    return ("Check the citation: %s %s past the end of the file, so the "
            "line it means is elsewhere." % (
                ", ".join(shown), "is" if len(shown) == 1 else "are"))


def _verdict_label(finding):
    """``Major``, ``Minor (tests)``, ``Major (pre-existing)``: how a
    verdict line names the finding it is for."""
    try:
        label = str(_shown_severity(finding) or finding.get("severity") or "")
    except Exception:
        label = str(finding.get("severity") or "")
    return label + _label_notes(finding)


def _where(finding):
    """``file:line`` for a list entry, ``file`` with no line, or "no file
    location" (#171 review): never a bare ``:`` or ``:0``."""
    try:
        path = finding.get("file") or ""
        line = finding.get("line_start") or ""
    except Exception:
        return "no file location"
    if not path:
        return "no file location"
    return "%s:%s" % (path, line) if line else str(path)


def line_mark(finding):
    """`` (changed line)`` or `` (unchanged line)`` for the place a test or
    doc finding cites (#360). "" when the review could not tell, and for a
    code finding, which is listed by whether the change introduced it."""
    mark = finding.get("in_diff")
    if mark is None or _is_code_finding(finding):
        return ""
    return " (changed line)" if mark else " (unchanged line)"


def _where_marked(finding):
    return _where(finding) + line_mark(finding)


def _label_notes(finding):
    """`` (docs)``, `` (tests, pre-existing)`` or "": the notes a finding's
    heading and its verdict line both carry (#164)."""
    notes = []
    kind = finding.get("kind")
    if kind == "test":
        notes.append("tests")
    elif kind == "doc":
        notes.append("docs")
    if _head_is_preexisting(finding):
        notes.append("pre-existing")
    return " (%s)" % ", ".join(notes) if notes else ""


def _head_is_preexisting(finding):
    """Return True when a head (group or single) is all pre-existing.

    A group head moves only when every member of its group is
    pre-existing (the head's own ``origin`` plus each ``also``
    member's); an ungrouped finding moves on its own ``origin``.
    """
    try:
        if "group" in finding:
            origins = [finding.get("origin")]
            for member in finding.get("also") or []:
                if isinstance(member, dict):
                    origins.append(member.get("origin"))
                else:
                    origins.append(None)
            return bool(origins) and all(
                origin == "pre-existing" for origin in origins)
        return finding.get("origin") == "pre-existing"
    except Exception:
        return False


def _capped_note(finding):
    """Return the ``(was Major: ...)`` title note, or ``""``."""
    try:
        raw = finding.get("severity_raw")
        shown = finding.get("severity")
    except Exception:
        return ""
    if not raw or raw == shown:
        return ""
    if raw not in ("Critical", "Major", "Minor"):
        return ""
    details = []
    try:
        likelihood = finding.get("likelihood")
    except Exception:
        likelihood = None
    try:
        stakes = finding.get("stakes")
    except Exception:
        stakes = None
    try:
        visible = finding.get("visible")
    except Exception:
        visible = None
    if likelihood:
        details.append(str(likelihood))
    if stakes:
        if stakes == "none":
            details.append("no stakes")
        else:
            details.append("%s stakes" % stakes)
    if visible is True:
        details.append("visible")
    elif visible is False:
        details.append("silent")
    if details:
        return " (was %s: %s)" % (raw, ", ".join(details))
    return " (was %s)" % raw


def _call_line(finding):
    """Return the ``Call: ...`` line for a block, or None."""
    parts = []
    try:
        call = finding.get("call")
    except Exception:
        call = None
    try:
        cost = finding.get("cost")
    except Exception:
        cost = None
    try:
        origin = finding.get("origin")
    except Exception:
        origin = None
    try:
        stakes = finding.get("stakes")
    except Exception:
        stakes = None
    try:
        likelihood = finding.get("likelihood")
    except Exception:
        likelihood = None
    try:
        visible = finding.get("visible")
    except Exception:
        visible = None
    unsure = _is_unsure(finding)
    if call:
        # #163: an UNSURE finding is not a "fix now": the verifier doubts
        # it, so the call is to check it first.
        parts.append("check first" if unsure and call == "fix now"
                     else str(call))
    if cost:
        parts.append(str(cost))
    if (unsure and origin in ("introduced", "worsened")
            and not finding.get("origin_corrected")):
        # An origin the diff corrected is not in doubt (#170 review).
        # The verifier's doubt is often the very premise of "introduced"
        # (that the old code handled the case): show it as a question.
        origin = origin + "?"
    if origin:
        try:
            corrected = finding.get("origin_corrected")
        except Exception:
            corrected = None
        try:
            was = finding.get("origin_was") or "pre-existing"
            cause = finding.get("cause")
        except Exception:
            was, cause = "pre-existing", None
        if corrected:
            # The verifier said otherwise and the diff decides; say whose
            # word the Why is, or the two read as one self-contradiction
            # (#96). The older line it named lets the reader check it.
            base = str(finding.get("base_cause") or "").strip()
            named = (" because of %s" % base if was == "pre-existing"
                     and base.lower() not in ("", "none") else "")
            parts.append("%s (the verifier said %s%s; corrected: %s)"
                         % (origin, was, named, corrected))
        elif (origin.rstrip("?") in ("introduced", "worsened") and cause
              and cause != "none"):
            parts.append("%s (cause %s)" % (origin, cause))
        elif (origin == "pre-existing" and finding.get("origin_base")
              and _head_is_preexisting(finding)):
            # The cited lines are new, but the verifier showed the defect
            # in the pre-change file (#96).
            parts.append("pre-existing (lines rewritten; the defect was "
                         "already at %s)" % finding.get("origin_base"))
        elif origin == "pre-existing" and not _head_is_preexisting(finding):
            # A group stays with the change's findings when any member
            # is new; say so, or the line contradicts the section (#61).
            _new = sum(1 for member in (finding.get("also") or [])
                       if not (isinstance(member, dict)
                               and member.get("origin") == "pre-existing"))
            parts.append("pre-existing (%d similar %s from this change)" % (
                _new, "is" if _new == 1 else "are"))
        elif origin == "pre-existing" and new_code_note(finding):
            parts.append("pre-existing (%s)" % new_code_note(finding))
        else:
            parts.append(str(origin))
    if stakes:
        parts.append("stakes %s" % stakes)
    if likelihood:
        parts.append(str(likelihood))
    if visible is True:
        parts.append("visible")
    elif visible is False:
        parts.append("silent")
    if not parts:
        return None
    return "Call: %s" % " · ".join(parts)


def _is_unsure(finding):
    """Whether the verifier left ``finding`` UNSURE."""
    try:
        return bool(finding.get("verdict") == "UNSURE"
                    or finding.get("unsure"))
    except Exception:
        return False


def _proposed_counts(blocks):
    """Count ``call`` values over the shown code blocks. An UNSURE
    "fix now" is shown as "check first" and not counted as one (#163)."""
    fix_now = 0
    lean = 0
    separate = 0
    for finding in blocks or []:
        try:
            call = finding.get("call") if isinstance(finding, dict) else None
        except Exception:
            call = None
        if call == "fix now":
            if not _is_unsure(finding):
                fix_now += 1
        elif call == "lean":
            lean += 1
        elif call == "separate task":
            separate += 1
    return fix_now, lean, separate


def _doc_record(doc_verdicts):
    """Return the JSON-serialisable doc-verdict map (B4b)."""
    if not doc_verdicts:
        return {}
    out = {}
    for doc_path, verdict in (doc_verdicts or {}).items():
        try:
            kind = getattr(verdict, "kind", None)
            if kind is None and isinstance(verdict, dict):
                kind = verdict.get("kind")
            score = getattr(verdict, "score", None)
            if score is None and isinstance(verdict, dict):
                score = verdict.get("score", 0)
            names = getattr(verdict, "signals", None)
            if names is None and isinstance(verdict, dict):
                names = verdict.get("signals", [])
            by = getattr(verdict, "by", None)
            if by is None and isinstance(verdict, dict):
                by = verdict.get("by")
            why = getattr(verdict, "why", None)
            if why is None and isinstance(verdict, dict):
                why = verdict.get("why")
            out[str(doc_path)] = {
                "kind": str(kind or "prose"),
                "score": int(score or 0),
                "signals": list(names or []),
                "by": str(by or "signals"),
                "why": str(why or ""),
            }
        except Exception:
            continue
    return out


def call_totals(count, seconds, time_by_pass):
    """Return ``(count, seconds)`` of the engine calls of one run (#375).

    ``count`` and ``seconds`` come from the run's own list, which leaves
    the classifier's calls out; the ``time_by_pass`` rows come from
    ``calls.jsonl``, which has every call. The rows win when they hold
    more calls: a call that could not be logged is only in the list.
    """
    logged, logged_seconds = 0, 0.0
    for row in time_by_pass or []:
        try:
            calls, secs = int(row["calls"]), float(row.get("seconds") or 0)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        logged += calls
        logged_seconds += secs
    if logged > count:
        return logged, logged_seconds
    return count, seconds


def build_payload(review_id, scope, decision, chunks, findings, refuted,
                  suppressed, still_open, calls, budget_hit, engines,
                  minutes, status="reviewed", branch="", context=None,
                  doc_verdicts=None, hunt_failures=None,
                  verify_failures=None, hunt_skipped=None, deduped=0,
                  hunt_mode="sweep", questions=None,
                  probe_failures=None, probe_skipped=None,
                  rules_errors=None, grouping=None,
                  scope_choice="auto", time_by_pass=None,
                  scope_note=None, carried=None, carried_gone=None,
                  tracked=None, pre_existing=None,
                  pre_existing_config=None, call_budget=None,
                  minute_budget=None, call_budget_base=None,
                  calls_per_file=None, max_calls_ceiling=None,
                  minute_budget_base=None, minutes_per_file=None,
                  minutes_per_question=None,
                  max_minutes_ceiling=None, classifier_status=None,
                  history_dropped=0, report_mode="hound",
                  mode_hidden=None, structure_pins=0, tokens=None,
                  budget_overrun_minutes=None,
                  merge_policy="ask", head_ref=None):
    """Build the ``reviews/<id>.json`` payload dict.

    ``branch`` is the B1a ``scope.state_key()`` of the head (B2: used by
    GitLab learning to match reviews to MR source branches). Each
    finding keeps its ``lessons`` id list. ``context`` is the optional
    MR context (B4); the payload records only its title and char count.
    ``doc_verdicts`` maps every changed doc file to its doctype verdict
    (B4b). ``classifier_status`` is the B16 ``(engine_name, status)``
    tuple (or None); the payload carries it only when it is not None.
    """
    files = [
        {
            "path": item.path,
            "added": item.added,
            "deleted": item.deleted,
            "status": item.status,
            "old_path": item.old_path,
        }
        for item in scope.files
    ]
    call_count, call_seconds = call_totals(
        len(calls), sum(call.get("seconds", 0.0) for call in calls),
        time_by_pass)
    payload = {
        "id": review_id,
        "status": status,
        "head_sha": scope.head_sha,
        "base_sha": scope.base_sha,
        "range": "%s..%s" % (scope.range_from, scope.head_sha),
        "range_from": scope.range_from,
        "incremental": scope.incremental,
        "branch": branch,
        "scope": {
            "base_sha": scope.base_sha,
            "head_sha": scope.head_sha,
            "range_from": scope.range_from,
            "incremental": scope.incremental,
            "files": files,
        },
        "decision": {
            "review": decision.review,
            "depth": decision.depth,
            "reason": decision.reason,
        },
        "files": files,
        "chunks": [
            {"files": list(chunk.files), "diff_lines": chunk.diff_lines,
             "related": dict(getattr(chunk, "related", {}) or {})}
            for chunk in chunks
        ],
        "findings": list(findings),
        "refuted": list(refuted),
        "suppressed": list(suppressed),
        "still_open": list(still_open),
        "calls": {
            "count": call_count,
            "seconds": call_seconds,
        },
        "engines": dict(engines),
        # Which release wrote this review, so reports from many projects
        # can be compared across versions.
        "rh_version": _rh_version(),
        "minutes": minutes,
        "budget_hit": budget_hit,
        "context": _context_record(context),
        "doc_verdicts": _doc_record(doc_verdicts),
        "hunt_failures": list(hunt_failures or []),
        "verify_failures": list(verify_failures or []),
        "hunt_skipped": list(hunt_skipped or []),
        "deduped": int(deduped or 0),
        "hunt_mode": str(hunt_mode or "sweep"),
        "questions": list(questions or []),
        "probe_failures": list(probe_failures or []),
        "probe_skipped": list(probe_skipped or []),
        "rules_errors": list(rules_errors or []),
        "grouping": dict(grouping or {}),
        "scope_choice": str(scope_choice or "auto"),
        "scope_note": str(scope_note or ""),
        "time_by_pass": list(time_by_pass or []),
        "carried": list(carried or []),
        "carried_gone": list(carried_gone or []),
        "tracked": list(tracked or []),
        "pre_existing": pre_existing,
        "pre_existing_config": pre_existing_config,
        "call_budget": call_budget,
        "minute_budget": minute_budget,
        "history_dropped": int(history_dropped or 0),
        "structure_pins": int(structure_pins or 0),
        "report_mode": str(report_mode or "hound"),
        "merge_policy": str(merge_policy or "ask"),
        "head_ref": str(head_ref or ""),
        "mode_hidden": list(mode_hidden or []),
        "call_budget_base": call_budget_base,
        "calls_per_file": calls_per_file,
        "max_calls_ceiling": max_calls_ceiling,
        "minute_budget_base": minute_budget_base,
        "minutes_per_file": minutes_per_file,
        "minutes_per_question": minutes_per_question,
        "max_minutes_ceiling": max_minutes_ceiling,
        "tokens": tokens,
        "budget_overrun_minutes": budget_overrun_minutes,
    }
    try:
        _repeat_heads = [
            item for item in (findings or [])
            if isinstance(item, dict)
            and ("group" not in item or item.get("group_head"))
            and _is_code_finding(item)
            and item.get("repeat_of")
        ]
        payload["pre_existing_repeats"] = len(_repeat_heads)
    except Exception:
        payload["pre_existing_repeats"] = 0
    if classifier_status is not None:
        payload["classifier_status"] = classifier_status
    return payload


# A lesson id as the engines cite it ("the L29 class", "which L108
# suppresses", "L29/L108", "L29-L30"). The first branch eats a line
# anchor ("#L12", "a.py:L12", "#L12-L20") so its numbers are not read as
# lesson ids (#226).
_LESSON_ID_RE = re.compile(
    r"[#:]L\d+(?:-L?\d+)?|(?<![\w.])(L\d+)(?!\w)")
LESSON_TEXT_CHARS = 160


def lesson_ids_in(text):
    """The lesson ids ``text`` cites, as a set."""
    return {match.group(1) for match in _LESSON_ID_RE.finditer(str(text))
            if match.group(1)}


def _strings_in(value):
    """Every string in ``value``, a payload part, walked depth first."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings_in(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings_in(item)


def cited_lessons(payload, lessons):
    """``{id: text}`` for the lessons whose ids the payload's text cites,
    so the report can say what a bare "L29" is (#226). The text is cut
    to ``LESSON_TEXT_CHARS``."""
    ids = set()
    for text in _strings_in(payload):
        ids |= lesson_ids_in(text)
    out = {}
    for lesson in lessons or []:
        if not isinstance(lesson, dict):
            continue
        lesson_id = str(lesson.get("id") or "")
        if lesson_id in ids:
            text = _one_line(lesson.get("text", ""))
            if len(text) > LESSON_TEXT_CHARS:
                text = text[:LESSON_TEXT_CHARS - 3].rstrip() + "..."
            out[lesson_id] = text
    return out


def local_day(stamp):
    """The day of the time ``stamp`` where the reader is, or ""."""
    try:
        moment = datetime.fromisoformat(str(stamp)).astimezone()
    except (ValueError, OverflowError, OSError):
        return ""
    return moment.date().isoformat()


def fact_dates(ids, lessons):
    """``{id: "2026-12-01"}``, the day each ``fact`` among the lessons
    ``ids`` was recorded: a change can be newer than the fact (#363). A
    retired fact is left out, because there is nothing to replace."""
    return {str(lesson.get("id")): local_day(lesson.get("created"))
            for lesson in lessons or []
            if isinstance(lesson, dict) and lesson.get("kind") == "fact"
            and not lesson.get("retired")
            and str(lesson.get("id")) in ids}


def cited_ids_line(payload, finding):
    """The lessons that ``finding`` cites, with the day of each fact, for a
    reader who has no list of them. Their words stay with the reviewer:
    a lesson may tell more than this change does."""
    texts, facts = payload.get("lesson_texts"), payload.get("lesson_facts")
    if not isinstance(texts, dict):
        return ""
    if not isinstance(facts, dict):
        facts = {}
    cited = lesson_ids_in("\n".join(
        str(finding.get(key) or "")
        for key in ("title", "body", "trigger", "unsure_why")))
    named = [lesson_id + (" (a fact of %s)" % (
                 facts[lesson_id] or "an unknown day")
                 if lesson_id in facts else "")
             for lesson_id in sorted(cited.intersection(texts),
                                     key=_lesson_sort_key)]
    return ("Cites lessons that the reviewer keeps for this project: %s."
            % ", ".join(named)) if named else ""


def _lesson_sort_key(lesson_id):
    try:
        return (0, int(lesson_id[1:]))
    except ValueError:
        return (1, lesson_id)


def _context_record(context):
    """Return the stored context record (title + char count) or None."""
    if context is None:
        return None
    try:
        title = str((context or {}).get("title") or "")
        desc = str((context or {}).get("description") or "")
    except Exception:
        return None
    if not title and not desc:
        return {"title": "", "description_chars": 0}
    return {"title": title, "description_chars": len(desc)}


def _failure_kinds_text(kinds):
    """``"3 x timed out, 1 x exit 2"`` from a payload's ``failure_kinds``,
    the most frequent first, or ""."""
    try:
        ranked = sorted(kinds.items(), key=lambda row: (-row[1], row[0]))
        return ", ".join("%d x %s" % (n, kind) for kind, n in ranked)
    except (AttributeError, TypeError):
        return ""


def _unreadable_answers(record):
    """How many of the unanswered chunks and questions got an answer that
    could not be read."""
    rows = []
    for key in ("hunt_failures", "probe_failures"):
        part = (record or {}).get(key)
        rows += part if isinstance(part, list) else []
    return sum(isinstance(row, dict) and row.get("reason") == "unparsed"
               for row in rows)


def incomplete_summary(record):
    """Return ``(n, m, unit, reason, verify_failed)`` for an incomplete run.

    ``record`` is a payload or the ``run_review`` info dict. Returns
    None when the status is not ``incomplete``. Questions mode counts
    unanswered questions (ask failures plus failed/skipped probes)
    over kept questions; sweep mode counts failed/skipped hunt chunks
    over chunks. ``reason`` is ``budget_hit`` when set, else
    ``"engine failures"`` with the number of unreadable answers and the
    kinds of all failed calls behind it.
    ``cli.py`` reads the same summary so the stderr warning agrees with
    the report line.
    """
    try:
        status = (record or {}).get("status", "")
    except Exception:
        return None
    if status != "incomplete":
        return None
    try:
        budget_hit = (record or {}).get("budget_hit")
    except Exception:
        budget_hit = None
    kinds = _failure_kinds_text((record or {}).get("failure_kinds"))
    unread = _unreadable_answers(record)
    reason = budget_hit if budget_hit else (
        "engine failures"
        + ("; unreadable answers: %d" % unread if unread else "")
        + ("; failed calls: " + kinds if kinds else ""))
    try:
        verify_failed = len((record or {}).get("verify_failures") or [])
    except TypeError:
        verify_failed = 0
    try:
        mode = str((record or {}).get("hunt_mode") or "sweep")
    except Exception:
        mode = "sweep"
    if mode == "questions":
        try:
            nfail = len((record or {}).get("hunt_failures") or [])
        except TypeError:
            nfail = 0
        try:
            pfail = len((record or {}).get("probe_failures") or [])
        except TypeError:
            pfail = 0
        try:
            pskip = len((record or {}).get("probe_skipped") or [])
        except TypeError:
            pskip = 0
        try:
            kept = len([q for q in ((record or {}).get("questions") or [])
                        if isinstance(q, dict) and q.get("kept")])
        except TypeError:
            kept = 0
        return (nfail + pfail + pskip, kept, "questions",
                reason, verify_failed)
    try:
        hfail = len((record or {}).get("hunt_failures") or [])
    except TypeError:
        hfail = 0
    try:
        hskip = len((record or {}).get("hunt_skipped") or [])
    except TypeError:
        hskip = 0
    try:
        total = len((record or {}).get("chunks") or [])
    except TypeError:
        total = 0
    return (hfail + hskip, total, "hunt chunks", reason, verify_failed)


def _count(record, key):
    try:
        return len((record or {}).get(key) or [])
    except (TypeError, AttributeError):
        return 0


def _ask_step_missing(record):
    """Return ``(chunks without an ask result, chunks)``, questions mode.

    A chunk's ask call that failed is in ``hunt_failures``; one that
    never ran (budget) is in ``hunt_skipped``.
    """
    missing = _count(record, "hunt_failures") + _count(record, "hunt_skipped")
    return missing, max(_count(record, "chunks"), missing)


def _slept_minutes_text(record):
    """``"about N minutes"`` when the computer slept during the review."""
    from . import sleepwatch

    try:
        return sleepwatch.minutes_text((record or {}).get("slept_seconds"))
    except Exception:
        return None


def incomplete_warning(record):
    """Return the one-line incomplete-review warning, or None.

    ``"> INCOMPLETE REVIEW: <n> of <m> <unit> not answered
    (<reason>). This is not a clean result."``; a verify-only
    incomplete instead names the failed verify batches, and a run
    with both appends the verify count to the unanswered line.

    In questions mode a chunk whose ask call failed or never ran has no
    questions at all, so it is named on its own (``the ask step failed
    on <a> of <c> chunks``) and never counted as an unanswered question.

    A review during which the computer slept gets one more sentence:
    the failures are then the sleep's, and running it again is the fix.
    An engine that cannot start lacks memory, with or without a sleep.
    """
    summary = incomplete_summary(record)
    if summary is None:
        return None
    slept = _slept_minutes_text(record)
    tail = " This is not a clean result."
    n, m, unit, reason, verify_failed = summary
    if str(reason or "").startswith("engine cannot start"):
        tail += (" Free some memory, then run the review again. The failed "
                 "call is in .radarhound/calls.jsonl (with the engine's last "
                 "error line, when it printed one).")
    elif slept:
        tail += (" The computer slept for %s during this review; run the "
                 "review again." % slept)
    elif str(reason or "").startswith(("engine failing", "engine failures;")):
        if "; last: " in str(reason) or "; failed calls: " in str(reason):
            tail += (" Each failed call is in .radarhound/calls.jsonl "
                     "(with the engine's last error line, when it printed "
                     "one); fix the cause, then run the review again.")
        else:
            tail += " Run the review again."
    parts = []
    if unit == "questions":
        ask_missing, ask_total = _ask_step_missing(record)
        if ask_missing:
            parts.append(
                "the ask step failed on %d of %d chunk%s, so no questions "
                "were written for %s" % (
                    ask_missing, ask_total, "" if ask_total == 1 else "s",
                    "it" if ask_missing == 1 else "them"))
            # ``n`` counts failed ask calls too; only probes are questions.
            n = max(0, n - _count(record, "hunt_failures"))
    if n > 0:
        parts.append("%d of %d %s not answered" % (n, m, unit))
    if parts:
        line = "> INCOMPLETE REVIEW: %s (%s)." % ("; ".join(parts), reason)
        if verify_failed:
            line = ("%s; %d verify batches failed."
                    % (line[:-1], verify_failed))
            return line + tail
        return line + tail
    if verify_failed:
        return ("> INCOMPLETE REVIEW: %d verify batches failed."
                % verify_failed) + tail
    return None


def rerun_line(record):
    """The report line with the command that runs an incomplete review
    again, or None (#327): a complete review, or no command saved."""
    command = str((record or {}).get("command") or "")
    if not command or incomplete_summary(record) is None:
        return None
    runs = re.findall("`+", command)
    fence = "`" * (1 + max(map(len, runs), default=0))
    return "> Run it again with: %s%s%s" % (fence, command, fence)


def _chunk_of(path, chunks):
    for number, chunk in enumerate(chunks, 1):
        if path in chunk.files:
            return number
    return ""


def _agent_files_line(counts):
    """The report line for the agent config files that the engines did not
    load (#92), or "" when there were none."""
    if not isinstance(counts, dict) or not counts:
        return ""
    try:
        names = sorted(counts, key=lambda name: (-counts[name], name))
        return ("Agent files: %d not loaded by the engines (%s); "
                "keep_agent_files = true lets them load"
                % (sum(counts.values()),
                   ", ".join("%s %d" % (name, counts[name])
                             for name in names)))
    except TypeError:
        return ""


def _tokens_line(tokens):
    """Return the ``Tokens: ...`` report line for a tokens record.

    Integers use ``,`` separators and cost shows 2 decimals; the
    ``, $X.XX`` part is left out when ``cost_usd`` is None. Returns
    None when the record is not a dict.
    """
    if not isinstance(tokens, dict):
        return None
    def _count(key):
        try:
            value = tokens.get(key, 0) or 0
        except Exception:
            return 0
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return value
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0
    try:
        with_usage = int(tokens.get("calls_with_usage", 0) or 0)
    except (TypeError, ValueError):
        with_usage = 0
    try:
        calls = int(tokens.get("calls", 0) or 0)
    except (TypeError, ValueError):
        calls = 0
    line = "Tokens: in {:,} (cache read {:,}, write {:,}) out {:,}".format(
        _count("in"), _count("cache_read"), _count("cache_write"),
        _count("out"))
    try:
        cost = tokens.get("cost_usd")
    except Exception:
        cost = None
    if cost is not None:
        try:
            line += ", $%.2f" % float(cost)
        except (TypeError, ValueError):
            pass
    line += " (usage on %d of %d calls)" % (with_usage, calls)
    return line


def _question_outcome(question, rank, payload):
    """What became of one kept question, in its own words (#326).

    Looks for the question's findings in every list of the payload, so a
    finding that was refuted, hidden or set aside never reads as a bare
    "ok", a probe that gave no result says "not answered", and one that
    answered with neither a finding nor a reason says so.
    """
    def mine(key):
        found = []
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            inner = item.get("finding")
            finding = inner if isinstance(inner, dict) else item
            if rank and finding.get("question") == rank:
                found.append(finding)
        return found

    def word(finding):
        return ("not proven either way"
                if finding.get("verdict") == "UNSURE" else "found")

    parts = []
    for finding in mine("findings"):
        parts.append("%s: %s" % (word(finding), finding.get("title", "")))
    for key, where in (("mode_hidden", "hidden by the report mode"),
                       ("tracked", "already in the backlog"),
                       ("suppressed", "declined before")):
        for finding in mine(key):
            parts.append("%s, %s: %s" % (
                word(finding), where, finding.get("title", "")))
    stated = [entry.get("finding") for entry in payload.get("refuted") or []
              if isinstance(entry, dict) and entry.get("decided")]
    dropped = [entry.get("finding") for entry in payload.get("refuted") or []
               if isinstance(entry, dict) and entry.get("deleted_file")]
    for finding in mine("refuted"):
        parts.append("%s: %s" % (
            "settled by a statement you gave" if finding in stated
            else "dropped with its deleted file" if finding in dropped
            else "refuted", finding.get("title", "")))
    if parts:
        return "; ".join(parts)
    why = question.get("no_defect_why")
    if why:
        warning = bad_cites_line(dict(question, body=why))
        if warning:
            # The reason rests on a line the file does not have, so the
            # question is not answered (#495).
            return ("not settled: \"no defect\" rests on a line the file "
                    "does not have: %s [%s]" % (why, warning))
        return "no defect: %s" % why
    if question.get("probe_findings"):
        return ("found, but not listed on its own (merged into another "
                "finding, pre-existing or filtered out)")
    status = str(question.get("probe_status") or "")
    if status == "ok":
        return "no defect reported (the probe gave no reason)"
    if status:
        return "not answered (probe %s)" % status
    return "not answered"


def variants_lines(variants):
    """The section that says that the findings of several rounds are
    variants of one problem (#63), empty when there is none."""
    if not (isinstance(variants, dict) and variants.get("findings")):
        return []
    lines = ["", "## Variants of one problem", "",
             "%d findings in %d rounds are variants of one problem in %s: %s. "
             "One more patch may leave the next variant. Another design that "
             "would end it: %s." % (
                 len(variants["findings"]), variants["rounds"],
                 variants["where"], variants["problem"],
                 variants["instead"]), ""]
    for item in variants["findings"]:
        lines.append("- %s:%s %s (%s)" % (
            item["file"], item["line_start"], item["title"],
            "review %s" % item["review"] if item["review"]
            else "this review"))
    return lines + [""]


def _rules_changed_line(paths):
    """Name the rules files that differ from the base commit, whose rules
    the review followed."""
    if not paths:
        return ""
    names = ["".join(c if c.isprintable() and c != "`" else "?"
                     for c in str(path)) for path in paths]
    shown = ", ".join("`%s`" % name for name in names[:5])
    if len(names) > 5:
        shown += " and %d more" % (len(names) - 5)
    return ("Review rules: not as in the base commit: %s; the review "
            "followed the rules of the base commit" % shown)


def render_markdown(payload, chunks, scope):
    """Render the ``reviews/<id>.md`` text for a payload."""
    lines = []
    try:
        warning = incomplete_warning(payload)
    except Exception:
        warning = None
    if warning:
        lines.append(warning)
        rerun = rerun_line(payload)
        if rerun:
            lines.extend([">", rerun])
    lines.append("# Radarhound review %s" % payload["id"])
    lines.append("")
    if payload.get("rh_version"):
        lines.append("Version: %s" % payload["rh_version"])
    if payload.get("kept_versions"):
        lines.append("Answers kept from the resumed review came from "
                     "version %s." % ", ".join(payload["kept_versions"]))
    lines.append("Range: %s (%s)" % (
        payload["range"],
        "incremental" if payload["incremental"] else "merge-base",
    ))
    # The ref the user gave, so a report says which commit it reviewed
    # (#359); a bare sha already says it, and the default HEAD was not given.
    _head_ref = str(payload.get("head_ref") or "")
    if (_head_ref and _head_ref != "HEAD"
            and not re.fullmatch(r"[0-9a-fA-F]{7,40}", _head_ref)):
        lines.append("Head: %s (%s)" % (
            _head_ref, str(payload.get("head_sha") or "")[:7]))
    _scope_choice = payload.get("scope_choice", "auto")
    _state_key = payload.get("branch", "")
    if _scope_choice == "auto":
        if payload["incremental"]:
            lines.append("Scope: auto (incremental from %s, key %s%s)" % (
                str(payload.get("range_from", ""))[:7], _state_key,
                ("; " + payload["scope_note"]) if payload.get("scope_note")
                else ""))
        else:
            lines.append("Scope: auto (merge-base, key %s%s)" % (
                _state_key,
                ("; " + payload["scope_note"]) if payload.get("scope_note")
                else ""))
    else:
        lines.append("Scope: %s (%s%s)" % (
            _scope_choice,
            "incremental" if payload["incremental"] else "merge-base",
            ("; " + payload["scope_note"]) if payload.get("scope_note")
            else "",
        ))
    if payload.get("pre_existing_config") is not None:
        lines.append("Pre-existing: %s (%s)" % (
            payload.get("pre_existing") or "on",
            payload.get("pre_existing_config"),
        ))
    if payload.get("raised_limits"):
        lines.append(
            "Question limits raised: %s. Each kept question can cost an "
            "engine call." % ", ".join(payload["raised_limits"]))
    _engines_text = "hunt=%s verify=%s" % (
        payload["engines"].get("hunt", "?"),
        payload["engines"].get("verify", "?"))
    if "ask" in payload["engines"]:
        # Questions mode: the engines whose ask calls succeeded.
        _engines_text += " ask=%s" % (payload["engines"]["ask"] or "none")
    header_line = ("Files: %d Depth: %s Engines: %s Minutes: %.1f Calls: %d" % (
        len(payload["files"]),
        payload["decision"]["depth"],
        _engines_text,
        payload.get("minutes", 0.0),
        payload["calls"]["count"],
    ))
    try:
        classifier_status_value = payload.get("classifier_status")
    except Exception:
        classifier_status_value = None
    if classifier_status_value is not None:
        try:
            if isinstance(classifier_status_value, dict):
                classifier_engine = classifier_status_value.get(
                    "engine", classifier_status_value.get(
                        "classifier_engine", "?"))
                classifier_state = classifier_status_value.get("status", "?")
            elif (isinstance(classifier_status_value, (list, tuple))
                    and len(classifier_status_value) == 2):
                classifier_engine, classifier_state = classifier_status_value
            elif isinstance(classifier_status_value, str):
                classifier_engine = payload.get("classifier_engine", "?")
                classifier_state = classifier_status_value
            else:
                classifier_engine, classifier_state = "?", classifier_status_value
            header_line += " Classifier: %s %s" % (
                classifier_engine, classifier_state)
        except Exception:
            pass
    lines.append(header_line)
    for _engine_note in payload.get("engine_notes") or []:
        lines.append("Engine note: %s" % _engine_note)
    _slept_text = _slept_minutes_text(payload)
    if _slept_text:
        lines.append("Slept: the computer slept for %s during this review"
                     % _slept_text)
    _agent_files_text = _agent_files_line(payload.get("agent_files"))
    if _agent_files_text:
        lines.append(_agent_files_text)
    _rules_changed_text = _rules_changed_line(payload.get("rules_changed"))
    if _rules_changed_text:
        lines.append(_rules_changed_text)
    try:
        _tokens_value = payload.get("tokens")
    except Exception:
        _tokens_value = None
    if _tokens_value is not None:
        try:
            _tokens_text = _tokens_line(_tokens_value)
        except Exception:
            _tokens_text = None
        if _tokens_text is not None:
            lines.append(_tokens_text)
    try:
        _all_heads = [
            item for item in (payload.get("findings") or [])
            if isinstance(item, dict)
            and ("group" not in item or item.get("group_head"))
        ]
    except Exception:
        _all_heads = []
    _code_blocks = [item for item in _all_heads if _is_code_finding(item)]
    _fix_now, _lean, _separate = _proposed_counts(_code_blocks)
    try:
        _pin_fix_now = sum(
            1 for item in _all_heads
            if isinstance(item, dict)
            and item.get("structure_pin") is True
            and item.get("call") == "fix now"
        )
    except Exception:
        _pin_fix_now = 0
    _fix_now = _fix_now + _pin_fix_now
    try:
        _notes = sum(
            1 for item in _all_heads
            if isinstance(item, dict) and item.get("call") == "note"
        )
    except Exception:
        _notes = 0
    _proposed = "Proposed: %d fix now, %d lean, %d separate task" % (
        _fix_now, _lean, _separate,
    )
    # #285: a finding that asks for the opposite of an earlier one.
    _choices = sum(
        1 for item in _code_blocks if item.get("call") == "your choice")
    if _choices:
        _proposed += ", %d your choice" % _choices
    if _notes:
        _proposed += ", %d notes" % _notes
    lines.append(_proposed)
    _breakdown = findings_breakdown(payload)
    if _breakdown:
        lines.append(_breakdown)
    _next = next_step_line(payload)
    if _next:
        lines.append(_next)
    _stated = statement_lines(payload)
    if payload.get("decided"):
        lines.append("Statements: %d given with --decided; findings they "
                     "settled: %d" % (len(payload["decided"]), len(_stated)))
    lines.append("Reason: %s" % payload["decision"]["reason"])
    if payload.get("status") == "incomplete":
        try:
            nfail = len(payload.get("hunt_failures") or [])
        except TypeError:
            nfail = 0
        try:
            ntotal = len(payload.get("chunks") or [])
        except TypeError:
            ntotal = 0
        if str(payload.get("hunt_mode") or "sweep") == "questions":
            try:
                pfail = len(payload.get("probe_failures") or [])
            except TypeError:
                pfail = 0
            try:
                pskip = len(payload.get("probe_skipped") or [])
            except TypeError:
                pskip = 0
            try:
                k = len([q for q in (payload.get("questions") or [])
                         if isinstance(q, dict) and q.get("kept")])
            except TypeError:
                k = 0
            lines.append(
                "Status: incomplete (%d of %d ask calls failed; "
                "%d of %d probes failed, %d skipped)" % (
                    nfail, ntotal, pfail, k, pskip))
        else:
            lines.append("Status: incomplete (%d of %d hunt calls failed)" % (
                nfail, ntotal))
    if payload.get("budget_hit"):
        lines.append("Budget hit: %s" % payload["budget_hit"])
    try:
        _verify_findings = list(payload.get("findings") or [])
        if str(payload.get("report_mode") or "hound") == "scout":
            _verify_findings += list(payload.get("mode_hidden") or [])
    except Exception:
        _verify_findings = []
    try:
        _verify_skipped = [
            item for item in _verify_findings
            if isinstance(item, dict)
            and str(item.get("unsure_why") or "").startswith(
                "verify skipped")]
    except Exception:
        _verify_skipped = []
    if _verify_skipped:
        try:
            _verify_total = len(_verify_findings)
        except Exception:
            _verify_total = 0
        try:
            _verify_raw = str(
                _verify_skipped[0].get("unsure_why") or "")
        except Exception:
            _verify_raw = ""
        try:
            if _verify_raw.startswith("verify skipped:"):
                _verify_why = _verify_raw[len("verify skipped:"):].strip()
            elif _verify_raw.startswith("verify skipped"):
                _verify_why = _verify_raw[len("verify skipped"):].strip()
            else:
                _verify_why = _verify_raw
        except Exception:
            _verify_why = ""
        lines.append("Verify skipped: %d of %d findings were not checked "
                     "(%s)" % (len(_verify_skipped), _verify_total,
                               _verify_why))
    try:
        _verify_failed = [
            item for item in _verify_findings
            if isinstance(item, dict)
            and str(item.get("unsure_why") or "").startswith(
                "verify failed")]
    except Exception:
        _verify_failed = []
    if _verify_failed:
        _verify_causes = []
        for _item in _verify_failed:
            _cause = str(_item.get("unsure_why") or "")[
                len("verify failed:"):].strip()
            if _cause not in _verify_causes:
                _verify_causes.append(_cause)
        lines.append("Verify failed: %d of %d findings were not verified "
                     "(%s)" % (
                         len(_verify_failed), len(_verify_findings),
                         "; ".join(_verify_causes)))
    try:
        _overrun = payload.get("budget_overrun_minutes")
    except Exception:
        _overrun = None
    try:
        _overrun_is_number = (
            isinstance(_overrun, (int, float))
            and not isinstance(_overrun, bool)
            and float(_overrun) >= 0.1)
    except Exception:
        _overrun_is_number = False
    if _overrun_is_number:
        try:
            lines.append(
                "Over budget by %.1f min: calls already running when "
                "the time budget ended were allowed to finish (up to "
                "the grace set by overrun_grace_minutes)"
                % float(_overrun))
        except Exception:
            pass
    try:
        call_budget = payload.get("call_budget")
    except Exception:
        call_budget = None
    if call_budget is not None:
        try:
            nfiles = len(payload.get("files") or [])
        except TypeError:
            nfiles = 0
        lines.append("Call budget: %s (%s base, %s/file x %d files, ceiling %s)" % (
            call_budget,
            payload.get("call_budget_base", call_budget),
            payload.get("calls_per_file", "?"),
            nfiles,
            payload.get("max_calls_ceiling", "?"),
        ))
    try:
        minute_budget = payload.get("minute_budget")
    except Exception:
        minute_budget = None
    if minute_budget is not None:
        try:
            _minutes_per_question = payload.get("minutes_per_question")
        except Exception:
            _minutes_per_question = None
        if _minutes_per_question is not None:
            lines.append(
                "Time budget: %s min (%s base, %s/file, %s/question, "
                "ceiling %s)" % (
                    minute_budget,
                    payload.get("minute_budget_base", minute_budget),
                    payload.get("minutes_per_file", "?"),
                    _minutes_per_question,
                    payload.get("max_minutes_ceiling", "?"),
                ))
        else:
            lines.append(
                "Time budget: %s min (%s base, %s/file, ceiling %s)" % (
                    minute_budget,
                    payload.get("minute_budget_base", minute_budget),
                    payload.get("minutes_per_file", "?"),
                    payload.get("max_minutes_ceiling", "?"),
                ))
    try:
        _history_dropped = int(payload.get("history_dropped") or 0)
    except (TypeError, ValueError):
        _history_dropped = 0
    if _history_dropped > 0:
        lines.append("History docs: %d finding(s) dropped (history_globs)" % (
            _history_dropped,
        ))
    try:
        _report_mode = str(payload.get("report_mode") or "hound")
    except Exception:
        _report_mode = "hound"
    if _report_mode not in ("hound", "scout"):
        _report_mode = "hound"
    try:
        _mode_hidden = list(payload.get("mode_hidden") or [])
    except TypeError:
        _mode_hidden = []
    if _report_mode == "scout":
        _hidden_test_doc = 0
        _hidden_minor = 0
        _hidden_unsure = 0
        for _hidden_item in _mode_hidden:
            try:
                _hidden_kind = _hidden_item.get("kind") \
                    if isinstance(_hidden_item, dict) else None
            except Exception:
                _hidden_kind = None
            try:
                _hidden_verdict = _hidden_item.get("verdict") \
                    if isinstance(_hidden_item, dict) else None
            except Exception:
                _hidden_verdict = None
            try:
                _hidden_unsure_flag = bool(_hidden_item.get("unsure")) \
                    if isinstance(_hidden_item, dict) else False
            except Exception:
                _hidden_unsure_flag = False
            if _hidden_kind in ("test", "doc"):
                _hidden_test_doc += 1
            elif _hidden_verdict == "UNSURE" or _hidden_unsure_flag:
                _hidden_unsure += 1
            else:
                _hidden_minor += 1
        lines.append("Mode: scout (%d hidden: %d test/doc, "
                     "%d minor without stakes, %d unsure)" % (
                         len(_mode_hidden), _hidden_test_doc,
                         _hidden_minor, _hidden_unsure,
                     ))
    else:
        lines.append("Mode: hound")
    lines.append("")
    if str(payload.get("hunt_mode") or "sweep") == "questions":
        lines.append("## Questions checked")
        lines.append("")
        try:
            _questions = list(payload.get("questions") or [])
        except TypeError:
            _questions = []
        _kept = [q for q in _questions if isinstance(q, dict) and q.get("kept")]
        try:
            _kept.sort(key=lambda q: (int(q.get("rank") or 0)
                                      if str(q.get("rank") or "").lstrip("-").isdigit()
                                      else 0))
        except Exception:
            pass
        for _q in _kept:
            try:
                _rank = int(_q.get("rank") or 0)
            except (TypeError, ValueError):
                _rank = 0
            _outcome = _question_outcome(_q, _rank, payload)
            lines.append("%d. %s:%s [risk %s] %s -> %s" % (
                _rank, _q.get("file", ""), _q.get("line", ""),
                _q.get("risk", ""), _q.get("q", ""), _outcome))
        _dropped = [q for q in _questions if isinstance(q, dict)
                    and not q.get("kept")]
        try:
            _cap = sum(1 for q in _dropped
                       if str(q.get("dropped_reason") or "") == "cap")
        except Exception:
            _cap = 0
        try:
            _near = sum(1 for q in _dropped
                        if str(q.get("dropped_reason") or "") == "near-duplicate")
        except Exception:
            _near = 0
        try:
            _triage = sum(1 for q in _dropped
                          if str(q.get("dropped_reason") or "") == "triage")
        except Exception:
            _triage = 0
        lines.append(
            "Dropped: %d question%s (cap %d, near-duplicate %d, triage %d)" % (
                len(_dropped), "" if len(_dropped) == 1 else "s",
                _cap, _near, _triage))
        try:
            _siblings = [q for q in _questions if isinstance(q, dict)
                         and q.get("source") == "sibling"]
        except Exception:
            _siblings = []
        try:
            _siblings_kept = sum(1 for q in _siblings if q.get("kept"))
        except Exception:
            _siblings_kept = 0
        lines.append("Sibling claims: %d (kept %d)" % (
            len(_siblings), _siblings_kept))
        lines.append("")
    _grouping = payload.get("grouping") or {}
    if _grouping.get("ran"):
        try:
            _group_n = int(_grouping.get("findings", 0))
        except (TypeError, ValueError):
            _group_n = 0
        try:
            _group_g = int(_grouping.get("groups", 0))
        except (TypeError, ValueError):
            _group_g = 0
        lines.append("Grouped: %d findings into %d" % (_group_n, _group_g))
    _group_why = _one_line(_grouping.get("reason"))
    if _group_why not in QUIET_GROUPING:
        # Both is said of a resumed review: one part grouped, one did not.
        lines += ["Finding groups skipped%s: %s" % (
            " for a part of the review" if _grouping.get("ran") else "",
            _group_why), ""]
    lines += variants_lines(payload.get("variants"))
    lines.append("## Walk-through")
    lines.append("")
    lines.append("| file | + | - | chunk |")
    lines.append("|---|---|---|---|")
    for item in payload["files"]:
        lines.append("| %s | %d | %d | %s |" % (
            item["path"], item["added"], item["deleted"],
            _chunk_of(item["path"], chunks),
        ))
    if not payload["files"]:
        lines.append("| (empty range: no files changed) | | | |")
    for number, entry in enumerate(payload.get("chunks") or [], 1):
        related = (entry or {}).get("related") or {}
        try:
            items = int(related.get("items", 0) or 0)
        except (TypeError, ValueError):
            items = 0
        if not items:
            continue
        try:
            chars = int(related.get("chars", 0) or 0)
        except (TypeError, ValueError):
            chars = 0
        by_rule = related.get("by_rule") or {}
        parts = []
        for rule in ("R1", "R2", "R3", "R4", "R5"):
            if rule in by_rule:
                try:
                    parts.append("%s %d" % (rule, int(by_rule[rule])))
                except (TypeError, ValueError):
                    continue
        rules_text = "/".join(parts)
        if rules_text:
            lines.append("chunk %d related: %d items, %s chars, rules %s" % (
                number, items, "%s" % format(chars, ",d"), rules_text))
        else:
            lines.append("chunk %d related: %d items, %s chars" % (
                number, items, "%s" % format(chars, ",d")))
    lines.append("")
    lines.append("## Documents")
    lines.append("")
    doc_map = payload.get("doc_verdicts") or {}
    if doc_map:
        for doc_path in sorted(doc_map):
            entry = doc_map.get(doc_path) or {}
            lines.append("- %s: %s (score %s; %s; %s)" % (
                doc_path,
                entry.get("kind", "prose"),
                entry.get("score", 0),
                ", ".join(entry.get("signals") or []) or "no signals",
                entry.get("why", ""),
            ))
    else:
        lines.append("(none)")
    lines.append("")

    _lesson_texts = payload.get("lesson_texts") or {}
    if not isinstance(_lesson_texts, dict):
        _lesson_texts = {}
    _facts = payload.get("lesson_facts")
    _facts = {
        _id: "fact of %s" % (_day or "an unknown day")
        for _id, _day in (_facts.items() if isinstance(_facts, dict) else ())
        if _id in _lesson_texts}

    def _render_block(severity_label, finding):
        _start = len(lines)
        is_code = _is_code_finding(finding)
        # The heading carries the same notes as the verdict line (#164);
        # a code finding's section already says it is pre-existing.
        title_suffix = "" if is_code else _label_notes(finding)
        if _report_mode == "hound" and (
                finding.get("verdict") == "UNSURE"
                or finding.get("unsure")):
            title_suffix += " (unsure)"
        _sites_suffix = ""
        try:
            _also_entries = finding.get("also") or []
        except Exception:
            _also_entries = []
        try:
            if _also_entries:
                _n = 1 if _is_code_finding(finding) else 0
                for _entry in _also_entries:
                    if not isinstance(_entry, dict):
                        continue
                    try:
                        _k = _entry.get("kind")
                    except Exception:
                        _k = None
                    if _k is None or _k == "code":
                        _n += 1
                if _n > 1:
                    _sites_suffix = " (%d sites)" % _n
        except Exception:
            _sites_suffix = ""
        lines.append("### %s: %s%s%s%s" % (
            severity_label, finding.get("title", ""),
            _capped_note(finding) if is_code else "",
            title_suffix,
            _sites_suffix,
        ))
        lines.append("")
        if finding.get("file"):
            lines.append("%s:%s-%s%s" % (
                finding.get("file", ""),
                finding.get("line_start", ""),
                finding.get("line_end", ""),
                line_mark(finding),
            ))
        else:
            # #164: say so rather than print ":-" or nothing.
            lines.append("(no file location)")
        lines.append("")
        lines.append(str(finding.get("body", "")))
        lines.append("")
        lines.append("Trigger: %s" % finding.get("trigger", ""))
        lines.append("")
        _evidence = finding.get("evidence")
        _evidence = ([str(item) for item in _evidence if item]
                     if isinstance(_evidence, list)
                     else ([str(_evidence)] if _evidence else []))
        lines.append("Evidence: %s" % (", ".join(_evidence) or "(none)"))
        _bad_cites = bad_cites_line(finding)
        if _bad_cites:
            lines.append(_bad_cites)
        _moved = relocated_cites_line(finding)
        if _moved:
            lines.append(_moved)
        _same_at = same_at_line(finding)
        if _same_at:
            lines.append(_same_at)
        _other_age = other_age_line(finding)
        if _other_age:
            lines.append(_other_age)
        _unread = source_unread_line(finding)
        if _unread:
            lines.append(_unread)
        try:
            _tracked_row = finding.get("tracked_row")
        except Exception:
            _tracked_row = None
        if _tracked_row:
            lines.append("Tracked: backlog %s" % _tracked_row)
        try:
            _reverses = finding.get("reverses") or []
        except Exception:
            _reverses = []
        if isinstance(_reverses, list) and _reverses:
            for _entry in _reverses:
                if not isinstance(_entry, dict):
                    continue
                _line = (
                    "Reverses: the earlier pass's finding %s \"%s\" "
                    "(review %s); the asks conflict." % (
                        _entry.get("fp", ""),
                        _entry.get("title", ""),
                        _entry.get("review", ""),
                    ))
                if _tracked_row:
                    _line += " Root: backlog %s." % _tracked_row
                else:
                    _line += (" Look for the shared root (a backlog row, "
                              "or a rule two places disagree on).")
                if finding.get("call") == "your choice":
                    _line += (" The choice is yours: keep one and decline "
                              "the other, so that it does not come back.")
                lines.append(_line)
        _repeats = finding.get("repeats") if isinstance(finding, dict) else None
        if isinstance(_repeats, list):
            for _entry in _repeats:
                if not isinstance(_entry, dict):
                    continue
                lines.append(
                    "Repeats: the earlier pass's finding %s \"%s\" "
                    "(review %s, %s); the same ask came back." % (
                        _entry.get("fp", ""),
                        _one_line(_entry.get("title", "")),
                        _entry.get("review", ""),
                        _entry.get("status", ""),
                    ))
        verdict = finding.get("verdict", "")
        if finding.get("unsure"):
            lines.append("Verdict: UNSURE (needs a human look)")
            if finding.get("unsure_why"):
                lines.append("Why unsure: %s" % finding["unsure_why"])
        elif verdict:
            lines.append("Verdict: %s" % verdict)
        call_line = _call_line(finding)
        if call_line:
            lines.append(call_line)
        if finding.get("why_call"):
            lines.append("Why: %s" % finding["why_call"])
        for entry in (finding.get("also") or []):
            if not isinstance(entry, dict):
                continue
            also_line = "Also: %s %s:%s %s" % (
                entry.get("severity", ""),
                entry.get("file", ""),
                entry.get("line_start", ""),
                entry.get("title", ""),
            )
            if entry.get("origin") == "pre-existing":
                also_line += " (pre-existing)"
            try:
                _entry_trigger = entry.get("trigger") or ""
            except Exception:
                _entry_trigger = ""
            if _entry_trigger:
                try:
                    also_line += " - trigger: %s" % str(_entry_trigger)
                except Exception:
                    pass
            lines.append(also_line)
        _cited = lesson_ids_in("\n".join(lines[_start:]))
        for _id in sorted(_cited.intersection(_facts), key=_lesson_sort_key):
            lines.append("Cites: %s, a %s: %s" % (
                _id, _facts[_id], _one_line(_lesson_texts[_id])))
        lines.append("")

    by_severity = {name: [] for name in SEVERITY_ORDER}
    pre_existing = []
    for finding in payload["findings"]:
        if "group" in finding and not finding.get("group_head"):
            continue
        _shown_sev = _shown_severity(finding)
        # A Critical or Major test or doc finding (a doc claim the code
        # contradicts, say) counts in the severity headings like code;
        # only Minor ones are listed under Tests and docs (#42).
        if "kind" in finding and finding["kind"] in ("test", "doc"):
            if _shown_sev not in ("Critical", "Major"):
                continue
        elif "kind" in finding and finding["kind"] != "code":
            continue
        # A serious test or doc finding that was there before the change
        # belongs with the other pre-existing ones: the severity headings
        # count only what the change introduced.
        if _head_is_preexisting(finding) and (
                _is_code_finding(finding)
                or finding.get("kind") in ("test", "doc")):
            pre_existing.append(finding)
            continue
        by_severity.setdefault(_shown_sev, []).append(finding)
    # Unknown severities (should not happen after clamping) trail last.
    ordered = [(name, by_severity.get(name, [])) for name in SEVERITY_ORDER]
    extra = [key for key in by_severity if key not in SEVERITY_ORDER]
    for key in extra:
        ordered.append((key, by_severity[key]))

    # The order findings appear in the body; the verdict list follows it.
    _body_order = []
    for severity, group in ordered:
        _body_order.extend(group)
        lines.append("## %s" % severity)
        lines.append("")
        if not group:
            lines.append("(none)")
            lines.append("")
            continue
        for finding in group:
            _render_block(severity, finding)

    lines.append("## Pre-existing (not from this change)")
    lines.append("")
    _td_heads = []
    for finding in payload["findings"]:
        if "group" in finding and not finding.get("group_head"):
            continue
        if finding.get("kind") not in ("test", "doc"):
            continue
        _td_shown = _shown_severity(finding)
        if _td_shown in ("Critical", "Major"):
            continue
        _td_heads.append(finding)
    # Minor test and doc findings stay under Tests and docs; this section
    # says how many of them were there before, so it reads complete (#61).
    _td_pre = sum(1 for item in _td_heads if _head_is_preexisting(item))
    _td_pre_note = (
        "%d more under Tests and docs, marked (pre-existing)." % _td_pre
        if _td_pre else None)
    try:
        _rank = {name: index for index, name in enumerate(SEVERITY_ORDER)}
    except Exception:
        _rank = {}
    try:
        # Critical first, as in the main sections; an unknown severity
        # trails last (#230: reverse=True put Minor first).
        pre_existing.sort(
            key=lambda item: _rank.get(_shown_severity(item),
                                       len(SEVERITY_ORDER)))
    except Exception:
        pass
    _body_order.extend(pre_existing)
    if not pre_existing:
        lines.append(("None among the findings above; " + _td_pre_note[0].lower()
                      + _td_pre_note[1:]) if _td_pre_note else "(none)")
        lines.append("")
    elif payload.get("pre_existing") == "on":
        try:
            _new_pre = [item for item in pre_existing
                        if not (isinstance(item, dict)
                                and item.get("repeat_of"))]
        except Exception:
            _new_pre = list(pre_existing)
        try:
            _repeat_pre = [item for item in pre_existing
                           if isinstance(item, dict)
                           and item.get("repeat_of")]
        except Exception:
            _repeat_pre = []
        for finding in _new_pre:
            lines.append("- %s: %s (%s)" % (
                _shown_severity(finding), finding.get("title", ""),
                _where(finding),
            ))
            _other_age = other_age_line(finding)
            # One printed in full below says it there.
            if _other_age and _shown_severity(finding) not in (
                    "Critical", "Major"):
                lines.append("  - " + _other_age)
            if new_code_note(finding):
                lines.append("  - Note: %s." % new_code_note(finding))
            # #206: the other members of its group were nowhere in the
            # report; list them under their head.
            for member in _group_members(payload, finding):
                lines.append("  - Also: %s: %s (%s)" % (
                    _shown_severity(member), member.get("title", ""),
                    _where(member)))
        if _repeat_pre:
            try:
                _crit = sum(1 for item in _repeat_pre
                            if _shown_severity(item) == "Critical")
            except Exception:
                _crit = 0
            try:
                _maj = sum(1 for item in _repeat_pre
                           if _shown_severity(item) == "Major")
            except Exception:
                _maj = 0
            try:
                _minor = sum(1 for item in _repeat_pre
                             if _shown_severity(item) == "Minor")
            except Exception:
                _minor = 0
            try:
                _ids = sorted(
                    {str(item.get("repeat_of", "")) for item in _repeat_pre
                     if isinstance(item, dict) and item.get("repeat_of")},
                    reverse=True,
                )
            except Exception:
                _ids = []
            lines.append("Already logged (%d): %d Critical, %d Major, %d Minor, first seen in %s" % (
                len(_repeat_pre), _crit, _maj, _minor, ", ".join(_ids),
            ))
        if _td_pre_note:
            lines.append(_td_pre_note)
        lines.append("Full text: .radarhound/pre-existing.md")
        lines.append("")
        # A serious one is a task of its own: its reason and its trigger
        # stand in the report, not only in a file on one machine.
        for finding in _new_pre:
            if _shown_severity(finding) in ("Critical", "Major"):
                _render_block(_shown_severity(finding), finding)
    else:
        for finding in pre_existing:
            _render_block(_shown_severity(finding), finding)
        if _td_pre_note:
            lines.append(_td_pre_note)
            lines.append("")

    lines.append("## Tests and docs")
    lines.append("")
    if not _td_heads:
        lines.append("(none)")
    else:
        _td_tests = [item for item in _td_heads
                     if item.get("kind") == "test"]
        _td_docs = [item for item in _td_heads
                    if item.get("kind") == "doc"]
        _body_order.extend(_td_tests + _td_docs)
        for finding in _td_tests:
            _td_sev = _shown_severity(finding)
            try:
                _td_count = len(finding.get("also") or [])
            except TypeError:
                _td_count = 0
            _td_line = "- %s %s %s" % (
                _td_sev,
                _where_marked(finding),
                finding.get("title", ""),
            )
            if _td_count:
                _td_line += " (+%d similar)" % _td_count
            if _head_is_preexisting(finding):
                _td_line += " (pre-existing)"
            lines.append(_td_line)
            _other_age = other_age_line(finding)
            if _other_age:
                lines.append("  - " + _other_age)
        if _td_docs:
            lines.append(
                "- doc: %d Minor doc mismatch(es)" % len(_td_docs))
            for finding in _td_docs:
                _doc_sev = _shown_severity(finding)
                try:
                    _doc_count = len(finding.get("also") or [])
                except TypeError:
                    _doc_count = 0
                _doc_line = "  - %s %s %s" % (
                    _doc_sev,
                    _where_marked(finding),
                    finding.get("title", ""),
                )
                if _doc_count:
                    _doc_line += " (+%d similar)" % _doc_count
                if _head_is_preexisting(finding):
                    _doc_line += " (pre-existing)"
                lines.append(_doc_line)
                _other_age = other_age_line(finding)
                if _other_age:
                    lines.append("    - " + _other_age)
    lines.append("")
    lines.append("## Still open")
    lines.append("")
    _still = list(payload.get("still_open") or [])
    _carried = list(payload.get("carried") or [])
    _gone = list(payload.get("carried_gone") or [])
    _recheck = recheck_line(payload)
    if _recheck:
        lines.extend([_recheck, ""])
    if _still or _carried or _gone:
        for finding in _still:
            lines.append("- %s (%s)" % (
                finding.get("title", ""),
                _where(finding),
            ))
        for finding in _carried:
            lines.append("- %s (%s) (%s)" % (
                finding.get("title", ""),
                _where(finding),
                carried_note(finding),
            ))
        for finding in _gone:
            lines.append("- No longer in the code: %s (%s): %s" % (
                finding.get("title", ""),
                _where(finding),
                _one_line(finding.get("reason")) or "no reason given",
            ))
    else:
        lines.append("(none)")
    lines.append("")
    _missing_refs = [entry for entry in (payload.get("doc_missing_refs") or [])
                     if isinstance(entry, dict)]
    if _missing_refs:
        # #148: model-free; shown only when a changed doc cites a path
        # that is not in the head commit.
        lines.append("## Paths cited in changed docs that do not exist")
        lines.append("")
        for entry in _missing_refs:
            lines.append("- %s:%s cites `%s`%s" % (
                _one_line(entry.get("doc", "")),
                _one_line(entry.get("line", "")),
                _one_line(entry.get("ref", "")).replace("`", "'"),
                " (as an example)" if entry.get("example") else ""))
        try:
            _missing_more = (int(payload.get("doc_missing_refs_total") or 0)
                             - len(_missing_refs))
        except (TypeError, ValueError):
            _missing_more = 0
        if _missing_more > 0:
            # #151 review: say the list stops, and how much is left out.
            lines.append("- ... and %d more not shown" % _missing_more)
        lines.append("")
    lines.append("## Tracked in the backlog")
    lines.append("")
    _tracked = list(payload.get("tracked") or [])
    if _tracked:
        for finding in _tracked:
            _line = "- %s (%s) -> backlog %s" % (
                finding.get("title", ""),
                _where(finding),
                finding.get("tracked_row", ""),
            )
            try:
                _tracked_reverses = finding.get("reverses") or []
            except Exception:
                _tracked_reverses = []
            if isinstance(_tracked_reverses, list) and _tracked_reverses:
                _first = _tracked_reverses[0] if isinstance(
                    _tracked_reverses[0], dict) else {}
                _line += "; reverses %s, root backlog %s" % (
                    _first.get("fp", ""),
                    finding.get("tracked_row", ""),
                )
            _tracked_repeats = finding.get("repeats")
            if isinstance(_tracked_repeats, list):
                _fps = [str(entry.get("fp", "")) for entry in _tracked_repeats
                        if isinstance(entry, dict)]
                if _fps:
                    _line += "; repeats %s" % ", ".join(_fps)
            lines.append(_line)
    else:
        lines.append("(none)")
    lines.append("")
    lines.append("## Reverses an earlier pass")
    lines.append("")
    try:
        _reversing = [
            item for item in (payload.get("findings") or [])
            if isinstance(item, dict) and item.get("reverses")
            and not item.get("tracked_row")
        ]
    except Exception:
        _reversing = []
    if _reversing:
        for finding in _reversing:
            try:
                _entries = finding.get("reverses") or []
            except Exception:
                _entries = []
            if isinstance(_entries, list) and _entries:
                for _entry in _entries:
                    if not isinstance(_entry, dict):
                        continue
                    lines.append("- %s (%s) reverses %s" % (
                        finding.get("title", ""),
                        _where(finding),
                        _entry.get("fp", ""),
                    ))
            else:
                lines.append("- %s (%s) reverses %s" % (
                    finding.get("title", ""),
                    _where(finding),
                    "",
                ))
    else:
        lines.append("(none)")
    lines.append("")
    lines.append("## Suppressed (declined before)")
    lines.append("")
    if payload["suppressed"]:
        for finding in payload["suppressed"]:
            _line = "- %s (%s)" % (
                finding.get("title", ""),
                _where(finding),
            )
            _earlier = finding.get("repeat_of_declined")
            if isinstance(_earlier, dict):
                _line += "; repeats %s \"%s\" (review %s)" % (
                    _earlier.get("fp", ""),
                    _one_line(_earlier.get("title", "")),
                    _earlier.get("review", ""))
            if finding.get("declined_reason"):
                _line += "; declined: %s" % _one_line(
                    finding.get("declined_reason"))
            lines.append(_line)
    else:
        lines.append("(none)")
    lines.append("")
    if _stated:
        lines += ["## Settled by a statement you gave", "",
                  "Left out because of the statement, not because of the "
                  "code: check that it is right.", ""] + _stated + [""]
    _gone = [pair for pair in _refuted_pairs(payload)
             if pair[0].get("deleted_file")]
    if _gone:
        lines += ["## Dropped with a deleted file", ""] + [
            "- %s (%s): %s" % (finding.get("title", ""), _where(finding),
                               entry.get("reason", ""))
            for entry, finding in _gone] + [""]
    lines.append("## Refuted by the verifier")
    lines.append("")
    _refuted = [pair for pair in _refuted_pairs(payload)
                if not (pair[0].get("decided") or pair[0].get("deleted_file"))]
    if _refuted:
        for entry, finding in _refuted:
            reason = entry.get("reason", "")
            lines.append("- %s (%s): %s" % (
                finding.get("title", ""),
                _where(finding),
                reason,
            ))
    else:
        lines.append("(none)")
    lines.append("")
    lines.append("## Record your verdicts")
    lines.append("")
    try:
        _shown_for_verdicts = list(payload.get("findings") or [])
    except TypeError:
        _shown_for_verdicts = []
    _shown_for_verdicts = [
        item for item in _shown_for_verdicts if isinstance(item, dict)]
    if _shown_for_verdicts:
        # One line per group: the verdict on the head covers its members.
        _group_sizes = {}
        _headed = set()
        for finding in _shown_for_verdicts:
            if "group" in finding and not finding.get("verdict_alone"):
                _group_sizes[finding["group"]] = (
                    _group_sizes.get(finding["group"], 0) + 1)
                if finding.get("group_head"):
                    _headed.add(finding["group"])
        # Same order as the body, each line led by its severity, so a
        # verdict cannot land on the wrong finding by position (#62).
        _position = {id(item): index for index, item in enumerate(_body_order)}
        _head_position = {}
        for finding in _shown_for_verdicts:
            if finding.get("group_head") and id(finding) in _position:
                _head_position[finding.get("group")] = _position[id(finding)]

        def _verdict_rank(item):
            index = _position.get(id(item))
            if index is None:
                index = _head_position.get(item.get("group"), len(_position))
            return index

        _shown_for_verdicts = sorted(_shown_for_verdicts, key=_verdict_rank)
        _members = {}
        for finding in _shown_for_verdicts:
            if ("group" in finding and finding.get("group") in _headed
                    and not finding.get("group_head")):
                _members.setdefault(finding.get("group"), []).append(finding)
        for finding in _shown_for_verdicts:
            _grouped = ("group" in finding
                        and finding.get("group") in _headed)
            if _grouped and not finding.get("group_head"):
                continue
            _similar = (_group_sizes.get(finding.get("group"), 1) - 1
                        if _grouped else 0)
            lines.append(
                "rh feedback %s accept|decline|fixed "
                "--reason \"...\"   # %s: %s%s" % (
                    _one_line(finding.get("fp", "")),
                    _verdict_label(finding),
                    _one_line(finding.get("title", "")),
                    (" (covers %d similar)" % _similar) if _similar > 0
                    else "",
                ))
            for member in (_members.get(finding.get("group")) or []
                           if _grouped else []):
                # A member can still get its own verdict, which overrides
                # the group's for that one.
                lines.append("#   covers %s  %s: %s (%s)" % (
                    _one_line(member.get("fp", "")), _verdict_label(member),
                    _one_line(member.get("title", "")),
                    _one_line(_where(member))))
        if any(_members.values()):
            # #135: a group can join findings the reader sees as two
            # defects; say how to judge one of them apart.
            lines.append("# A covered finding that is a different defect: "
                         "rh feedback <fp> accept|decline|fixed --own")
    else:
        lines.append("(none)")
    lines.append("")
    if _lesson_texts:
        _cited = lesson_ids_in("\n".join(lines))
        _shown_ids = sorted((i for i in _lesson_texts if i in _cited),
                            key=_lesson_sort_key)
        if _shown_ids:
            lines.append("## Lessons cited")
            lines.append("")
            lines.append("Ids like L29 in this report are lessons learned "
                         "from this project's past reviews "
                         "(`rh lessons show <id>`).")
            if any(_lesson_id in _facts for _lesson_id in _shown_ids):
                lines.append("A fact that no longer holds: `rh lessons "
                             "replace <id> --text \"...\"` or `rh lessons "
                             "retire <id> --reason \"...\"`.")
            lines.append("")
            for _lesson_id in _shown_ids:
                lines.append("- %s%s: %s" % (
                    _lesson_id,
                    " (%s)" % _facts[_lesson_id]
                    if _lesson_id in _facts else "",
                    _one_line(_lesson_texts[_lesson_id])))
            lines.append("")
    _tbp = list(payload.get("time_by_pass") or [])
    if _tbp:
        lines.append("## Time by pass")
        lines.append("")
        lines.append("| Pass | Calls | Engine minutes |")
        lines.append("|---|---|---|")
        for _row in _tbp:
            try:
                _mins = float(_row.get("minutes", 0.0))
            except (TypeError, ValueError):
                _mins = 0.0
            try:
                _ncalls = int(_row.get("calls", 0))
            except (TypeError, ValueError):
                _ncalls = 0
            lines.append("| %s | %d | %.1f |" % (_row.get("pass", "?"), _ncalls, _mins))
        try:
            _wall = float(payload.get("minutes", 0.0))
        except (TypeError, ValueError):
            _wall = 0.0
        lines.append("Wall minutes: %.1f. Engine minutes add up to more than wall time when calls run in parallel." % _wall)
        lines.append("")
    return "\n".join(lines)


def write_review(reviews_dir, review_id, payload, chunks, scope):
    """Write ``<id>.json`` + ``<id>.md``; return ``(json_path, md_path)``."""
    reviews = Path(reviews_dir)
    reviews.mkdir(parents=True, exist_ok=True)
    json_path = reviews / (review_id + ".json")
    json_path.write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_path = reviews / (review_id + ".md")
    md_path.write_text(
        render_markdown(payload, chunks, scope), encoding="utf-8")
    return str(json_path), str(md_path)
