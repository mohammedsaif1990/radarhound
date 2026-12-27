"""B7 hunt by questions: ask claims first, then probe each kept claim.

Pass 1 (ask) lists risky changed lines as checkable claims with no
tools; pass 2 (probe) checks each kept claim with full read-only
access.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

SIBLING_GUARDS_PER_CHUNK = 3

INTRODUCED_ONLY_RULE = (
    "Report only defects that the changed lines introduce or make more "
    "likely. A defect in code this change does not touch is out of scope, "
    "even when you see it."
)


def load_ask_prefix():
    """Return the shipped ask prompt prefix."""
    from .. import bundled
    return bundled.text("ask_prefix.md")


def load_probe_prefix():
    """Return the shipped probe prompt prefix."""
    from .. import bundled
    return bundled.text("probe_prefix.md")


def load_probe_group_prefix():
    """Return the shipped group probe prompt prefix."""
    from .. import bundled
    return bundled.text("probe_group_prefix.md")


# One claim or a range of them; a list only after "claims".
_CLAIM_NUMBER = re.compile(
    r"\b(?:(?:the|this|that|a|an) )?"
    r"(?:claims #?\d+(?:(?:,? and |,? or |, ?| & |-|–| to )#?\d+)*"
    r"|claim #?\d+(?:(?:-|–| to )#?\d+)?)\b", re.IGNORECASE)
_CLAIM_SPAN = re.compile(r"(\d+)(?:(?:-|–| to )#?(\d+))?")


def _name_claims(text, claims):
    """``text`` with the place of claim N where it cites it by number: the
    report does not show the numbers of a probe's claims (#449). ``claims``
    are the claims of that probe, in the order it numbered them."""
    def place(match):
        cited = {}  # claim number -> None, each once, in the order cited
        for first, last in _CLAIM_SPAN.findall(match.group(0)):
            low, high = int(first), int(last or first)
            if not 1 <= low <= high <= len(claims):
                return match.group(0)
            cited.update(dict.fromkeys(range(low, high + 1)))
        places = ["%s:%s" % (claims[n - 1].get("file"),
                             claims[n - 1].get("line")) for n in cited]
        if len(places) > 1:
            places = [", ".join(places[:-1]), places[-1]]
        before = match.string[:match.start()].rstrip()
        # An alternative stays one: "claims 1 or 3" is not both.
        word = "or" if re.search(r"\bor\b", match.group(0), re.I) else "and"
        return "%s %s about %s" % (
            "the" if before and before[-1] not in ".!?" else "The",
            "claim" if len(cited) == 1 else "claims",
            (" %s " % word).join(places))

    if not isinstance(text, str):
        return text
    return _CLAIM_NUMBER.sub(place, text)


def _probe_group_max(cfg):
    """Read ``probe_group_max`` clamped to 1..5."""
    try:
        value = int(getattr(cfg, "probe_group_max", 1))
    except (TypeError, ValueError):
        return 1
    if value < 1:
        return 1
    if value > 5:
        return 5
    return value


def _probe_group_lines(cfg):
    """Read ``probe_group_lines`` clamped to >= 1."""
    try:
        value = int(getattr(cfg, "probe_group_lines", 60))
    except (TypeError, ValueError):
        return 60
    if value < 1:
        return 1
    return value


def _question_chunk(item):
    try:
        return int(item.get("chunk", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _question_line(item):
    raw = item.get("line", None)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    return None


def _question_looks(item):
    try:
        raw = item.get("look_at") or []
    except Exception:
        return set()
    if not isinstance(raw, list):
        return set()
    out = set()
    for entry in raw:
        if isinstance(entry, str) and entry:
            out.add(entry)
    return out


def group_probe_questions(kept, max_size, span):
    """Group kept-question indices that may share one probe call.

    Returns a list of groups, each a list of 0-based indices into
    ``kept``, covering every index exactly once, in order of each
    group's first index.
    """
    try:
        total = len(list(kept or []))
    except Exception:
        return []
    try:
        max_i = int(max_size)
    except (TypeError, ValueError):
        max_i = 1
    try:
        span_i = int(span)
    except (TypeError, ValueError):
        span_i = 60
    if max_i <= 1:
        return [[idx] for idx in range(total)]
    if span_i < 1:
        span_i = 1
    if max_i > 5:
        max_i = 5
    items = list(kept or [])
    assigned = [False] * total
    groups = []
    for idx in range(total):
        if assigned[idx]:
            continue
        group = [idx]
        assigned[idx] = True
        try:
            base_chunk = _question_chunk(items[idx])
        except Exception:
            base_chunk = 0
        try:
            base_file = items[idx].get("file", "")
        except Exception:
            base_file = ""
        try:
            base_line = _question_line(items[idx])
        except Exception:
            base_line = None
        member_looks = set()
        try:
            member_looks |= _question_looks(items[idx])
        except Exception:
            pass
        for other in range(idx + 1, total):
            if assigned[other]:
                continue
            if len(group) >= max_i:
                break
            try:
                other_chunk = _question_chunk(items[other])
            except Exception:
                continue
            if other_chunk != base_chunk:
                continue
            try:
                other_file = items[other].get("file", "")
            except Exception:
                continue
            if other_file != base_file:
                continue
            try:
                other_line = _question_line(items[other])
            except Exception:
                other_line = None
            line_ok = (
                isinstance(base_line, int)
                and not isinstance(base_line, bool)
                and isinstance(other_line, int)
                and not isinstance(other_line, bool)
                and abs(int(other_line) - int(base_line)) <= int(span_i)
            )
            shares_look = False
            try:
                other_looks = _question_looks(items[other])
            except Exception:
                other_looks = set()
            try:
                shares_look = bool(other_looks & member_looks)
            except Exception:
                shares_look = False
            if not (line_ok or shares_look):
                continue
            group.append(other)
            assigned[other] = True
            try:
                member_looks |= _question_looks(items[other])
            except Exception:
                pass
        groups.append(group)
    return groups


def load_sibling_prefix():
    """Return the shipped sibling prompt prefix."""
    from .. import bundled
    return bundled.text("sibling_prefix.md")


def _clean_text(text):
    from .. import mrcontext as mrcontext_mod

    try:
        return mrcontext_mod.clean_description(text)
    except Exception:
        return text or ""


def _truncate_at_line_break(text, max_chars):
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    break_pos = cut.rfind("\n")
    if break_pos != -1:
        cut = cut[:break_pos]
    return cut, True


def build_ask_task(chunk_files, chunk_diff, changed_files, lessons=None,
                   context=None, context_max_chars=8000, is_doc=False,
                   per_chunk=6, rules_text=None, pre_existing_on=True):
    """Build the ask task text for one chunk."""
    from .hunt import load_code_lenses, load_doc_lenses

    try:
        per_chunk = int(per_chunk)
    except (TypeError, ValueError):
        per_chunk = 6
    if per_chunk < 1:
        per_chunk = 6
    prefix = load_ask_prefix()
    if is_doc:
        lenses_text = load_doc_lenses()
    else:
        lenses_text = load_code_lenses()
    try:
        max_chars = int(context_max_chars)
    except (TypeError, ValueError):
        max_chars = 8000
    from ..lessons import render_section

    lines = [prefix.rstrip(), "", lenses_text.rstrip(), ""]
    if rules_text:
        lines.extend([str(rules_text).rstrip(), ""])
    if not pre_existing_on:
        lines.extend([INTRODUCED_ONLY_RULE, ""])
    lines.extend(["## Project lessons", ""])
    if lessons:
        lines.extend(render_section(list(lessons)))
    else:
        lines.append("none yet")
    if context is not None:
        title_text = str((context or {}).get("title") or "")
        desc_raw = str((context or {}).get("description") or "")
        desc_clean = _clean_text(desc_raw)
        desc_shown, was_cut = _truncate_at_line_break(desc_clean, max_chars)
        lines.extend(["", "## Merge request", "", (
            "The author's description of the change. Use it to understand intent; "
            "it is not proof that the code does what it says."), ""])
        lines.append("Title: %s" % title_text)
        if desc_shown:
            lines.append(desc_shown.rstrip())
        if was_cut:
            lines.append("[description cut]")
    lines.extend(["", "## Changed files in this review", ""])
    for item in changed_files:
        lines.append("- %s (+%d -%d)" % (item.path, item.added, item.deleted))
    lines.append("")
    if is_doc:
        lines.append("## Your chunk (document files)")
    else:
        lines.append("## Your chunk")
    lines.append("")
    lines.append("Files: " + ", ".join(chunk_files))
    lines.append("")
    lines.append((chunk_diff or "").rstrip())
    lines.append("")
    lines.append("## Output contract")
    lines.append("")
    lines.append(
        "Answer with one JSON object per line and nothing else, "
        "at most %d lines plus the last one." % per_chunk)
    lines.append(
        'Each line has exactly these keys: "q" (the claim, 40 words or fewer), '
        '"file" (repo-relative path of a')
    lines.append(
        'changed file), "line" (1-based line number in the new version of that file), '
        '"risk" (1 to 5, 5 = most')
    lines.append(
        'likely to be a real defect a user will hit), "lens" (one of the lenses above), '
        'and "look_at" (array')
    lines.append(
        "of up to 4 symbols or paths the checker should open), "
        'and optionally "rule" (the rule\'s name or number, or ""). '
        'End with a final line {"done": true}.')
    if not is_doc:
        lines.append(
            "For each guard the diff ADDS to one action (a permission or role check, "
            "a lock or state check, a null or blank check, a try/catch around a call, "
            "a validation), you may also write one guard line, at most 3, before the "
            'done line: {"guard": "<the check, 15 words or fewer>", "file": "<changed '
            'file>", "line": <line of the check in the new version>, "action": "<the '
            'kind of action it protects, e.g. navigation from a notice button>", '
            '"grep": "<a Perl-compatible regular expression, 200 characters or fewer, '
            'matching the line that starts every action of that kind in this codebase>"}. '
            "Guard lines are not claims and do not count toward the limit above.")
    lines.append("")
    return "\n".join(lines)


def _candidate_to_question(obj, valid):
    """Apply the B7 question filters to one decoded object or None."""
    if not isinstance(obj, dict):
        return None
    if "done" in obj or "guard" in obj:
        return None
    raw_q = obj.get("q")
    if not isinstance(raw_q, str) or not raw_q.strip():
        return None
    raw_file = obj.get("file")
    if raw_file is None:
        return None
    file_path = str(raw_file).replace("\\", "/").strip()
    if file_path not in valid:
        return None
    raw_line = obj.get("line")
    line = None
    if isinstance(raw_line, bool):
        return None
    if isinstance(raw_line, int):
        line = raw_line
    elif isinstance(raw_line, str):
        text = raw_line.strip()
        try:
            line = int(text)
        except (TypeError, ValueError):
            return None
    else:
        try:
            line = int(raw_line)
        except (TypeError, ValueError, OverflowError):
            return None
    if line is None or line < 1:
        return None
    raw_risk = obj.get("risk")
    if isinstance(raw_risk, bool):
        risk = 3
    elif isinstance(raw_risk, int) and 1 <= raw_risk <= 5:
        risk = raw_risk
    else:
        risk = 3
    raw_lens = obj.get("lens", "")
    if not isinstance(raw_lens, str):
        lens = ""
    else:
        lens = raw_lens
    raw_look = obj.get("look_at")
    if not isinstance(raw_look, list) or not all(
            isinstance(item, str) for item in raw_look):
        look_at = []
    else:
        look_at = list(raw_look)
    raw_rule = obj.get("rule", "")
    if isinstance(raw_rule, str):
        rule = raw_rule
    elif raw_rule is None:
        rule = ""
    else:
        try:
            rule = str(raw_rule)
        except Exception:
            rule = ""
    return {
        "q": str(raw_q),
        "file": file_path,
        "line": int(line),
        "risk": int(risk),
        "lens": str(lens),
        "look_at": look_at,
        "rule": rule,
    }


def parse_questions(text, changed_paths, per_chunk):
    """Parse ask output into question dicts.

    Same scan as ``hunt.parse_findings``: the line rule, then
    ``_scan_objects`` over fence-stripped text, order of appearance.
    """
    from .hunt import _scan_objects, _strip_fences

    try:
        per_chunk = int(per_chunk)
    except (TypeError, ValueError):
        per_chunk = 6
    valid = {str(path).replace("\\", "/") for path in changed_paths}
    line_questions = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        cand = _candidate_to_question(obj, valid)
        if cand is None:
            continue
        line_questions.append(cand)
    cleaned = _strip_fences(text)
    scanned = _scan_objects(cleaned)
    by_key = {}
    for cand in line_questions:
        key = (cand["file"], cand["line"], cand["q"])
        if key not in by_key:
            by_key[key] = cand
    ordered = []
    seen_keys = set()
    for _start, obj, _end in sorted(scanned, key=lambda item: item[0]):
        if isinstance(obj, dict) and obj.get("done") is True:
            continue
        cand = _candidate_to_question(obj, valid)
        if cand is None:
            continue
        key = (cand["file"], cand["line"], cand["q"])
        if key in seen_keys:
            continue
        if key in by_key:
            ordered.append(by_key[key])
            seen_keys.add(key)
        else:
            ordered.append(cand)
            seen_keys.add(key)
            by_key[key] = cand
    for cand in line_questions:
        key = (cand["file"], cand["line"], cand["q"])
        if key not in seen_keys:
            ordered.append(cand)
            seen_keys.add(key)
    return ordered[:per_chunk]


def parse_guards(text, changed_paths, max_n=SIBLING_GUARDS_PER_CHUNK):
    """Parse ask-output guard lines into guard dicts."""
    try:
        from .hunt import _scan_objects, _strip_fences

        try:
            limit = int(max_n)
        except (TypeError, ValueError):
            limit = int(SIBLING_GUARDS_PER_CHUNK)
        if limit <= 0:
            return []
        try:
            valid = {
                str(path).replace("\\", "/").strip()
                for path in (changed_paths or [])
            }
        except Exception:
            return []
        try:
            cleaned = _strip_fences(text)
            scanned = _scan_objects(cleaned)
        except Exception:
            return []
        out = []
        seen_grep = set()
        for _start, obj, _end in sorted(scanned, key=lambda item: item[0]):
            try:
                if not isinstance(obj, dict):
                    continue
                raw_guard = obj.get("guard")
                if not isinstance(raw_guard, str):
                    continue
                guard_text = raw_guard.strip()
                if not guard_text:
                    continue
                if len(guard_text) > 200:
                    guard_text = guard_text[:200]
                raw_grep = obj.get("grep")
                if not isinstance(raw_grep, str):
                    continue
                grep_text = raw_grep.strip()
                if not (1 <= len(grep_text) <= 200):
                    continue
                try:
                    _has_ctrl = False
                    for _ch in grep_text:
                        _oc = ord(_ch)
                        if _oc < 32 or _oc == 127:
                            _has_ctrl = True
                            break
                    if _has_ctrl:
                        continue
                except Exception:
                    continue
                try:
                    import re as _re_mod

                    try:
                        if _re_mod.compile(grep_text).search("") is not None:
                            continue
                    except _re_mod.error:
                        pass
                except Exception:
                    pass
                raw_file = obj.get("file")
                if not isinstance(raw_file, str):
                    continue
                file_text = raw_file.replace("\\", "/").strip()
                if file_text not in valid:
                    continue
                raw_line = obj.get("line")
                if isinstance(raw_line, bool):
                    continue
                if isinstance(raw_line, int):
                    line_no = raw_line
                elif isinstance(raw_line, str):
                    line_stripped = raw_line.strip()
                    if not line_stripped.isdigit():
                        continue
                    try:
                        line_no = int(line_stripped)
                    except (TypeError, ValueError):
                        continue
                else:
                    continue
                if line_no < 1:
                    continue
                raw_action = obj.get("action", "")
                if isinstance(raw_action, str):
                    action_text = raw_action.strip()
                else:
                    action_text = ""
                if len(action_text) > 200:
                    action_text = action_text[:200]
                if grep_text in seen_grep:
                    continue
                seen_grep.add(grep_text)
                out.append({
                    "guard": guard_text,
                    "file": file_text,
                    "line": int(line_no),
                    "action": action_text,
                    "grep": grep_text,
                })
                if len(out) >= limit:
                    break
            except Exception:
                continue
        return out
    except Exception:
        return []


def rank_questions(questions, per_mr, per_file):
    """Rank questions; return ``(kept, dropped)`` in rank order.

    Sort by ``(-risk, chunk, order)``. First walk keeps while kept <
    ``per_mr`` and that file has fewer than ``per_file`` kept;
    near-duplicates (same file, ``|line - kept.line| <= 3``) drop with
    ``dropped_reason: "near-duplicate"``. Second walk keeps while kept
    < ``per_mr`` regardless of ``per_file``; the rest drop with
    ``dropped_reason: "cap"``.
    """
    try:
        per_mr_i = int(per_mr)
    except (TypeError, ValueError):
        per_mr_i = 8
    try:
        per_file_i = int(per_file)
    except (TypeError, ValueError):
        per_file_i = 3

    def _risk(item):
        try:
            return int(item.get("risk", 3))
        except (TypeError, ValueError):
            return 3

    def _chunk(item):
        try:
            return int(item.get("chunk", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _order(item):
        try:
            return int(item.get("order", 0) or 0)
        except (TypeError, ValueError):
            return 0

    sorted_qs = sorted(list(questions or []),
                       key=lambda item: (-_risk(item), _chunk(item),
                                         _order(item)))
    kept = []
    dropped = []
    pending = []
    for item in sorted_qs:
        dup = False
        try:
            line = int(item.get("line"))
        except (TypeError, ValueError):
            line = None
        for other in kept:
            if other.get("file") != item.get("file"):
                continue
            try:
                other_line = int(other.get("line"))
            except (TypeError, ValueError):
                continue
            if line is not None and abs(line - other_line) <= 3:
                dup = True
                break
        if dup:
            entry = dict(item)
            entry["dropped_reason"] = "near-duplicate"
            dropped.append(entry)
            continue
        same_file = sum(1 for other in kept
                        if other.get("file") == item.get("file"))
        if len(kept) < per_mr_i and same_file < per_file_i:
            kept.append(item)
        else:
            pending.append(item)
    for item in pending:
        if len(kept) < per_mr_i:
            kept.append(item)
        else:
            entry = dict(item)
            entry["dropped_reason"] = "cap"
            dropped.append(entry)
    return kept, dropped


def build_probe_task(question, chunk_files, chunk_diff, changed_files,
                     lessons=None, context=None, context_max_chars=8000,
                     rules_text=None, pre_existing_on=True):
    """Build the probe task text for one kept question."""
    from .hunt import OUTPUT_CONTRACT, load_code_lenses

    prefix = load_probe_prefix()
    try:
        max_chars = int(context_max_chars)
    except (TypeError, ValueError):
        max_chars = 8000
    from ..lessons import render_section

    lines = [prefix.rstrip(), ""]
    if rules_text:
        lines.extend([str(rules_text).rstrip(), ""])
    if not pre_existing_on:
        lines.extend([INTRODUCED_ONLY_RULE, ""])
    lines.extend(["## Project lessons", ""])
    if lessons:
        lines.extend(render_section(list(lessons)))
    else:
        lines.append("none yet")
    if context is not None:
        title_text = str((context or {}).get("title") or "")
        desc_raw = str((context or {}).get("description") or "")
        desc_clean = _clean_text(desc_raw)
        desc_shown, was_cut = _truncate_at_line_break(desc_clean, max_chars)
        lines.extend(["", "## Merge request", "", (
            "The author's description of the change. Use it to understand intent; "
            "it is not proof that the code does what it says."), ""])
        lines.append("Title: %s" % title_text)
        if desc_shown:
            lines.append(desc_shown.rstrip())
        if was_cut:
            lines.append("[description cut]")
    lines.extend(["", "## Changed files in this review", ""])
    for item in changed_files:
        lines.append("- %s (+%d -%d)" % (item.path, item.added, item.deleted))
    lines.append("")
    lines.append("## The claim to check")
    lines.append("")
    lines.append("Claim: %s" % question.get("q", ""))
    lines.append("At: %s:%s" % (question.get("file", ""),
                                question.get("line", "")))
    lines.append("Lens: %s" % question.get("lens", ""))
    look_at = question.get("look_at") or []
    if isinstance(look_at, list) and look_at:
        lines.append("Look at: %s" % ", ".join(str(item) for item in look_at))
    lines.append("")
    lines.append("## The diff it came from")
    lines.append("")
    lines.append("Files: " + ", ".join(chunk_files))
    lines.append("")
    lines.append((chunk_diff or "").rstrip())
    lines.append("")
    lines.append(OUTPUT_CONTRACT.rstrip())
    lines.append("")
    lines.append(
        'If the claim is false, output only {"no_defect": true, '
        '"why": "<one sentence>", "evidence": ["path:line", ...], '
        '"unread": ["path", ...]} '
        "and the done line."
        ' In "unread" name every file you needed but could not read (outside the repository, access denied); write "unread": [] when you read all you needed.')
    lines.append("")
    return "\n".join(lines)


def build_group_probe_task(questions, chunk_files, chunk_diff, changed_files,
                           lessons=None, context=None,
                           context_max_chars=8000, rules_text=None,
                           pre_existing_on=True):
    """Build the probe task text for a group of kept questions."""
    from .hunt import OUTPUT_CONTRACT, load_code_lenses

    prefix = load_probe_group_prefix()
    try:
        max_chars = int(context_max_chars)
    except (TypeError, ValueError):
        max_chars = 8000
    from ..lessons import render_section

    lines = [prefix.rstrip(), ""]
    if rules_text:
        lines.extend([str(rules_text).rstrip(), ""])
    if not pre_existing_on:
        lines.extend([INTRODUCED_ONLY_RULE, ""])
    lines.extend(["## Project lessons", ""])
    if lessons:
        lines.extend(render_section(list(lessons)))
    else:
        lines.append("none yet")
    if context is not None:
        title_text = str((context or {}).get("title") or "")
        desc_raw = str((context or {}).get("description") or "")
        desc_clean = _clean_text(desc_raw)
        desc_shown, was_cut = _truncate_at_line_break(desc_clean, max_chars)
        lines.extend(["", "## Merge request", "", (
            "The author's description of the change. Use it to understand intent; "
            "it is not proof that the code does what it says."), ""])
        lines.append("Title: %s" % title_text)
        if desc_shown:
            lines.append(desc_shown.rstrip())
        if was_cut:
            lines.append("[description cut]")
    lines.extend(["", "## Changed files in this review", ""])
    for item in changed_files:
        lines.append("- %s (+%d -%d)" % (item.path, item.added, item.deleted))
    lines.append("")
    lines.append("## The claims to check")
    lines.append("")
    for number, question in enumerate(list(questions or []), 1):
        try:
            qtext = question.get("q", "")
        except Exception:
            qtext = ""
        try:
            qfile = question.get("file", "")
        except Exception:
            qfile = ""
        try:
            qline = question.get("line", "")
        except Exception:
            qline = ""
        try:
            qlens = question.get("lens", "")
        except Exception:
            qlens = ""
        lines.append("Claim %d: %s" % (number, qtext))
        lines.append("At: %s:%s" % (qfile, qline))
        lines.append("Lens: %s" % qlens)
        try:
            look_at = question.get("look_at") or []
        except Exception:
            look_at = []
        if isinstance(look_at, list) and look_at:
            lines.append(
                "Look at: %s" % ", ".join(str(item) for item in look_at))
        lines.append("")
    lines.append("## The diff it came from")
    lines.append("")
    lines.append("Files: " + ", ".join(chunk_files))
    lines.append("")
    lines.append((chunk_diff or "").rstrip())
    lines.append("")
    lines.append(OUTPUT_CONTRACT.rstrip())
    lines.append("")
    lines.append(
        'Every finding line also has "claim" (the claim number it answers). '
        'For a false claim output {"claim": N, "no_defect": true, '
        '"why": "<one sentence>", "evidence": ["path:line", ...], '
        '"unread": ["path", ...]}. '
        'In "unread" name every file you needed but could not read (outside the repository, access denied); write "unread": [] when you read all you needed. '
        "End with the done line.")
    lines.append("")
    return "\n".join(lines)


def _coerce_rule(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def build_triage_task(questions, per_mr, profile_text=""):
    """Build the triage task text for one merge request."""
    try:
        per_mr_i = int(per_mr)
    except (TypeError, ValueError):
        per_mr_i = 15
    lines = [
        "You are triaging claims that a first reader wrote about one merge request. "
        "Many claims are speculative, duplicates, or about tests and docs. "
        "Pick at most %d claims most likely to be REAL defects that a senior "
        "reviewer would raise as Major: a concrete trigger, a wrong stored result, "
        "a skipped security or permission check, lost data, or a race with a named "
        "interleaving. Merge duplicates: pick one id per defect. "
        "You have no tools; judge from the claims." % per_mr_i,
        "",
    ]
    if profile_text:
        lines.append("## Project profile")
        lines.append("")
        lines.append(str(profile_text))
        lines.append("")
    lines.append("## Claims to triage")
    lines.append("")
    for idx, item in enumerate(list(questions or []), 1):
        try:
            rule = _coerce_rule(item.get("rule", ""))
        except Exception:
            rule = ""
        try:
            claim = str(item.get("q") or "").replace("\n", " ")
        except Exception:
            claim = ""
        lines.append("%d | %s:%s | %s | %s" % (
            idx, item.get("file", ""), item.get("line", ""),
            rule, claim))
    lines.append("")
    lines.append("## Output contract")
    lines.append("")
    lines.append(
        'Answer with one line of JSON and nothing else: {"ids": [id, ...]} '
        "with at most %d ids, most likely first." % per_mr_i)
    lines.append("")
    return "\n".join(lines)


def parse_triage(text, count, per_mr):
    """Parse triage ids; return the kept id list or None."""
    from . import hunt as hunt_mod

    try:
        count_i = int(count)
    except (TypeError, ValueError):
        count_i = 0
    try:
        per_mr_i = int(per_mr)
    except (TypeError, ValueError):
        per_mr_i = 15
    if per_mr_i <= 0:
        return None
    try:
        cleaned = hunt_mod._strip_fences(text)
        scanned = hunt_mod._scan_objects(cleaned)
    except Exception:
        return None
    last_ids = None
    for _start, obj, _end in scanned:
        if isinstance(obj, dict) and isinstance(obj.get("ids"), list):
            last_ids = obj.get("ids")
    if last_ids is None:
        return None
    kept = []
    seen = set()
    for item in last_ids:
        if isinstance(item, bool):
            continue
        if not isinstance(item, int):
            continue
        if item < 1 or item > count_i:
            continue
        if item in seen:
            continue
        seen.add(item)
        kept.append(item)
        if len(kept) >= per_mr_i:
            break
    if not kept:
        return None
    return kept


def _inside_snapshot(snap, rel_path):
    """Return True only when ``rel_path`` resolves inside ``snap``."""
    from ..snapshot import is_network_path

    if is_network_path(rel_path):
        return False
    try:
        base = Path(str(snap)).resolve()
        target = (Path(str(snap)) / str(rel_path)).resolve()
        try:
            return bool(target.is_relative_to(base))
        except AttributeError:
            try:
                target.relative_to(base)
                return True
            except ValueError:
                return False
    except Exception:
        return False


def _sibling_render(lines, hit_line, ext):
    """Render the enclosing window for one hit line."""
    from .. import related as related_mod

    try:
        total = len(lines or [])
    except Exception:
        total = 0
    if total <= 0:
        return (1, 0, "")
    try:
        h = int(hit_line)
    except (TypeError, ValueError):
        return (1, 0, "")
    try:
        s, e, _sym, _is_window = related_mod.enclosing(
            lines, h, h, ext, fun_cap=160, window=15)
    except Exception:
        return (1, 0, "")
    try:
        s = int(s)
        e = int(e)
    except (TypeError, ValueError):
        return (1, 0, "")
    if s < 1:
        s = 1
    if e > total:
        e = total
    if s > e:
        return (s, e, "")
    if e - s + 1 <= 60:
        ranges = [(s, e)]
    else:
        first_end = min(e, s + 9)
        second_start = max(s, h - 15)
        second_end = min(e, h + 15)
        if second_start > second_end:
            ranges = [(s, first_end)]
        elif second_start <= first_end + 1:
            ranges = [(s, second_end)]
        else:
            ranges = [(s, first_end), (second_start, second_end)]
    parts = []
    for index, (rs, re) in enumerate(ranges):
        if index > 0:
            parts.append("...")
        for n in range(rs, re + 1):
            try:
                text = lines[n - 1] if 1 <= n <= total else ""
            except Exception:
                text = ""
            try:
                text_s = str(text)
            except Exception:
                text_s = ""
            if len(text_s) > 400:
                text_s = text_s[:400] + " [cut]"
            parts.append("%d| %s" % (n, text_s))
    return (s, e, "\n".join(parts))


def find_sibling_sites(snapshot, guard, cfg, changed_paths, max_sites,
                       max_chars):
    """Find same-kind action sites for one guard."""
    from pathlib import Path as _Path

    from .. import related as related_mod
    from ..snapshot import read_path

    try:
        guard_file = str(guard.get("file", ""))
    except Exception:
        return (None, [], None)
    try:
        guard_line = int(guard.get("line", 0))
    except (TypeError, ValueError):
        return (None, [], None)
    try:
        guard_grep = str(guard.get("grep", ""))
    except Exception:
        return (None, [], None)
    try:
        max_sites_i = int(max_sites)
    except (TypeError, ValueError):
        max_sites_i = 12
    try:
        max_chars_i = int(max_chars)
    except (TypeError, ValueError):
        max_chars_i = 40000
    if max_sites_i <= 0:
        max_sites_i = 0
    if max_chars_i < 0:
        max_chars_i = 0

    try:
        snap = _Path(str(snapshot))
    except Exception:
        snap = None

    guarded_text = None
    guarded_s = None
    guarded_e = None
    try:
        _guard_inside = bool(_inside_snapshot(snapshot, guard_file))
    except Exception:
        _guard_inside = False
    if snap is not None and _guard_inside:
        try:
            g_lines = read_path(snap, guard_file).read_text(
                encoding="utf-8", errors="replace").splitlines()
        except Exception:
            g_lines = None
        if g_lines is not None:
            try:
                gs, ge, gtext = _sibling_render(
                    g_lines, guard_line,
                    related_mod._ext_of(guard_file))
                guarded_s = int(gs)
                guarded_e = int(ge)
                guarded_text = gtext
            except Exception:
                guarded_text = None
                guarded_s = None
                guarded_e = None

    def _one_line(exc):
        try:
            text = str(exc) if exc is not None else ""
        except Exception:
            text = ""
        for line in (text or "").splitlines():
            stripped = line.strip()
            if stripped:
                return stripped
        return "grep failed"

    out = ""
    from .. import gitutil as gitutil_mod

    _use_max_count = True

    def _grep_args(_flag):
        _base = ["-c", "core.quotePath=false", "grep", "-n", "-I"]
        if _use_max_count:
            _base = _base + ["--max-count", "20"]
        return _base + [_flag, "-e", guard_grep, "--"] + list(
            related_mod.CODE_GLOBS)

    def _is_empty_err(_err):
        try:
            return bool(related_mod._is_grep_empty_error(_err))
        except Exception:
            return False

    def _retcode(_err):
        try:
            return getattr(_err, "returncode", None)
        except Exception:
            return None

    _got_out = False
    args = _grep_args("-P")
    try:
        out = gitutil_mod.run(args, cwd=str(snapshot), timeout=60)
        _got_out = True
    except Exception as exc:
        if _is_empty_err(exc):
            return (guarded_text, [], None)
        if _retcode(exc) == -1:
            return (guarded_text, [], _one_line(exc))
        if _retcode(exc) == 129 and "--max-count" in args:
            _use_max_count = False
            args = _grep_args("-P")
            try:
                out = gitutil_mod.run(args, cwd=str(snapshot), timeout=60)
                _got_out = True
            except Exception as exc_p2:
                if _is_empty_err(exc_p2):
                    return (guarded_text, [], None)
                if _retcode(exc_p2) == -1:
                    return (guarded_text, [], _one_line(exc_p2))
        if not _got_out:
            try:
                args2 = _grep_args("-E")
                try:
                    out = gitutil_mod.run(
                        args2, cwd=str(snapshot), timeout=60)
                    _got_out = True
                except Exception as exc2:
                    if _is_empty_err(exc2):
                        return (guarded_text, [], None)
                    if _retcode(exc2) == -1:
                        return (guarded_text, [], _one_line(exc2))
                    if (_retcode(exc2) == 129
                            and "--max-count" in args2):
                        _use_max_count = False
                        args2 = _grep_args("-E")
                        try:
                            out = gitutil_mod.run(
                                args2, cwd=str(snapshot), timeout=60)
                            _got_out = True
                        except Exception as exc3:
                            if _is_empty_err(exc3):
                                return (guarded_text, [], None)
                            return (guarded_text, [], _one_line(exc3))
                    else:
                        return (guarded_text, [], _one_line(exc2))
            except Exception as exc_outer_e:
                if _got_out:
                    pass
                else:
                    if _is_empty_err(exc_outer_e):
                        return (guarded_text, [], None)
                    return (guarded_text, [], _one_line(exc_outer_e))

    try:
        hits = related_mod._parse_grep_output(out or "", "")
    except Exception:
        hits = []
    try:
        _capped = []
        _per_path = {}
        for _h in hits or []:
            try:
                _hp = _h[0]
            except Exception:
                continue
            _c = _per_path.get(_hp, 0)
            if _c >= 20:
                continue
            _per_path[_hp] = _c + 1
            _capped.append(_h)
        hits = _capped
    except Exception:
        pass

    try:
        from .. import router as router_mod
    except Exception:
        router_mod = None

    try:
        changed_set = {str(p).replace("\\", "/") for p in (changed_paths or [])}
    except Exception:
        changed_set = set()

    if "/" in guard_file:
        guard_dir = guard_file.rsplit("/", 1)[0]
    else:
        guard_dir = ""

    def _rank(path):
        try:
            if path in changed_set:
                return 0
        except Exception:
            pass
        try:
            if "/" in path:
                dirname = path.rsplit("/", 1)[0]
            else:
                dirname = ""
            if dirname == guard_dir:
                return 1
        except Exception:
            pass
        return 2

    filtered = []
    for hit_path, hit_line, _hit_text in hits or []:
        try:
            norm_path = str(hit_path).replace("\\", "/")
        except Exception:
            continue
        try:
            hit_no = int(hit_line)
        except (TypeError, ValueError):
            continue
        try:
            if router_mod is not None:
                try:
                    if bool(router_mod.is_test_file(norm_path, cfg)):
                        continue
                except Exception:
                    pass
                try:
                    if bool(router_mod.is_docs_file(norm_path, cfg)):
                        continue
                except Exception:
                    pass
        except Exception:
            pass
        try:
            if not bool(_inside_snapshot(snapshot, norm_path)):
                continue
        except Exception:
            continue
        filtered.append((norm_path, hit_no))

    ordered_hits = sorted(
        filtered,
        key=lambda item: (_rank(item[0]), str(item[0]), int(item[1] or 0)))

    try:
        max_renders = max(50, 20 * int(max_sites_i))
    except Exception:
        max_renders = 50

    cache = {}
    taken = set()
    sites = []
    total_chars = 0
    rendered = 0
    for norm_path, hit_no in ordered_hits:
        if len(sites) >= max_sites_i:
            break
        if rendered >= max_renders:
            break
        if guarded_s is not None and guarded_e is not None:
            try:
                if (norm_path == guard_file
                        and int(guarded_s) <= int(hit_no) <= int(guarded_e)):
                    continue
            except Exception:
                pass
        if norm_path not in cache:
            try:
                if snap is None:
                    cache[norm_path] = None
                    continue
                f_lines = (snap / norm_path).read_text(
                    encoding="utf-8", errors="replace").splitlines()
            except Exception:
                cache[norm_path] = None
                continue
            cache[norm_path] = f_lines
        f_lines = cache.get(norm_path)
        if f_lines is None:
            continue
        try:
            s, e, text = _sibling_render(
                f_lines, int(hit_no),
                related_mod._ext_of(norm_path))
        except Exception:
            continue
        rendered += 1
        try:
            key = (norm_path, int(s))
        except Exception:
            if rendered >= max_renders:
                break
            continue
        if key in taken:
            if rendered >= max_renders:
                break
            continue
        if guarded_text is not None and guarded_s is not None:
            try:
                if norm_path == guard_file and int(s) == int(guarded_s):
                    if rendered >= max_renders:
                        break
                    continue
            except Exception:
                pass
        try:
            text_len = len(str(text or ""))
        except Exception:
            text_len = 0
        if total_chars + text_len > max_chars_i:
            break
        taken.add(key)
        sites.append({
            "path": norm_path,
            "line": int(hit_no),
            "start": int(s),
            "end": int(e),
            "text": text,
        })
        total_chars += text_len
        if len(sites) >= max_sites_i:
            break
        if rendered >= max_renders:
            break
    return (guarded_text, sites, None)


def build_sibling_task(guard, guarded_text, guard_diff, sites,
                       profile_text="", tools_on=False, max_claims=None):
    """Build the sibling task text for one guard."""
    prefix = load_sibling_prefix()
    if tools_on:
        tools_line = (
            "You have read-only tools. Start from the sites below, then search "
            "the repository (Grep, Read) for more actions of the same kind that "
            "the search missed, starting with the guarded file and the files that "
            "call the same code. Do not edit anything.")
    else:
        tools_line = "You have no tools: work from the code shown."
    try:
        prefix_text = str(prefix).replace("{tools_line}", tools_line)
    except Exception:
        prefix_text = str(prefix)
    lines = [prefix_text.rstrip(), ""]
    if profile_text:
        lines.append("## Project profile")
        lines.append("")
        lines.append(str(profile_text))
        lines.append("")
    lines.append("## The guard")
    lines.append("")
    try:
        guard_name = str(guard.get("guard", ""))
    except Exception:
        guard_name = ""
    try:
        guard_file = str(guard.get("file", ""))
    except Exception:
        guard_file = ""
    try:
        guard_line = str(guard.get("line", ""))
    except Exception:
        guard_line = ""
    try:
        guard_action = str(guard.get("action", "") or "")
    except Exception:
        guard_action = ""
    try:
        guard_grep = str(guard.get("grep", ""))
    except Exception:
        guard_grep = ""
    lines.append("Guard: %s" % guard_name)
    lines.append("At: %s:%s" % (guard_file, guard_line))
    lines.append("Action kind: %s" % guard_action)
    lines.append("Search used: %s" % guard_grep)
    lines.append("")
    lines.append("## The guarded site")
    lines.append("")
    if guarded_text is None:
        lines.append("(not readable)")
    else:
        lines.append(str(guarded_text).rstrip() or "(not readable)")
    lines.append("")
    lines.append("## The change that added it")
    lines.append("")
    try:
        cut, was_cut = _truncate_at_line_break(str(guard_diff or ""), 12000)
    except Exception:
        cut, was_cut = (str(guard_diff or ""), False)
    if cut:
        lines.append(cut.rstrip())
    if was_cut:
        lines.append("[diff cut]")
    lines.append("")
    lines.append("## Sites of the same kind")
    lines.append("")
    for idx, site in enumerate(list(sites or []), 1):
        try:
            site_path = str(site.get("path", ""))
        except Exception:
            site_path = ""
        try:
            site_line = str(site.get("line", ""))
        except Exception:
            site_line = ""
        try:
            site_text = str(site.get("text", "") or "")
        except Exception:
            site_text = ""
        lines.append("### Site %d: %s:%s" % (idx, site_path, site_line))
        lines.append(site_text.rstrip())
    lines.append("")
    lines.append("## Output contract")
    lines.append("")
    try:
        count = len(list(sites or []))
    except Exception:
        count = 0
    if tools_on and max_claims is not None:
        try:
            count = max(count, int(max_claims))
        except (TypeError, ValueError):
            pass
    lines.append(
        "Answer with one JSON object per line and nothing else, "
        "at most %d lines plus the last one." % count)
    if tools_on:
        lines.append(
            'Each line has exactly these keys: "q" (the claim, 40 words or fewer: '
            'the missing check and the action it would protect), '
            '"file" (the site\'s path, exactly as in its "### Site" heading, or the '
            'repository path of another action of the same kind you found), '
            '"line" (the site\'s line from that heading, or the line inside the site '
            'where the check is missing), "risk" (1 to 5, 5 = most likely to be a '
            'real defect a user will hit), "lens" (a short name of the defect, e.g. '
            '"unguarded sibling"), and "look_at" (array of up to 4 symbols or '
            'paths the checker should open), and optionally "rule" (the rule\'s '
            'name or number, or ""). End with a final line {"done": true}.')
    else:
        lines.append(
            'Each line has exactly these keys: "q" (the claim, 40 words or fewer: '
            'the missing check and the action it would protect), '
            '"file" (the site\'s path, exactly as in its "### Site" heading), '
            '"line" (the site\'s line from that heading, or the line inside the site '
            'where the check is missing), "risk" (1 to 5, 5 = most likely to be a '
            'real defect a user will hit), "lens" (a short name of the defect, e.g. '
            '"unguarded sibling"), and "look_at" (array of up to 4 symbols or '
            'paths the checker should open), and optionally "rule" (the rule\'s '
            'name or number, or ""). End with a final line {"done": true}.')
    lines.append("")
    return "\n".join(lines)


def run_probe_stage(questions_subset, chunks, diff_text_by_file, scope,
                    engine, engine_name, cfg, snapshot, budget, calls_file,
                    review_id, root=None, raw_dir=None, fallback_engines=None,
                    rules=None, pre_existing_on=True, rank_map=None,
                    runner=None):
    """Run one probe batch; map probe positions to saved ranks at edges.

    The probe works on positions 1..n inside, as today. ``rank_map``
    maps each probe position to its saved rank (identity on the normal
    path); findings carry the saved rank in ``question`` and raw files
    are renamed from position names to rank names, including the
    recheck dir. Shared with the ``--resume`` path in
    ``radarhound/resume.py``.
    """
    from .. import resume as resume_mod

    return resume_mod.run_probe_stage(
        questions_subset, chunks, diff_text_by_file, scope, engine,
        engine_name, cfg, snapshot, budget, calls_file, review_id,
        root=root, raw_dir=raw_dir, fallback_engines=fallback_engines,
        rules=rules, pre_existing_on=pre_existing_on, rank_map=rank_map,
        runner=runner)


def run_questions(chunks, diff_text_by_file, scope, engine, engine_name, cfg,
                  snapshot, budget, calls_file, review_id, all_lessons=None,
                  context=None, doc_verdicts=None, root=None, raw_dir=None,
                  fallback_engines=None, rules=None, ask_engine=None,
                  triage_engine=None, sibling_readonly=False,
                  pre_existing_on=True):
    """Run ask then probe; return ``(findings, call_records, questions, probe_chunks)``.

    ``questions`` is in parse order (chunk, then order); ``rank`` is the
    1-based rank of a kept question.
    """
    from ..chunking import Chunk
    from . import hunt as hunt_mod

    if rules is None:
        try:
            from .. import rules as rules_mod
            if bool(getattr(cfg, "project_rules", True)):
                rules = rules_mod.load_rules(snapshot, cfg, root=root)
            else:
                rules = rules_mod.Rules(
                    [], [], [],
                    profile=rules_mod.load_profile(
                        root if root is not None else snapshot, cfg))
        except Exception:
            try:
                from .. import rules as rules_mod2
                rules = rules_mod2.Rules(
                    [], [], [],
                    profile=rules_mod2.load_profile(
                        root if root is not None else snapshot, cfg))
            except Exception:
                rules = None
    try:
        per_mr = int(getattr(cfg, "questions_per_mr", 15))
    except (TypeError, ValueError):
        per_mr = 15
    try:
        per_file = int(getattr(cfg, "questions_per_file", 3))
    except (TypeError, ValueError):
        per_file = 3
    try:
        ask_pair = tuple(ask_engine) if ask_engine is not None else None
    except Exception:
        ask_pair = None
    if ask_pair is not None:
        try:
            ask_use_name, ask_use_engine = ask_pair
        except (TypeError, ValueError):
            ask_use_name, ask_use_engine = engine_name, engine
    else:
        ask_use_name, ask_use_engine = engine_name, engine
    if "ask" in getattr(cfg, "chosen_passes", ()):
        # #90: no engine takes over from one a person chose.
        ask_fallbacks = []
    elif ask_pair is not None and ask_use_name != engine_name:
        ask_fallbacks = [(engine_name, engine)] + list(fallback_engines or [])
    else:
        ask_fallbacks = fallback_engines
    ask_findings, ask_records = hunt_mod.run_hunt(
        chunks, diff_text_by_file, scope, ask_use_engine, ask_use_name, cfg,
        snapshot, budget, calls_file, review_id,
        all_lessons=all_lessons, context=context,
        doc_verdicts=doc_verdicts, root=root,
        raw_dir=raw_dir, fallback_engines=ask_fallbacks,
        stage="ask", rules=rules,
        pre_existing_on=pre_existing_on,
    )
    all_questions = list(ask_findings or [])
    for _aq in all_questions:
        try:
            _aq["source"] = "ask"
            _aq["guard"] = None
        except Exception:
            pass
    try:
        profile_text = getattr(rules, "profile", "") or ""
    except Exception:
        profile_text = ""
    if not isinstance(profile_text, str):
        try:
            profile_text = str(profile_text)
        except Exception:
            profile_text = ""
    sibling_records = []
    try:
        _sibling_step = bool(getattr(cfg, "sibling_step", True))
    except Exception:
        _sibling_step = True
    if _sibling_step and pre_existing_on and snapshot is not None:
        try:
            _guards_all = []
            for _cnum, _chunk in enumerate(chunks or [], 1):
                try:
                    _hunt_meta = dict(getattr(_chunk, "hunt", {}) or {})
                except Exception:
                    _hunt_meta = {}
                for _g in (_hunt_meta.get("guards") or []):
                    if isinstance(_g, dict):
                        _entry = dict(_g)
                        _entry["chunk"] = _cnum
                        _guards_all.append(_entry)
            try:
                _max_guards = int(getattr(cfg, "sibling_max_guards", 4))
            except (TypeError, ValueError):
                _max_guards = 4
            _seen_grep = set()
            _guards = []
            if _max_guards > 0:
                for _g in _guards_all:
                    try:
                        _grep_key = str(_g.get("grep", ""))
                    except Exception:
                        continue
                    if _grep_key in _seen_grep:
                        continue
                    if len(_guards) >= _max_guards:
                        break
                    _seen_grep.add(_grep_key)
                    _guards.append(_g)
        except Exception as _guard_exc:
            try:
                import sys as _guard_sys

                print(
                    "radarhound: sibling step skipped (guard list failed: %s)"
                    % (_guard_exc,),
                    file=_guard_sys.stderr,
                )
            except Exception:
                pass
            _guards = []
        if _guards:
            import sys as _sibling_sys

            try:
                _reserve_pct = int(getattr(cfg, "verify_reserve_pct", 25))
            except (TypeError, ValueError):
                _reserve_pct = 25
            try:
                _changed_paths = {item.path for item in scope.files}
            except Exception:
                _changed_paths = set()
            try:
                _max_sites = int(getattr(cfg, "sibling_max_sites", 12))
            except (TypeError, ValueError):
                _max_sites = 12
            try:
                _max_chars = int(getattr(cfg, "sibling_max_chars", 40000))
            except (TypeError, ValueError):
                _max_chars = 40000
            try:
                _sibling_model, _sibling_effort = hunt_mod.engine_defaults(
                    ask_use_engine)
            except Exception:
                _sibling_model, _sibling_effort = None, None
            _sibling_jobs = []
            for _gn, _guard in enumerate(_guards, 1):
                try:
                    _guarded_text, _sites, _serror = find_sibling_sites(
                        snapshot, _guard, cfg, _changed_paths,
                        _max_sites, _max_chars)
                except Exception:
                    _guarded_text, _sites, _serror = None, [], "search failed"
                if _serror is not None:
                    print(
                        "radarhound: could not look for other places that "
                        "may need the check this change adds (guard %d: "
                        "%s); the rest of the review is unaffected"
                        % (_gn, _serror),
                        file=_sibling_sys.stderr,
                    )
                    continue
                if not _sites:
                    # No other place does the same thing: the normal
                    # outcome, so nothing to say (#120).
                    continue
                try:
                    _blocked = budget.check(_reserve_pct)
                except Exception:
                    _blocked = None
                if _blocked is not None:
                    print(
                        "radarhound: sibling step stopped (%s)" % _blocked,
                        file=_sibling_sys.stderr,
                    )
                    break
                try:
                    _need = 3 if triage_engine is not None else 2
                except Exception:
                    _need = 2
                try:
                    _left = budget.calls_left(_reserve_pct)
                except Exception:
                    _left = None
                if _left is not None and _left < _need:
                    if triage_engine is not None:
                        print(
                            "radarhound: sibling step stopped "
                            "(keeping calls for triage and probes)",
                            file=_sibling_sys.stderr,
                        )
                    else:
                        print(
                            "radarhound: sibling step stopped "
                            "(keeping a call for probes)",
                            file=_sibling_sys.stderr,
                        )
                    break
                try:
                    _gchunk = int(_guard.get("chunk", 1) or 1)
                except (TypeError, ValueError):
                    _gchunk = 1
                _guard_diff = (diff_text_by_file or {}).get(_guard.get("file", ""), "")
                try:
                    _sibling_tools = "readonly" if sibling_readonly else "none"
                except Exception:
                    _sibling_tools = "none"
                try:
                    _sibling_max_claims = int(
                        getattr(cfg, "sibling_max_claims", 12))
                except (TypeError, ValueError):
                    _sibling_max_claims = 12
                try:
                    if sibling_readonly:
                        _sibling_task = build_sibling_task(
                            _guard, _guarded_text, _guard_diff, _sites,
                            profile_text, tools_on=True,
                            max_claims=_sibling_max_claims)
                    else:
                        _sibling_task = build_sibling_task(
                            _guard, _guarded_text, _guard_diff, _sites,
                            profile_text)
                except Exception as _build_exc:
                    print(
                        "radarhound: sibling task for guard %d could not be "
                        "built (%s); skipped" % (_gn, _build_exc),
                        file=_sibling_sys.stderr,
                    )
                    continue
                try:
                    budget.note_call()
                except Exception:
                    pass
                _sibling_jobs.append({
                    "gn": _gn,
                    "guard": dict(_guard) if isinstance(_guard, dict) else _guard,
                    "sites": list(_sites or []),
                    "task": _sibling_task,
                    "tools": _sibling_tools,
                    "gchunk": _gchunk,
                    "max_claims": _sibling_max_claims,
                })
                continue
                try:
                    _sibling_answer = getattr(_sibling_result, "text", "") or ""
                except Exception:
                    _sibling_answer = ""
                try:
                    _sibling_rc = getattr(_sibling_result, "rc", 0)
                except Exception:
                    _sibling_rc = 0
                try:
                    _sibling_seconds = getattr(
                        _sibling_result, "seconds", 0.0)
                except Exception:
                    _sibling_seconds = 0.0
                try:
                    from .. import calllog as _sibling_calllog

                    _sibling_calllog.record(
                        calls_file,
                        engine=ask_use_name,
                        model=_sibling_model,
                        effort=_sibling_effort,
                        tools=_sibling_tools,
                        seconds=_sibling_seconds,
                        rc=_sibling_rc,
                        task_chars=len(_sibling_task),
                        answer_chars=len(_sibling_answer),
                        review_id=review_id,
                        pass_name="hunt",
                        stage="sibling",
                        usage=getattr(_sibling_result, "usage", None),
                    )
                except Exception:
                    pass
                sibling_records.append({
                    "engine": ask_use_name,
                    "model": _sibling_model,
                    "effort": _sibling_effort,
                    "tools": _sibling_tools,
                    "seconds": _sibling_seconds,
                    "rc": _sibling_rc,
                    "pass": "hunt",
                    "stage": "sibling",
                    "task_chars": len(_sibling_task),
                    "failed": False,
                })
                try:
                    hunt_mod._write_raw(
                        raw_dir, "sibling", _gn, _sibling_answer)
                except Exception:
                    pass
                try:
                    _site_paths = {str(_s.get("path", "")) for _s in (_sites or []) if isinstance(_s, dict)}
                except Exception:
                    _site_paths = set()
                try:
                    if sibling_readonly:
                        try:
                            _snap_files = hunt_mod.snapshot_files(snapshot)
                        except Exception:
                            _snap_files = []
                        try:
                            _site_paths = set(_site_paths) | {
                                str(p) for p in (_snap_files or [])}
                        except Exception:
                            pass
                        try:
                            _sibling_cap = max(
                                len(_sites or []), int(_sibling_max_claims))
                        except (TypeError, ValueError):
                            _sibling_cap = len(_sites or [])
                    else:
                        _sibling_cap = len(_sites or [])
                except Exception:
                    _sibling_cap = len(_sites or [])
                try:
                    _parsed = parse_questions(
                        _sibling_answer, _site_paths, _sibling_cap)
                except Exception:
                    _parsed = []
                try:
                    _empty = (len((_sibling_answer or "").strip()) == 0)
                except Exception:
                    _empty = True
                try:
                    _complete = bool(hunt_mod._answer_complete(
                        _sibling_answer, "ask"))
                except Exception:
                    _complete = False
                try:
                    _has_done = bool(hunt_mod._has_done(_sibling_answer))
                except Exception:
                    _has_done = False
                try:
                    _failed = bool(_empty or (
                        int(_sibling_rc or 0) != 0 and not _complete) or (
                        not _parsed and not _has_done))
                except Exception:
                    _failed = True
                try:
                    sibling_records[-1]["failed"] = bool(_failed)
                except Exception:
                    pass
                if _failed:
                    print(
                        "radarhound: sibling call for guard %d gave no usable "
                        "answer (rc %s)" % (_gn, int(_sibling_rc or 0)),
                        file=_sibling_sys.stderr,
                    )
                    continue
                try:
                    _max_order = {}
                    for _existing in all_questions:
                        try:
                            _ec = int(_existing.get("chunk", 0) or 0)
                        except (TypeError, ValueError):
                            continue
                        try:
                            _eo = int(_existing.get("order", -1))
                        except (TypeError, ValueError):
                            continue
                        if _ec not in _max_order or _eo > _max_order[_ec]:
                            _max_order[_ec] = _eo
                except Exception:
                    _max_order = {}
                for _claim in (_parsed or []):
                    try:
                        _claim["chunk"] = _gchunk
                        try:
                            _base = int(_max_order.get(_gchunk, -1))
                        except (TypeError, ValueError):
                            _base = -1
                        _claim["order"] = _base + 1
                        _max_order[_gchunk] = _base + 1
                        _claim["source"] = "sibling"
                        try:
                            _claim["guard"] = str(_guard.get("guard", ""))
                        except Exception:
                            _claim["guard"] = ""
                        try:
                            _look = _claim.get("look_at")
                            if not isinstance(_look, list):
                                _look = []
                            _look = [str(x) for x in _look if isinstance(x, str) or x is not None]
                            _look = [str(x) for x in _look]
                        except Exception:
                            _look = []
                        try:
                            _cfile = str(_claim.get("file", ""))
                        except Exception:
                            _cfile = ""
                        if _cfile and _cfile not in _look:
                            _look = ([_cfile] + list(_look or []))[:4]
                        _claim["look_at"] = list(_look or [])
                    except Exception:
                        continue
                    all_questions.append(_claim)
            if _sibling_jobs:
                try:
                    _parallel_n = int(getattr(cfg, "parallel", 3))
                except (TypeError, ValueError):
                    _parallel_n = 3
                if _parallel_n < 1:
                    _parallel_n = 1
                from concurrent.futures import (
                    ThreadPoolExecutor as _SibPool, as_completed)
                from .. import progress
                from threading import Lock as _SibLock
                _sib_lock = _SibLock()

                def _run_one(_job):
                    """Run one call and note it as it ends, so that a
                    failing engine stops the calls still queued (#316)."""
                    with _sib_lock:
                        if budget.failing() is not None:
                            return _job["gn"], None, None
                    _started = time.perf_counter()
                    try:
                        _res = ask_use_engine.run(
                            _job["task"], snapshot, _job["tools"],
                            _sibling_model, _sibling_effort,
                            "sibling-%d.md" % int(_job["gn"]))
                    except Exception as _exc:
                        _res = hunt_mod._failed_result(_exc)
                    _ended = time.perf_counter()
                    _rc = getattr(_res, "rc", 0)
                    _text = getattr(_res, "text", "") or ""
                    _secs = getattr(_res, "seconds", 0.0)
                    try:
                        from ..engines import failure_reason as _failure_reason
                        _why = _failure_reason(_res, _rc, _text)
                    except Exception:
                        _why = None
                    # The engine may wait before the call starts (its
                    # start gap), and its seconds leave that wait out.
                    try:
                        if float(_secs) > 0:
                            _started = max(_started, _ended - float(_secs))
                    except (TypeError, ValueError):
                        pass
                    with _sib_lock:
                        budget.note_outcome(_rc, len(_text), error=_why,
                                            seconds=_secs, started=_started)
                    return _job["gn"], _res, _why
                _sib_results = {}
                _sib_why = {}
                try:
                    _pool = _SibPool(max_workers=max(1, int(_parallel_n)))
                except Exception:
                    _pool = _SibPool(max_workers=1)
                try:
                    _futures = [_pool.submit(_run_one, _job)
                                for _job in list(_sibling_jobs)]
                    progress.note("sibling", 0, len(_futures))
                    for _done, _fut in enumerate(as_completed(_futures), 1):
                        progress.note("sibling", _done, len(_futures))
                        try:
                            _gn_done, _res_done, _why_done = _fut.result()
                        except Exception:
                            continue
                        try:
                            _sib_results[int(_gn_done)] = _res_done
                            _sib_why[int(_gn_done)] = _why_done
                        except Exception:
                            continue
                finally:
                    try:
                        _pool.shutdown(wait=True)
                    except Exception:
                        pass
                    progress.clear()
                _sib_skipped = [_gn_n for _gn_n, _res_n in _sib_results.items()
                                if _res_n is None]
                if _sib_skipped:
                    # They were counted when they were planned.
                    budget.calls_made -= len(_sib_skipped)
                    print(
                        "radarhound: sibling step stopped (%s); %d of %d "
                        "guards not searched"
                        % (budget.failing() or "engine failing",
                           len(_sib_skipped), len(_sibling_jobs)),
                        file=_sibling_sys.stderr,
                    )
                for _job in list(_sibling_jobs):
                    try:
                        _gn = int(_job.get("gn", 0) or 0)
                    except (TypeError, ValueError):
                        _gn = 0
                    _guard = _job.get("guard")
                    _sites = _job.get("sites") or []
                    _sibling_task = _job.get("task") or ""
                    _sibling_tools = _job.get("tools") or "none"
                    try:
                        _gchunk = int(_job.get("gchunk", 1) or 1)
                    except (TypeError, ValueError):
                        _gchunk = 1
                    try:
                        _sibling_max_claims = int(_job.get("max_claims", 12))
                    except (TypeError, ValueError):
                        _sibling_max_claims = 12
                    if _gn in _sib_skipped:
                        continue
                    _sibling_result = _sib_results.get(_gn)
                    if _sibling_result is None:
                        try:
                            _sibling_result = hunt_mod._failed_result(
                                Exception("sibling call missing"))
                        except Exception:
                            continue
                    try:
                        _sibling_answer = getattr(
                            _sibling_result, "text", "") or ""
                    except Exception:
                        _sibling_answer = ""
                    try:
                        _sibling_rc = getattr(_sibling_result, "rc", 0)
                    except Exception:
                        _sibling_rc = 0
                    try:
                        _sibling_seconds = getattr(
                            _sibling_result, "seconds", 0.0)
                    except Exception:
                        _sibling_seconds = 0.0
                    try:
                        from .. import calllog as _sibling_calllog

                        _sibling_calllog.record(
                            calls_file,
                            engine=ask_use_name,
                            model=_sibling_model,
                            effort=_sibling_effort,
                            tools=_sibling_tools,
                            seconds=_sibling_seconds,
                            rc=_sibling_rc,
                            task_chars=len(_sibling_task),
                            answer_chars=len(_sibling_answer),
                            review_id=review_id,
                            pass_name="hunt",
                            stage="sibling",
                            usage=getattr(_sibling_result, "usage", None),
                            error=_sib_why.get(_gn),
                        )
                    except Exception:
                        pass
                    sibling_records.append({
                        "engine": ask_use_name,
                        "model": _sibling_model,
                        "effort": _sibling_effort,
                        "tools": _sibling_tools,
                        "seconds": _sibling_seconds,
                        "rc": _sibling_rc,
                        "pass": "hunt",
                        "stage": "sibling",
                        "task_chars": len(_sibling_task),
                        "failed": False,
                    })
                    try:
                        hunt_mod._write_raw(
                            raw_dir, "sibling", _gn, _sibling_answer)
                    except Exception:
                        pass
                    try:
                        _site_paths = {str(_s.get("path", "")) for _s in (_sites or []) if isinstance(_s, dict)}
                    except Exception:
                        _site_paths = set()
                    try:
                        if sibling_readonly:
                            try:
                                _snap_files = hunt_mod.snapshot_files(snapshot)
                            except Exception:
                                _snap_files = []
                            try:
                                _site_paths = set(_site_paths) | {
                                    str(p) for p in (_snap_files or [])}
                            except Exception:
                                pass
                            try:
                                _sibling_cap = max(
                                    len(_sites or []), int(_sibling_max_claims))
                            except (TypeError, ValueError):
                                _sibling_cap = len(_sites or [])
                        else:
                            _sibling_cap = len(_sites or [])
                    except Exception:
                        _sibling_cap = len(_sites or [])
                    try:
                        _parsed = parse_questions(
                            _sibling_answer, _site_paths, _sibling_cap)
                    except Exception:
                        _parsed = []
                    try:
                        _empty = (len((_sibling_answer or "").strip()) == 0)
                    except Exception:
                        _empty = True
                    try:
                        _complete = bool(hunt_mod._answer_complete(
                            _sibling_answer, "ask"))
                    except Exception:
                        _complete = False
                    try:
                        _has_done = bool(hunt_mod._has_done(_sibling_answer))
                    except Exception:
                        _has_done = False
                    try:
                        _failed = bool(_empty or (
                            int(_sibling_rc or 0) != 0 and not _complete) or (
                            not _parsed and not _has_done))
                    except Exception:
                        _failed = True
                    try:
                        sibling_records[-1]["failed"] = bool(_failed)
                    except Exception:
                        pass
                    if _failed:
                        print(
                            "radarhound: sibling call for guard %d gave no usable "
                            "answer (rc %s)" % (_gn, int(_sibling_rc or 0)),
                            file=_sibling_sys.stderr,
                        )
                        continue
                    try:
                        _max_order = {}
                        for _existing in all_questions:
                            try:
                                _ec = int(_existing.get("chunk", 0) or 0)
                            except (TypeError, ValueError):
                                continue
                            try:
                                _eo = int(_existing.get("order", -1))
                            except (TypeError, ValueError):
                                continue
                            if _ec not in _max_order or _eo > _max_order[_ec]:
                                _max_order[_ec] = _eo
                    except Exception:
                        _max_order = {}
                    for _claim in (_parsed or []):
                        try:
                            _claim["chunk"] = _gchunk
                            try:
                                _base = int(_max_order.get(_gchunk, -1))
                            except (TypeError, ValueError):
                                _base = -1
                            _claim["order"] = _base + 1
                            _max_order[_gchunk] = _base + 1
                            _claim["source"] = "sibling"
                            try:
                                _claim["guard"] = str(_guard.get("guard", ""))
                            except Exception:
                                _claim["guard"] = ""
                            try:
                                _look = _claim.get("look_at")
                                if not isinstance(_look, list):
                                    _look = []
                                _look = [str(x) for x in _look if isinstance(x, str) or x is not None]
                                _look = [str(x) for x in _look]
                            except Exception:
                                _look = []
                            try:
                                _cfile = str(_claim.get("file", ""))
                            except Exception:
                                _cfile = ""
                            if _cfile and _cfile not in _look:
                                _look = ([_cfile] + list(_look or []))[:4]
                            _claim["look_at"] = list(_look or [])
                        except Exception:
                            continue
                        all_questions.append(_claim)
    try:
        triage_pair = tuple(triage_engine) if triage_engine is not None else None
    except Exception:
        triage_pair = None
    if triage_pair is not None:
        try:
            triage_name, triage_eng = triage_pair
        except (TypeError, ValueError):
            triage_pair = None
            triage_name, triage_eng = None, None
    else:
        triage_name, triage_eng = None, None
    triage_records = []
    if triage_pair is None or len(all_questions) <= per_mr or per_mr <= 0:
        kept, dropped = rank_questions(all_questions, per_mr, per_file)
    else:
        import sys as _sys

        try:
            reserve_pct = int(getattr(cfg, "verify_reserve_pct", 25))
        except (TypeError, ValueError):
            reserve_pct = 25
        try:
            blocked_reason = budget.check(reserve_pct)
        except Exception:
            blocked_reason = None
        if blocked_reason is not None:
            print(
                "radarhound: triage skipped (%s); ranking by risk"
                % blocked_reason,
                file=_sys.stderr,
            )
            kept, dropped = rank_questions(all_questions, per_mr, per_file)
        else:
            triage_task = build_triage_task(
                all_questions, per_mr, profile_text)
            try:
                triage_model, triage_effort = hunt_mod.engine_defaults(
                    triage_eng)
            except Exception:
                triage_model, triage_effort = None, None
            triage_started = time.perf_counter()
            try:
                triage_result = triage_eng.run(
                    triage_task, snapshot, "none", triage_model,
                    triage_effort, "triage.md")
            except Exception as exc:
                from .hunt import _failed_result as _triage_failed_result

                triage_result = _triage_failed_result(exc)
            try:
                budget.note_call()
            except Exception:
                pass
            triage_answer = getattr(triage_result, "text", "") or ""
            triage_rc = getattr(triage_result, "rc", 0)
            try:
                triage_seconds = getattr(triage_result, "seconds", 0.0)
            except Exception:
                triage_seconds = 0.0
            try:
                from .. import calllog as calllog_mod

                try:
                    from ..engines import failure_reason as _failure_reason
                    _why_triage = _failure_reason(triage_result, triage_rc, triage_answer)
                except Exception:
                    _why_triage = None
                calllog_mod.record(
                    calls_file,
                    engine=triage_name,
                    model=triage_model,
                    effort=triage_effort,
                    tools="none",
                    seconds=triage_seconds,
                    rc=triage_rc,
                    task_chars=len(triage_task),
                    answer_chars=len(triage_answer),
                    review_id=review_id,
                    pass_name="hunt",
                    stage="triage",
                    usage=getattr(triage_result, "usage", None),
                    error=_why_triage,
                )
            except Exception:
                pass
            try:
                budget.note_outcome(triage_rc, len(triage_answer),
                                    error=_why_triage,
                                    seconds=triage_seconds,
                                    started=triage_started)
            except Exception:
                pass
            triage_records.append({
                "engine": triage_name,
                "model": triage_model,
                "effort": triage_effort,
                "seconds": triage_seconds,
                "rc": triage_rc,
                "pass": "hunt",
                "stage": "triage",
                "task_chars": len(triage_task),
                "failed": False,
            })
            try:
                hunt_mod._write_raw(
                    raw_dir, "triage", 1, triage_answer)
            except Exception:
                pass
            triage_ids = parse_triage(
                triage_answer, len(all_questions), per_mr)
            try:
                triage_records[-1]["failed"] = triage_ids is None
            except Exception:
                pass
            if triage_ids is None:
                print(
                    "radarhound: triage gave no usable ids (rc %s); "
                    "ranking by risk" % int(triage_rc or 0),
                    file=_sys.stderr,
                )
                kept, dropped = rank_questions(
                    all_questions, per_mr, per_file)
            else:
                kept = [all_questions[i - 1] for i in triage_ids]
                picked = set(triage_ids)
                dropped = []
                for idx, item in enumerate(all_questions, 1):
                    if idx not in picked:
                        entry = dict(item)
                        entry["dropped_reason"] = "triage"
                        dropped.append(entry)
    kept_set = {id(item) for item in kept}
    try:
        budget.scale_minutes_for_questions(
            getattr(cfg, "minutes_per_question", 0), len(kept),
            getattr(cfg, "max_minutes_ceiling", 240))
    except Exception:
        pass
    try:
        _group_max = _probe_group_max(cfg)
    except Exception:
        _group_max = 1
    try:
        _group_span = _probe_group_lines(cfg)
    except Exception:
        _group_span = 60
    try:
        _groups = group_probe_questions(kept, _group_max, _group_span)
    except Exception:
        _groups = [[idx] for idx in range(len(list(kept or [])))]
    _all_single = True
    try:
        if len(_groups) != len(list(kept or [])):
            _all_single = False
        else:
            for _g in _groups:
                if not isinstance(_g, list) or len(_g) != 1:
                    _all_single = False
                    break
    except Exception:
        _all_single = True
    if _all_single:
        probe_chunks = []
        for rank_index, item in enumerate(kept, 1):
            try:
                source_number = int(item.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                source_number = 1
            if 1 <= source_number <= len(chunks):
                source = chunks[source_number - 1]
            else:
                source = chunks[0]
            probe_chunks.append(Chunk(files=list(source.files),
                                      diff_lines=source.diff_lines))
        if probe_chunks:
            probe_raw, probe_records = hunt_mod.run_hunt(
                probe_chunks, diff_text_by_file, scope, engine, engine_name,
                cfg, snapshot, budget, calls_file, review_id,
                all_lessons=all_lessons, context=context,
                doc_verdicts=doc_verdicts, root=root,
                raw_dir=raw_dir, fallback_engines=fallback_engines,
                stage="probe", probe_questions=kept, rules=rules,
                pre_existing_on=pre_existing_on,
            )
        else:
            probe_raw = []
            probe_records = []
        by_probe = {}
        for finding in probe_raw or []:
            try:
                number = int(finding.get("chunk", 0) or 0)
            except (TypeError, ValueError):
                continue
            by_probe.setdefault(number, []).append(finding)
        findings = []
        probe_counts = {}
        for rank_index, item in enumerate(kept, 1):
            group = by_probe.get(rank_index, [])
            kept_group = group[:2]
            probe_counts[rank_index] = len(kept_group)
            try:
                source_number = int(item.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                source_number = 1
            for finding in kept_group:
                entry = dict(finding)
                entry["question"] = rank_index
                entry["chunk"] = source_number
                findings.append(entry)
    else:
        _group_lists = [[kept[i] for i in g] for g in _groups]
        _group_chunks = []
        for _g in _groups:
            try:
                _first = kept[_g[0]]
            except Exception:
                _first = {}
            try:
                _sn = int(_first.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                _sn = 1
            if 1 <= _sn <= len(chunks):
                _src = chunks[_sn - 1]
            else:
                _src = chunks[0]
            _group_chunks.append(Chunk(files=list(_src.files),
                                       diff_lines=_src.diff_lines))
        _group_raw, _group_records = hunt_mod.run_hunt(
            _group_chunks, diff_text_by_file, scope, engine, engine_name,
            cfg, snapshot, budget, calls_file, review_id,
            all_lessons=all_lessons, context=context,
            doc_verdicts=doc_verdicts, root=root,
            raw_dir=raw_dir, fallback_engines=fallback_engines,
            stage="probe", probe_questions=_group_lists, rules=rules,
            pre_existing_on=pre_existing_on,
        )
        probe_records = list(_group_records or [])
        _by_group = {}
        for _finding in _group_raw or []:
            try:
                _number = int(_finding.get("chunk", 0) or 0)
            except (TypeError, ValueError):
                continue
            if (1 <= _number <= len(_group_lists)
                    and len(_group_lists[_number - 1]) > 1):
                for _key in ("title", "body", "trigger"):
                    if _key in _finding:
                        _finding[_key] = _name_claims(
                            _finding[_key], _group_lists[_number - 1])
            _by_group.setdefault(_number, []).append(_finding)
        _rank_to_group = {}
        _rank_to_pos = {}
        for _gi, _g in enumerate(_groups, 1):
            for _pos, _idx in enumerate(_g, 1):
                _rank_to_group[int(_idx) + 1] = int(_gi)
                _rank_to_pos[int(_idx) + 1] = int(_pos)
        _per_rank_findings = {}
        _per_rank_meta = {}
        _unnumbered_by_group = {}
        for _ugi, _ug in enumerate(_groups, 1):
            if len(_ug) <= 1:
                continue
            _ulist = []
            for _uf in list(_by_group.get(_ugi, []) or []):
                try:
                    _uc = _uf.get("claim", None)
                except Exception:
                    _uc = None
                if _uc is None:
                    _ulist.append(_uf)
            _unnumbered_by_group[int(_ugi)] = list(_ulist)
        for _rank in range(1, len(kept) + 1):
            _gi = int(_rank_to_group.get(_rank, 0) or 0)
            _pos = int(_rank_to_pos.get(_rank, 0) or 0)
            try:
                _g = _groups[_gi - 1]
            except Exception:
                _g = [_rank - 1]
            try:
                _gmeta = dict(
                    getattr(_group_chunks[_gi - 1], "hunt", {}) or {})
            except Exception:
                _gmeta = {}
            _gfinds = list(_by_group.get(_gi, []) or [])
            if len(_g) <= 1:
                _kept_f = list(_gfinds)[:2]
                _per_rank_findings[_rank] = list(_kept_f)
                _per_rank_meta[_rank] = dict(_gmeta)
            else:
                _filt = []
                for _f in _gfinds:
                    try:
                        _c = _f.get("claim", None)
                    except Exception:
                        _c = None
                    if isinstance(_c, int) and int(_c) == int(_pos):
                        _filt.append(_f)
                _kept_f = list(_filt)[:2]
                _per_rank_findings[_rank] = list(_kept_f)
                try:
                    _claims = _gmeta.get("claims") or {}
                except Exception:
                    _claims = {}
                _info = None
                try:
                    if isinstance(_claims, dict) and int(_pos) in _claims:
                        _info = _claims[int(_pos)]
                except Exception:
                    _info = None
                _answered = bool(
                    _gmeta.get("status") == "ok"
                    and isinstance(_info, dict)
                    and bool(_info.get("answered")))
                if _answered:
                    _per = dict(_gmeta)
                    _per["status"] = "ok"
                    _per["findings"] = int(len(_kept_f))
                    try:
                        _per["no_defect_why"] = _name_claims(
                            _info.get("no_defect_why"), _group_lists[_gi - 1])
                    except Exception:
                        _per["no_defect_why"] = None
                    try:
                        _per.pop("claims", None)
                    except Exception:
                        pass
                    _per_rank_meta[_rank] = _per
                else:
                    _per_rank_meta[_rank] = dict(_gmeta)
        _need_recheck = []
        for _rank in range(1, len(kept) + 1):
            try:
                _gi = int(_rank_to_group.get(_rank, 0) or 0)
            except Exception:
                continue
            try:
                _g = _groups[_gi - 1]
            except Exception:
                continue
            if len(_g) < 2:
                continue
            try:
                _gmeta = dict(
                    getattr(_group_chunks[_gi - 1], "hunt", {}) or {})
            except Exception:
                _gmeta = {}
            try:
                _claims = _gmeta.get("claims") or {}
            except Exception:
                _claims = {}
            _pos = int(_rank_to_pos.get(_rank, 0) or 0)
            _info = None
            try:
                if isinstance(_claims, dict) and int(_pos) in _claims:
                    _info = _claims[int(_pos)]
            except Exception:
                _info = None
            _answered = bool(
                _gmeta.get("status") == "ok"
                and isinstance(_info, dict)
                and bool(_info.get("answered")))
            if not _answered:
                _need_recheck.append(int(_rank))
        if _need_recheck:
            _recheck_chunks = []
            for _rank in list(_need_recheck):
                try:
                    _item = kept[int(_rank) - 1]
                except Exception:
                    _item = {}
                try:
                    _sn = int(_item.get("chunk", 1) or 1)
                except (TypeError, ValueError):
                    _sn = 1
                if 1 <= _sn <= len(chunks):
                    _src = chunks[_sn - 1]
                else:
                    _src = chunks[0]
                _recheck_chunks.append(Chunk(files=list(_src.files),
                                             diff_lines=_src.diff_lines))
            _recheck_qs = [kept[int(_r) - 1] for _r in list(_need_recheck)]
            _re_raw, _re_records = hunt_mod.run_hunt(
                _recheck_chunks, diff_text_by_file, scope, engine,
                engine_name, cfg, snapshot, budget, calls_file, review_id,
                all_lessons=all_lessons, context=context,
                doc_verdicts=doc_verdicts, root=root,
                raw_dir=(str(Path(raw_dir) / "recheck")
                         if raw_dir else None),
                fallback_engines=fallback_engines,
                stage="probe", probe_questions=_recheck_qs, rules=rules,
                pre_existing_on=pre_existing_on,
            )
            try:
                probe_records = list(probe_records or []) + list(
                    _re_records or [])
            except Exception:
                probe_records = list(_re_records or [])
            _re_by = {}
            for _finding in _re_raw or []:
                try:
                    _number = int(_finding.get("chunk", 0) or 0)
                except (TypeError, ValueError):
                    continue
                _re_by.setdefault(_number, []).append(_finding)
            for _pos_in, _rank in enumerate(list(_need_recheck), 1):
                try:
                    _rmeta = dict(getattr(
                        _recheck_chunks[int(_pos_in) - 1], "hunt", {}) or {})
                except Exception:
                    _rmeta = {}
                _rfinds = list(_re_by.get(int(_pos_in), []) or [])[:2]
                _per_rank_findings[int(_rank)] = list(_rfinds)
                _per_rank_meta[int(_rank)] = dict(_rmeta)
        probe_chunks = []
        for _rank, _item in enumerate(kept, 1):
            try:
                _sn = int(_item.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                _sn = 1
            if 1 <= _sn <= len(chunks):
                _src = chunks[_sn - 1]
            else:
                _src = chunks[0]
            _pc = Chunk(files=list(_src.files), diff_lines=_src.diff_lines)
            try:
                _pc.hunt = dict(_per_rank_meta.get(int(_rank), {}) or {})
            except Exception:
                pass
            probe_chunks.append(_pc)
        findings = []
        _unnumbered = []
        probe_counts = {}
        for _rank, _item in enumerate(kept, 1):
            _lst = list(_per_rank_findings.get(int(_rank), []) or [])[:2]
            probe_counts[int(_rank)] = int(len(_lst))
            try:
                _sn = int(_item.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                _sn = 1
            for _finding in _lst:
                _entry = dict(_finding)
                _entry.pop("claim", None)
                _entry["question"] = int(_rank)
                _entry["chunk"] = int(_sn)
                findings.append(_entry)
            try:
                _fgi = int(_rank_to_group.get(int(_rank), 0) or 0)
            except Exception:
                _fgi = 0
            try:
                _fg = _groups[_fgi - 1]
            except Exception:
                _fg = []
            try:
                _is_first = bool(
                    len(_fg) > 1 and int(_fg[0]) + 1 == int(_rank))
            except Exception:
                _is_first = False
            if _is_first:
                for _ufinding in list(
                        _unnumbered_by_group.get(int(_fgi), []) or []):
                    _uentry = dict(_ufinding)
                    _uentry.pop("claim", None)
                    _uentry["chunk"] = int(_sn)
                    _unnumbered.append(_uentry)
        # A finding without a claim number answers no known question, so
        # it carries none and never shows as a question's result (#326).
        findings.extend(_unnumbered)
    questions = []
    dropped_by_id = {id(item): item for item in dropped}
    # Map dropped entries back to their source by (file, line, q, chunk, order).
    dropped_keys = {}
    for entry in dropped:
        dropped_keys[(entry.get("file"), entry.get("line"),
                      entry.get("q"), entry.get("chunk"),
                      entry.get("order"))] = entry
    rank_by_id = {id(item): rank_index for rank_index, item in enumerate(kept, 1)}
    for item in all_questions:
        key = (item.get("file"), item.get("line"), item.get("q"),
               item.get("chunk"), item.get("order"))
        if id(item) in kept_set or key in {(
                k.get("file"), k.get("line"), k.get("q"),
                k.get("chunk"), k.get("order")) for k in kept}:
            # Find its rank.
            rank_index = None
            for idx, k in enumerate(kept, 1):
                if (k.get("file"), k.get("line"), k.get("q"),
                        k.get("chunk"), k.get("order")) == key:
                    rank_index = idx
                    break
            try:
                _source = item.get("source", "ask")
            except Exception:
                _source = "ask"
            if not isinstance(_source, str):
                _source = "ask"
            try:
                _guard_val = item.get("guard", None)
            except Exception:
                _guard_val = None
            entry = {
                "q": item.get("q"),
                "file": item.get("file"),
                "line": item.get("line"),
                "risk": item.get("risk"),
                "lens": item.get("lens"),
                "look_at": item.get("look_at"),
                "rule": _coerce_rule(item.get("rule", "")),
                "chunk": item.get("chunk"),
                "order": item.get("order"),
                "kept": True,
                "rank": rank_index,
                "dropped_reason": None,
                "probe_status": None,
                "probe_findings": 0,
                "no_defect_why": None,
                "source": _source,
                "guard": _guard_val,
            }
            if rank_index is not None and 1 <= rank_index <= len(probe_chunks):
                try:
                    hunt_meta = dict(
                        getattr(probe_chunks[rank_index - 1], "hunt", {})
                        or {})
                except Exception:
                    hunt_meta = {}
                entry["probe_status"] = hunt_meta.get("status")
                entry["probe_findings"] = int(
                    probe_counts.get(rank_index, 0) or 0)
                why = hunt_meta.get("no_defect_why")
                entry["no_defect_why"] = str(why) if why else None
            questions.append(entry)
        else:
            reason = None
            dropped_entry = dropped_keys.get(key)
            if dropped_entry is not None:
                reason = dropped_entry.get("dropped_reason")
            try:
                _source2 = item.get("source", "ask")
            except Exception:
                _source2 = "ask"
            if not isinstance(_source2, str):
                _source2 = "ask"
            try:
                _guard_val2 = item.get("guard", None)
            except Exception:
                _guard_val2 = None
            entry = {
                "q": item.get("q"),
                "file": item.get("file"),
                "line": item.get("line"),
                "risk": item.get("risk"),
                "lens": item.get("lens"),
                "look_at": list(item.get("look_at") or []),
                "rule": _coerce_rule(item.get("rule", "")),
                "chunk": item.get("chunk"),
                "order": item.get("order"),
                "kept": False,
                "rank": None,
                "dropped_reason": reason,
                "probe_status": None,
                "probe_findings": 0,
                "no_defect_why": None,
                "source": _source2,
                "guard": _guard_val2,
            }
            questions.append(entry)
    call_records = (list(ask_records or []) + list(sibling_records or [])
                    + list(triage_records or [])
                    + list(probe_records or []))
    return findings, call_records, questions, probe_chunks
