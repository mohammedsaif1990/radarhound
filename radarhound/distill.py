"""Distillation: turn feedback items into lessons (B2, ``rh learn --distill``).

Takes undistilled items in batches of ``distill_batch``. One engine
call per batch on ``distill_engine`` with tools off. Each call goes
through ``calllog.record`` with pass ``"distill"``. Items of a batch
whose call failed (``rc != 0``, or no ``{"done": true}`` line) stay
undistilled; the others are marked ``distilled: true``
(``feedback.jsonl`` rewritten atomically). After the batches: the
retirement check, ``lessons.md`` regeneration, and the summary line
``distilled N items: +A lessons, S strengthened, E edited, K skipped``,
then a line with the engine calls made and the path of ``lessons.md``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil

DISTILL_TASK_NAME = "distill.md"
DISTILL_LESSON_CAP = 60

KINDS = ("check", "suppress", "fact")
CREDIT_MISS_KINDS = ("miss", "bot_accepted")
CONFIRM_KINDS = ("declined", "bot_declined")
RETIRE_OK_KINDS = ("accepted", "miss", "bot_accepted")

RULES = """\
Rules: accepted, miss and bot_accepted items teach `check` lessons (what to
look for, general enough to catch the next case, never naming one
variable); declined and bot_declined items teach `suppress` lessons (the
class the team declines and why) or `fact` lessons (a project truth that
made the finding wrong). Prefer strengthening an existing lesson over
adding a near-duplicate. Scope each lesson to the narrowest glob that
covers its items' files (e.g. `**/sync/**`,
`src/**/*Controller.*`); use [] only for a rule that holds
everywhere. Skip items too specific to teach anything. Each lesson text
is at most 300 characters: one sentence saying what to check, suppress
or know, plus the reason in a few words.\
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _batch_items(batch):
    """Render one feedback item as a JSON line (index + fields)."""
    lines = []
    for index, item in enumerate(batch):
        lines.append(json.dumps({
            "index": index,
            "kind": item.get("kind"),
            "severity": item.get("severity"),
            "file": item.get("file"),
            "title": item.get("title"),
            "body": item.get("body"),
            "reason": item.get("reason", ""),
        }))
    return lines


def _lesson_ref(lesson):
    scope = lesson.get("scope") or []
    label = ",".join(scope) if scope else "all"
    return "%s %s [%s] %s" % (
        lesson.get("id", "?"), lesson.get("kind", "check"),
        label, lesson.get("text", ""))


def build_distill_task(batch, lessons):
    """Build the distill task text for one batch of feedback items."""
    lines = ["## Feedback items", ""]
    lines.extend(_batch_items(batch))
    lines.append("")
    lines.append("## Active lessons")
    lines.append("")
    if lessons:
        for lesson in lessons[:DISTILL_LESSON_CAP]:
            lines.append(_lesson_ref(lesson))
    else:
        lines.append("(none)")
    lines.append("")
    lines.append("## Rules")
    lines.append("")
    lines.append(RULES)
    lines.append("")
    lines.append("## Output contract")
    lines.append("")
    lines.append(
        'Answer with one JSON object per line, one op each: '
        '{"op":"add","kind":"check|suppress|fact","scope":[...],'
        '"text":"...","items":[indexes]}, '
        '{"op":"strengthen","id":"L7","items":[indexes]}, '
        '{"op":"edit","id":"L7","text":"...","items":[indexes]}, '
        '{"op":"retire","id":"L7","items":[indexes],"why":"..."}, '
        '{"op":"skip","items":[indexes]}; last line {"done": true}.'
    )
    lines.append("")
    return "\n".join(lines)


def lessons_for_items(all_lessons, batch, cap=DISTILL_LESSON_CAP):
    """Active lessons whose scope matches any batch item's file (cap 60)."""
    from . import config as config_mod

    files = [str(item.get("file") or "") for item in batch]
    picked = []
    for lesson in all_lessons or []:
        if lesson.get("retired"):
            continue
        scope = lesson.get("scope") or []
        if not scope:
            picked.append(lesson)
            continue
        if any(
            config_mod.matches_any(path, scope)
            for path in files if path
        ):
            picked.append(lesson)
        if len(picked) >= cap:
            break
    return picked[:cap]


def parse_ops(text):
    """Parse distill output into ``(ops, done)``.

    Tolerates code fences and stray prose. ``done`` is True when a
    ``{"done": true}`` line is present.
    """
    ops = []
    done = False
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("done") is True:
            done = True
            continue
        if "op" in obj:
            ops.append(obj)
    return ops, done


