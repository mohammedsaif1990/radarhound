"""Stats: ``rh stats`` reports reviews, findings, time, money (B3)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def _parse_since(value):
    if value is None:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError:
        print(
            "radarhound: bad --since date (want YYYY-MM-DD): %r"
            % (value,),
            file=sys.stderr,
        )
        raise SystemExit(2)


def _load_json_lines(path):
    items = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return items
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def _review_date(review_id, since):
    text = str(review_id or "")
    if len(text) >= 8 and text[:8].isdigit():
        try:
            day = datetime.strptime(text[:8], "%Y%m%d").date()
        except ValueError:
            return True
        return day >= since
    return True


def run_stats(root, cfg=None, trend=False, usage=False, since=None,
              memory_dir=None):
    """Print the stats report; returns a summary dict."""
    from . import config as config_mod
    from . import findings as findings_mod
    from . import lessons as lessons_mod

    root = Path(root)
    if cfg is None:
        cfg = config_mod.load(root)
    since_date = _parse_since(since)

    base = root / ".radarhound"
    reviews_dir = base / "reviews"
    review_payloads = []
    if reviews_dir.is_dir():
        for path in sorted(reviews_dir.glob("*.json")):
            try:
                payload = json.loads(
                    path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            if since_date is not None and not _review_date(
                    payload.get("id") or path.stem, since_date):
                continue
            review_payloads.append(payload)

    calls = _load_json_lines(base / "calls.jsonl")
    if since_date is not None:
        calls = [
            item for item in calls
            if str(item.get("ts") or "")[:10] >= since_date.isoformat()
        ]
    # A run that tried other engines (`rh eval --engine`) says nothing
    # about the engines of the config.
    evals = [item for item in _load_json_lines(base / "eval.jsonl")
             if not item.get("engines")]
    if since_date is not None:
        evals = [
            item for item in evals
            if str(item.get("ts") or "")[:10] >= since_date.isoformat()
        ]

    store = findings_mod.load_store(base / "findings.jsonl")
    lessons = lessons_mod.load_lessons(root, memory_dir)

    # Reviews.
    skipped = sum(
        1 for payload in review_payloads
        if payload.get("status") == "skipped")
    reviewed = [
        payload for payload in review_payloads
        if payload.get("status") != "skipped"]
    incremental = sum(
        1 for payload in review_payloads if payload.get("incremental"))
    minutes_list = [
        float(payload.get("minutes") or 0.0) for payload in review_payloads]
    calls_list = [
        int((payload.get("calls") or {}).get("count", 0))
        for payload in review_payloads]
    mean_minutes = (
        sum(minutes_list) / len(minutes_list) if minutes_list else 0.0)
    mean_calls = (
        sum(calls_list) / len(calls_list) if calls_list else 0.0)
    reviewed_calls = [
        int((payload.get("calls") or {}).get("count", 0))
        for payload in reviewed]
    mean_reviewed_calls = (
        sum(reviewed_calls) / len(reviewed_calls) if reviewed_calls else 0.0)
    task_chars = [int(item.get("task_chars") or 0) for item in calls]
    answer_chars = [int(item.get("answer_chars") or 0) for item in calls]
    mean_task = sum(task_chars) / len(task_chars) if task_chars else 0.0
    mean_answer = (
        sum(answer_chars) / len(answer_chars) if answer_chars else 0.0)
    avoided = skipped * mean_reviewed_calls
    mode = getattr(cfg, "router", "docs") or "docs"

    print("reviews: %d (skipped %d by router %s)" % (
        len(review_payloads), skipped, mode))
    print("incremental reviews: %d" % incremental)
    print("mean minutes per review: %.2f" % mean_minutes)
    print("mean calls per review: %.2f" % mean_calls)
    print("mean task chars: %.1f" % mean_task)
    print("mean answer chars: %.1f" % mean_answer)
    print("calls avoided by skips: %.1f (estimate)" % avoided)

    # Findings.
    raised = len(store)
    by_status = {"open": 0, "accepted": 0, "fixed": 0, "declined": 0}
    suppressed = 0
    for record in store.values():
        status = record.get("status")
        if status in by_status:
            by_status[status] += 1
        history = record.get("history") or []
        if any(
            isinstance(event, dict) and event.get("event") == "suppressed"
            for event in history
        ):
            suppressed += 1
    print("findings raised: %d" % raised)
    print("findings open: %d" % by_status["open"])
    print("findings accepted: %d" % by_status["accepted"])
    print("findings fixed: %d" % by_status["fixed"])
    print("findings declined: %d" % by_status["declined"])
    print("findings suppressed by fingerprint: %d" % suppressed)
    try:
        from . import feedback as feedback_mod

        feedback_items = feedback_mod.load_feedback(root, memory_dir)
    except Exception:
        feedback_items = []
    doc_missed = sum(
        1 for entry in feedback_items
        if entry.get("kind") == "miss"
        and str(entry.get("reason") or "").startswith("doc classified prose")
    )
    print("doc findings missed: %d" % doc_missed)

    # Lessons.
    active = [item for item in lessons if not item.get("retired")]
    retired = [item for item in lessons if item.get("retired")]
    kinds_active = {"check": 0, "suppress": 0, "fact": 0}
    kinds_retired = {"check": 0, "suppress": 0, "fact": 0}
    for item in active:
        kinds_active[item.get("kind", "check")] = kinds_active.get(
            item.get("kind", "check"), 0) + 1
    for item in retired:
        kinds_retired[item.get("kind", "check")] = kinds_retired.get(
            item.get("kind", "check"), 0) + 1
    print("lessons active: %d (check %d, suppress %d, fact %d)" % (
        len(active), kinds_active.get("check", 0),
        kinds_active.get("suppress", 0), kinds_active.get("fact", 0)))
    print("lessons retired: %d (check %d, suppress %d, fact %d)" % (
        len(retired), kinds_retired.get("check", 0),
        kinds_retired.get("suppress", 0), kinds_retired.get("fact", 0)))

    # Time.
    try:
        round_minutes = int(getattr(cfg, "review_round_minutes", 15))
    except (TypeError, ValueError):
        round_minutes = 15
    review_ids = set()
    for record in store.values():
        if record.get("status") not in ("accepted", "fixed"):
            continue
        history = record.get("history") or []
        if any(
            isinstance(event, dict) and event.get("event") == "bot_paired"
            for event in history
        ):
            continue
        review_ref = record.get("last_review") or record.get(
            "first_review") or ""
        if review_ref:
            review_ids.add(review_ref)
    rounds_avoided = len(review_ids)
    minutes_saved = rounds_avoided * round_minutes
    print("rounds avoided: %d" % rounds_avoided)
    print("minutes saved: %d (while the paid reviewer still runs, a finding it "
          "later also raised does not count)" % minutes_saved)

    # Money.
    try:
        monthly = int(getattr(cfg, "paid_reviewer_monthly_usd", 60))
    except (TypeError, ValueError):
        monthly = 60
    try:
        target = int(getattr(cfg, "paid_reviewer_target_usd", 30))
    except (TypeError, ValueError):
        target = 30
    try:
        gate = float(getattr(cfg, "replace_gate", 0.80))
    except (TypeError, ValueError):
        gate = 0.80
    print("paid reviewer monthly usd: %d" % monthly)
    print("paid reviewer target usd: %d" % target)
    by_key = {}
    for item in evals:
        by_key.setdefault(str(item.get("key")), []).append(item)
    best_overall = None
    for key in sorted(by_key):
        lines = by_key[key]
        newest_ts = max(str(item.get("ts") or "") for item in lines)
        newest_run = None
        for item in lines:
            if str(item.get("ts") or "") == newest_ts:
                newest_run = item.get("run_id")
                break
        group = [item for item in lines
                 if item.get("run_id") == newest_run]
        recalls = [float(item.get("recall") or 0.0) for item in group]
        mean_recall = sum(recalls) / len(recalls) if recalls else 0.0
        if best_overall is None or mean_recall > best_overall:
            best_overall = mean_recall
        print("eval key %s newest mean recall: %.3f" % (key, mean_recall))
    if best_overall is None:
        best_overall = 0.0
        print("eval key none newest mean recall: 0.000")
    met = best_overall >= gate
    print("pays off when recall >= %.2f on the key: %s" % (
        gate, "met" if met else "not met"))
    subscribed = set(getattr(cfg, "subscription_engines", []) or [])
    used = {str(item.get("engine") or "") for item in calls if item.get("engine")}
    if used and all(engine in subscribed for engine in used):
        print("extra model cost: 0")
    elif not used:
        print("extra model cost: 0")
    else:
        print("extra model cost: unknown")

    if trend:
        ordered = sorted(evals, key=lambda item: str(item.get("ts") or ""))
        for item in ordered:
            print("trend %s key %s memory %s lessons %s recall %s" % (
                str(item.get("ts") or "")[:10], item.get("key"),
                "on" if item.get("memory") else "off",
                item.get("lessons_active"), item.get("recall")))
        by_date = {}
        for item in ordered:
            by_date.setdefault(
                str(item.get("ts") or "")[:10], []).append(item)
        for date in sorted(by_date):
            group = by_date[date]
            mem = [float(item.get("recall") or 0.0) for item in group
                   if item.get("memory")]
            nomem = [float(item.get("recall") or 0.0) for item in group
                     if not item.get("memory")]
            if mem and nomem:
                mean_mem = sum(mem) / len(mem)
                mean_nomem = sum(nomem) / len(nomem)
                print("trend delta %s: %.3f" % (
                    date, mean_mem - mean_nomem))

    if usage:
        for tool, argv in (("muse", ["muse", "usage"]),
                           ("opencode", ["opencode", "stats",
                                         "--days", "7"])):
            print("## %s" % tool)
            if shutil.which(argv[0]) is None:
                print("not installed")
                continue
            try:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    encoding="utf-8", errors="replace",
                    timeout=60,
                )
            except Exception as exc:
                print("not installed (%s)" % exc)
                continue
            out = (completed.stdout or "") + (completed.stderr or "")
            print(out.rstrip() if out.strip() else "(no output)")

    return {
        "reviews": len(review_payloads),
        "skipped": skipped,
        "rounds_avoided": rounds_avoided,
        "recall_best": best_overall,
        "doc_missed": doc_missed,
    }


__all__ = ["run_stats"]
