"""One static status page per shadow repo (B34).

``rh page`` writes ``.radarhound/page.html``: every config option with
its current value, plus the recent review runs (range, files, minutes,
calls, tokens, findings by severity). The page is one self-contained HTML
document (inline CSS only, no JS frameworks, no fonts, no network) so it
opens from disk, and every value from the config or the review JSONs is
HTML-escaped.
"""

from __future__ import annotations

import html
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from . import config as config_mod
from . import fsutil


def _short_range(value):
    """Shorten a ``"<base>..<head>"`` range to 7-char shas each side."""
    text = str(value or "")
    if ".." in text:
        left, right = text.split("..", 1)
        return "%s..%s" % (left[:7], right[:7])
    return text


def _tokens_counts(tokens):
    """Return ``(in, out)`` counts for a tokens record (both 0 when unreadable)."""
    if not isinstance(tokens, dict):
        return (0, 0)

    def _one(key):
        try:
            value = tokens.get(key)
        except Exception:
            return 0
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return value
        try:
            return int(float(str(value)))
        except (TypeError, ValueError, OverflowError):
            return 0

    return (_one("in"), _one("out"))


def _tokens_cost(tokens):
    """Return the cost as a finite float, or None when there is none."""
    if not isinstance(tokens, dict):
        return None
    try:
        cost = tokens.get("cost_usd")
    except Exception:
        return None
    if cost is None or isinstance(cost, bool):
        return None
    try:
        value = float(cost)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    return value


def _tokens_cell(tokens):
    """Return the short ``in X / out Y[, $Z]`` cell text for a tokens record."""
    if not isinstance(tokens, dict):
        return ""
    count_in, count_out = _tokens_counts(tokens)
    text = "in {:,} / out {:,}".format(count_in, count_out)
    cost = _tokens_cost(tokens)
    if cost is not None:
        text += ", $%.2f" % cost
    return text


def _read_reviews(root, limit):
    """Return newest-first row dicts for the review JSONs (at most ``limit``)."""
    reviews_dir = Path(root) / ".radarhound" / "reviews"
    try:
        paths = sorted(reviews_dir.glob("*.json"), key=lambda p: p.name,
                       reverse=True)
    except OSError:
        paths = []
    try:
        count = max(0, int(limit))
    except (TypeError, ValueError):
        count = 30
    rows = []
    for path in paths[:count]:
        stem = path.name[:-len(".json")]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("not a dict")
        except Exception:
            rows.append({"unreadable": True, "id": stem})
            continue
        findings = payload.get("findings")
        if not isinstance(findings, list):
            findings = []
        crit = major = minor = docs = tests = other = 0
        titles = []
        for item in findings:
            if not isinstance(item, dict):
                continue
            title = item.get("title", "")
            if isinstance(title, str) and title:
                titles.append(title)
            kind = item.get("kind", "")
            if isinstance(kind, str) and kind.lower() == "test":
                tests += 1
                continue
            if isinstance(kind, str) and kind.lower() == "doc":
                docs += 1
                continue
            severity = str(item.get("severity", "")).lower()
            if severity == "critical":
                crit += 1
            elif severity == "major":
                major += 1
            elif severity == "minor":
                minor += 1
            else:
                other += 1
        files = payload.get("files")
        nfiles = len(files) if isinstance(files, list) else 0
        try:
            minutes = float(payload.get("minutes", 0.0) or 0.0)
        except (TypeError, ValueError):
            minutes = 0.0
        calls = payload.get("calls")
        try:
            ncalls = int((calls or {}).get("count", 0) or 0)
        except (TypeError, ValueError, AttributeError):
            ncalls = 0
        scope = payload.get("scope_choice", "")
        if not isinstance(scope, str):
            scope = ""
        budget = payload.get("budget_hit") or ""
        if not isinstance(budget, str):
            budget = str(budget)
        rid = payload.get("id", stem) or stem
        if not isinstance(rid, str):
            rid = str(rid)
        rows.append({
            "unreadable": False,
            "id": rid,
            "range": _short_range(payload.get("range", "")),
            "scope": scope,
            "status": str(payload.get("status", "")),
            "files": nfiles,
            "minutes": minutes,
            "calls": ncalls,
            "tokens": payload.get("tokens") if isinstance(payload.get("tokens"), dict) else None,
            "critical": crit,
            "major": major,
            "minor": minor,
            "tests": tests,
            "docs": docs,
            "other": other,
            "budget": budget,
            "titles": titles,
        })
    return rows