def _valid_indexes(items, count):
    if not isinstance(items, list) or not items:
        return None
    indexes = []
    for entry in items:
        if isinstance(entry, bool):
            return None
        try:
            number = int(entry)
        except (TypeError, ValueError, OverflowError):
            return None
        if number < 0 or number >= count:
            return None
        indexes.append(number)
    return indexes


def _text_problem(text):
    """Why a proposed lesson text was refused, in plain words."""
    if not isinstance(text, str):
        return "is not text (%s)" % type(text).__name__
    if not text:
        return "is empty"
    return "is longer than 300 characters (%d)" % len(text)


def _scope_split(scope, batch, indexes):
    """Split a proposed scope into the globs that match a file of its items
    and the ones that match none (#139).

    Returns ``None`` when ``scope`` is not a list of strings.
    """
    from . import config as config_mod

    if not isinstance(scope, list):
        return None
    for glob in scope:
        if not isinstance(glob, str):
            return None
    files = [str(batch[i].get("file") or "") for i in indexes]
    matched, unmatched = [], []
    # A pattern named twice is kept and named once.
    for glob in dict.fromkeys(scope):
        if any(path and config_mod.matches_any(path, [glob]) for path in files):
            matched.append(glob)
        else:
            unmatched.append(glob)
    return matched, unmatched


def _patterns(globs):
    """``'a'`` or ``'a', 'b'``: the globs named in a message."""
    return ", ".join(repr(g) for g in globs)


def _lesson_would_hide(lesson, batch, indexes):
    """Whether a suppress/fact ``lesson`` would have hidden each item."""
    from . import config as config_mod

    if lesson.get("kind") not in ("suppress", "fact"):
        return False
    scope = lesson.get("scope") or []
    for i in indexes:
        item = batch[i]
        if item.get("kind") not in RETIRE_OK_KINDS:
            return False
        path = str(item.get("file") or "")
        if scope and not (path and config_mod.matches_any(path, scope)):
            return False
    return True


def _credit(lesson, batch, indexes):
    """Apply miss/confirmation credits to ``lesson`` for ``indexes``."""
    for i in indexes:
        kind = batch[i].get("kind")
        if kind in CREDIT_MISS_KINDS:
            try:
                lesson["miss_catches"] = int(lesson.get("miss_catches", 0)) + 1
            except (TypeError, ValueError):
                lesson["miss_catches"] = 1
        elif kind in CONFIRM_KINDS and lesson.get("kind") in (
            "suppress", "fact"
        ):
            try:
                lesson["accepted"] = int(lesson.get("accepted", 0)) + 1
            except (TypeError, ValueError):
                lesson["accepted"] = 1


def _append_sources(lesson, batch, indexes):
    sources = lesson.get("source")
    if not isinstance(sources, list):
        sources = []
        lesson["source"] = sources
    for i in indexes:
        source = batch[i].get("source")
        if source and source not in sources:
            sources.append(source)


def _lesson_label(text, batch, indexes):
    """The proposed lesson's first words and the findings it was learned
    from, for a note about it (#253): a batch holds several findings, so
    a note must say which lesson and which findings it is about."""
    words = str(text or "").replace('"', "'").split()
    head = " ".join(words[:8]) + (" ..." if len(words) > 8 else "")
    # A finding's id; else where the feedback came from (a review
    # comment's "repo!MR#note"), or a lesson added by hand.
    names = []
    for i in indexes:
        item = batch[i]
        if item.get("fp"):
            name = "finding %s" % item.get("fp")
        elif item.get("source") and item.get("source") != "manual":
            name = str(item.get("source"))
        else:
            name = "a lesson added by hand"
        if name not in names:
            names.append(name)
    text = ", ".join(names[:3])
    if len(names) > 3:
        text += " and %d more" % (len(names) - 3)
    return '"%s", learned from %s' % (head or "no text", text or "nothing")


