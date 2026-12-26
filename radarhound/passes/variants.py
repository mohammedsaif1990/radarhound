"""Variants pass: findings of several rounds that are one problem (#63).

When a guess in the code is patched case by case, each review finds the
next case and never says that the cases are one problem. One tools-off
call gets the findings of this round and those of the earlier reviews of
the branch in the same files. Its answer counts only when it names
findings of this round and of at least two earlier ones.
"""

from __future__ import annotations

import json
import sys

ROUNDS_MIN = 3
ROUNDS_MAX = 10
ROUND_FINDINGS_MAX = 8
BODY_CHARS = 350
WORDS_CHARS = 200


def _code_findings(findings, cfg):
    """The confirmed defects in code that the change brought in."""
    from .group import finding_kind

    return [item for item in findings
            if isinstance(item, dict) and item.get("verdict") == "CONFIRMED"
            and item.get("origin") != "pre-existing"
            and not item.get("no_model")  # no engine judged it
            and finding_kind(str(item.get("file") or ""), cfg) == "code"]


def _fresh(findings, seen, store):
    """The findings of one review that no earlier review reported and
    nobody declined. Several that say the same (a group) count once, as
    the head when that is one of them. ``seen`` gets all of them."""
    groups = {}
    for place, item in enumerate(findings):
        key = "g%s" % item["group"] if "group" in item else place
        groups.setdefault(key, []).append(item)
    fresh = []
    for members in groups.values():
        if any(item.get("fp") in seen for item in members):
            continue
        members = [item for item in members if (store.get(
            item.get("fp")) or {}).get("status") != "declined"]
        fresh += sorted(
            members, key=lambda item: not item.get("group_head"))[:1]
    seen.update(item.get("fp") for item in findings)
    return fresh


def rounds_of(findings, reviews, store, cfg, head_sha=None):
    """``[(review id, findings)]``, oldest first; this round is the last
    one and has no id. A finding is in the round that reported it first.
    Reviews of one commit are one round, whether one was run again or
    finished by another; those of ``head_sha`` belong to this round.
    Findings in files without one of this round are left out, and so is a
    round without any."""
    from ..findings import _stored_rows

    seen, commits = set(), {}
    for review_id, stored in reviews.items():
        commit = stored.get("head_sha") or review_id
        if commit == head_sha:
            continue
        fresh = _fresh(_code_findings(
            _stored_rows(stored, "findings")
            + _stored_rows(stored, "mode_hidden"), cfg), seen, store)
        commits.setdefault(commit, []).extend(
            (review_id, item) for item in fresh)
    now = _fresh(_code_findings(findings, cfg), seen, store)
    files = {item.get("file") for item in now}
    rounds = []
    for found in commits.values():
        found = [entry for entry in found if entry[1].get("file") in files]
        if found:
            # Named after the last review of the commit that adds one.
            rounds.append((found[-1][0], [item for _id, item in found]))
    return rounds[-(ROUNDS_MAX - 1):] + [("", now)] if now else []


def _named(rounds):
    """``{"R1.2": (round number, review id, finding)}``."""
    return {"R%d.%d" % (number, place): (number, review_id, item)
            for number, (review_id, items) in enumerate(rounds, 1)
            for place, item in enumerate(items[:ROUND_FINDINGS_MAX], 1)}


def build_task(rounds):
    """The task text: the rules, then the findings round by round."""
    from .. import bundled

    lines = [bundled.text("variants_prefix.md").rstrip()]
    last = 0
    for name, (number, review_id, item) in _named(rounds).items():
        if number != last:
            last = number
            lines += ["", "## Round %d%s" % (
                number, "" if review_id else " (this review)")]
        lines.append("[%s] %s:%s | %s" % (
            name, item.get("file"), item.get("line_start"),
            item.get("title")))
        lines.append("    " + " ".join(
            str(item.get("body") or "").split())[:BODY_CHARS])
    return "\n".join(lines) + "\n"


def parse_variants(text, rounds):
    """The problem that the answer names, ``{}`` when it names none that
    holds, None when the answer cannot be read."""
    try:
        entries = json.loads(
            text[text.index("{"):text.rindex("}") + 1])["variants"]
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(entries, list):
        return None
    named = _named(rounds)
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(
                entry.get("ids"), list):
            continue
        words = {key: " ".join(str(entry.get(key) or "").split())
                 [:WORDS_CHARS].rstrip(" .")
                 for key in ("where", "problem", "instead")}
        members = [named[name] for name in named if name in entry["ids"]]
        numbers = {number for number, _review_id, _item in members}
        if (all(words.values()) and len(rounds) in numbers
                and len(numbers) >= ROUNDS_MIN):
            return dict(words, rounds=len(numbers), findings=[
                {"review": review_id, "fp": item.get("fp"),
                 "file": item.get("file"),
                 "line_start": item.get("line_start"),
                 "title": item.get("title")}
                for _number, review_id, item in members])
    return {}


def find_variants(findings, reviews, store_path, engine, engine_name, cfg,
                  snapshot, budget, calls_file, review_id, raw_dir=None,
                  head_sha=None):
    """``(the problem or None, call records)`` for this round's findings.

    ``reviews`` are the earlier reviews of the branch by id, oldest first,
    and ``head_sha`` is the commit of this one. There is no call before the
    third round with findings in one file. A failure prints one line and
    never reaches the review."""
    from .. import findings as findings_mod
    from .group import tools_off_call

    records = []
    try:
        try:
            store = findings_mod.load_store(store_path)
        except (OSError, ValueError):
            store = {}
        rounds = rounds_of(findings, reviews, store, cfg, head_sha)
        if len(rounds) < ROUNDS_MIN or budget.check():
            return None, records
        text, why, record = tools_off_call(
            build_task(rounds), "variants", engine, engine_name, snapshot,
            budget, calls_file, review_id, raw_dir=raw_dir)
        records.append(record)
        found = parse_variants(text, rounds) if why is None else None
        if found is not None:
            return found or None, records
        record["failed"] = True
    except Exception as exc:
        why = str(exc) or type(exc).__name__
        for record in records:
            record["failed"] = True
    print("radarhound: the look for variants of one problem was skipped "
          "(%s)" % (why or "unparsed"), file=sys.stderr)
    return None, records
