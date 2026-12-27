"""Find the other places of a line that a finding cites (#56).

A change often carries one defect through the same line in several files,
and the finding names only some of them. This module looks for the places
in the snapshot where a cited line stands word for word. The verifier
then says which of them have the same defect.
"""

from __future__ import annotations

import sys
from pathlib import Path

MAX_LINES = 6  # cited lines of one finding that are looked for
MAX_PLACES = 8  # a line that stands at more places is a common one
MIN_CHARS = 25
MAX_CHARS = 300
PER_CALL = 40  # lines in one git grep

# Comments, imports and declarations: the same text there does not mean
# the same defect.
_SKIP = ("#", "//", "/*", "*", "--", "<!--", "@", "import ", "from ",
         "package ", "use ", "using ", "def ", "fun ", "func ",
         "function ", "class ", "export ", "private ", "public ",
         "protected ", "override ")


def _span(finding):
    """``(path, first line, last line)`` of the finding, or None."""
    path = str(finding.get("file") or "").replace("\\", "/")
    try:
        start = int(finding.get("line_start"))
        end = int(finding.get("line_end") or start)
    except (TypeError, ValueError):
        return None
    if not path or start < 1:
        return None
    return path, start, max(start, end)


def _cited_lines(snapshot, path, start, end):
    """The first lines of the range that are worth a search."""
    from .questions import _inside_snapshot

    if not _inside_snapshot(snapshot, path):
        return []
    try:
        text = (Path(str(snapshot)) / path).read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for line in text.split("\n")[start - 1:min(end, start + MAX_LINES - 1)]:
        line = line.strip()
        if (MIN_CHARS <= len(line) <= MAX_CHARS
                and not line.startswith(_SKIP) and line not in found):
            found.append(line)
    return found


def _why(exc):
    """Why a ``git grep`` failed, without the command and its patterns."""
    code = getattr(exc, "returncode", None)
    if "timed out after" in str(exc) and code == -1:
        return "git grep timed out"
    said = (getattr(exc, "stderr", "") or "").strip().splitlines()
    if said:
        return said[0][:200]
    if code is None:
        return "git did not run"
    return "git grep failed with exit %s" % code


def _search(snapshot, lines, globs, failed=None):
    """``{line: [(path, number), ...]}`` for lines that stand as a whole
    line in a tracked file of the snapshot. A call that fails leaves its
    lines in ``failed``, with the reason; the other calls still run."""
    from .. import gitutil as gitutil_mod
    from .. import related as related_mod

    hits = {}
    for at in range(0, len(lines), PER_CALL):
        args = ["-c", "core.quotePath=false", "grep", "-n", "-I", "-F"]
        for line in lines[at:at + PER_CALL]:
            args += ["-e", line]
        try:
            out = gitutil_mod.run(
                args + ["--"] + globs, cwd=str(snapshot), timeout=60)
        except gitutil_mod.GitError as exc:
            if related_mod._is_grep_empty_error(exc):
                continue
            if failed is None:
                raise
            for line in lines[at:at + PER_CALL]:
                failed[line] = _why(exc)
            continue
        for path, number, text in related_mod._parse_grep_output(out, ""):
            hits.setdefault(text.strip(), []).append((path, number))
    return hits


def with_same_lines(findings, snapshot, cfg):
    """Copies of ``findings``. A finding in code whose cited line stands
    elsewhere in code too gets ``same_line``, a list of ``path:line``."""
    from .. import related as related_mod
    from .group import finding_kind

    findings = [dict(finding) for finding in findings]
    cited = []
    wanted = []
    globs = list(related_mod.CODE_GLOBS)
    for finding in findings:
        span = _span(finding)
        if span is None or finding_kind(span[0], cfg) != "code":
            continue
        lines = _cited_lines(snapshot, *span)
        if not lines:
            continue
        cited.append((finding, span, lines))
        wanted += [line for line in lines if line not in wanted]
        # A script or a query is no code file for the shared list.
        own = "*" + Path(span[0]).suffix
        if own != "*" and own not in globs:
            globs.append(own)
    if not wanted:
        return findings
    failed = {}
    hits = _search(snapshot, wanted, globs, failed)
    if failed:
        missed = ["%s:%d" % (path, start)
                  for _finding, (path, start, _end), lines in cited
                  if any(line in failed for line in lines)]
        more = len(missed) - 5
        print("verify: other places of the cited lines were not searched "
              "for %s%s (%s)"
              % (", ".join(missed[:5]),
                 " and %d more" % more if more > 0 else "",
                 "; ".join(sorted(set(failed.values())))),
              file=sys.stderr)
    for finding, (path, start, end), lines in cited:
        places = []
        for line in lines:
            here = [(other, number) for other, number in hits.get(line, [])
                    if not (other == path and start <= number <= end)
                    and finding_kind(other, cfg) == "code"]
            if len(here) > MAX_PLACES:
                continue
            for other, number in here:
                # A copied block counts once, not once per line.
                if not any(other == seen and abs(number - near) < MAX_LINES
                           for seen, near in places):
                    places.append((other, number))
        if places:
            finding["same_line"] = ["%s:%d" % place
                                    for place in sorted(places)]
    return findings


def outside(places, findings):
    """The ``path:line`` places that stand in none of the findings."""
    spans = [span for span in map(_span, findings) if span]
    kept = []
    for place in places:
        path, _colon, number = place.rpartition(":")
        if not any(path == own and start <= int(number) <= end
                   for own, start, end in spans):
            kept.append(place)
    return kept