def apply_ops(lessons, batch, ops):
    """Validate and apply distill ``ops`` to ``lessons`` in place.

    Invalid ops are dropped with a stderr note. Returns
    ``(added, strengthened, edited, skipped, dropped_by_reason)`` where
    ``dropped_by_reason`` maps a short reason to a count.
    """
    from . import lessons as lessons_mod

    added = strengthened = edited = skipped = 0
    dropped = {}
    count = len(batch)

    def _drop(reason):
        dropped[reason] = int(dropped.get(reason, 0)) + 1

    for op in ops:
        if not isinstance(op, dict):
            _drop("bad op")
            continue
        name = op.get("op")
        indexes = _valid_indexes(op.get("items"), count)
        if indexes is None:
            print(
                "radarhound: learning: a proposed lesson change was not "
                "saved: its items must be a list of finding numbers from "
                "0 to %d (items %r)" % (count - 1, op.get("items")),
                file=sys.stderr,
            )
            _drop("bad items")
            continue
        if name == "add":
            kind = op.get("kind")
            text = op.get("text", "")
            scope = op.get("scope")
            if kind not in KINDS:
                print(
                    "radarhound: learning: a proposed lesson (%s) was not "
                    "saved: its kind %r is not one of %s"
                    % (_lesson_label(text, batch, indexes), kind,
                       ", ".join(sorted(KINDS))),
                    file=sys.stderr,
                )
                _drop("bad kind")
                continue
            if not isinstance(text, str) or not 1 <= len(text) <= 300:
                print(
                    "radarhound: learning: a proposed lesson (%s) was not "
                    "saved: its text %s" % (
                        _lesson_label(text if isinstance(text, str) else "",
                                      batch, indexes),
                        _text_problem(text)),
                    file=sys.stderr,
                )
                _drop("bad text")
                continue
            split = _scope_split(scope, batch, indexes)
            sources = ", ".join(sorted({str(batch[i].get("file") or "?")
                                        for i in indexes}))
            label = _lesson_label(text, batch, indexes)
            if split is None:
                print(
                    "radarhound: learning: a proposed lesson (%s) was not "
                    "saved: its file pattern %r is not a list of patterns"
                    % (label, scope),
                    file=sys.stderr,
                )
                _drop("bad scope")
                continue
            matched, unmatched = split
            if unmatched and not matched:
                print(
                    "radarhound: learning: a proposed lesson (%s) was not "
                    "saved: its file pattern%s %s match%s none of the files "
                    "it was learned from (%s)" % (
                        label, "s" if len(unmatched) > 1 else "",
                        _patterns(unmatched),
                        "" if len(unmatched) > 1 else "es",
                        sources),
                    file=sys.stderr,
                )
                _drop("bad scope")
                continue
            scope = matched
            new_id = lessons_mod.next_id(lessons)
            if unmatched:
                # Keep the lesson on the patterns its findings back (#139).
                print(
                    "radarhound: learning: lesson %s (%s) was saved without "
                    "the file pattern%s %s: %s none of the files it was "
                    "learned from (%s); it covers %s" % (
                        new_id, label,
                        "s" if len(unmatched) > 1 else "",
                        _patterns(unmatched),
                        "they match" if len(unmatched) > 1 else "it matches",
                        sources, _patterns(matched)),
                    file=sys.stderr,
                )
            record = {
                "id": new_id,
                "kind": kind,
                "scope": list(scope),
                "text": text,
                "source": [],
                "hits": 0,
                "accepted": 0,
                "declined": 0,
                "miss_catches": 0,
                "created": _now(),
                "last_used": _now(),
                "retired": False,
            }
            _append_sources(record, batch, indexes)
            _credit(record, batch, indexes)
            lessons.append(record)
            added += 1
        elif name in ("strengthen", "edit"):
            lesson = lessons_mod.get_lesson(lessons, op.get("id"))
            if lesson is None or lesson.get("retired"):
                print(
                    "radarhound: learning: a proposed %s of lesson %r was "
                    "not saved: there is no such lesson, or it is retired"
                    % (name, op.get("id")),
                    file=sys.stderr,
                )
                _drop("unknown id")
                continue
            if name == "edit":
                text = op.get("text", "")
                if not isinstance(text, str) or not 1 <= len(text) <= 300:
                    print(
                        "radarhound: learning: a proposed edit of lesson %r "
                        "was not saved: its text %s"
                        % (op.get("id"), _text_problem(text)),
                        file=sys.stderr,
                    )
                    _drop("bad text")
                    continue
                lesson["text"] = text
                edited += 1
            else:
                strengthened += 1
            _append_sources(lesson, batch, indexes)
            _credit(lesson, batch, indexes)
        elif name == "retire":
            lesson = lessons_mod.get_lesson(lessons, op.get("id"))
            why = op.get("why", "")
            if lesson is None or lesson.get("retired"):
                print(
                    "radarhound: learning: lesson %r was not retired: there "
                    "is no such lesson, or it is retired already"
                    % (op.get("id"),),
                    file=sys.stderr,
                )
                _drop("unknown id")
                continue
            if not isinstance(why, str) or not why.strip():
                print(
                    "radarhound: learning: lesson %r was not retired: no "
                    "reason was given" % (op.get("id"),),
                    file=sys.stderr,
                )
                _drop("no reason")
                continue
            if not _lesson_would_hide(lesson, batch, indexes):
                print(
                    "radarhound: learning: lesson %r was not retired: the "
                    "findings it cites are ones the lesson would not have "
                    "hidden" % (op.get("id"),),
                    file=sys.stderr,
                )
                _drop("would not hide")
                continue
            lesson["retired"] = "distill: %s" % why.strip()
        elif name == "skip":
            skipped += 1
        else:
            print(
                "radarhound: learning: an unknown lesson action %r was "
                "ignored" % (name,),
                file=sys.stderr,
            )
            _drop("unknown op")
            continue
    return added, strengthened, edited, skipped, dropped


