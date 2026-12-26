"""Check the findings of one stored review again with other verify engines.

``rh compare --verify claude,codex`` hunts nothing: each engine gets the
same findings and the same files, so what differs is the engine (#90).
Nothing of the review, the findings or the lessons is changed.
"""

from __future__ import annotations

import itertools
import json
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

VERDICTS = ("CONFIRMED", "REFUTED", "UNSURE")

# What the verify task reads of a finding. The verdict of the review and
# the fields that came with it are left out.
_FIELDS = ("category", "file", "line_start", "line_end", "title", "body",
           "trigger", "evidence")


def _items(review, key):
    value = review.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def stored_findings(review):
    """``[(finding, verdict, reason)]`` of a review, refuted ones too.

    A finding of a check with no model is left out: no engine judged it. So is
    one that a statement settled: the engines would not see the statement.
    """
    chunk_of = {}
    for number, chunk in enumerate(_items(review, "chunks"), 1):
        for name in chunk.get("files") or []:
            chunk_of.setdefault(name, number)
    judged = [(item, item.get("verdict"), item.get("unsure_why"))
              for item in _items(review, "findings")
              if not (item.get("structure_pin") or item.get("no_model"))]
    judged += [(item.get("finding"), "REFUTED", item.get("reason"))
               for item in _items(review, "refuted")
               if not (item.get("decided") or item.get("deleted_file"))]
    out = []
    for item, verdict, reason in judged:
        if not isinstance(item, dict) or verdict not in VERDICTS:
            continue
        finding = dict((key, item.get(key)) for key in _FIELDS)
        finding["severity"] = item.get("severity_raw") or item.get("severity")
        finding["chunk"] = chunk_of.get(item.get("file"), 1)
        finding["number"] = len(out)
        out.append((finding, verdict, reason))
    return out


def load_review(root, review_id=None):
    """The stored review with that id, or the newest one with findings to
    compare. None when there is none."""
    folder = Path(root) / ".radarhound" / "reviews"
    paths = sorted(folder.glob("*.json"), key=lambda path: path.name,
                   reverse=True)
    for path in paths:
        if review_id and path.stem != review_id:
            continue
        try:
            review = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(review, dict) and stored_findings(review):
            return review
    return None


def _judge(findings, review, name, engine, cfg, snap, root, call_id,
           note=None):
    """What one engine says: its answers by finding number, and its cost.
    ``note`` is a paragraph on these findings for the task."""
    from . import budget as budget_mod
    from . import review as review_mod
    from .passes import verify as verify_mod

    calls_file = Path(root) / ".radarhound" / "calls.jsonl"
    calls, minutes = review_mod._effective_budgets(
        cfg, SimpleNamespace(files=_items(review, "files")))
    budget = budget_mod.Budget(
        calls, minutes,
        fail_streak_limit=getattr(cfg, "engine_fail_streak", 6),
        overrun_grace_minutes=getattr(cfg, "overrun_grace_minutes", 5.0))
    # The review stores the title of the merge request, not its text.
    title = (review.get("context") or {}).get("title")
    started = time.monotonic()
    kept, refuted, records = verify_mod.run_verify(
        findings, (review.get("decision") or {}).get("depth"), engine, name,
        cfg, snap, budget, str(calls_file), call_id,
        context={"title": title} if title else None,
        base_sha=review.get("base_sha"), note=note)
    seconds = time.monotonic() - started
    answers = {}
    for item in kept:
        answers[item["number"]] = (item["verdict"], item.get("unsure_why"))
    for item in refuted:
        answers[item["finding"]["number"]] = ("REFUTED", item["reason"])
    tokens = review_mod._token_totals(calls_file, call_id) or {}
    return {"name": name, "answers": answers, "kept": kept,
            "minutes": seconds / 60.0,
            "calls": len(records), "cost": tokens.get("cost_usd"),
            "failed": sum(1 for item in records if item.get("failed")),
            "stopped": budget.hit}


def _same(left, right):
    return sum(1 for number in left if left[number][0] == right[number][0])


