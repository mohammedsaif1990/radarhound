"""Hunt pass: one engine call per chunk, findings parsed from JSON lines.

Task = ``resources/hunt_prefix.md`` + "## Project lessons" (B1b writes
"none yet") + "## Changed files in this review" (all paths with +/-) +
"## Your chunk" (the chunk's diff) + the output contract. The parser
accepts lines that parse as JSON objects with the finding keys,
tolerates code fences and stray prose, drops findings with empty
``evidence`` or a ``file`` not in the repo snapshot, and clamps
severity to Critical/Major/Minor.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SEVERITIES = ("Critical", "Major", "Minor")

REQUIRED_KEYS = (
    "severity",
    "category",
    "file",
    "line_start",
    "line_end",
    "title",
    "body",
    "trigger",
    "evidence",
)

OUTPUT_CONTRACT = """\
## Output contract

Answer with one JSON object per line and nothing else. Each finding line
has exactly these keys: "severity" (one of Critical, Major, Minor),
"category" (one of the eight lenses), "file" (repo-relative path),
"line_start", "line_end" (1-based line numbers), "title" (12 words or
fewer), "body" (what is wrong and why), "trigger" (a concrete scenario
that hits it), "evidence" (array of "path:line" entries you read), and
optionally "lessons" (array of lesson ids from "## Project lessons"
above that this finding applied, e.g. ["L7"]). End
with a final line {"done": true, "files_read": N} where N counts the
repo files you read.
"""


def load_prefix():
    """Return the shipped hunt prompt prefix."""
    from .. import bundled
    return bundled.text("hunt_prefix.md")


def load_code_lenses():
    """Return the shipped code lenses text."""
    from .. import bundled
    return bundled.text("hunt_code_lenses.md")


def load_doc_lenses():
    """Return the shipped document lenses text."""
    from .. import bundled
    return bundled.text("hunt_doc_lenses.md")


MERGE_INTRO = (
    "The author's description of the change. Use it to understand intent; "
    "it is not proof that the code does what it says."
)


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


def diff_offset(task, diff):
    """How many lines of ``task`` come before ``diff``, or None without
    it. An engine reads the task as a file, so it counts a line that it
    knows only from the diff from the top of the task (#397)."""
    diff = (diff or "").rstrip()
    lines = "\n" + task
    start = lines.find("\n" + diff) if diff else -1
    return None if start < 0 else lines.count("\n", 0, start)


def build_task(chunk_files, chunk_diff, changed_files, prefix=None,
               lessons=None, context=None, context_max_chars=8000,
               is_doc=False, code_lenses=None, doc_lenses=None,
               related_text=None, rules_text=None, pre_existing_on=True):
    """Build the hunt task text for one chunk.

    ``changed_files`` holds scope items with ``path``/``added``/
    ``deleted``; ``chunk_files`` is this chunk's file list. ``lessons``
    is the selected lesson dicts for this chunk (B2); when empty or
    None the section reads "none yet" (B1b behaviour). ``context`` is
    an optional ``{"title": str, "description": str}`` MR context (B4);
    when present a ``## Merge request`` section is added after lessons.
    ``is_doc`` selects the document lenses for document chunks.
    """
    if prefix is None:
        prefix = load_prefix()
    if is_doc:
        if doc_lenses is None:
            doc_lenses = load_doc_lenses()
        lenses_text = doc_lenses
    else:
        if code_lenses is None:
            code_lenses = load_code_lenses()
        lenses_text = code_lenses
    try:
        max_chars = int(context_max_chars)
    except (TypeError, ValueError):
        max_chars = 8000
    lines = [prefix.rstrip(), "", lenses_text.rstrip(), ""]
    if rules_text:
        lines.extend([str(rules_text).rstrip(), ""])
    if not pre_existing_on:
        from .questions import INTRODUCED_ONLY_RULE
        lines.extend([INTRODUCED_ONLY_RULE, ""])
    lines.extend(["## Project lessons", ""])
    if lessons:
        from ..lessons import render_section

        lines.extend(render_section(list(lessons)))
    else:
        lines.append("none yet")
    if context is not None:
        title_text = str((context or {}).get("title") or "")
        desc_raw = str((context or {}).get("description") or "")
        desc_clean = _clean_text(desc_raw)
        desc_shown, was_cut = _truncate_at_line_break(desc_clean, max_chars)
        lines.extend(["", "## Merge request", "", MERGE_INTRO, ""])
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
    if related_text and str(related_text).strip() != "":
        lines.append(
            "Code the changed lines depend on: enclosing functions, "
            "where their local values are set, the functions they call, "
            "their callers, and other reads/writes of the fields they "
            "touch. Read it before you judge a change, and cite the "
            "lines you relied on.")
        lines.append("")
        lines.append("## Related code (found by search, head)")
        lines.append("")
        lines.append(str(related_text).rstrip())
        lines.append("")
    lines.append(OUTPUT_CONTRACT.rstrip())
    lines.append("")
    return "\n".join(lines)


def clamp_severity(value):
    """Force a severity into Critical/Major/Minor."""
    text = str(value or "").strip()
    if text in SEVERITIES:
        return text
    lowered = text.lower()
    if lowered == "critical":
        return "Critical"
    if lowered in ("major", "high"):
        return "Major"
    return "Minor"


def _strip_fences(text):
    """Remove code-fence marker lines for the whole-text scan."""
    return "\n".join(
        line for line in (text or "").splitlines()
        if not line.strip().startswith("```")
    )


def _candidate_to_finding(obj, valid, allowed):
    """Apply the line-rule filters to one decoded object or None."""
    if not isinstance(obj, dict) or "done" in obj:
        return None
    if any(key not in obj for key in REQUIRED_KEYS):
        return None
    try:
        line_start = int(obj["line_start"])
        line_end = int(obj["line_end"])
    except (TypeError, ValueError):
        return None
    evidence = obj["evidence"]
    if not isinstance(evidence, list):
        return None
    clean_evidence = [
        str(item).replace("\\", "/").strip() for item in evidence
    ]
    clean_evidence = [item for item in clean_evidence if item]
    if not clean_evidence:
        return None
    file_path = str(obj["file"]).replace("\\", "/").strip()
    if file_path not in valid:
        return None
    raw_lessons = obj.get("lessons", [])
    if not isinstance(raw_lessons, list):
        raw_lessons = []
    lesson_ids = [
        str(item).strip() for item in raw_lessons
        if isinstance(item, str) and str(item).strip()
    ]
    if not raw_lessons and "lessons" in obj and obj["lessons"] is None:
        lesson_ids = []
    if allowed is not None:
        lesson_ids = [item for item in lesson_ids if item in allowed]
    return {
        "severity": clamp_severity(obj["severity"]),
        "category": str(obj["category"]),
        "file": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "title": str(obj["title"]),
        "body": str(obj["body"]),
        "trigger": str(obj["trigger"]),
        "evidence": clean_evidence,
        "lessons": lesson_ids,
    }


def _scan_objects(cleaned):
    """Yield ``(start, obj, end)`` for top-level JSON values via raw_decode.

    Scans from every ``{`` or ``[`` not inside an already-parsed span;
    arrays contribute their object elements in order.
    """
    decoder = json.JSONDecoder()
    spans = []
    out = []

    def _inside(pos):
        for start, end in spans:
            if start <= pos < end:
                return True
        return False

    index = 0
    total = len(cleaned)
    while index < total:
        char = cleaned[index]
        if char not in "{[" or _inside(index):
            index += 1
            continue
        try:
            obj, end = decoder.raw_decode(cleaned, index)
        except ValueError:
            index += 1
            continue
        spans.append((index, end))
        if isinstance(obj, dict):
            out.append((index, obj, end))
        elif isinstance(obj, list):
            for element in obj:
                if isinstance(element, dict):
                    out.append((index, element, end))
        index = end if end > index else index + 1
    return out


def _has_done(text):
    """True when any decoded object in the answer is a done marker."""
    for _start, obj, _end in _scan_objects(_strip_fences(text)):
        if isinstance(obj, dict) and obj.get("done") is True:
            return True
    return False


def _answer_complete(text, stage):
    """True when the last non-blank line is the stage completeness marker."""
    try:
        cleaned = _strip_fences(text)
    except Exception:
        return False
    last = None
    for line in cleaned.splitlines():
        if line.strip():
            last = line.strip()
    if not last:
        return False
    try:
        obj = json.loads(last)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if obj.get("done") is True:
        return True
    if stage == "probe" and obj.get("no_defect") is True:
        return True
    return False


def _why_with_unread(obj, why):
    """The no_defect why plus the files the probe could not read (#270)."""
    try:
        unread = obj.get("unread")
    except Exception:
        return why
    if not isinstance(unread, list):
        return why
    names = []
    for p in unread:
        try:
            if not str(p or "").strip():
                continue
        except Exception:
            continue
        try:
            text = " ".join(str(p).split())
        except Exception:
            continue
        if not text:
            continue
        names.append(text)
    if not names:
        return why
    if len(names) > 3:
        text = ", ".join(names[:3]) + " and %d more" % (len(names) - 3)
    else:
        text = ", ".join(names)
    if why:
        return "%s (could not read %s)" % (why, text)
    return "could not read %s" % text


def _coerce_claim(obj, claim_count):
    """Return the object's claim number in ``1..k`` or None."""
    try:
        raw = obj.get("claim", None) if isinstance(obj, dict) else None
    except Exception:
        return None
    if isinstance(raw, bool):
        return None
    value = None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        try:
            text = raw.strip()
        except Exception:
            return None
        if not text:
            return None
        try:
            if text[0] in ("+", "-"):
                value = int(text)
            elif text.isdigit():
                value = int(text)
            else:
                return None
        except (TypeError, ValueError):
            return None
    else:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    try:
        limit = int(claim_count) if claim_count is not None else None
    except (TypeError, ValueError):
        limit = None
    if number < 1:
        return None
    if limit is not None and number > limit:
        return None
    return number


def parse_findings(text, valid_files, allowed_lessons=None, keep_claim=False,
                   claim_count=None):
    """Parse hunt output into finding dicts.

    ``valid_files`` is the set of repo-relative paths a finding may cite
    (the snapshot's files). Lines that are not JSON objects, miss keys,
    have bad line numbers, empty evidence, or an unknown file are
    skipped (this also skips the final ``{"done": true, ...}`` line).
    The optional ``"lessons"`` key keeps only ids that were in that
    chunk's prompt (``allowed_lessons``); with ``allowed_lessons=None``
    any string ids are kept.

    After the line rule, the whole text with code fences removed is
    scanned with ``JSONDecoder.raw_decode`` from every ``{`` or ``[``
    not inside an already-parsed span; arrays contribute their object
    elements. Duplicates (same file, line_start, title) are kept once.
    Order is order of appearance.
    """
    valid = {str(path).replace("\\", "/") for path in valid_files}
    allowed = None
    if allowed_lessons is not None:
        allowed = {str(item) for item in allowed_lessons}
    line_findings = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        finding = _candidate_to_finding(obj, valid, allowed)
        if finding is None:
            continue
        if keep_claim:
            finding["claim"] = _coerce_claim(obj, claim_count)
        line_findings.append(finding)
    cleaned = _strip_fences(text)
    scanned = _scan_objects(cleaned)
    by_key = {}
    for finding in line_findings:
        key = (finding["file"], finding["line_start"],
               finding["title"])
        if key not in by_key:
            by_key[key] = finding
    ordered = []
    seen_keys = set()
    for _start, obj, _end in sorted(scanned, key=lambda item: item[0]):
        if isinstance(obj, dict) and obj.get("done") is True:
            continue
        finding = _candidate_to_finding(obj, valid, allowed)
        if finding is None:
            continue
        if keep_claim:
            finding["claim"] = _coerce_claim(obj, claim_count)
        key = (finding["file"], finding["line_start"], finding["title"])
        if key in seen_keys:
            continue
        if key in by_key:
            ordered.append(by_key[key])
            seen_keys.add(key)
        else:
            ordered.append(finding)
            seen_keys.add(key)
            by_key[key] = finding
    for finding in line_findings:
        key = (finding["file"], finding["line_start"], finding["title"])
        if key not in seen_keys:
            ordered.append(finding)
            seen_keys.add(key)
    return ordered


def files_read_from_output(text):
    """Return the ``files_read`` count of the final done line (0)."""
    for _start, obj, _end in _scan_objects(_strip_fences(text)):
        if isinstance(obj, dict) and obj.get("done") is True:
            try:
                return int(obj.get("files_read", 0))
            except (TypeError, ValueError):
                return 0
    return 0


def _write_raw(raw_dir, pass_name, number, text):
    """Write one raw engine answer; failures are ignored."""
    if not raw_dir:
        return
    try:
        from pathlib import Path as _Path

        directory = _Path(raw_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (_Path(directory) / ("%s-%s.txt" % (pass_name, number))).write_text(
            text or "", encoding="utf-8")
    except Exception:
        pass


def snapshot_files(snapshot):
    """Return the repo-relative file list of a snapshot worktree."""
    from .. import gitutil

    try:
        out = gitutil.run(
            ["-c", "core.quotepath=off", "ls-files", "-z"],
            cwd=str(snapshot))
    except Exception:
        return []
    return [piece for piece in out.split("\0") if piece]


def engine_defaults(engine):
    """Configured (model, effort) for an engine, else (None, None)."""
    spec = getattr(engine, "spec", None)
    if isinstance(spec, dict):
        return spec.get("model"), spec.get("effort")
    return None, None


def run_hunt(chunks, diff_text_by_file, scope, engine, engine_name, cfg,
             snapshot, budget, calls_file, review_id, all_lessons=None,
             context=None, doc_verdicts=None, root=None, raw_dir=None,
             fallback_engines=None, stage="hunt", probe_questions=None,
             rules=None, pre_existing_on=True):
    """Run one hunt call per chunk inside ``snapshot``.

    Each call gets its own ``.rh/task-<n>.md``. Returns
    ``(findings, call_records)``; findings carry a ``chunk`` number
    (1-based) and a ``lessons`` id list (B2, filtered to the ids shown
    in that chunk's prompt). Stops scheduling new calls when ``budget``
    is hit. ``all_lessons`` is the full lesson list; per-chunk
    selection honours ``lessons_max_per_chunk``/``lessons_max_chars``.
    ``context`` is the optional MR context passed to each task (B4).
    ``doc_verdicts`` marks reviewed document chunks (B4b).
    ``raw_dir`` receives ``hunt-<n>.txt`` answers. ``fallback_engines``
    is a list of ``(name, engine)``; a failed chunk is resubmitted
    once on the first fallback, and after two consecutive completed
    primary failures new chunks go to the first fallback.
    """
    from .. import calllog as calllog_mod
    from .. import router as router_mod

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
        rules_max_chars = int(getattr(cfg, "rules_max_chars", 40000))
    except (TypeError, ValueError):
        rules_max_chars = 40000

    try:
        parallel = int(getattr(cfg, "parallel", 3))
    except (TypeError, ValueError):
        parallel = 3
    if parallel < 1:
        parallel = 1

    try:
        valid = set(snapshot_files(snapshot))
    except Exception:
        valid = set()
    valid.update(item.path for item in scope.files)

    model, effort = engine_defaults(engine)
    prefix = load_prefix()
    code_lenses_text = load_code_lenses()
    doc_lenses_text = load_doc_lenses()
    try:
        context_max_chars = int(getattr(cfg, "context_max_chars", 8000))
    except (TypeError, ValueError):
        context_max_chars = 8000
    try:
        from .. import lessons as lessons_mod
    except Exception:  # pragma: no cover - defensive
        lessons_mod = None

    def chunk_diff(files):
        parts = []
        for path in files:
            text = (diff_text_by_file or {}).get(path, "")
            if text:
                parts.append(text)
        return "\n".join(parts)

    def chunk_lessons(files):
        if not all_lessons or lessons_mod is None:
            return []
        try:
            per_chunk = int(getattr(cfg, "lessons_max_per_chunk", 30))
        except (TypeError, ValueError):
            per_chunk = 30
        try:
            max_chars = int(getattr(cfg, "lessons_max_chars", 6000))
        except (TypeError, ValueError):
            max_chars = 6000
        return lessons_mod.select_for_chunk(
            all_lessons, files, per_chunk, max_chars)

    try:
        from .. import related as related_mod
    except Exception:  # pragma: no cover - defensive
        related_mod = None
    try:
        related_on = bool(getattr(cfg, "related_code", False))
    except Exception:
        related_on = False
    try:
        _per_mr_cfg = int(getattr(cfg, "questions_per_mr", 15))
    except (TypeError, ValueError):
        _per_mr_cfg = 15
    try:
        _per_chunk_cfg = int(getattr(cfg, "questions_per_chunk", 6))
    except (TypeError, ValueError):
        _per_chunk_cfg = 6
    try:
        _ask_per_file_cfg = int(getattr(cfg, "ask_claims_per_file", 3))
    except (TypeError, ValueError):
        _ask_per_file_cfg = 3
    try:
        _ask_max_cfg = int(getattr(cfg, "ask_max_per_chunk", 40))
    except (TypeError, ValueError):
        _ask_max_cfg = 40
    tasks = []
    allowed_by_chunk = {}
    rules_chars_by_chunk = {}
    ask_cap_by_chunk = {}
    probe_is_group = {}
    probe_claim_count = {}
    for number, chunk in enumerate(chunks, 1):
        chunk_file_list = list(chunk.files)
        try:
            import math as _cap_math

            _cap = max(
                _per_chunk_cfg,
                int(_cap_math.ceil(
                    1.5 * _per_mr_cfg / len(chunks))) if chunks else _per_chunk_cfg,
                int(_ask_per_file_cfg) * len(chunk_file_list))
        except (TypeError, ValueError):
            _cap = _per_chunk_cfg
        try:
            if int(_ask_max_cfg) >= int(_per_chunk_cfg):
                _cap = min(int(_cap), int(_ask_max_cfg))
        except (TypeError, ValueError):
            pass
        ask_cap_by_chunk[number] = int(_cap)
        try:
            from .. import rules as _rules_mod
            _rules_text = _rules_mod.rules_for_chunk(
                rules, chunk_file_list, rules_max_chars)
        except Exception:
            _rules_text = ""
        if not isinstance(_rules_text, str):
            try:
                _rules_text = str(_rules_text)
            except Exception:
                _rules_text = ""
        rules_chars_by_chunk[number] = len(_rules_text)
        selected = chunk_lessons(chunk_file_list)
        allowed_by_chunk[number] = [item.get("id") for item in selected]
        chunk_is_doc = bool(chunk_file_list) and all(
            router_mod.is_reviewed_doc(path, cfg, doc_verdicts)
            for path in chunk_file_list
        )
        related_text = ""
        related_stats = {}
        if stage == "hunt" and (not chunk_is_doc) and (root is not None) \
                and related_on and related_mod is not None:
            try:
                pack = related_mod.build_pack(
                    root, getattr(scope, "head_sha", ""),
                    getattr(scope, "range_from", ""),
                    chunk_file_list, cfg,
                    starts=getattr(scope, "starts", None))
                related_text = pack.text or ""
                related_stats = dict(pack.stats or {})
            except Exception as exc:
                related_text = ""
                related_stats = {"items": 0, "chars": 0, "files": 0,
                                 "dropped": 0, "by_rule": {},
                                 "symbols": [],
                                 "errors": ["pack: %s" % exc]}
        try:
            chunk.related = dict(related_stats or {})
        except Exception:
            pass
        if stage == "ask":
            from . import questions as questions_mod

            task = questions_mod.build_ask_task(
                chunk_file_list, chunk_diff(chunk_file_list), scope.files,
                lessons=selected, context=context,
                context_max_chars=context_max_chars, is_doc=chunk_is_doc,
                per_chunk=ask_cap_by_chunk[number], rules_text=_rules_text,
                pre_existing_on=pre_existing_on,
            )
        elif stage == "probe":
            from . import questions as questions_mod

            try:
                _probe_q = (probe_questions or [])[number - 1]
            except (TypeError, IndexError):
                _probe_q = {}
            _is_group = False
            _claim_count = 0
            if isinstance(_probe_q, list):
                if len(_probe_q) == 1 and isinstance(_probe_q[0], dict):
                    _probe_q = _probe_q[0]
                elif len(_probe_q) >= 2:
                    _is_group = True
                    _claim_count = len(_probe_q)
                else:
                    _probe_q = {}
            if not isinstance(_probe_q, dict):
                if not _is_group:
                    _probe_q = {}
            if _is_group:
                task = questions_mod.build_group_probe_task(
                    list(_probe_q), chunk_file_list,
                    chunk_diff(chunk_file_list), scope.files,
                    lessons=selected, context=context,
                    context_max_chars=context_max_chars,
                    rules_text=_rules_text,
                    pre_existing_on=pre_existing_on,
                )
            else:
                task = questions_mod.build_probe_task(
                    _probe_q, chunk_file_list,
                    chunk_diff(chunk_file_list), scope.files,
                    lessons=selected, context=context,
                    context_max_chars=context_max_chars,
                    rules_text=_rules_text,
                    pre_existing_on=pre_existing_on,
                )
            probe_is_group[number] = bool(_is_group)
            probe_claim_count[number] = int(_claim_count or 0)
        else:
            task = build_task(
                chunk_file_list, chunk_diff(chunk_file_list), scope.files,
                prefix=prefix, lessons=selected, context=context,
                context_max_chars=context_max_chars, is_doc=chunk_is_doc,
                code_lenses=code_lenses_text, doc_lenses=doc_lenses_text,
                related_text=related_text, rules_text=_rules_text,
                pre_existing_on=pre_existing_on,
            )
        tasks.append((number, chunk_file_list, task, chunk_is_doc))

    # Windowed scheduling: at most ``parallel`` in flight, submitting
    # the next chunk in order only when a slot frees. Before each
    # submit the budget (with reserve) and the fallback switch are
    # checked; a chunk not submitted is ``skipped``. Findings are
    # assembled in chunk order after all calls end.
    from collections import deque
    from concurrent.futures import wait, FIRST_COMPLETED

    try:
        reserve_pct = int(getattr(cfg, "verify_reserve_pct", 25))
    except (TypeError, ValueError):
        reserve_pct = 25
    fallbacks = list(fallback_engines or [])
    first_fallback = fallbacks[0] if fallbacks else None
    if first_fallback is not None:
        try:
            _fb_name, _fb_eng = first_fallback
        except (TypeError, ValueError):
            first_fallback = None
            fallbacks = []
    defaults_cache = {}

    def _defaults(eng):
        key = id(eng)
        if key not in defaults_cache:
            defaults_cache[key] = engine_defaults(eng)
        return defaults_cache[key]

    findings_by_chunk = {}
    final_meta = {}
    provisional_failed = {}
    retried_records = {}
    call_records = []
    task_by_number = {number: task for number, _f, task, _d in tasks}
    is_doc_by_number = {number: bool(_d) for number, _f, _t, _d in tasks}
    attempts = {number: 0 for number, _f, _t, _d in tasks}
    pending_new = deque([number for number, _f, _t, _d in tasks])
    retry_queue = deque()
    submitted_numbers = set()
    primary_recent_failed = []
    in_flight = {}
    blocked_reason = None
    pool = ThreadPoolExecutor(max_workers=parallel)
    try:
        def _switch_to_fallback():
            return (
                first_fallback is not None
                and len(primary_recent_failed) >= 2
                and all(primary_recent_failed[-2:])
            )

        def _take_next():
            if retry_queue:
                number = retry_queue.popleft()
                fb_name, fb_eng = first_fallback
                fb_model, fb_effort = _defaults(fb_eng)
                return (number, task_by_number[number], fb_name,
                        fb_eng, fb_model, fb_effort, 2, False)
            if pending_new:
                number = pending_new[0]
                if _switch_to_fallback():
                    fb_name, fb_eng = first_fallback
                    fb_model, fb_effort = _defaults(fb_eng)
                    pending_new.popleft()
                    return (number, task_by_number[number], fb_name,
                            fb_eng, fb_model, fb_effort, 1, False)
                pending_new.popleft()
                return (number, task_by_number[number], engine_name,
                        engine, model, effort, 1, True)
            return None

        while True:
            while len(in_flight) < parallel:
                nxt = _take_next()
                if nxt is None:
                    break
                (number, task, use_name, use_eng, use_model,
                 use_effort, attempt_no, retry_allowed) = nxt
                blocked_hit = budget.check(reserve_pct)
                if blocked_hit is not None:
                    if blocked_reason is None:
                        blocked_reason = blocked_hit
                    if attempt_no == 2:
                        retry_queue.appendleft(number)
                    else:
                        pending_new.appendleft(number)
                    # All remaining new chunks are skipped; a pending
                    # retry that cannot be submitted leaves its chunk
                    # failed with the primary result already recorded.
                    break_flag = True
                    # Put back the popped item already handled above;
                    # stop submitting further this round.
                    break
                _tools = "none" if stage == "ask" else "readonly"
                call_started = time.perf_counter()
                future = pool.submit(
                    use_eng.run, task, snapshot, _tools,
                    use_model, use_effort, "task-%d.md" % number,
                )
                budget.note_call()
                attempts[number] = attempts.get(number, 0) + 1
                submitted_numbers.add(number)
                in_flight[future] = (
                    number, task, use_name, use_eng, use_model,
                    use_effort, attempt_no, retry_allowed, call_started,
                )
            else:
                pass
            if not in_flight:
                # No work in flight: either done or budget-blocked.
                if pending_new or retry_queue:
                    # Budget blocked: mark remaining new chunks skipped.
                    break
                break
            # If the inner submit loop broke on budget, stop outer too
            # when no slot can take more work.
            if (pending_new or retry_queue) and not in_flight:
                break
            # When budget blocks further submits, still drain in-flight.
            # Check whether further submits are possible.
            more_possible = bool(pending_new or retry_queue) and (
                budget.check(reserve_pct) is None)
            done_set = None
            if more_possible and len(in_flight) >= parallel:
                from concurrent.futures import wait as _wait

                done_set, _ = _wait(
                    list(in_flight), return_when=FIRST_COMPLETED)
            elif in_flight and not more_possible:
                # Drain everything that is running.
                from concurrent.futures import wait as _wait2

                done_set, _ = _wait2(list(in_flight))
                # After draining, remaining pending are skipped.
            elif in_flight:
                from concurrent.futures import wait as _wait3

                done_set, _ = _wait3(
                    list(in_flight), return_when=FIRST_COMPLETED)
            else:
                break
            for future in list(done_set or []):
                meta = in_flight.pop(future, None)
                if meta is None:
                    continue
                (number, task, use_name, use_eng, use_model,
                 use_effort, attempt_no, retry_allowed,
                 call_started) = meta
                try:
                    result = future.result()
                except Exception as exc:
                    result = _failed_result(exc)
                rc = getattr(result, "rc", 0)
                answer = getattr(result, "text", "") or ""
                _call_tools = "none" if stage == "ask" else "readonly"
                # Whether an ask answer can be read: the call log then
                # names only the engines whose answers were used.
                _parsed = None
                if stage == "ask" and answer.strip():
                    try:
                        from . import questions as _log_questions_mod

                        _parsed = bool(
                            _log_questions_mod.parse_questions(
                                answer, {item.path for item in scope.files},
                                ask_cap_by_chunk[number])
                            or _has_done(answer))
                    except Exception:
                        _parsed = None
                try:
                    from ..engines import failure_reason as _failure_reason
                    _why = _failure_reason(result, rc, answer)
                except Exception:
                    _why = None
                calllog_mod.record(
                    calls_file,
                    engine=use_name,
                    model=use_model,
                    effort=use_effort,
                    tools=_call_tools,
                    seconds=getattr(result, "seconds", 0.0),
                    rc=rc,
                    task_chars=len(task),
                    answer_chars=len(answer),
                    review_id=review_id,
                    pass_name="hunt",
                    stage=stage,
                    usage=getattr(result, "usage", None),
                    parsed=_parsed,
                    error=_why,
                )
                try:
                    budget.note_outcome(
                        rc, len(answer), error=_why,
                        seconds=getattr(result, "seconds", None),
                        started=call_started)
                except Exception:
                    pass
                call_records.append({
                    "engine": use_name,
                    "model": use_model,
                    "effort": use_effort,
                    "seconds": getattr(result, "seconds", 0.0),
                    "rc": rc,
                    "pass": "hunt",
                    "stage": stage,
                    "task_chars": len(task),
                    "failed": False,
                })
                _write_raw(raw_dir, stage, number, answer)
                empty = (len(answer.strip()) == 0)
                failed_call = empty or (
                    int(rc or 0) != 0 and not _answer_complete(answer, stage))
                try:
                    call_records[-1]["failed"] = bool(failed_call)
                except Exception:
                    pass
                if use_name == engine_name:
                    primary_recent_failed.append(bool(failed_call))
                    primary_recent_failed = primary_recent_failed[-2:]
                if failed_call and retry_allowed and first_fallback is not None:
                    retry_queue.append(number)
                    provisional_failed[number] = (
                        use_name, int(rc or 0), answer)
                    retried_records[number] = call_records[-1]
                    continue
                provisional_failed.pop(number, None)
                if stage == "ask":
                    from . import questions as questions_mod

                    changed_paths = {item.path for item in scope.files}
                    parsed_q = questions_mod.parse_questions(
                        answer, changed_paths, ask_cap_by_chunk[number])
                    for _idx, _q in enumerate(parsed_q):
                        _q["chunk"] = number
                        _q["order"] = _idx
                    if failed_call:
                        status = "failed"
                        kept = []
                    elif not parsed_q and not _has_done(answer):
                        status = "unparsed"
                        kept = []
                    else:
                        status = "ok"
                        kept = parsed_q
                    findings_by_chunk[number] = kept
                    try:
                        _is_doc_chunk = bool(is_doc_by_number.get(number, False))
                    except Exception:
                        _is_doc_chunk = False
                    if status == "ok" and not _is_doc_chunk:
                        try:
                            _guards = questions_mod.parse_guards(
                                answer, changed_paths)
                        except Exception:
                            _guards = []
                    else:
                        _guards = []
                    final_meta[number] = {
                        "status": status,
                        "engine": use_name,
                        "rc": int(rc or 0),
                        "answer_chars": len(answer),
                        "findings": len(kept),
                        "rules_chars": int(
                            rules_chars_by_chunk.get(number, 0) or 0),
                        "guards": list(_guards or []),
                    }
                elif stage == "probe":
                    _probe_is_group = bool(probe_is_group.get(number, False))
                    try:
                        _probe_k = int(
                            probe_claim_count.get(number, 0) or 0)
                    except (TypeError, ValueError):
                        _probe_k = 0
                    if _probe_is_group and _probe_k >= 2:
                        parsed = parse_findings(
                            answer, valid,
                            allowed_by_chunk.get(number),
                            keep_claim=True, claim_count=_probe_k)
                        _no_defect_map = {}
                        _has_no_defect = False
                        _no_defect_why = None
                        try:
                            for _s, _o, _e in _scan_objects(
                                    _strip_fences(answer)):
                                if isinstance(_o, dict) and _o.get(
                                        "no_defect") is True:
                                    _cn = _coerce_claim(_o, _probe_k)
                                    if _cn is None:
                                        continue
                                    try:
                                        _why = _o.get("why")
                                    except Exception:
                                        _why = None
                                    if isinstance(_why, str):
                                        _why_s = _why
                                    elif _why is not None:
                                        try:
                                            _why_s = str(_why)
                                        except Exception:
                                            _why_s = None
                                    else:
                                        _why_s = None
                                    _why_s = _why_with_unread(_o, _why_s)
                                    if _cn not in _no_defect_map:
                                        _no_defect_map[_cn] = _why_s
                                    if _no_defect_why is None:
                                        _no_defect_why = _why_s
                                    _has_no_defect = True
                        except Exception:
                            pass
                    else:
                        parsed = parse_findings(
                            answer, valid, allowed_by_chunk.get(number))
                        _has_no_defect = False
                        _no_defect_why = None
                        try:
                            for _s, _o, _e in _scan_objects(
                                    _strip_fences(answer)):
                                if isinstance(_o, dict) and _o.get(
                                        "no_defect") is True:
                                    _has_no_defect = True
                                    _why = _o.get("why")
                                    if isinstance(_why, str):
                                        _no_defect_why = _why
                                    elif _why is not None:
                                        _no_defect_why = str(_why)
                                    _no_defect_why = _why_with_unread(_o, _no_defect_why)
                                    break
                        except Exception:
                            pass
                    if failed_call:
                        status = "failed"
                        kept = []
                    elif (not parsed and not _has_done(answer)
                            and not _has_no_defect):
                        status = "unparsed"
                        kept = []
                    else:
                        status = "ok"
                        kept = parsed
                    repaired = False
                    if status == "unparsed":
                        try:
                            _repair_blocked = budget.check(reserve_pct)
                        except Exception:
                            _repair_blocked = "error"
                        if _repair_blocked is None:
                            try:
                                from . import questions as _repair_qmod

                                _repair_cut, _ = (
                                    _repair_qmod._truncate_at_line_break(
                                        answer, 6000))
                            except Exception:
                                _repair_cut = (answer or "")[:6000]
                            repair_task = (
                                task
                                + "\n## Your previous answer was not in "
                                "the output contract\n\n"
                                "Below is your previous answer. Do not "
                                "re-check the code; rewrite the same "
                                "conclusion in the output contract above: "
                                "JSON lines only, then the done line.\n\n"
                                + (_repair_cut or ""))
                            repair_started = time.perf_counter()
                            try:
                                repair_result = use_eng.run(
                                    repair_task, snapshot, "none",
                                    use_model, use_effort,
                                    "repair-%d.md" % number)
                            except Exception as exc:
                                repair_result = _failed_result(exc)
                            repair_answer = getattr(
                                repair_result, "text", "") or ""
                            repair_rc = getattr(
                                repair_result, "rc", 0)
                            try:
                                repair_seconds = getattr(
                                    repair_result, "seconds", 0.0)
                            except Exception:
                                repair_seconds = 0.0
                            try:
                                budget.note_call()
                            except Exception:
                                pass
                            try:
                                from ..engines import failure_reason as _failure_reason
                                _why_repair = _failure_reason(repair_result, repair_rc, repair_answer)
                            except Exception:
                                _why_repair = None
                            calllog_mod.record(
                                calls_file,
                                engine=use_name,
                                model=use_model,
                                effort=use_effort,
                                tools="none",
                                seconds=repair_seconds,
                                rc=repair_rc,
                                task_chars=len(repair_task),
                                answer_chars=len(repair_answer),
                                review_id=review_id,
                                pass_name="hunt",
                                stage="probe-repair",
                                usage=getattr(repair_result, "usage", None),
                                error=_why_repair,
                            )
                            try:
                                budget.note_outcome(
                                    repair_rc, len(repair_answer),
                                    error=_why_repair,
                                    seconds=repair_seconds,
                                    started=repair_started)
                            except Exception:
                                pass
                            call_records.append({
                                "engine": use_name,
                                "model": use_model,
                                "effort": use_effort,
                                "seconds": repair_seconds,
                                "rc": repair_rc,
                                "pass": "hunt",
                                "stage": "probe-repair",
                                "task_chars": len(repair_task),
                                "failed": False,
                            })
                            _write_raw(raw_dir, "probe-repair", number,
                                       repair_answer)
                            repair_empty = (
                                len(repair_answer.strip()) == 0)
                            repair_failed = repair_empty or (
                                int(repair_rc or 0) != 0
                                and not _answer_complete(
                                    repair_answer, "probe"))
                            try:
                                call_records[-1]["failed"] = bool(
                                    repair_failed)
                            except Exception:
                                pass
                            if _probe_is_group and _probe_k >= 2:
                                repair_parsed = parse_findings(
                                    repair_answer, valid,
                                    allowed_by_chunk.get(number),
                                    keep_claim=True,
                                    claim_count=_probe_k)
                                repair_map = {}
                                repair_no_defect = False
                                repair_why = None
                                try:
                                    for _rs, _ro, _re in _scan_objects(
                                            _strip_fences(repair_answer)):
                                        if isinstance(_ro, dict) and _ro.get(
                                                "no_defect") is True:
                                            _rcn = _coerce_claim(
                                                _ro, _probe_k)
                                            if _rcn is None:
                                                continue
                                            try:
                                                _rw = _ro.get("why")
                                            except Exception:
                                                _rw = None
                                            if isinstance(_rw, str):
                                                _rw_s = _rw
                                            elif _rw is not None:
                                                try:
                                                    _rw_s = str(_rw)
                                                except Exception:
                                                    _rw_s = None
                                            else:
                                                _rw_s = None
                                            _rw_s = _why_with_unread(_ro, _rw_s)
                                            if _rcn not in repair_map:
                                                repair_map[_rcn] = _rw_s
                                            if repair_why is None:
                                                repair_why = _rw_s
                                            repair_no_defect = True
                                except Exception:
                                    pass
                            else:
                                repair_parsed = parse_findings(
                                    repair_answer, valid,
                                    allowed_by_chunk.get(number))
                                repair_no_defect = False
                                repair_why = None
                                repair_map = {}
                                try:
                                    for _rs, _ro, _re in _scan_objects(
                                            _strip_fences(repair_answer)):
                                        if isinstance(_ro, dict) and _ro.get(
                                                "no_defect") is True:
                                            repair_no_defect = True
                                            _rw = _ro.get("why")
                                            if isinstance(_rw, str):
                                                repair_why = _rw
                                            elif _rw is not None:
                                                repair_why = str(_rw)
                                            repair_why = _why_with_unread(_ro, repair_why)
                                            break
                                except Exception:
                                    pass
                            if (not repair_failed and (
                                    repair_parsed or repair_no_defect)):
                                status = "ok"
                                kept = repair_parsed
                                _no_defect_why = repair_why
                                if _probe_is_group and _probe_k >= 2:
                                    _no_defect_map = dict(repair_map)
                                answer = repair_answer
                                repaired = True
                    findings_by_chunk[number] = kept
                    final_meta[number] = {
                        "status": status,
                        "engine": use_name,
                        "rc": int(rc or 0),
                        "answer_chars": len(answer),
                        "findings": len(kept),
                        "no_defect_why": _no_defect_why,
                        "rules_chars": int(
                            rules_chars_by_chunk.get(number, 0) or 0),
                    }
                    if _probe_is_group and _probe_k >= 2:
                        try:
                            _counts = {idx: 0 for idx in range(
                                1, int(_probe_k) + 1)}
                        except Exception:
                            _counts = {}
                        _unattributed = 0
                        try:
                            for _finding in kept or []:
                                try:
                                    _fc = _finding.get("claim", None)
                                except Exception:
                                    _fc = None
                                if _fc is None:
                                    _unattributed += 1
                                elif isinstance(_fc, int) and _fc in _counts:
                                    _counts[_fc] += 1
                        except Exception:
                            pass
                        try:
                            _claims_meta = {}
                            for idx in range(1, int(_probe_k) + 1):
                                try:
                                    _why_v = _no_defect_map.get(idx)
                                except Exception:
                                    _why_v = None
                                try:
                                    _cnt = int(_counts.get(idx, 0) or 0)
                                except Exception:
                                    _cnt = 0
                                _answered = bool(
                                    _cnt > 0 or idx in (
                                        _no_defect_map or {}))
                                _claims_meta[idx] = {
                                    "answered": bool(_answered),
                                    "no_defect_why": _why_v,
                                    "findings": int(_cnt),
                                }
                        except Exception:
                            _claims_meta = {}
                        final_meta[number]["claims"] = dict(_claims_meta)
                        try:
                            final_meta[number]["unattributed"] = int(
                                _unattributed)
                        except Exception:
                            final_meta[number]["unattributed"] = 0
                    if repaired:
                        final_meta[number]["repaired"] = True
                else:
                    parsed = parse_findings(
                        answer, valid, allowed_by_chunk.get(number))
                    if failed_call:
                        status = "failed"
                        kept = []
                    elif not parsed and not _has_done(answer):
                        status = "unparsed"
                        kept = []
                    else:
                        status = "ok"
                        kept = parsed
                    findings_by_chunk[number] = kept
                    final_meta[number] = {
                        "status": status,
                        "engine": use_name,
                        "rc": int(rc or 0),
                        "answer_chars": len(answer),
                        "findings": len(kept),
                        "rules_chars": int(
                            rules_chars_by_chunk.get(number, 0) or 0),
                    }
            if (pending_new or retry_queue) and (
                    budget.check(reserve_pct) is not None):
                # Budget hit: drain in-flight without new submits.
                continue
        # The fallback engine answered for a failed call: nothing is
        # missing from the review, so the call does not count (#383).
        for number, record in retried_records.items():
            if final_meta.get(number, {}).get("status") == "ok":
                record["failed"] = False
                record["recovered"] = True
        # A failed chunk whose retry never ran (budget) stays failed.
        retried_never_submitted = False
        for number, prov in list(provisional_failed.items()):
            if number not in final_meta:
                use_name, rc_val, answer = prov
                findings_by_chunk[number] = []
                final_meta[number] = {
                    "status": "failed",
                    "engine": use_name,
                    "rc": int(rc_val or 0),
                    "answer_chars": len(answer),
                    "findings": 0,
                    "rules_chars": int(
                        rules_chars_by_chunk.get(number, 0) or 0),
                }
                retried_never_submitted = True
        # Mark chunks never submitted as skipped.
        saw_skipped = False
        for number, _files, _task, _is_doc in tasks:
            if number not in submitted_numbers and number not in final_meta:
                final_meta[number] = {
                    "status": "skipped",
                    "engine": engine_name,
                    "rc": 0,
                    "answer_chars": 0,
                    "findings": 0,
                    "rules_chars": int(
                        rules_chars_by_chunk.get(number, 0) or 0),
                }
                findings_by_chunk[number] = []
                saw_skipped = True
        if blocked_reason is not None and (
                saw_skipped or retried_never_submitted):
            budget.note_hit(blocked_reason)
            # A failed chunk whose retry never ran (budget) already has
            # its final meta; nothing more to do.
        for number, chunk in enumerate(chunks, 1):
            meta = final_meta.get(number, {
                "status": "skipped",
                "engine": engine_name,
                "rc": 0,
                "answer_chars": 0,
                "findings": 0,
                "rules_chars": int(
                    rules_chars_by_chunk.get(number, 0) or 0),
            })
            try:
                if "rules_chars" not in meta:
                    meta = dict(meta)
                    meta["rules_chars"] = int(
                        rules_chars_by_chunk.get(number, 0) or 0)
            except Exception:
                pass
            try:
                chunk.hunt = dict(meta)
            except Exception:
                pass
        findings = []
        for number, _files, _task, _is_doc in tasks:
            for finding in findings_by_chunk.get(number, []):
                finding["chunk"] = number
                if stage != "ask":
                    finding["diff_offset"] = diff_offset(
                        _task, chunk_diff(_files))
                findings.append(finding)
    finally:
        pool.shutdown(wait=True)

    if stage != "ask":
        findings.sort(key=lambda item: (item["chunk"], item["file"]))
    return findings, call_records


def _failed_result(exc):
    """EngineResult-shaped fallback for an engine call that raised."""
    from ..engines import EngineResult

    return EngineResult(
        text="", seconds=0.0, rc=1, stderr_tail=str(exc)[-2000:])
