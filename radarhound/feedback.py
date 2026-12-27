"""Feedback: ``rh feedback`` records human verdicts on findings (B2).

``memory/feedback.jsonl``, append-only: ``{ts, kind, fp (or null),
file, title, body, severity, reason, source, lessons, distilled}``.
Kinds: ``accepted`` | ``declined`` | ``miss`` | ``bot_accepted`` |
``bot_declined``. ``fixed`` on the CLI is stored as kind ``accepted``
(the finding's status becomes ``fixed``; ``accept`` sets ``accepted``).

After each command: when the count of items with ``distilled: false``
reaches ``distill_every``, distillation runs.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil

FEEDBACK_FILE = "memory/feedback.jsonl"

KINDS = ("accepted", "declined", "miss", "bot_accepted", "bot_declined")
VERBS = ("accept", "decline", "fixed")


def _memory_base(root, memory_dir=None):
    """Return the memory directory for ``root`` (global ``--memory-dir``)."""
    if memory_dir is None:
        return Path(root) / ".radarhound" / "memory"
    candidate = Path(memory_dir)
    if candidate.is_absolute():
        return candidate
    return Path(root) / candidate


def store_lock(root, memory_dir=None, wait_s=None):
    """Hold this from the read to the write of feedback.jsonl and
    lessons.jsonl: two commands at once lost verdicts (#448)."""
    return fsutil.file_lock(
        _memory_base(root, memory_dir) / "store.lock", wait_s)


def feedback_path(root, memory_dir=None):
    """Return the ``feedback.jsonl`` path for a repo ``root``."""
    return _memory_base(root, memory_dir) / "feedback.jsonl"


def _now():
    return datetime.now(timezone.utc).isoformat()


def load_feedback(root_or_path, memory_dir=None):
    """Load feedback items (``[]`` when missing). Damaged lines skipped."""
    candidate = Path(root_or_path)
    if candidate.suffix == ".jsonl" and "feedback" in candidate.name:
        path = candidate
    else:
        path = _memory_base(root_or_path, memory_dir) / "feedback.jsonl"
    return fsutil.load_json_lines(path)


def decline_reasons(root_or_path, memory_dir=None):
    """``{fp: reason}`` of the latest decline of each finding that still
    stands (superseded items are left out)."""
    reasons = {}
    try:
        items = load_feedback(root_or_path, memory_dir)
    except (OSError, ValueError):
        return reasons
    for item in items:
        if item.get("superseded"):
            continue
        fp = item.get("fp")
        if not fp:
            continue
        if item.get("kind") == "declined":
            reasons[fp] = str(item.get("reason") or "")
        elif item.get("kind") == "accepted":
            reasons.pop(fp, None)
    return reasons


def annotate_declined(items, reasons):
    """Set ``declined_reason`` on each suppressed item: its own decline's
    reason, else that of the declined finding it repeats (#57)."""
    for item in items or []:
        if not isinstance(item, dict):
            continue
        earlier = item.get("repeat_of_declined")
        earlier_fp = earlier.get("fp") if isinstance(earlier, dict) else None
        why = reasons.get(item.get("fp")) or reasons.get(earlier_fp)
        if why:
            item["declined_reason"] = why


def save_feedback(root_or_path, items, memory_dir=None):
    """Rewrite ``feedback.jsonl`` atomically."""
    candidate = Path(root_or_path)
    if candidate.suffix == ".jsonl" and "feedback" in candidate.name:
        path = candidate
    else:
        path = _memory_base(root_or_path, memory_dir) / "feedback.jsonl"
    fsutil.write_json_lines(path, items)
    return path


def _item_key(item):
    """Who an item is, across a re-read: what it was written with."""
    return tuple(json.dumps(item.get(name), sort_keys=True)
                 for name in ("ts", "kind", "fp", "file", "title"))


def save_distilled(root, items, memory_dir=None):
    """Save the ``distilled`` flags of ``items`` over a fresh read (#74).

    Distillation runs for minutes; ``rh feedback`` may add or supersede
    items meanwhile. Writing the list read at the start would drop those,
    so the file is read again and only the flags this run set are applied
    to it."""
    done = {_item_key(item) for item in items
            if isinstance(item, dict) and item.get("distilled")}
    with store_lock(root, memory_dir):
        fresh = load_feedback(root, memory_dir)
        for item in fresh:
            if isinstance(item, dict) and _item_key(item) in done:
                item["distilled"] = True
        return save_feedback(root, fresh, memory_dir)


def append_feedback(root, item, memory_dir=None):
    """Append one feedback item; returns the item."""
    path = feedback_path(root, memory_dir)
    with store_lock(root, memory_dir):
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(item) + "\n")
    return item