def _engine_for(cfg):
    from . import engines as engines_mod

    name = getattr(cfg, "distill_engine", "") or getattr(
        cfg, "verify_engine", "claude")
    return engines_mod.get_engine(name, cfg), name


def _distill_error(result, done=True):
    """Why a distill call failed, or None: a call that raised says so, a
    failed exit gives failure_reason, and a clean exit whose answer has
    no done line says that (#117)."""
    raised = getattr(result, "raised", None)
    if raised:
        return raised
    from .engines import failure_reason as _failure_reason
    why = _failure_reason(result)
    if why:
        return why
    return None if done else "the answer had no done line"


def run_distillation(root, cfg=None, engine=None, memory_dir=None,
                     skip_if_busy=False):
    """Distill all undistilled feedback items; returns a summary dict.
    Listed by ``rh running`` while it runs (#191 review).

    One distillation runs at a time, because two would learn the same items
    twice (#452). A second one waits for the first. With ``skip_if_busy`` it
    returns False at once and leaves the items to a later run."""
    from . import lessons as lessons_mod
    from . import running as running_mod

    turn = lessons_mod._memory_base(root, memory_dir) / "distill.lock"
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(fsutil.file_lock(
                turn, 0 if skip_if_busy else fsutil.PAID_WAIT_S))
        except fsutil.LockTimeout:
            if not skip_if_busy:
                raise
            return False
        running_path = running_mod.register(root, "distilling lessons",
                                            limit_s=3600.0)
        try:
            return _run_distillation(root, cfg=cfg, engine=engine,
                                     memory_dir=memory_dir)
        finally:
            running_mod.unregister(running_path)