def _css():
    return (
        ":root{color-scheme:light dark}"
        "body{font-family:sans-serif;margin:1rem auto;max-width:70rem;"
        "padding:0 1rem;line-height:1.4;background:#fff;color:#111}"
        "table{border-collapse:collapse;width:100%;font-size:.85rem}"
        "th,td{border:1px solid #999;padding:.25rem .5rem;text-align:left;"
        "vertical-align:top;white-space:nowrap}"
        "td.wrap{white-space:normal}"
        ".tbl{overflow-x:auto}"
        "code{background:#eee;padding:0 .3em;border-radius:.25em}"
        ".cmd{margin:.25rem 0}"
        "button.copy{margin-left:.5rem;cursor:pointer}"
        "@media (prefers-color-scheme:dark){"
        "body{background:#111;color:#eee}"
        "th,td{border-color:#555}"
        "code{background:#222}"
        "a{color:#8ab4f8}"
        "button.copy{background:#222;color:#eee;border:1px solid #555}}"
    )


def _copy_script():
    return (
        "<script>(function(){function t(n,e){if(navigator.clipboard&&"
        "navigator.clipboard.writeText){navigator.clipboard.writeText(n);"
        "return}var o=document.createElement(\"textarea\");o.value=n;"
        "document.body.appendChild(o);o.select();try{document.execCommand"
        "(\"copy\")}catch(e){}document.body.removeChild(o)}"
        "document.querySelectorAll(\"button.copy\").forEach(function(n){"
        "n.addEventListener(\"click\",function(){t(n.getAttribute"
        "(\"data-cmd\")||\"\")})})})();</script>"
    )


def build_page(root, limit=30) -> str:
    """Build the one-page status HTML for the shadow repo at ``root``."""
    root = Path(root)
    options = config_mod.describe(root)
    reviews = _read_reviews(root, limit)
    reviewed = sum(1 for row in reviews
                   if not row.get("unreadable") and row.get("status") == "reviewed")
    skipped = sum(1 for row in reviews
                  if not row.get("unreadable") and row.get("status") == "skipped")
    incomplete = sum(1 for row in reviews
                     if not row.get("unreadable") and row.get("status") == "incomplete")
    total_minutes = sum(row.get("minutes", 0.0) for row in reviews
                        if not row.get("unreadable"))
    total_calls = sum(row.get("calls", 0) for row in reviews
                      if not row.get("unreadable"))
    total_crit = sum(row.get("critical", 0) for row in reviews
                     if not row.get("unreadable"))
    total_major = sum(row.get("major", 0) for row in reviews
                      if not row.get("unreadable"))
    total_minor = sum(row.get("minor", 0) for row in reviews
                      if not row.get("unreadable"))
    total_docs = sum(row.get("docs", 0) for row in reviews
                     if not row.get("unreadable"))
    total_tests = sum(row.get("tests", 0) for row in reviews
                      if not row.get("unreadable"))
    total_other = sum(row.get("other", 0) for row in reviews
                      if not row.get("unreadable"))
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    parts = []
    parts.append("<!DOCTYPE html>")
    parts.append('<html lang="en">')
    parts.append("<head>")
    parts.append('<meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    parts.append("<title>radarhound page &mdash; %s</title>"
                 % html.escape(root.name))
    parts.append("<style>%s</style>" % _css())
    parts.append("</head>")
    parts.append("<body>")
    parts.append("<h1>radarhound page: %s</h1>" % html.escape(root.name))
    parts.append("<p>Generated %s. Reviews shown: %d "
                 "(reviewed %d, skipped %d, incomplete %d).</p>"
                 % (html.escape(generated), len(reviews),
                    reviewed, skipped, incomplete))
    parts.append("<h2>Options</h2>")
    parts.append('<div class="tbl"><table>')
    parts.append("<thead><tr><th>key</th><th>value</th><th>default</th>"
                 "<th>source</th><th>choices</th><th>what it does</th></tr></thead>")
    parts.append("<tbody>")
    for row in options:
        value = row["value"]
        default = row["default"]
        changed = row["source"] == "file" and value != default
        choices = row["choices"]
        if choices:
            choices_text = ", ".join(str(choice) for choice in choices)
        else:
            choices_text = ""
        if changed:
            source_html = '%s <span class="changed">changed</span>' % html.escape(
                str(row["source"]))
        else:
            source_html = html.escape(str(row["source"]))
        parts.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
            '<td class="wrap">%s</td></tr>'
            % (html.escape(str(row["key"])),
               html.escape(config_mod._fmt_value(value)),
               html.escape(config_mod._fmt_value(default)),
               source_html,
               html.escape(choices_text),
               html.escape(str(row["help"]))))
    parts.append("</tbody></table></div>")
    parts.append("<p>To switch a value, run one of these "
                 "(select the text or use copy):</p>")
    parts.append('<div class="cmds">')
    for row in options:
        key = str(row["key"])
        choices = row["choices"]
        if choices:
            others = [str(choice) for choice in choices
                      if choice != row["value"]]
        elif row["type"] == "bool":
            others = ["false"] if row["value"] else ["true"]
        else:
            continue
        for other in others:
            cmd = "rh config set %s %s" % (key, other)
            parts.append(
                '<div class="cmd"><code>%s</code>'
                '<button type="button" class="copy" data-cmd="%s">copy</button></div>'
                % (html.escape(cmd), html.escape(cmd, quote=True)))
    parts.append("</div>")
    parts.append("<h2>Recent runs</h2>")
    parts.append('<div class="tbl"><table>')
    parts.append("<thead><tr><th>id</th><th>range</th><th>scope</th><th>status</th>"
                 "<th>files</th><th>minutes</th><th>calls</th><th>tokens</th><th>Critical</th>"
                 "<th>Major</th><th>Minor</th><th>tests</th><th>docs</th>"
                 "<th>other</th><th>budget note</th>"
                 "</tr></thead>")
    parts.append("<tbody>")
    for row in reviews:
        if row.get("unreadable"):
            parts.append(
                '<tr><td>%s</td><td colspan="14">unreadable</td></tr>'
                % html.escape(str(row.get("id", ""))))
            continue
        if row.get("titles"):
            title_attr = ' title="%s"' % html.escape(
                "; ".join(row["titles"]), quote=True)
        else:
            title_attr = ""
        parts.append(
            '<tr%s><td><a href="%s">%s</a></td><td>%s</td><td>%s</td><td>%s</td>'
            "<td>%d</td><td>%.1f</td><td>%d</td><td>%s</td><td>%d</td><td>%d</td><td>%d</td>"
            "<td>%d</td><td>%d</td><td>%d</td>"
            '<td class="wrap">%s</td></tr>'
            % (title_attr,
               html.escape("reviews/%s.md" % row["id"], quote=True),
               html.escape(str(row["id"])),
               html.escape(str(row["range"])),
               html.escape(str(row["scope"])),
               html.escape(str(row["status"])),
               row["files"], row["minutes"], row["calls"],
               html.escape(_tokens_cell(row["tokens"])),
               row["critical"], row["major"], row["minor"],
               row["tests"], row["docs"], row["other"],
               html.escape(str(row["budget"]))))
    parts.append("</tbody></table></div>")
    token_rows = [row for row in reviews
                    if not row.get("unreadable")
                    and isinstance(row.get("tokens"), dict)]
    if token_rows:
        sum_in = sum(_tokens_counts(row.get("tokens"))[0]
                     for row in token_rows)
        sum_out = sum(_tokens_counts(row.get("tokens"))[1]
                      for row in token_rows)
        costs = [_tokens_cost(row.get("tokens")) for row in token_rows]
        costs = [cost for cost in costs if cost is not None]
        tokens_part = (" Tokens over the rows with usage: in {:,} / out {:,}"
                       .format(sum_in, sum_out))
        if costs:
            tokens_part += ", $%.2f" % sum(costs)
        tokens_part += "."
    else:
        tokens_part = ""
    parts.append("<p>Totals over the rows shown: %d runs, %.1f minutes, "
                 "%d calls, Critical %d, Major %d, Minor %d, tests %d, "
                 "docs %d, other %d.%s</p>"
                 % (len(reviews), total_minutes, total_calls,
                    total_crit, total_major, total_minor, total_tests,
                    total_docs, total_other, tokens_part))
    parts.append(_copy_script())
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts) + "\n"