def undistilled_count(root, memory_dir=None):
    """Return the number of feedback items with ``distilled: false``."""
    return sum(
        1 for item in load_feedback(root, memory_dir)
        if not item.get("distilled", False)
    )


def apply_verdict(root, fp, verb, reason="", source=None,
                   memory_dir=None, own=False):
    """:func:`_apply_verdict` with the three stores locked (#448)."""
    from . import findings as findings_mod

    store_path = Path(root) / ".radarhound" / "findings.jsonl"
    with store_lock(root, memory_dir), findings_mod.store_lock(store_path):
        return _apply_verdict(root, fp, verb, reason, source, memory_dir, own)


def _apply_verdict(root, fp, verb, reason, source, memory_dir, own):
    """Apply ``verb`` to finding ``fp``; returns the feedback item.

    Shared path for ``rh feedback`` and GitLab learning: updates the
    finding's status in ``findings.jsonl`` (with a history event),
    appends a feedback item (``source`` defaults to ``"fp:<fp>"``),
    and updates the lessons the finding listed
    (``accept``/``fixed`` -> ``accepted += 1``; ``decline`` ->
    ``declined += 1``). Unknown ``fp`` raises ``KeyError``.

    ``own`` gives ``fp`` a verdict of its own and covers no group member
    (#135): a member whose group put an unrelated defect under one head
    gets its own feedback item, and a head's verdict stays on the head.
    """
    from . import findings as findings_mod
    from . import lessons as lessons_mod

    if verb not in VERBS:
        raise ValueError("unknown feedback verb: %r" % (verb,))
    store_path = Path(root) / ".radarhound" / "findings.jsonl"
    store = findings_mod.load_store(store_path)
    if fp not in store:
        raise KeyError(fp)
    record = store[fp]
    if verb == "accept":
        status = "accepted"
        kind = "accepted"
    elif verb == "fixed":
        status = "fixed"
        kind = "accepted"
    else:
        status = "declined"
        kind = "declined"
    # #55: a member its group's verdict already gave this status gets no
    # second feedback item: that would count the problem twice. The latest
    # verdict event decides (a later review may have added other events).
    _verdict = _last_verdict_event(record)
    if (not own and _verdict.get("group_head")
            and _verdict.get("event") == status
            and record.get("status") == status):
        head_fp = _verdict.get("group_head")
        return {"fp": fp, "kind": kind, "status": status,
                "already": "group", "group_head": head_fp,
                "group_head_where": _where(store.get(head_fp))}
    # A second verdict on the same finding replaces the first. The same
    # kind (accept, then fixed) updates the status and the reason without
    # counting again; another kind supersedes the earlier items and takes
    # back their lesson counts.
    items = load_feedback(root, memory_dir)
    earlier = [entry for entry in items
               if isinstance(entry, dict) and entry.get("fp") == fp
               and entry.get("kind") in ("accepted", "declined")
               and not entry.get("superseded")]
    same_kind = bool(earlier) and earlier[-1].get("kind") == kind
    unchanged = same_kind and record.get("status") == status
    # A verdict of its own ends a decline it only had as a repeat of
    # another finding (#57): it no longer follows that one.
    record.pop("repeat_of_declined", None)
    if not unchanged:
        record["status"] = status
        history = record.get("history")
        if not isinstance(history, list):
            history = []
            record["history"] = history
        history.append({"review": "feedback", "event": status})
    # A group is one problem: the verdict on its head covers the other
    # members its latest report showed. They get the status only; the
    # feedback item and the lesson counts are recorded once, for the head.
    # A member that already has a verdict of its own keeps it; one whose
    # status came from an earlier verdict on this head follows the new one.
    covered = []
    released = []
    if own:
        # A head judged alone no longer covers its group: members whose
        # status came from its earlier verdict are open again, so none
        # keeps a verdict no feedback item backs (#145 review).
        for member_fp in findings_mod.current_group_members(record):
            member = store.get(member_fp)
            if member_fp == fp or not isinstance(member, dict):
                continue
            if member.get("status", "open") == "open":
                continue
            if _last_verdict_event(member).get("group_head") != fp:
                continue
            member["status"] = "open"
            if not isinstance(member.get("history"), list):
                member["history"] = []
            member["history"].append(
                {"review": "feedback", "event": "open", "group_head": fp,
                 "released": True})
            released.append(member_fp)
    members = [] if own else findings_mod.current_group_members(record)
    for member_fp in members:
        member = store.get(member_fp)
        if member_fp == fp or not isinstance(member, dict):
            continue
        if member.get("status", "open") != "open":
            if _last_verdict_event(member).get("group_head") != fp:
                continue
        member["status"] = status
        member.pop("repeat_of_declined", None)
        member_history = member.get("history")
        if not isinstance(member_history, list):
            member_history = []
            member["history"] = member_history
        member_history.append(
            {"review": "feedback", "event": status, "group_head": fp})
        covered.append(member_fp)
    covered_where = [(member_fp, _where(store.get(member_fp)))
                     for member_fp in covered]
    if unchanged:
        findings_mod.save_store(store_path, store)
        # Nothing new for this finding, but a head still covers members
        # that joined its group since (they were open).
        result = {"fp": fp, "kind": kind, "status": status, "already": "same"}
        if covered:
            result["group_members"] = covered
            result["group_members_where"] = covered_where
        if released:
            result["released"] = released
        return result
    if same_kind:
        entry = earlier[-1]
        entry["status"] = status
        if reason:
            entry["reason"] = reason
        save_feedback(root, items, memory_dir)
        findings_mod.save_store(store_path, store)
        result = dict(entry)
        result.update(already="updated", status=status)
        if covered:
            result["group_members"] = covered
            result["group_members_where"] = covered_where
        if released:
            result["released"] = released
        return result
    lesson_ids = sorted(set(record.get("lessons") or []))
    item = {
        "ts": _now(),
        "kind": kind,
        "fp": fp,
        "file": record.get("file"),
        "title": record.get("title"),
        "body": record.get("body"),
        "severity": record.get("severity"),
        "reason": reason or "",
        "source": source if source is not None else "fp:%s" % fp,
        "lessons": lesson_ids,
        "distilled": False,
    }
    if covered:
        item["group_members"] = covered
    # Lesson counts: take back every superseded item's, add the new one's.
    changes = {}
    for entry in earlier:
        field = "declined" if entry.get("kind") == "declined" else "accepted"
        for lesson_id in set(entry.get("lessons") or []):
            changes[(lesson_id, field)] = changes.get((lesson_id, field), 0) - 1
    field = "declined" if kind == "declined" else "accepted"
    for lesson_id in lesson_ids:
        changes[(lesson_id, field)] = changes.get((lesson_id, field), 0) + 1
    if earlier:
        item["replaces"] = earlier[-1].get("kind")
        if any(entry.get("distilled") for entry in earlier):
            item["replaced_distilled"] = True
        for entry in earlier:
            entry["superseded"] = True
            # A superseded item is never distilled again.
            entry["distilled"] = True

    def write():
        if earlier:
            # One write: the earlier items superseded and the new one added.
            save_feedback(root, items + [item], memory_dir)
        else:
            append_feedback(root, item, memory_dir)

    lessons_mod.count_with(root, changes, write, memory_dir)
    # The finding is marked last: a verdict that was not saved leaves it as
    # it was, and one that was saved is not counted again.
    findings_mod.save_store(store_path, store)
    if covered:
        item = dict(item, group_members_where=covered_where)
    if released:
        item = dict(item, released=released)
    return item


