"""Review-bot history import: ``rh learn --import-history`` (B2).

Reads a jsonl export, one MR per line::

    {repo, mr, state, created, title, desc, files: [...],
     findings: [{sev, file, title, human, bot_replies, resolved, ...}],
     ...}

(the v2 pull adds ``body`` and ``line`` to each finding; used when
present). Filters: ``repo`` equal to ``--repo`` (default
``repo_label``), ``since <= mr < before`` when given.

Each finding with ``sev`` in Critical/Major/Minor becomes a feedback
item: ``bot_declined`` if ``human`` matches the DECLINE regex (shipped
in ``resources/decline.txt``); else ``bot_accepted`` only when there is
a sign the team acted (``human`` contains "changed this line" or
``resolved`` is true). A finding with neither is skipped and counted
as ``unconfirmed`` in the summary line. Idempotent: an item whose
source is already in ``feedback.jsonl`` is not added again. Then
distill (when ``distill_every`` is reached).
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil

SEVERITIES = ("Critical", "Major", "Minor")

DECLINE_RESOURCE = "decline.txt"


def _now():
    return datetime.now(timezone.utc).isoformat()


def decline_pattern():
    """Compile the shipped DECLINE regex (case-insensitive)."""
    from . import bundled
    text = bundled.text(DECLINE_RESOURCE).strip()
    return re.compile(text, re.IGNORECASE)


def _changed_line(text):
    return "changed this line" in (text or "").lower()


def finding_kind(finding, decline_re):
    """Return ``bot_declined`` / ``bot_accepted`` / ``unconfirmed`` / ``skip``.

    ``skip`` means the severity is not Critical/Major/Minor (Trivial
    and below teach nothing).
    """
    if finding.get("sev") not in SEVERITIES:
        return "skip"
    human = finding.get("human") or ""
    if decline_re.search(human):
        return "bot_declined"
    if _changed_line(human) or finding.get("resolved") is True:
        return "bot_accepted"
    return "unconfirmed"


def _entry_head_sha(entry):
    """Return the head sha for an import row ("" when absent)."""
    if not isinstance(entry, dict):
        return ""
    for key in ("head_sha", "head", "sha"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    diff_refs = entry.get("diff_refs")
    if isinstance(diff_refs, dict):
        for key in ("head_sha", "head", "sha"):
            val = diff_refs.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _human_declined(human, decline_re):
    """True when a human reply declines (regex or Declined/Declining)."""
    text = str(human or "")
    if decline_re.search(text):
        return True
    stripped = text.lstrip()
    return stripped.startswith("Declined") or stripped.startswith("Declining")


def _read_export(path):
    """The entries of an export. A line that is no JSON object is left out
    and counted on stderr; a file that cannot be read ends the command."""
    try:
        if not Path(path).exists():
            raise FileNotFoundError("no such file")
        entries, damaged = fsutil.read_json_lines(path)
    except OSError as exc:
        print("radarhound: cannot read %s (%s)" % (path, exc),
              file=sys.stderr)
        raise SystemExit(2)
    if damaged:
        print("radarhound: %s: left out %d line(s) that are no JSON object"
              % (path, len(damaged)), file=sys.stderr)
    return entries


def import_file(root, path, cfg=None, repo=None, since=None, before=None,
                memory_dir=None):
    """Import one review-bot history jsonl file; returns a summary dict.

    Idempotent; runs distillation afterwards when ``distill_every`` is
    reached. Prints a summary line.
    """
    from . import config as config_mod
    from . import doctype as doctype_mod
    from . import feedback as feedback_mod

    if cfg is None:
        cfg = config_mod.load(root)
    want_repo = repo if repo is not None else getattr(
        cfg, "repo_label", "app")
    decline_re = decline_pattern()
    existing_sources = {
        item.get("source")
        for item in feedback_mod.load_feedback(root, memory_dir)
        if item.get("source")
    }
    new = []
    unconfirmed = 0
    skipped = 0
    for entry in _read_export(path):
        if entry.get("repo") != want_repo:
            continue
        try:
            mr = int(entry.get("mr"))
        except (TypeError, ValueError):
            continue
        if since is not None and mr < since:
            continue
        if before is not None and mr >= before:
            continue
        row_head = _entry_head_sha(entry)
        findings = entry.get("findings") or []
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            kind = finding_kind(finding, decline_re)
            if kind == "skip":
                skipped += 1
                continue
            source = "%s!%d#%d" % (want_repo, mr, index)
            if source in existing_sources:
                continue
            human = finding.get("human") or ""
            doc_miss_reason = ""
            if row_head and finding.get("file"):
                try:
                    prose_info = doctype_mod.doc_prose_info(
                        root, row_head, finding.get("file"), cfg)
                except Exception:
                    prose_info = None
                if prose_info is not None and prose_info[0]:
                    if not _human_declined(human, decline_re):
                        doc_miss_reason = "doc classified prose (score %d)" % (
                            prose_info[1],)
            if doc_miss_reason:
                miss_item = {
                    "ts": _now(),
                    "kind": "miss",
                    "fp": None,
                    "file": finding.get("file"),
                    "title": finding.get("title"),
                    "body": finding.get("body") or "",
                    "severity": finding.get("sev"),
                    "reason": doc_miss_reason,
                    "source": source,
                    "lessons": [],
                    "distilled": False,
                }
                new.append(miss_item)
                existing_sources.add(source)
                continue
            if kind == "unconfirmed":
                unconfirmed += 1
                continue
            item = {
                "ts": _now(),
                "kind": kind,
                "fp": None,
                "file": finding.get("file"),
                "title": finding.get("title"),
                "body": finding.get("body") or "",
                "severity": finding.get("sev"),
                "reason": human[:300] if kind == "bot_declined" else "",
                "source": source,
                "lessons": [],
                "distilled": False,
            }
            new.append(item)
            existing_sources.add(source)
    added = 0
    # Read again and append under one lock, so that two imports at once add
    # an item once (#452).
    with feedback_mod.store_lock(root, memory_dir):
        there = {item.get("source")
                 for item in feedback_mod.load_feedback(root, memory_dir)}
        for item in new:
            if item["source"] not in there:
                feedback_mod.append_feedback(root, item, memory_dir)
                added += 1
    from . import feedback as feedback_mod2

    distill_summary = feedback_mod2.maybe_distill(root, cfg, memory_dir)
    distill_failed = 0
    if isinstance(distill_summary, dict):
        try:
            distill_failed = int(distill_summary.get("failed", 0))
        except (TypeError, ValueError):
            distill_failed = 0
    if distill_failed:
        print(
            "imported %d items (%d unconfirmed, %d skipped non-material; "
            "distill: %d batches failed)"
            % (added, unconfirmed, skipped, distill_failed)
        )
    else:
        print(
            "imported %d items (%d unconfirmed, %d skipped non-material)"
            % (added, unconfirmed, skipped)
        )
    return {"added": added, "unconfirmed": unconfirmed, "skipped": skipped,
            "distill_failed": distill_failed,
            "distill": distill_summary}


__all__ = ["decline_pattern", "finding_kind", "import_file"]
