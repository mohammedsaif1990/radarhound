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
import time
from pathlib import Path

from . import same_line as same_line_mod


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


def link_ages(found):
    """Name the older copies of a new defect at its head, and the new one at
    the head of the older ones (#56). ``found`` is one group of the model,
    whose two ages ``split_by_origin`` has parted."""
    from .. import output as output_mod

    new, old = [], []
    for item in found:
        item.pop("other_age", None)
        (old if item.get("origin") == "pre-existing" else new).append(item)
    for part, other in ((new, old), (old, new)):
        for item in part:
            if other and item.get("group_head"):
                item["other_age"] = list(dict.fromkeys(
                    output_mod._where(copy) for copy in other))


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
        try:
            trigger = " ".join(str(finding.get("trigger") or "").split())
        except Exception:
            trigger = ""
        lines.append("[%d] %s | %s:%s | %s | %s" % (
            idx, severity, file_path, line_start, origin, title))
        lines.append("    %s" % flat[:600])
        if trigger:
            # The input and outcome, so two wordings of one defect at the
            # same line can be seen as one (#137).
            lines.append("    Trigger: %s" % trigger[:300])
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


def tools_off_call(task, stage, engine, engine_name, snapshot, budget,
                   calls_file, review_id, raw_dir=None):
    """One engine call without tools, counted and logged as ``stage``.

    Returns ``(text, why, record)``; ``why`` says why there is no answer to
    read, and is None when there is one."""
    from . import hunt as hunt_mod

    try:
        model, effort = hunt_mod.engine_defaults(engine)
    except Exception:
        model, effort = None, None
    error = None
    call_started = time.perf_counter()
    try:
        result = engine.run(task, snapshot, "none", model, effort,
                            stage + ".md")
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
            stage=stage,
            usage=getattr(result, "usage", None),
            error=_why,
        )
        try:
            budget.note_outcome(rc, len(text), error=_why,
                                seconds=seconds, started=call_started)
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
        "stage": stage,
        "task_chars": len(task),
        "failed": False,
    }
    try:
        hunt_mod._write_raw(raw_dir, stage, 1, text)
    except Exception:
        pass
    why = None
    if error is not None:
        why = error
    elif rc != 0:
        why = "rc %d" % rc
    elif not text:
        why = "empty"
    return text, why, record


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

    text, why, record = tools_off_call(
        build_group_task(items), "group", engine, engine_name, snapshot,
        budget, calls_file, review_id, raw_dir=raw_dir)
    groups = parse_groups(text, total) if why is None else None
    if groups is None:
        print("radarhound: finding groups skipped (%s)" % (why or "unparsed"),
              file=sys.stderr)
        record["failed"] = True
        info["reason"] = why or "unparsed"
        return findings, info, [record]

    whole = [[i for i in grp if 1 <= i <= total] for grp in groups]
    groups = split_by_origin(whole, items)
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
                if member.get("cites_new_code"):
                    also[-1]["cites_new_code"] = True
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
        # #207: one verdict covers the group; if the verifier could not
        # read source for any member, the head says so, and names every
        # member's unread paths (#251).
        if any(items[i - 1].get("source_unread") for i in ids):
            head["source_unread"] = True
            unread = []
            for i in ids:
                for path in items[i - 1].get("unread") or []:
                    if path not in unread:
                        unread.append(path)
            if unread:
                head["unread"] = unread
        # #56: the group's places, without the ones its members are at.
        same_at = []
        for i in ids:
            for place in items[i - 1].get("same_at") or []:
                if place not in same_at:
                    same_at.append(place)
        same_at = same_line_mod.outside(
            same_at, [items[i - 1] for i in ids])
        if same_at or head.get("same_at"):
            head["same_at"] = same_at
    for grp in whole:
        link_ages([items[i - 1] for i in grp])
    info = {"findings": total, "groups": len(groups), "ran": True,
            "reason": ""}
    return findings, info, [record]