def _where(record):
    """``file:line title`` of a finding record, for verdict messages."""
    if not isinstance(record, dict):
        return ""
    where = "%s:%s" % (record.get("file") or "?", record.get("line_start") or "?")
    title = str(record.get("title") or "").strip()
    return "%s %s" % (where, title[:80]) if title else where


def _last_verdict_event(record):
    """The latest ``feedback`` history event of a finding record, or {}."""
    history = record.get("history") if isinstance(record, dict) else None
    if not isinstance(history, list):
        return {}
    for event in reversed(history):
        if isinstance(event, dict) and event.get("review") == "feedback":
            return event
    return {}


def record_feedback(root, fp, verb, reason="", memory_dir=None, own=False):
    """Apply ``rh feedback <fp> <verb>``; returns the feedback item.

    Updates the finding's status in ``findings.jsonl`` (with a history
    event), appends a feedback item, and updates the lessons the
    finding listed (``accept``/``fixed`` -> ``accepted += 1``;
    ``decline`` -> ``declined += 1``). Unknown ``fp`` exits 2 naming it.
    """
    from . import findings as findings_mod
    from . import lessons as lessons_mod

    if verb not in VERBS:
        print("radarhound: unknown feedback verb: %r" % (verb,),
              file=sys.stderr)
        raise SystemExit(2)
    try:
        item = apply_verdict(root, fp, verb, reason, memory_dir=memory_dir,
                             own=own)
    except KeyError:
        print("radarhound: unknown finding: %s" % fp, file=sys.stderr)
        raise SystemExit(2)
    summary = maybe_distill(root, memory_dir=memory_dir)
    if isinstance(summary, dict) and int(summary.get("failed", 0)) > 0:
        raise SystemExit(4)
    return item