def render(review, findings, columns):
    """The table, how often the engines agree, and where they differ."""
    from .output import _one_line

    total = len(findings)
    stored = dict((finding["number"], (verdict, reason))
                  for finding, verdict, reason in findings)
    engine = (review.get("engines") or {}).get("verify") or "unknown"
    rows = [{"name": "%s (the review)" % engine, "answers": stored}] + columns
    lines = ["Review %s: %d findings checked again" % (
                 review.get("id"), total),
             "",
             "| Verify engine | Confirmed | Refuted | Unsure "
             "| Same as the review | Calls | Minutes | Cost |",
             "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        said = [answer[0] for answer in row["answers"].values()]
        cells = [row["name"]] + [str(said.count(name)) for name in VERDICTS]
        if row in columns:
            cells += ["%d of %d" % (_same(stored, row["answers"]), total),
                      str(row["calls"]), "%.1f" % row["minutes"],
                      "unknown" if row["cost"] is None
                      else "$%.2f" % row["cost"]]
        else:
            cells += ["", "", "", ""]
        lines.append("| %s |" % " | ".join(cells))
    lines.append("")
    for left, right in itertools.combinations(columns, 2):
        lines.append("%s and %s agree on %d of %d." % (
            left["name"], right["name"],
            _same(left["answers"], right["answers"]), total))
    for row in columns:
        if row["failed"]:
            lines.append("%s: %d of %d calls failed; a finding without an "
                         "answer counts as unsure."
                         % (row["name"], row["failed"], row["calls"]))
        if row["stopped"]:
            lines.append("%s stopped early (%s); the findings left count as "
                         "unsure." % (row["name"], row["stopped"]))
    differ = [finding for finding, _verdict, _reason in findings
              if len(set(row["answers"][finding["number"]][0]
                         for row in rows)) > 1]
    lines.append("Different verdicts:" if differ
                 else "All verdicts are the same.")
    for finding in differ:
        lines.append("- %s %s:%s %s" % (
            finding["severity"], finding["file"], finding["line_start"],
            _one_line(finding["title"])))
        for row in rows:
            verdict, reason = row["answers"][finding["number"]]
            lines.append("  - %s: %s%s" % (
                row["name"], verdict,
                ", %s" % _one_line(reason) if reason else ""))
    return "\n".join(lines)


def run(root, cfg, names, review_id=None, engines=None):
    """Compare the engines ``names`` and print the result. Exit code 0, 1
    when findings got no answer, 2 when there is nothing to compare; an engine
    without a passing canary exits 3."""
    from . import canary as canary_mod
    from . import gitutil
    from . import review as review_mod
    from . import running as running_mod
    from . import snapshot as snapshot_mod

    def refuse(text):
        print("radarhound: %s" % text, file=sys.stderr)
        return 2

    if not names or len(set(names)) != len(names):
        return refuse("--verify needs one or more different engines, "
                      "for example --verify claude,codex")
    review = load_review(root, review_id)
    if review is None:
        return refuse("no stored review%s with findings to compare"
                      % (" " + review_id if review_id else ""))
    head = str(review.get("head_sha"))
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        return refuse("review %s names no commit" % review.get("id"))
    entries = canary_mod.read_canary(root)
    built = []
    for name in names:
        engine = review_mod._build_engine(cfg, name, engines)
        review_mod._check_canary(cfg, entries, name, "verify", engine=engine)
        built.append((name, engine))
    findings = stored_findings(review)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    listed = running_mod.register(root, "compare %s" % review.get("id"))
    columns = []
    try:
        with snapshot_mod.Snapshot(root, head=head) as snap:
            review_mod._strip_agent_files(snap, cfg)
            for name, engine in built:
                print("radarhound: checking %d findings with %s"
                      % (len(findings), name), file=sys.stderr)
                columns.append(_judge(
                    [finding for finding, _verdict, _reason in findings],
                    review, name, engine, cfg, snap, root,
                    "compare-%s-%s" % (stamp, name)))
    except gitutil.GitError as exc:
        return refuse("cannot check out the reviewed commit %s (%s)"
                      % (head, exc))
    finally:
        running_mod.unregister(listed)
    print(render(review, findings, columns))
    return 1 if any(row["failed"] or row["stopped"] for row in columns) else 0
