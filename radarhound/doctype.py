"""Doctype: detect reviewable documents by content (B4b).

`signals` scores a document's text with content signals (no engine);
`decide` applies the score pre-filter (score <= 0 -> prose, no model call)
and batches the rest in classifier calls on `classifier_engine`.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil
from .snapshot import plain_path


@dataclass
class Verdict:
    kind: str
    score: int
    signals: list
    by: str
    why: str


#: Last classifier outcome as an ``(engine_name, status)`` tuple, or
#: None when no docs were classified (B16). ``status`` is ``"ok"``
#: (every batch answered), ``"failed"`` (a batch failed) or
#: ``"skipped"`` (the breaker stopped the run). Set by :func:`decide`
#: (reset to None at its start); ``_classify_changed_docs`` in
#: ``review.py`` resets it at its own start and the payload builders
#: read it from there.
LAST_STATUS = None

#: When the classifier failed or was skipped: one sentence that says why
#: and what it cost, for an ``Engine note:`` line (#45); else None.
LAST_NOTE = None

#: Why the classifier did not finish, in a few words, for the note that
#: names the engine that took over (#251); else None.
LAST_WHY = None


def _docs_word(count):
    return "%d doc%s" % (count, "" if count == 1 else "s")


#: Without the classifier, a doc is reviewed as a decision only when its
#: signals are this strong (#165); the rest are left out as prose.
FAIL_OPEN_MIN_SCORE = 3


def _fail_open(score, names, why):
    """The verdict for a doc the classifier did not answer for (#165):
    a decision when its signals are strong, else prose."""
    try:
        strong = int(score) >= FAIL_OPEN_MIN_SCORE
    except (TypeError, ValueError):
        strong = True
    return Verdict(kind="decision" if strong else "prose", score=score,
                   signals=list(names), by="fail-open", why=why)


def _cost_note(engine_name, why, verdicts):
    """The note for a classifier that did not finish: ``why`` it stopped,
    how many docs were reviewed as decisions without it (strong signals)
    and how many were left out as prose."""
    # A doc an answered batch left out fell open for another reason.
    fell = [verdict for verdict in verdicts.values()
            if getattr(verdict, "by", "") == "fail-open"
            and getattr(verdict, "why", "") != "missing from model answer"]
    decided = sum(1 for verdict in fell
                  if getattr(verdict, "kind", "") == "decision")
    left = len(fell) - decided
    note = ("the doc classifier (%s) %s; %s reviewed as decisions "
            "without it" % (
                engine_name, why, _docs_word(decided)
                + (" was" if decided == 1 else " were")))
    if left:
        note += (" (strong signals), %s with weaker signals left out as "
                 "prose" % _docs_word(left))
    return note


def recent_classifier_failures(calls_file, engine_name, n=3):
    """Count failures among the last ``n`` doctype records (B16).

    Only records with ``pass == "doctype"``, ``engine == engine_name``
    and a ``ts`` (ISO UTC, as written by ``calllog.record``) within
    the last 24 hours count, newest last. A missing/unreadable file,
    garbage lines and unparseable timestamps are skipped and count 0;
    this helper never raises.
    """
    try:
        want = int(n)
    except (TypeError, ValueError):
        want = 3
    if want <= 0:
        return 0
    try:
        entries = fsutil.read_json_lines(calls_file)[0]
    except Exception:
        return 0
    try:
        now = datetime.now(timezone.utc)
    except Exception:
        return 0
    matching = []
    for entry in entries:
        if entry.get("pass") != "doctype":
            continue
        if entry.get("engine") != engine_name:
            continue
        try:
            stamp = datetime.fromisoformat(str(entry.get("ts")))
        except (TypeError, ValueError):
            continue
        try:
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age_seconds = (now - stamp).total_seconds()
        except Exception:
            continue
        if age_seconds > 24 * 3600:
            continue
        matching.append(entry)
    recent = matching[-want:]
    failures = 0
    for entry in recent:
        try:
            rc = int(entry.get("rc", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            rc = 1
        # An empty answer ends with exit code 0 too: its line names an error.
        if rc != 0 or entry.get("error"):
            failures += 1
    return failures


NORM_RE = re.compile(
    r"\b(must not|should not|is required|must|shall|required|never|always)\b",
    re.IGNORECASE,
)

HEADING_KEYWORDS = (
    "requirement",
    "acceptance",
    "scope",
    "goal",
    "non-goal",
    "decision",
    "design",
    "plan",
    "step",
    "phase",
    "task",
    "rollout",
    "migration",
    "test plan",
    "done when",
    "success criteria",
)

ID_RE = re.compile(r"^[A-Z]{1,3}\d+[a-z]?(?:-\d+)?\b")

CHECKLIST_RE = re.compile(r"^\s*-\s*\[[ xX]\]")

TABLE_HEADERS = ("status", "owner", "priority", "batch", "gate", "row")

NUMBERED_RE = re.compile(r"^\s*(\d+)\.\s+")

INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")

AUTO_GEN_RE = re.compile(r"<!--.*?auto[- ]?generated.*?-->", re.IGNORECASE | re.DOTALL)

HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*)$")

VERSION_RE = re.compile(r"v?\d+\.\d+(\.\d+)*\b")

DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\b")

TIMESTAMP_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2}|\d{2}:\d{2}(:\d{2})?|\d{4}/\d{2}/\d{2})\b")

DOLLAR_RE = re.compile(r"^\s*\$(\s|$)")

GT_RE = re.compile(r"^\s*>")

BRACKET_RE = re.compile(
    r"^\s*\[(INFO|DEBUG|WARN|WARNING|ERROR|TRACE|LOG)[^\]]*\]",
    re.IGNORECASE,
)

BULLET_PREFIX_RE = re.compile(r"^(\s*[-*+]\s+|\s*\d+\.\s+)")


def _strip_fence_lines(line_list):
    """Return lines outside ``` fences (fence markers dropped)."""
    kept = []
    in_fence = False
    for raw_line in line_list:
        stripped_line = raw_line.strip()
        if stripped_line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(raw_line)
    return kept


def _normative_fires(line_list):
    count = 0
    for raw_line in line_list:
        if NORM_RE.search(raw_line):
            count += 1
    return count >= 3


def _requirements_fires(line_list):
    for raw_line in line_list:
        match = HEADING_RE.match(raw_line)
        if match is not None:
            heading_text = match.group(1).lower()
            for keyword in HEADING_KEYWORDS:
                if keyword in heading_text:
                    return True
    id_count = 0
    for raw_line in line_list:
        stripped_line = raw_line.strip()
        debulleted = BULLET_PREFIX_RE.sub("", stripped_line)
        if ID_RE.match(debulleted):
            id_count += 1
    return id_count >= 3


def _checklist_fires(line_list):
    count = 0
    for raw_line in line_list:
        if CHECKLIST_RE.match(raw_line):
            count += 1
    return count >= 2


def _table_fires(line_list):
    total = len(line_list)
    for idx, raw_line in enumerate(line_list):
        if "|" not in raw_line:
            continue
        lowered = raw_line.lower()
        has_header = False
        for header in TABLE_HEADERS:
            if re.search(r"\b%s\b" % re.escape(header), lowered):
                has_header = True
                break
        if not has_header:
            continue
        if idx + 1 < total:
            next_line = line_list[idx + 1]
            if re.search(r"[-:]{3,}", next_line) and "|" in next_line:
                return True
        cells = [cell.strip().lower() for cell in raw_line.split("|")]
        for header in TABLE_HEADERS:
            if header in cells:
                return True
    return False


def _steps_fires(line_list):
    run = 0
    want = 1
    for raw_line in line_list:
        match = NUMBERED_RE.match(raw_line)
        if match is not None:
            try:
                num = int(match.group(1))
            except (TypeError, ValueError):
                run = 0
                want = 1
                continue
            if num == want:
                run += 1
                want += 1
                if run >= 4:
                    return True
            elif num == 1:
                run = 1
                want = 2
            else:
                run = 0
                want = 1
        else:
            if raw_line.strip() == "":
                continue
            run = 0
            want = 1
    return False


def _default_grep(repo_dir, token):
    from . import gitutil as gitutil_mod

    try:
        out = gitutil_mod.run(
            ["grep", "-l", "-F", "--", token], cwd=str(repo_dir)
        )
    except Exception:
        return False
    return bool(out.strip())


def _code_refs_fires(text, repo_dir, grep):
    seen = []
    for token_raw in INLINE_CODE_RE.findall(text or ""):
        token = token_raw.strip()
        if not token:
            continue
        if token not in seen:
            seen.append(token)
        if len(seen) >= 20:
            break
    hits = 0
    for token in seen:
        first_piece = token.split(":")[0].split("#")[0].strip()
        candidate_list = [token, first_piece]
        found = False
        for candidate in candidate_list:
            if not candidate or not plain_path(repo_dir, candidate):
                continue
            try:
                if (Path(repo_dir) / candidate).is_file():
                    found = True
                    break
            except Exception:
                pass
        if not found:
            try:
                if grep is not None:
                    found = bool(grep(token))
                else:
                    found = bool(_default_grep(repo_dir, token))
            except Exception:
                found = False
        if found:
            hits += 1
            if hits >= 2:
                return True
    return False


def _generated_fires(text):
    if AUTO_GEN_RE.search(text or ""):
        return True
    split_lines = (text or "").splitlines()
    nonempty = [item for item in split_lines if item.strip()]
    if not nonempty:
        return False
    log_count = 0
    for raw_line in nonempty:
        if TIMESTAMP_RE.match(raw_line):
            log_count += 1
        elif DOLLAR_RE.match(raw_line):
            log_count += 1
        elif GT_RE.match(raw_line):
            log_count += 1
        elif BRACKET_RE.match(raw_line):
            log_count += 1
    return log_count > len(nonempty) / 2.0


def _changelog_fires(line_list):
    headings = []
    for raw_line in line_list:
        match = HEADING_RE.match(raw_line)
        if match is not None:
            headings.append(match.group(1).strip())
    if not headings:
        return False
    dated = 0
    for heading_text in headings:
        if VERSION_RE.search(heading_text) or DATE_RE.search(heading_text):
            dated += 1
    return dated > len(headings) / 2.0


def signals(path, text, repo=None, grep=None):
    """Score document text; return (score, [signal names])."""
    repo_dir = Path(repo) if repo is not None else Path.cwd()
    body = text if isinstance(text, str) else str(text or "")
    split_lines = body.splitlines()
    outside_lines = _strip_fence_lines(split_lines)
    names = []
    total = 0
    if _normative_fires(outside_lines):
        total += 2
        names.append("normative")
    if _requirements_fires(split_lines):
        total += 2
        names.append("requirements")
    if _checklist_fires(split_lines):
        total += 1
        names.append("checklist")
    if _table_fires(split_lines):
        total += 1
        names.append("table")
    if _steps_fires(split_lines):
        total += 1
        names.append("steps")
    if _code_refs_fires(body, repo_dir, grep):
        total += 1
        names.append("code-refs")
    if _generated_fires(body):
        total -= 3
        names.append("generated")
    if _changelog_fires(split_lines):
        total -= 2
        names.append("changelog")
    return total, names


def _excerpt_of(body):
    return (body or "")[:3000]


def _batch_docs(pending, cap):
    try:
        limit = int(cap)
    except (TypeError, ValueError):
        limit = 60000
    if limit <= 0:
        limit = 60000
    batches = []
    batch_now = []
    chars_now = 0
    for entry in pending:
        entry_chars = len(entry[3])
        if batch_now and chars_now + entry_chars > limit:
            batches.append(batch_now)
            batch_now = []
            chars_now = 0
        batch_now.append(entry)
        chars_now += entry_chars
    if batch_now:
        batches.append(batch_now)
    return batches


def _build_task(batch):
    out_lines = [
        "You classify changed documents for a code review.",
        'Is each document a decision document (a spec, plan, brief, design, ADR, runbook or task list that states what must be built or done, so a reviewer can find contradictions, gaps or wrong references in it) or prose (a report, notes, review output, transcript, model answer, changelog, README)?',
        "",
        "## Documents",
        "",
    ]
    for doc_path, line_count, sig_names, excerpt in batch:
        out_lines.append(
            json.dumps({
                "path": doc_path,
                "lines": line_count,
                "signals": list(sig_names),
                "excerpt": excerpt,
            })
        )
    out_lines.append("")
    out_lines.append(
        'One JSON line per document: {"path": ..., "kind": "decision|prose", "why": "<= 15 words"}.'
    )
    out_lines.append("")
    return "\n".join(out_lines)


def _parse_answer(answer_text, batch):
    by_path = {}
    for raw_line in (answer_text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("```"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        obj_path = obj.get("path")
        obj_kind = str(obj.get("kind") or "").strip().lower()
        obj_why = str(obj.get("why") or "")
        if not isinstance(obj_path, str) or not obj_path:
            continue
        if obj_kind not in ("decision", "prose"):
            continue
        if obj_path not in by_path:
            by_path[obj_path] = (obj_kind, obj_why)
    return by_path


#: A changed doc that adds at least this many lines, every one of them
#: also added by another changed doc, is reviewed once, through that doc
#: (#165).
COPY_MIN_LINES = 5


def _changed_pair(value):
    """``(added, removed)`` sets of stripped, non-blank lines; a plain
    iterable counts as added lines only."""
    if isinstance(value, tuple) and len(value) == 2:
        added, removed = value
    else:
        added, removed = value, ()

    def norm(lines):
        return {str(line).strip() for line in lines or ()
                if str(line).strip()}
    return norm(added), norm(removed)


def copies(changed_by_path, paths):
    """``{copy: original}`` among ``paths`` (#165).

    ``changed_by_path`` maps a path to ``(added, removed)`` lines. A doc
    is a copy when it adds at least :data:`COPY_MIN_LINES` non-blank
    lines, every one of them is also added by another of ``paths``, and
    every line it removes is removed there too: reviewing the other one
    reviews all it changed. Only the changed lines count, not the whole
    file, so two templated docs that share their headings but not their
    new lines are not copies. Of two docs changing the same lines, the
    first path is kept.
    """
    changed = {path: _changed_pair((changed_by_path or {}).get(path))
               for path in paths}
    order = sorted(paths, key=lambda path: (
        -len(changed[path][0]), -len(changed[path][1]), path))
    kept = []
    out = {}
    for path in order:
        added, removed = changed[path]
        original = None
        if len(added) >= COPY_MIN_LINES:
            original = next(
                (other for other in kept
                 if added <= changed[other][0]
                 and removed <= changed[other][1]), None)
        if original is None:
            kept.append(path)
        else:
            out[path] = original
    return out


def decide(docs, cfg, engine_getter, repo=None, calls_file=None, review_id="doctype", workdir=None,
           changed_by_path=None):
    """Classify docs; return {path: Verdict}.

    ``changed_by_path`` (``{path: (added lines, removed lines)}``) lets a doc
    whose changes are all in another changed doc be reviewed once (#165).
    """
    global LAST_STATUS, LAST_NOTE, LAST_WHY
    LAST_STATUS = None
    LAST_NOTE = None
    LAST_WHY = None
    from . import calllog as calllog_mod

    mode = getattr(cfg, "review_docs", "auto") or "auto"
    try:
        effort = getattr(cfg, "classifier_effort", "low") or "low"
    except Exception:
        effort = "low"
    try:
        cap = int(getattr(cfg, "doc_classify_max_chars", 60000))
    except (TypeError, ValueError):
        cap = 60000
    repo_dir = Path(repo) if repo is not None else Path.cwd()
    verdicts = {}
    pending = []
    for doc_path, doc_text in list(docs or []):
        body = doc_text if isinstance(doc_text, str) else str(doc_text or "")
        score, sig_names = signals(doc_path, body, repo_dir)
        line_count = len(body.splitlines())
        excerpt = _excerpt_of(body)
        if mode == "all":
            verdicts[str(doc_path)] = Verdict(
                kind="decision",
                score=score,
                signals=list(sig_names),
                by="signals",
                why="review_docs=all",
            )
        elif mode == "none":
            verdicts[str(doc_path)] = Verdict(
                kind="prose",
                score=score,
                signals=list(sig_names),
                by="signals",
                why="review_docs=none",
            )
        elif score <= 0:
            verdicts[str(doc_path)] = Verdict(
                kind="prose",
                score=score,
                signals=list(sig_names),
                by="signals",
                why="score %d <= 0" % score,
            )
        else:
            pending.append((str(doc_path), line_count, excerpt, score, list(sig_names), body))
    if mode == "auto" and changed_by_path:
        copy_of = copies(changed_by_path, [entry[0] for entry in pending])
        for entry in pending:
            if entry[0] in copy_of:
                verdicts[entry[0]] = Verdict(
                    kind="prose", score=entry[3], signals=list(entry[4]),
                    by="copy", why="copy of %s: every line it adds or "
                    "removes is changed there too" % copy_of[entry[0]])
        pending = [entry for entry in pending if entry[0] not in copy_of]
    if mode != "auto" or not pending:
        return verdicts
    batches = _batch_docs(
        [(pend_path, pend_lines, pend_names, pend_excerpt) for pend_path, pend_lines, pend_excerpt, _pend_score, pend_names, _pend_body in pending],
        cap,
    )
    path_meta = {meta_path: (meta_score, meta_names) for meta_path, _meta_lines, _meta_excerpt, meta_score, meta_names, _meta_body in pending}
    engine = None
    try:
        engine = engine_getter()
    except Exception as getter_exc:
        for getter_path, _getter_lines, _getter_excerpt, getter_score, getter_names, _getter_body in pending:
            verdicts[getter_path] = _fail_open(
                getter_score, getter_names,
                why="model call failed: %s" % str(getter_exc)[:120],
            )
        try:
            getter_name = getattr(cfg, "classifier_engine", "claude") or "claude"
        except Exception:
            getter_name = "claude"
        LAST_STATUS = (getter_name, "failed")
        LAST_WHY = "could not start"
        LAST_NOTE = _cost_note(getter_name, "could not start", verdicts)
        return verdicts
    try:
        engine_name = getattr(engine, "name", None) or getattr(cfg, "classifier_engine", "claude")
    except Exception:
        engine_name = "claude"
    try:
        spec_map = getattr(engine, "spec", None)
        if isinstance(spec_map, dict):
            model_name = spec_map.get("model")
        else:
            model_name = None
    except Exception:
        model_name = None
    try:
        breaker_on = getattr(cfg, "classifier_breaker", True)
    except Exception:
        breaker_on = True
    if breaker_on and calls_file is not None:
        try:
            breaker_failures = recent_classifier_failures(
                calls_file, engine_name, 3)
        except Exception:
            breaker_failures = 0
        if breaker_failures >= 3:
            for skip_path, _skip_lines, _skip_excerpt, skip_score, skip_names, _skip_body in pending:
                verdicts[skip_path] = _fail_open(
                    skip_score, skip_names,
                    why=("classifier skipped: its last 3 calls failed "
                         "(engine %s)" % engine_name),
                )
            LAST_STATUS = (engine_name, "skipped")
            LAST_WHY = "its last 3 calls failed"
            LAST_NOTE = _cost_note(
                engine_name,
                "was skipped because its last 3 calls failed (run `rh "
                "canary %s`)" % engine_name, verdicts)
            return verdicts
    classifier_status = "ok"
    classifier_stopped = False
    failure_kind = None
    for batch in batches:
        if classifier_stopped:
            for stop_path, _stop_lines, _stop_names, _stop_excerpt in batch:
                stop_score, stop_signals = path_meta.get(stop_path, (0, []))
                verdicts[stop_path] = _fail_open(
                    stop_score, stop_signals,
                    why="classifier stopped after a failed batch",
                )
            continue
        task = _build_task(batch)
        answer_text = ""
        answer_rc = 0
        got_answer = True
        fail_reason = ""
        tmpdir = None
        try:
            if workdir is not None:
                work_base = str(workdir)
            else:
                work_base = tempfile.mkdtemp(prefix="rh-doctype-")
                tmpdir = work_base
            try:
                result = engine.run(task, work_base, "none", model_name, effort, "doctype.md")
            finally:
                if tmpdir is not None:
                    try:
                        shutil.rmtree(tmpdir, ignore_errors=True)
                    except Exception:
                        pass
            answer_text = getattr(result, "text", "") or ""
            answer_rc = int(getattr(result, "rc", 0) or 0)
        except Exception as exc:
            got_answer = False
            fail_reason = str(exc)[:200]
            answer_text = ""
            answer_rc = 1
        call_error = None
        failed = answer_rc != 0 or not answer_text.strip()
        if not got_answer:
            call_error = "error: %s" % fail_reason if fail_reason else "error"
        elif failed:
            try:
                from .engines import failure_reason as _failure_reason
                call_error = _failure_reason(result, answer_rc, answer_text)
            except Exception:
                call_error = "exit %s" % answer_rc
        if calls_file is not None:
            try:
                calls_path = Path(calls_file)
                calllog_mod.record(
                    calls_path,
                    engine=engine_name,
                    model=model_name,
                    effort=effort,
                    tools="none",
                    seconds=float(getattr(result, "seconds", 0.0)) if got_answer else 0.0,
                    rc=answer_rc,
                    task_chars=len(task),
                    answer_chars=len(answer_text),
                    review_id=review_id,
                    pass_name="doctype",
                    usage=(getattr(result, "usage", None)
                           if got_answer else None),
                    error=call_error,
                )
            except Exception:
                pass
        if failed:
            for fail_path, _fail_lines, _fail_names, _fail_excerpt in batch:
                fail_score, fail_signals = path_meta.get(fail_path, (0, []))
                if fail_reason:
                    fail_why = "model call failed: %s" % fail_reason[:120]
                else:
                    fail_why = "model call failed (%s)" % (
                        "rc %s" % answer_rc if answer_rc else "empty answer")
                verdicts[fail_path] = _fail_open(
                    fail_score, fail_signals,
                    why=fail_why,
                )
            classifier_status = "failed"
            classifier_stopped = True
            # A non-zero exit shows its kind and the engine's last stderr
            # line, scrubbed of keys, tokens and the home folder by
            # failure_reason, so the note says why (#95). A call that
            # raised shows only "error": its text stays in calls.jsonl.
            if got_answer:
                failure_kind = str(call_error or "error")[:160]
            else:
                failure_kind = "error"
            continue
        parsed = _parse_answer(answer_text, batch)
        for parsed_path, _parsed_lines, _parsed_names, _parsed_excerpt in batch:
            parsed_score, parsed_signals = path_meta.get(parsed_path, (0, []))
            if parsed_path not in parsed:
                # The classifier ran and skipped this doc: review it, as
                # before, rather than leave it out with no note (#172
                # review).
                verdicts[parsed_path] = Verdict(
                    kind="decision", score=parsed_score,
                    signals=list(parsed_signals), by="fail-open",
                    why="missing from model answer",
                )
                continue
            kind_val, why_val = parsed[parsed_path]
            words = why_val.split()
            if len(words) > 15:
                why_val = " ".join(words[:15])
            if not why_val:
                why_val = "model classified %s" % kind_val
            verdicts[parsed_path] = Verdict(
                kind=kind_val,
                score=parsed_score,
                signals=list(parsed_signals),
                by="model",
                why=why_val,
            )
    LAST_STATUS = (engine_name, classifier_status)
    if classifier_status == "failed":
        LAST_WHY = failure_kind
        LAST_NOTE = _cost_note(
            engine_name, "failed (%s; run `rh canary %s` to check it; the "
            "call is in .radarhound/calls.jsonl)" % (
                failure_kind, engine_name), verdicts)
    return verdicts


def doc_prose_info(repo_root, head_sha, doc_path, cfg):
    """Return (is_prose, score, names) for a doc file at head, or None.

    None means not a docs file or the fetch failed (skip the finding).
    """
    from . import gitutil as gitutil_mod
    from . import router as router_mod

    try:
        if not router_mod.is_docs_file(str(doc_path), cfg):
            return None
    except Exception:
        return None
    try:
        body = gitutil_mod.run(
            ["show", "%s:%s" % (head_sha, doc_path)], cwd=str(repo_root)
        )
    except Exception:
        return None
    try:
        score, names = signals(str(doc_path), body, repo_root)
    except Exception:
        return None
    if score <= 0:
        return True, score, list(names)
    return False, score, list(names)


__all__ = [
    "LAST_STATUS",
    "Verdict",
    "decide",
    "doc_prose_info",
    "recent_classifier_failures",
    "signals",
]