def record_miss(root, file, title, body="", severity="Major",
                memory_dir=None):
    """Append a ``miss`` item (a defect a human found that RH did not)."""
    item = {
        "ts": _now(),
        "kind": "miss",
        "fp": None,
        "file": file,
        "title": title,
        "body": body or "",
        "severity": severity or "Major",
        "reason": "",
        "source": "manual",
        "lessons": [],
        "distilled": False,
    }
    append_feedback(root, item, memory_dir)
    summary = maybe_distill(root, memory_dir=memory_dir)
    if isinstance(summary, dict) and int(summary.get("failed", 0)) > 0:
        raise SystemExit(4)
    return item


def record_imported(root, item, memory_dir=None):
    """Append a pre-built feedback item (import/GitLab path)."""
    append_feedback(root, item, memory_dir)
    return item


def maybe_distill(root, cfg=None, memory_dir=None):
    """Run distillation when undistilled items reach ``distill_every``.

    Returns the distill summary dict when a run happened, else False.
    When the run had failed batches the caller (``rh learn`` / ``rh
    feedback``) exits 4 after printing the summary. False too while another
    distillation runs: a later call takes up the items.
    """
    from . import config as config_mod

    if cfg is None:
        cfg = config_mod.load(root)
    try:
        every = int(getattr(cfg, "distill_every", 5))
    except (TypeError, ValueError):
        every = 5
    if every <= 0:
        return False
    if undistilled_count(root, memory_dir) < every:
        return False
    from . import distill as distill_mod

    summary = distill_mod.run_distillation(
        root, cfg, memory_dir=memory_dir, skip_if_busy=True)
    return summary


def mark_finding(root, fp, status, review="feedback"):
    """Set a finding's status with a history event; returns the record.

    Used by GitLab learning (review bot/team agreement on a paired
    finding). Unknown ``fp`` raises ``KeyError``.
    """
    from . import findings as findings_mod

    store_path = Path(root) / ".radarhound" / "findings.jsonl"
    with findings_mod.store_lock(store_path):
        store = findings_mod.load_store(store_path)
        if fp not in store:
            raise KeyError(fp)
        record = store[fp]
        record["status"] = status
        history = record.get("history")
        if not isinstance(history, list):
            history = []
            record["history"] = history
        history.append({"review": review, "event": status})
        findings_mod.save_store(store_path, store)
    return record


__all__ = [
    "FEEDBACK_FILE",
    "KINDS",
    "VERBS",
    "append_feedback",
    "apply_verdict",
    "feedback_path",
    "load_feedback",
    "mark_finding",
    "maybe_distill",
    "record_feedback",
    "record_imported",
    "record_miss",
    "save_distilled",
    "save_feedback",
    "undistilled_count",
]
