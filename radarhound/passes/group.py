"""Group pass: merge duplicate findings after verify (B9g).

Runs one tools-off engine call that groups the findings shown in the
review (every finding in exactly one group) and annotates them in
place with ``kind`` (``"code"``/``"test"``/``"doc"``), ``group`` (the
1-based group number), ``group_head`` plus, on the head, ``also`` (the
other members) and ``group_severity`` (the highest severity).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def load_group_prefix():
    """Return the shipped group prompt prefix."""
    from .. import bundled
    return bundled.text("group_prefix.md")


def split_by_origin(groups, items):
    """Split each group whose members differ in origin (#94).

    A defect this change introduced or worsened and an older one never
    share a group: one verdict would cover both, and the head's origin
    would hide the other. Members with no origin stay with the change's
    findings. The order inside each part is kept, so the model's choice
    of the best-stated finding still leads where it can.
    """
    out = []
    for grp in groups:
        new, old = [], []
        for i in grp:
            try:
                origin = items[i - 1].get("origin")
            except Exception:
                origin = None
            (old if origin == "pre-existing" else new).append(i)
        out.extend(part for part in (new, old) if part)
    return out


_STOP_WORDS = frozenset(
    "the and for with that this from into when then than its it's are was "
    "were not but can will has have had its their there which while what "
    "only also any all one two each so as an a of on in to is be by or "
    "if at no".split())
SAME_SITE_OVERLAP = 0.5


def _site_words(item):
    import re

    text = " ".join(str(item.get(key) or "") for key in ("title", "trigger"))
    return {word for word in re.findall(r"[a-z0-9_]+", text.lower())
            if len(word) >= 3 and word not in _STOP_WORDS}


def join_same_site(groups, items):
    """Join groups holding findings on the same file and lines, of the
    same origin, whose titles and triggers share half the words of the shorter one
    (#137): the same defect worded twice should take one verdict. Two
    different defects on one line keep apart: their words differ."""
    def site(i):
        item = items[i - 1]
        try:
            start = int(item.get("line_start") or 0)
            end = int(item.get("line_end") or start)
        except (TypeError, ValueError, AttributeError):
            return None
        if not start or not item.get("file"):
            return None
        return (str(item.get("file")), start, end,
                item.get("origin") == "pre-existing")

    out = [list(grp) for grp in groups]
    changed = True
    while changed:
        changed = False
        for a in range(len(out)):
            for b in range(a + 1, len(out)):
                if _same_site(out[a], out[b], items, site):
                    out[a].extend(out[b])
                    del out[b]
                    changed = True
                    break
            if changed:
                break
    return out


def _same_site(first, second, items, site):
    for i in first:
        here = site(i)
        if here is None:
            continue
        words = _site_words(items[i - 1])
        for j in second:
            if site(j) != here:
                continue
            other = _site_words(items[j - 1])
            # Shared words over the shorter text: one finding may say more
            # than the other about the same defect.
            shared = len(words & other)
            smaller = min(len(words), len(other))
            if (shared >= 3 and smaller
                    and shared / smaller >= SAME_SITE_OVERLAP):
                return True
    return False


def build_group_task(findings):
    """Build the group task text for the shown findings."""
    lines = [load_group_prefix().rstrip(), "", "## Findings", ""]
    for idx, finding in enumerate(list(findings or []), 1):
        try:
            severity = finding.get("severity", "")
        except Exception:
            severity = ""
        try:
            file_path = finding.get("file", "")
        except Exception:
            file_path = ""
        try:
            line_start = finding.get("line_start", "")
        except Exception:
            line_start = ""
        try:
            title = finding.get("title", "")
        except Exception:
            title = ""
        try:
            body = finding.get("body") or ""
        except Exception:
            body = ""
        try:
            flat = " ".join(str(body).split())
        except Exception:
            flat = ""
        try:
            origin = finding.get("origin") or "origin unknown"
        except Exception:
            origin = "origin unknown"
        lines.append("[%d] %s | %s:%s | %s | %s" % (
            idx, severity, file_path, line_start, origin, title))
        lines.append("    %s" % flat[:600])
    lines.append("")
    return "\n".join(lines)


def parse_groups(text, count):
    """Parse ``{"groups": [[ids...], ...]}``; None when nothing parses.

    Ids that are not ints, are out of ``1..count`` or were already
    placed are skipped; empty groups are skipped; every id never
    placed is appended as a group of one, in id order.
    """
    try:
        count_i = int(count)
    except (TypeError, ValueError):
        return None
    try:
        blob = str(text)
        start = blob.index("{")
        end = blob.rindex("}")
    except (ValueError, AttributeError):
        return None
    if end < start:
        return None
    try:
        obj = json.loads(blob[start:end + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    groups = obj.get("groups")
    if not isinstance(groups, list):
        return None
    for entry in groups:
        if not isinstance(entry, list):
            return None
    out = []
    placed = set()
    for entry in groups:
        ids = []
        for item in entry:
            if isinstance(item, bool) or not isinstance(item, int):
                continue
            if item < 1 or item > count_i:
                continue
            if item in placed:
                continue
            placed.add(item)
            ids.append(item)
        if ids:
            out.append(ids)
    for idx in range(1, count_i + 1):
        if idx not in placed:
            placed.add(idx)
            out.append([idx])
    return out


def finding_kind(path, cfg):
    """Return ``"test"``, ``"doc"`` or ``"code"`` for a finding path."""
    from .. import router as router_mod

    try:
        if router_mod.is_test_file(path, cfg):
            return "test"
    except Exception:
        pass
    try:
        if router_mod.is_docs_file(path, cfg):
            return "doc"
    except Exception:
        pass
    return "code"


def group_findings(findings, engine, engine_name, cfg, snapshot, budget,
                   calls_file, review_id, raw_dir=None):
    """Annotate ``findings`` with kinds and duplicate groups.

    Returns ``(findings, info, call_records)`` where ``info`` is
    ``{"findings": n, "groups": g, "ran": bool, "reason": str}``.
    """
    from .. import findings as findings_mod

    items = list(findings or [])
    for item in items:
        try:
            path = str(item.get("file", ""))
        except Exception:
            path = ""
        try:
            item["kind"] = finding_kind(path, cfg)
        except Exception:
            item["kind"] = "code"
    total = len(items)
    info = {"findings": total, "groups": total, "ran": False, "reason": ""}
    try:
        enabled = bool(getattr(cfg, "group_findings", True))
    except Exception:
        enabled = True
    if not enabled:
        info["reason"] = "off"
        return findings, info, []
    if total < 2:
        info["reason"] = "fewer than 2"
        return findings, info, []
    try:
        limit = int(getattr(cfg, "group_max_findings", 150))
    except (TypeError, ValueError):
        limit = 150
    if total > limit:
        info["reason"] = "over %d" % limit
        return findings, info, []
    try:
        over = budget.check()
    except Exception:
        over = None
    if over:
        info["reason"] = "budget"
        return findings, info, []

    from . import hunt as hunt_mod

    try:
        model, effort = hunt_mod.engine_defaults(engine)
    except Exception:
        model, effort = None, None
    task = build_group_task(items)
    error = None
    try:
        result = engine.run(task, snapshot, "none", model, effort,
                            "group.md")
    except Exception as exc:
        result = hunt_mod._failed_result(exc)
        error = str(exc) or "error"
    try:
        budget.note_call()
    except Exception:
        pass
    text = getattr(result, "text", "") or ""
    try:
        rc = int(getattr(result, "rc", 0) or 0)
    except (TypeError, ValueError):
        rc = 1
    try:
        seconds = getattr(result, "seconds", 0.0)
    except Exception:
        seconds = 0.0
    try:
        from .. import calllog as calllog_mod

        try:
            from ..engines import failure_reason as _failure_reason
            _why = _failure_reason(result, rc, text)
        except Exception:
            _why = None
        calllog_mod.record(
            calls_file,
            engine=engine_name,
            model=model,
            effort=effort,
            tools="none",
            seconds=seconds,
            rc=rc,
            task_chars=len(task),
            answer_chars=len(text),
            review_id=review_id,
            pass_name="hunt",
            stage="group",
            usage=getattr(result, "usage", None),
            error=_why,
        )
        try:
            budget.note_outcome(rc, len(text), error=_why)
        except Exception:
            pass
    except Exception:
        pass
    record = {
        "engine": engine_name,
        "model": model,
        "effort": effort,
        "seconds": seconds,
        "rc": rc,
        "pass": "hunt",
        "stage": "group",
        "task_chars": len(task),
        "failed": False,
    }
    try:
        hunt_mod._write_raw(raw_dir, "group", 1, text)
    except Exception:
        pass
    groups = None
    if error is None and rc == 0 and text:
        groups = parse_groups(text, total)
    if groups is None:
        if error is not None:
            why = error
        elif rc != 0:
            why = "rc %d" % rc
        elif not text:
            why = "empty"
        else:
            why = "unparsed"
        print("radarhound: finding groups skipped (%s)" % why,
              file=sys.stderr)
        record["failed"] = True
        return findings, info, [record]

    groups = split_by_origin(
        [[i for i in grp if 1 <= i <= total] for grp in groups], items)
    try:
        groups = join_same_site(groups, items)
    except Exception:
        pass
    try:
        rank = findings_mod._SEVERITY_RANK
    except Exception:
        rank = {"Minor": 0, "Major": 1, "Critical": 2}
    kinds = []
    for item in items:
        try:
            kinds.append(str(item.get("kind") or "code"))
        except Exception:
            kinds.append("code")
    for number, grp in enumerate(groups, 1):
        ids = [i for i in grp if 1 <= i <= total]
        if not ids:
            continue
        code_ids = [i for i in ids if kinds[i - 1] == "code"]
        pool = code_ids if code_ids else ids
        head_id = pool[0]
        try:
            best_head_rank = rank.get(
                str(items[head_id - 1].get("severity", "")), 0)
        except Exception:
            best_head_rank = 0
        for i in pool[1:]:
            try:
                sev = str(items[i - 1].get("severity", ""))
            except Exception:
                sev = ""
            try:
                here = rank.get(sev, 0)
            except Exception:
                here = 0
            if here > best_head_rank:
                best_head_rank = here
                head_id = i
        for i in ids:
            items[i - 1]["group"] = number
            items[i - 1]["group_head"] = (i == head_id)
        head = items[head_id - 1]
        also = []
        for i in ids:
            if i == head_id:
                continue
            member = items[i - 1]
            try:
                _trigger = member.get("trigger") or ""
            except Exception:
                _trigger = ""
            try:
                _trigger = str(_trigger)[:200]
            except Exception:
                _trigger = ""
            try:
                _kind = member.get("kind")
            except Exception:
                _kind = None
            try:
                also.append({
                    "file": member.get("file", ""),
                    "line_start": member.get("line_start", ""),
                    "title": member.get("title", ""),
                    "severity": member.get("severity", ""),
                    "origin": member.get("origin"),
                    "trigger": _trigger,
                    "kind": _kind,
                })
            except Exception:
                continue
        best = ""
        best_rank = -1
        for i in ids:
            try:
                sev = str(items[i - 1].get("severity", ""))
            except Exception:
                sev = ""
            try:
                here = rank.get(sev, 0)
            except Exception:
                here = 0
            if here > best_rank:
                best_rank = here
                best = sev
        head["group_severity"] = best
        head["also"] = also
    info = {"findings": total, "groups": len(groups), "ran": True,
            "reason": ""}
    return findings, info, [record]