def _cut(text, width):
    """Return ``text`` on one line, cut to ``width`` characters. A control
    character, such as the start of a terminal escape, becomes a space."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(text))
    text = " ".join(text.split())
    return text if len(text) <= width else text[:width - 3] + "..."


def summary(root, limit=30, runs=5) -> str:
    """Return the page in a few plain lines (#369): the options that
    differ from their default, then the newest runs (at most ``runs``,
    and at most ``limit``)."""
    root = Path(root)
    options = config_mod.describe(root)
    changed = [row for row in options if row["value"] != row["default"]]
    lines = ["options: %d of %d differ from the default%s"
             % (len(changed), len(options), ":" if changed else "")]
    for row in changed:
        lines.append("  %s = %s"
                     % (row["key"],
                        _cut(config_mod._fmt_value(row["value"]), 60)))
    try:
        count = min(max(0, int(limit)), runs)
    except (TypeError, ValueError):
        count = runs
    reviews = _read_reviews(root, count)
    if not reviews:
        lines.append("recent runs: none")
        return "\n".join(lines)
    lines.append("recent runs (newest first):")
    for row in reviews:
        if row.get("unreadable"):
            lines.append("  %s  unreadable" % _cut(row["id"], 80))
            continue
        lines.append(
            "  %s  %s, %d files, %.1f min, Critical %d, Major %d, Minor %d"
            % (_cut(row["id"], 80), _cut(row["status"], 20), row["files"],
               row["minutes"], row["critical"], row["major"],
               row["minor"]))
    return "\n".join(lines)


def write_page(root, limit=30) -> Path:
    """Write ``.radarhound/page.html`` for ``root`` and return its path."""
    root = Path(root)
    text = build_page(root, limit=limit)
    rh_dir = root / ".radarhound"
    rh_dir.mkdir(parents=True, exist_ok=True)
    target = rh_dir / "page.html"
    tmp = rh_dir / "page.html.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    fsutil.replace_retry(tmp, target)
    return target
