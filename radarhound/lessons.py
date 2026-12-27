"""Lessons store: ``memory/lessons.jsonl`` plus generated ``memory/lessons.md`` (B2).

One record per lesson, rewritten atomically (temp file + ``os.replace``)::

    {id: "L<n>", kind: "check"|"suppress"|"fact", scope: [globs] ([] = whole
    repo), text (<= 300 chars), source: ["<repo>!<mr>#<i>" | "fp:<fp>" |
    "manual"], hits, accepted, declined, miss_catches, created, last_used,
    retired: false | "<reason>"}.

``usefulness = accepted + miss_catches - declined``. Automatic retirement
applies to ``check`` lessons only: a check lesson with ``hits >= 10`` and
``usefulness <= 0`` is retired (``retired = "usefulness <= 0 after N
uses"``), checked after every distillation and every feedback.
``suppress`` and ``fact`` lessons never retire on usefulness; they retire
only by ``rh lessons retire`` or ``replace``, or by a distill ``retire`` op.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil

LESSONS_FILE = "memory/lessons.jsonl"
LESSONS_MD = "memory/lessons.md"

KINDS = ("check", "suppress", "fact")

_SOURCES_MR_RE = re.compile(r"^(?:[^!]+!|[^!#]+#)(\d+)#")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _memory_base(root, memory_dir=None):
    """Return the memory directory for ``root``.

    Default ``.radarhound/memory``; ``memory_dir`` (the global
    ``--memory-dir``) is repo-relative unless absolute.
    """
    if memory_dir is None:
        return Path(root) / ".radarhound" / "memory"
    candidate = Path(memory_dir)
    if candidate.is_absolute():
        return candidate
    return Path(root) / candidate


def lessons_path(root, memory_dir=None):
    """Return the ``lessons.jsonl`` path for a repo ``root``."""
    return _memory_base(root, memory_dir) / "lessons.jsonl"


def lessons_md_path(root, memory_dir=None):
    """Return the ``lessons.md`` path for a repo ``root``."""
    return _memory_base(root, memory_dir) / "lessons.md"


def usefulness(lesson):
    """Return ``accepted + miss_catches - declined`` for a lesson."""
    try:
        accepted = int(lesson.get("accepted", 0))
    except (TypeError, ValueError):
        accepted = 0
    try:
        misses = int(lesson.get("miss_catches", 0))
    except (TypeError, ValueError):
        misses = 0
    try:
        declined = int(lesson.get("declined", 0))
    except (TypeError, ValueError):
        declined = 0
    return accepted + misses - declined


def _lessons_file(root_or_path, memory_dir=None):
    """Resolve the ``lessons.jsonl`` path for a root or explicit path."""
    candidate = Path(root_or_path)
    if candidate.suffix == ".jsonl" and "lessons" in candidate.name:
        return candidate
    return _memory_base(root_or_path, memory_dir) / "lessons.jsonl"


def load_lessons(root_or_path, memory_dir=None):
    """Load lessons from a repo root or an explicit jsonl path.

    Returns a list of lesson dicts (``[]`` when missing). Damaged lines
    are skipped, and a count that is infinite starts again at 0.
    """
    path = _lessons_file(root_or_path, memory_dir)
    lessons = fsutil.load_json_lines(path, "id")
    for lesson in lessons:
        for name, value in lesson.items():
            if isinstance(value, float) and math.isinf(value):
                lesson[name] = 0
    return lessons


def save_lessons(root_or_path, lessons, memory_dir=None):
    """Rewrite the lessons store atomically (one JSON record per line)."""
    path = _lessons_file(root_or_path, memory_dir)
    fsutil.write_json_lines(
        path, sorted(lessons, key=lambda item: item.get("id", "")), "id")
    return path


def next_id(lessons):
    """Return the next ``L<n>`` id (1 + max existing)."""
    best = 0
    for lesson in lessons or []:
        text = str(lesson.get("id", ""))
        if text.startswith("L"):
            try:
                number = int(text[1:])
            except ValueError:
                continue
            best = max(best, number)
    return "L%d" % (best + 1)


def get_lesson(lessons, lesson_id):
    """Return the lesson with ``id`` or None."""
    for lesson in lessons or []:
        if lesson.get("id") == lesson_id:
            return lesson
    return None


COUNTERS = ("hits", "accepted", "declined", "miss_catches")


def _count(lesson, name):
    try:
        return int((lesson or {}).get(name, 0) or 0)
    except (TypeError, ValueError):
        return 0


def merge_run(lessons, start, disk):
    """The lessons to save after a long run (#452).

    ``start`` has the lessons as the run read them, ``lessons`` what the run
    made of them and ``disk`` what is there now. A distillation holds the
    lessons for minutes while commands add, retire, edit and count them
    (#74), so what is on disk stands and only what the run changed is added
    to it: its new lessons, under a free id, its counts, its sources, and
    each other field nobody else changed."""
    before = {lesson.get("id"): lesson for lesson in start or []}
    merged = [dict(lesson) for lesson in disk or []]
    on_disk = {lesson.get("id"): lesson for lesson in merged}
    for lesson in lessons or []:
        lid = lesson.get("id")
        old = before.get(lid)
        if old is None:
            if lid in on_disk:
                lesson = dict(lesson, id=next_id(merged))
            merged.append(lesson)
            on_disk[lesson.get("id")] = lesson
            continue
        now = on_disk.get(lid)
        if now is None:
            continue  # removed meanwhile
        for name, value in lesson.items():
            if value == old.get(name):
                continue
            if name in COUNTERS:
                now[name] = (_count(now, name) + _count(lesson, name)
                             - _count(old, name))
            elif name == "source":
                had = list(now.get(name) or [])
                now[name] = had + [item for item in value if item not in had]
            elif now.get(name) == old.get(name):
                now[name] = value
    return merged


def is_active(lesson):
    """True when the lesson is not retired."""
    return not lesson.get("retired")


def check_retirement(lessons):
    """Retire ``check`` lessons with ``hits >= 10`` and ``usefulness <= 0``.

    Returns the number of newly retired lessons. Suppress/fact lessons
    never retire here.
    """
    retired = 0
    for lesson in lessons or []:
        if lesson.get("retired"):
            continue
        if lesson.get("kind") != "check":
            continue
        try:
            hits = int(lesson.get("hits", 0))
        except (TypeError, ValueError):
            hits = 0
        if hits >= 10 and usefulness(lesson) <= 0:
            lesson["retired"] = "usefulness <= 0 after %d uses" % hits
            retired += 1
    return retired


def _scope_label(scope):
    if not scope:
        return "all"
    return ", ".join(scope)


def regenerate_md(root_or_path, lessons=None, memory_dir=None):
    """Regenerate ``memory/lessons.md`` from ``lessons``.

    Three sections (Checks, Suppressions, Facts), each lesson as
    ``- **L7** [scope globs or "all"] text (used 4, +2 / -0)``; a fourth
    section "Retired" lists retired ids and reasons.
    """
    if lessons is None:
        lessons = load_lessons(root_or_path, memory_dir)
        path = lessons_md_path(root_or_path, memory_dir)
    else:
        candidate = Path(root_or_path)
        if candidate.suffix == ".jsonl" or (
            candidate.suffix == ".md" and "lessons" in candidate.name
        ):
            path = candidate.parent / "lessons.md"
        elif candidate.suffix == ".md":
            path = candidate
        else:
            path = lessons_md_path(root_or_path, memory_dir)
    groups = {"check": [], "suppress": [], "fact": []}
    retired = []
    for lesson in lessons or []:
        if lesson.get("retired"):
            retired.append(lesson)
            continue
        groups.get(lesson.get("kind"), groups["check"]).append(lesson)

    def line(lesson):
        try:
            hits = int(lesson.get("hits", 0))
        except (TypeError, ValueError):
            hits = 0
        try:
            accepted = int(lesson.get("accepted", 0))
        except (TypeError, ValueError):
            accepted = 0
        try:
            misses = int(lesson.get("miss_catches", 0))
        except (TypeError, ValueError):
            misses = 0
        try:
            declined = int(lesson.get("declined", 0))
        except (TypeError, ValueError):
            declined = 0
        return "- **%s** [%s] %s (used %d, +%d / -%d)" % (
            lesson.get("id", "?"),
            _scope_label(lesson.get("scope") or []),
            lesson.get("text", ""),
            hits,
            accepted + misses,
            declined,
        )

    out = ["# Project lessons", ""]
    for title, kind in (
        ("Checks", "check"),
        ("Suppressions", "suppress"),
        ("Facts", "fact"),
    ):
        out.append("## %s" % title)
        out.append("")
        items = sorted(groups[kind], key=lambda item: item.get("id", ""))
        if not items:
            out.append("(none)")
            out.append("")
        else:
            for lesson in items:
                out.append(line(lesson))
            out.append("")
    out.append("## Retired")
    out.append("")
    if not retired:
        out.append("(none)")
        out.append("")
    else:
        for lesson in sorted(retired, key=lambda item: item.get("id", "")):
            out.append(
                "- **%s** %s"
                % (lesson.get("id", "?"), lesson.get("retired", ""))
            )
        out.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")
    return str(path)


def save_and_regenerate(root, lessons, memory_dir=None):
    """Save ``lessons`` and regenerate ``lessons.md``."""
    save_lessons(root, lessons, memory_dir)
    regenerate_md(root, lessons, memory_dir)


def save_with(root, lessons, write, memory_dir=None):
    """Save ``lessons`` and then call ``write()``, which saves what they
    come from. When that fails, the lessons on disk are taken back, so the
    same command run again counts everything once."""
    before = load_lessons(root, memory_dir)
    save_lessons(root, lessons, memory_dir)
    try:
        write()
    except Exception:
        save_lessons(root, before, memory_dir)
        raise
    regenerate_md(root, lessons, memory_dir)


def count_with(root, changes, write, memory_dir=None):
    """Add ``changes``, ``{(lesson id, counter): number}``, to the counts of
    the lessons and save them with ``write()`` (:func:`save_with`)."""
    if not any(changes.values()):
        write()
        return
    lessons = load_lessons(root, memory_dir)
    for (lesson_id, name), delta in changes.items():
        lesson = get_lesson(lessons, lesson_id)
        if lesson is None or not delta:
            continue
        lesson[name] = max(0, _count(lesson, name) + delta)
    check_retirement(lessons)
    save_with(root, lessons, write, memory_dir)


def add_lesson(root, kind, scope, text, source="manual",
               memory_dir=None, replaces=None):
    """Append one lesson; returns the new record.

    ``scope`` is a list of globs (``[]`` = whole repo). ``text`` must be
    1-300 chars. ``replaces`` is the id of the lesson that the new one
    retires, in the same write (#363).
    """
    if kind not in KINDS:
        raise ValueError("bad kind: %r" % (kind,))
    text = str(text or "")
    if not 1 <= len(text) <= 300:
        raise ValueError("lesson text must be 1-300 chars")
    from . import feedback as feedback_mod

    with feedback_mod.store_lock(root, memory_dir):
        lessons = load_lessons(root, memory_dir)
        record = {
            "id": next_id(lessons),
            "kind": kind,
            "scope": list(scope or []),
            "text": text,
            "source": ([source] if isinstance(source, str)
                       else list(source or [])),
            "hits": 0,
            "accepted": 0,
            "declined": 0,
            "miss_catches": 0,
            "created": _now(),
            "last_used": _now(),
            "retired": False,
        }
        for lesson in lessons:
            if replaces and lesson.get("id") == replaces:
                lesson["retired"] = "replaced by %s" % record["id"]
        lessons.append(record)
        save_and_regenerate(root, lessons, memory_dir)
    return record


def sources_mrs(lesson):
    """Return the set of MR and PR numbers in a lesson's ``source`` list.

    Reads ``<repo>!<mr>#...`` (import ``#<i>`` and GitLab ``#n<note id>``)
    and GitHub's ``<repo>#<pr>#n<comment id>``; ``fp:`` and ``manual``
    sources carry no number.
    """
    numbers = set()
    for source in (lesson or {}).get("source") or []:
        match = _SOURCES_MR_RE.match(str(source))
        if match:
            try:
                numbers.add(int(match.group(1)))
            except ValueError:
                continue
    return numbers


def _lesson_sort_key(lesson):
    try:
        last = str(lesson.get("last_used") or "")
    except Exception:
        last = ""
    return (usefulness(lesson), last, str(lesson.get("id", "")))


def select_for_chunk(lessons, chunk_files, max_per_chunk=30, max_chars=6000):
    """Select active lessons for one chunk.

    Active (not retired) lessons whose ``scope`` is ``[]`` or has a glob
    matching any file in the chunk (B1a ``matches_any``). Order:
    usefulness desc, then ``last_used`` desc, then id. Capped at
    ``max_per_chunk`` lessons and ``max_chars`` whole lesson lines.
    Returns the selected lesson dicts in display order.
    """
    from . import config as config_mod

    files = [str(path).replace("\\", "/") for path in (chunk_files or [])]
    candidates = []
    for lesson in lessons or []:
        if lesson.get("retired"):
            continue
        scope = lesson.get("scope") or []
        if not scope:
            candidates.append(lesson)
            continue
        matched = False
        for path in files:
            if config_mod.matches_any(path, scope):
                matched = True
                break
        if matched:
            candidates.append(lesson)
    candidates.sort(key=_lesson_sort_key, reverse=True)
    try:
        limit = int(max_per_chunk)
    except (TypeError, ValueError):
        limit = 30
    try:
        char_limit = int(max_chars)
    except (TypeError, ValueError):
        char_limit = 6000
    selected = []
    chars = 0
    for lesson in candidates:
        if len(selected) >= limit:
            break
        text = "- [%s %s] %s" % (
            lesson.get("id", "?"),
            lesson.get("kind", "check"),
            lesson.get("text", ""),
        )
        if selected and chars + len(text) + 1 > char_limit:
            break
        if not selected and len(text) > char_limit:
            break
        selected.append(lesson)
        chars += len(text) + (1 if selected else 0)
    return selected


def lesson_line(lesson):
    """Render one lesson as ``- [L7 check] text``."""
    return "- [%s %s] %s" % (
        lesson.get("id", "?"),
        lesson.get("kind", "check"),
        lesson.get("text", ""),
    )


LESSONS_PREAMBLE = (
    "Checks are things to look for. Suppressions are classes this "
    "team declines: do not report them. Facts are true for this project."
)


def render_section(selected):
    """Render the ``## Project lessons`` body lines for ``selected``."""
    if not selected:
        return ["none yet"]
    lines = [LESSONS_PREAMBLE]
    for lesson in selected:
        lines.append(lesson_line(lesson))
    return lines


__all__ = [
    "KINDS",
    "LESSONS_FILE",
    "LESSONS_MD",
    "LESSONS_PREAMBLE",
    "add_lesson",
    "check_retirement",
    "count_with",
    "get_lesson",
    "is_active",
    "lesson_line",
    "lessons_md_path",
    "lessons_path",
    "load_lessons",
    "next_id",
    "regenerate_md",
    "render_section",
    "save_and_regenerate",
    "save_lessons",
    "save_with",
    "select_for_chunk",
    "sources_mrs",
    "usefulness",
]