def _run_distillation(root, cfg=None, engine=None, memory_dir=None):
    from . import budget as budget_mod
    from . import calllog
    from . import canary as canary_mod
    from . import config as config_mod
    from . import feedback as feedback_mod
    from . import lessons as lessons_mod

    root = Path(root)
    if cfg is None:
        cfg = config_mod.load(root)
    try:
        batch_size = int(getattr(cfg, "distill_batch", 40))
    except (TypeError, ValueError):
        batch_size = 40
    if batch_size <= 0:
        batch_size = 40
    items = feedback_mod.load_feedback(root, memory_dir)
    pending = [item for item in items if not item.get("distilled", False)]
    lessons = lessons_mod.load_lessons(root, memory_dir)
    as_read = copy.deepcopy(lessons)
    total_added = total_strengthened = total_edited = total_skipped = 0
    total_dropped = 0
    dropped_by_reason = {}
    distilled = 0
    failed = 0
    first_error = ""
    if engine is None and pending:
        engine, engine_name = _engine_for(cfg)
    elif engine is not None:
        engine_name = getattr(engine, "name", "engine")
    else:
        engine_name = getattr(cfg, "distill_engine", "") or "claude"
    if pending:
        entries = canary_mod.read_canary(root)
        canary_mod.require_engine(entries, engine_name, "distill", False,
                                  cfg=cfg, engine=engine)
    batches = (
        (len(pending) + batch_size - 1) // batch_size if pending else 0)
    calls_file = root / ".radarhound" / "calls.jsonl"
    # Only the failure stop of a review's budget (#316).
    streak = budget_mod.Budget(
        batches, 0, fail_streak_limit=getattr(cfg, "engine_fail_streak", 6))
    not_tried = 0
    for start in range(0, len(pending), batch_size):
        if streak.failing():
            not_tried = batches - start // batch_size
            break
        batch = pending[start: start + batch_size]
        refs = lessons_for_items(lessons, batch)
        task = build_distill_task(batch, refs)
        workdir = tempfile.mkdtemp(prefix="rh-learn-")
        call_started = time.perf_counter()
        try:
            try:
                result = engine.run(
                    task, workdir, "none", None, None, DISTILL_TASK_NAME)
            except Exception as exc:
                from .engines import EngineResult, raised_reason

                result = EngineResult(
                    text="", seconds=0.0, rc=1,
                    stderr_tail=str(exc)[-2000:])
                result.raised = raised_reason(exc)
            text = getattr(result, "text", "") or ""
            ops, done = parse_ops(text)
            _why = _distill_error(result, done)
            calllog.record(
                calls_file,
                engine=engine_name,
                model=None,
                effort=None,
                tools="none",
                seconds=getattr(result, "seconds", 0.0),
                rc=getattr(result, "rc", 0),
                task_chars=len(task),
                answer_chars=len(getattr(result, "text", "") or ""),
                review_id="learn",
                pass_name="distill",
                usage=getattr(result, "usage", None),
                error=_why,
            )
            bad = getattr(result, "rc", 0) != 0 or not done
            streak.note_outcome(1 if bad else 0, 1, error=_why,
                                seconds=getattr(result, "seconds", None),
                                started=call_started)
            if bad:
                failed += 1
                if not first_error:
                    # Scrubbed last line with "exit N"/"timed out", as
                    # the classifiers do (#117).
                    first_error = (_why or "failed")[:200]
                continue
            counts = apply_ops(lessons, batch, ops)
            total_added += counts[0]
            total_strengthened += counts[1]
            total_edited += counts[2]
            total_skipped += counts[3]
            for reason, number in (counts[4] or {}).items():
                dropped_by_reason[reason] = int(
                    dropped_by_reason.get(reason, 0)) + int(number)
                total_dropped += int(number)
            for item in batch:
                item["distilled"] = True
            distilled += len(batch)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    # A long wait: the engine calls are paid, and giving up loses them.
    with feedback_mod.store_lock(root, memory_dir, fsutil.PAID_WAIT_S):
        lessons = lessons_mod.merge_run(
            lessons, as_read,
            lessons_mod.load_lessons(root, memory_dir))
        lessons_mod.check_retirement(lessons)
        # An item counts as distilled only when its lessons are saved.
        lessons_mod.save_with(
            root, lessons,
            lambda: feedback_mod.save_distilled(root, items, memory_dir),
            memory_dir)
    if dropped_by_reason:
        reasons = ", ".join(
            "%s: %d" % (reason, dropped_by_reason[reason])
            for reason in sorted(dropped_by_reason))
    else:
        reasons = "none"
    if failed:
        err_part = "%s; run `rh canary %s` to check the engine; the calls "             "are in .radarhound/calls.jsonl" % (
                (first_error or "failed")[:200], engine_name)
    else:
        err_part = "none"
    stop_part = ""
    if not_tried:
        stop_part = "; %d batches not tried: %s" % (
            not_tried, streak.failing())
    print(
        "distilled %d items in %d batches: +%d lessons, %d strengthened, "
        "%d edited, %d skipped; %d batches failed (first error: %s)%s; "
        "%d ops dropped (%s)"
        % (distilled, batches - not_tried, total_added, total_strengthened,
           total_edited, total_skipped, failed, err_part, stop_part,
           total_dropped, reasons)
    )
    calls = batches - not_tried
    if calls:
        if distilled:
            outcome = ("verdicts, declines included, feed the lessons in %s"
                       % lessons_mod.lessons_md_path(root, memory_dir))
        else:
            outcome = "no batch worked, so the verdicts stay collected"
        print("  this took %d engine call%s (%s); %s"
              % (calls, "" if calls == 1 else "s", engine_name, outcome))
    return {
        "distilled": distilled,
        "batches": batches,
        "added": total_added,
        "strengthened": total_strengthened,
        "edited": total_edited,
        "skipped": total_skipped,
        "failed": failed,
        "first_error": first_error,
        "not_tried": not_tried,
        "dropped": total_dropped,
        "dropped_by_reason": dict(dropped_by_reason),
    }


__all__ = [
    "apply_ops",
    "build_distill_task",
    "lessons_for_items",
    "parse_ops",
    "run_distillation",
]
