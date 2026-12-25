"""``rh review --fail-on``: whether a review holds a finding that must
block (#8), so a pull request check can stop a merge."""

import json
import sys
from pathlib import Path

from . import findings as findings_mod
from . import output as output_mod

#: The exit code of ``rh review --fail-on`` when a finding blocks.
EXIT_BLOCKED = 6

LEVELS = tuple(name.lower() for name in output_mod.SEVERITY_ORDER)

#: What a broken report or store raises: it cannot be read, it is no
#: JSON, or it is JSON of another shape.
_BROKEN = (OSError, ValueError, TypeError, AttributeError)

#: Where a report keeps the findings that count.
_LISTS = ("findings", "mode_hidden", "still_open")


def _key(item):
    return item.get("fp") or (item.get("file"), item.get("line_start"),
                              item.get("title"))


def _counted(payload, keep):
    """The findings of ``payload`` that count and pass ``keep``: no
    pre-existing ones, and a group once, by its head. When the head does
    not pass ``keep``, its members count on their own."""
    items = [item for name in _LISTS for item in payload.get(name) or []
             if isinstance(item, dict) and keep(item)]
    heads = {item.get("group") for item in items if item.get("group_head")}
    found = {}
    for item in items:
        if output_mod._head_is_preexisting(item):
            continue
        if ("group" in item and not item.get("group_head")
                and item["group"] in heads):
            continue
        found.setdefault(_key(item), item)
    return found


def _read(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a review")
    return data


def blocking(json_path, level):
    """``(finding, review id)`` for every finding at or above ``level``,
    and the earlier reports that could not be read.

    A finding declined since the review does not count. A review of only
    the newest commits also counts what earlier reviews of the branch
    raised and is not fixed yet, accepted or not: the commit it looked at
    is the head, and a docs-only push must not turn the check green."""
    path = Path(json_path)
    payload = _read(path)
    try:
        store = findings_mod.load_store(
            path.parent.parent / "findings.jsonl")
    except _BROKEN:
        print("radarhound: --fail-on %s: findings.jsonl could not be read, "
              "so %s findings count too" % (
                  level, "declined and fixed" if payload.get("incremental")
                  else "declined"), file=sys.stderr)
        store = {}

    def status(item):
        return (store.get(item.get("fp")) or {}).get("status")

    found = {key: (item, payload.get("id")) for key, item in _counted(
        payload, lambda item: status(item) != "declined").items()}
    unread = []
    if payload.get("incremental"):
        for other in sorted(path.parent.glob("*.json"), reverse=True):
            if other.name == path.name:
                continue
            try:
                earlier = _read(other)
                if earlier.get("branch") != payload.get("branch"):
                    continue
                left = _counted(earlier, lambda item: status(item) not in (
                    "declined", "fixed"))
            except _BROKEN:
                unread.append(other)
                continue
            for key, item in left.items():
                found.setdefault(key, (item, earlier.get("id")))
    order = output_mod.SEVERITY_ORDER
    wanted = order[:LEVELS.index(level) + 1]
    rows = [row for row in found.values()
            if output_mod._shown_severity(row[0]) in wanted]
    return sorted(rows, key=lambda row: order.index(
        output_mod._shown_severity(row[0]))), unread


def exit_code(json_path, level):
    """``EXIT_BLOCKED`` when a finding blocks, else 0. Says which
    findings block on stderr. A report that cannot be read is no pass,
    an earlier one neither: it gives 1."""
    try:
        rows, unread = blocking(json_path, level)
    except _BROKEN as exc:
        print("radarhound: --fail-on %s: the report could not be read (%s)"
              % (level, exc), file=sys.stderr)
        return 1
    for other in unread:
        print("radarhound: --fail-on %s: the earlier report %s could not be "
              "read, so its findings are not known; repair or delete it"
              % (level, other), file=sys.stderr)
    if not rows:
        return 1 if unread else 0
    own = Path(json_path).stem
    print("radarhound: --fail-on %s: %d finding%s block%s:"
          % (level, len(rows), "" if len(rows) == 1 else "s",
             "s" if len(rows) == 1 else ""), file=sys.stderr)
    for item, review_id in rows:
        print("  %s %s:%s %s [%s]%s" % (
            output_mod._shown_severity(item), item.get("file"),
            item.get("line_start"), output_mod._one_line(item.get("title")),
            item.get("fp"),
            "" if review_id == own else " (open since review %s)"
            % review_id), file=sys.stderr)
    return EXIT_BLOCKED
