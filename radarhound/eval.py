"""Eval harness: ``rh eval <key.json>`` (B3).

Key format: a JSON object ``{"<mr>": {base, head,
from_mr_base, review_note, findings: [{sev, file, line, body,
replies: [str]}]}}``. Runs full reviews through the normal pipeline
(router forced to review), matches to the key with one matcher call
per MR-run on ``verify_engine`` (tools off; a failed call is made
again, and the eval stops when it keeps failing), writes
``.radarhound/eval/<run_id>/<mr>-r<k>.json`` + ``.md`` and one line
per repeat to ``.radarhound/eval.jsonl``. Eval mode never updates
``state.json``, ``findings.jsonl`` or lesson ``hits``/``last_used``.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

EVAL_TASK_NAME = "match.md"

# How often the matcher is asked about one MR before the eval stops.
MATCH_TRIES = 3

TITLE_RE = re.compile(r"(?m)^\*\*([^*\n]{8,220})\*\*[ \t]*$")

_BASENAME_RE = re.compile(r"^([^:#]+)")
_CITE_RE = re.compile(r"^[\w.$-]+\.[A-Za-z0-9]+$")


def _evidence_basename(entry):
    text = str(entry or "").replace("\\", "/")
    text = re.sub(r"^[A-Za-z]:", "", text)
    match = _BASENAME_RE.match(text)
    if not match:
        return ""
    head = match.group(1).strip()
    if not head:
        return ""
    return head.rsplit("/", 1)[-1].strip()


def _is_cite(basename):
    if not basename:
        return False
    return bool(_CITE_RE.match(basename))


def outside_diff_cite_pct(kept, refuted, changed_files):
    changed_basenames = set()
    for path in changed_files or []:
        base = str(path).replace("\\", "/").rsplit("/", 1)[-1].strip()
        if base:
            changed_basenames.add(base)
    cites = 0
    outside = 0
    findings = list(kept or [])
    for entry in list(refuted or []):
        if isinstance(entry, dict) and "finding" in entry:
            findings.append(entry.get("finding") or {})
        else:
            findings.append(entry)
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        for raw in finding.get("evidence") or []:
            base = _evidence_basename(raw)
            if not _is_cite(base):
                continue
            cites += 1
            if base not in changed_basenames:
                outside += 1
    if cites == 0:
        return 0.0
    return round(100.0 * outside / cites, 1)


def hunt_task_chars(calls):
    total = 0
    for entry in calls or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("pass") != "hunt":
            continue
        try:
            total += int(entry.get("task_chars", 0) or 0)
        except (TypeError, ValueError):
            continue
    return total


def hunt_minutes(calls):
    total = 0.0
    for entry in calls or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("pass") != "hunt":
            continue
        try:
            total += float(entry.get("seconds", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
    return round(total / 60.0, 2)


ASK_STAGES = ("ask", "sibling", "triage")


def _stage_seconds(calls, stages):
    """Sum ``seconds`` for call records whose ``stage`` is in ``stages``."""
    wanted = set(stages or [])
    total = 0.0
    for entry in calls or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("stage") or "") not in wanted:
            continue
        try:
            total += float(entry.get("seconds", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
    return total



def _now():
    return datetime.now(timezone.utc).isoformat()


def key_title(body):
    """Title of a key finding: first bold-only line, else 120 chars."""
    text = body or ""
    match = TITLE_RE.search(text)
    if match:
        return match.group(1).strip()
    return text[:120]


def _decline_re():
    from . import botimport as botimport_mod

    return botimport_mod.decline_pattern()


def is_declined_key_finding(finding, decline_re=None):
    """True when a key finding's FIRST reply declines it."""
    if decline_re is None:
        decline_re = _decline_re()
    replies = finding.get("replies") or []
    if not replies:
        return False
    first = str(replies[0] or "")
    if decline_re.search(first):
        return True
    stripped = first.lstrip()
    return stripped.startswith("Declined") or stripped.startswith(
        "Declining")


def denominator_findings(findings, decline_re=None):
    """Key findings counted in the denominator (Major/Critical, kept)."""
    if decline_re is None:
        decline_re = _decline_re()
    out = []
    for finding in findings or []:
        sev = finding.get("sev")
        if sev not in ("Major", "Critical"):
            continue
        if is_declined_key_finding(finding, decline_re):
            continue
        out.append(finding)
    return out


def load_key(path):
    """Load an eval key file (JSON object keyed by MR)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("eval key must be a JSON object")
    return data


def parse_mr_selection(key_data, mr_arg):
    """Return the selected MR keys (strings) in sorted order."""
    all_keys = sorted(key_data.keys(), key=lambda item: str(item))
    if mr_arg is None:
        return all_keys
    wanted = []
    for part in str(mr_arg).split(","):
        part = part.strip()
        if part:
            wanted.append(part)
    wanted_set = set(wanted)
    selected = []
    for key in all_keys:
        if str(key) in wanted_set:
            selected.append(key)
            continue
        if _is_int(key) and str(int(key)) in wanted_set:
            selected.append(key)
    return sorted(selected, key=lambda item: str(item))


def _is_int(value):
    try:
        int(value)
        return True
    except (TypeError, ValueError):
        return False


def _mr_int(key):
    try:
        return int(key)
    except (TypeError, ValueError):
        return None


def check_shas_exist(root, selected_entries):
    """Exit 2 naming the MR and missing sha (no fetch)."""
    from . import gitutil

    for mr_key, entry in selected_entries:
        for name in ("base", "head"):
            sha = (entry or {}).get(name) or ""
            if not sha:
                print(
                    "radarhound: eval MR %s has no %s sha"
                    % (mr_key, name),
                    file=sys.stderr,
                )
                raise SystemExit(2)
            try:
                gitutil.run(
                    ["cat-file", "-e", "%s^{commit}" % sha],
                    cwd=str(root),
                )
            except gitutil.GitError:
                print(
                    "radarhound: eval MR %s missing %s sha %s"
                    % (mr_key, name, sha),
                    file=sys.stderr,
                )
                raise SystemExit(2)


def check_leakage_gate(root, selected_mrs, memory_dir=None,
                       allow_unverifiable=False):
    """Enforce the eval leakage gate (exit 3 when it trips)."""
    from . import lessons as lessons_mod

    lessons = lessons_mod.load_lessons(root, memory_dir)
    active = [item for item in lessons if not item.get("retired")]
    numbers = []
    for mr_key in selected_mrs:
        try:
            numbers.append(int(mr_key))
        except (TypeError, ValueError):
            continue
    if not numbers:
        return active
    smallest = min(numbers)
    leaking = []
    unverifiable = []
    for lesson in active:
        mrs = lessons_mod.sources_mrs(lesson)
        if not mrs:
            unverifiable.append(lesson.get("id", "?"))
        elif any(mr >= smallest for mr in mrs):
            leaking.append(lesson.get("id", "?"))
    if leaking:
        print(
            "radarhound: eval leakage gate: lessons %s cite MR >= %d; "
            "build an eval memory with --memory-dir and --before %d"
            % (", ".join(sorted(leaking)), smallest, smallest),
            file=sys.stderr,
        )
        raise SystemExit(3)
    if unverifiable and not allow_unverifiable:
        print(
            "radarhound: eval unverifiable lessons: %s (no MR source; "
            "cannot check the leakage gate); use --allow-unverifiable"
            % (", ".join(sorted(unverifiable)),),
            file=sys.stderr,
        )
        raise SystemExit(3)
    return active


def build_eval_matcher_task(key_findings, rh_findings):
    """Build the eval matcher task text (tools off, one call)."""
    lines = [
        "Match each key finding to the Radarhound finding that "
        "reports the same defect.",
        "Rule: same = the same defect (same root cause; the trigger may "
        "be worded differently); half = the same defect area or code "
        "path but a different trigger or consequence; else miss.",
        "",
        "## Key findings",
        "",
    ]
    for index, finding in enumerate(key_findings):
        lines.append(json.dumps({
            "index": index,
            "sev": finding.get("sev"),
            "file": finding.get("file"),
            "line": finding.get("line"),
            "title": finding.get("title") or key_title(
                finding.get("body") or ""),
            "body": str(finding.get("body") or "")[:600],
        }))
    lines.append("")
    lines.append("## Radarhound findings")
    lines.append("")
    for index, finding in enumerate(rh_findings):
        lines.append(json.dumps({
            "index": index,
            "sev": finding.get("severity"),
            "file": finding.get("file"),
            "line": "%s-%s" % (
                finding.get("line_start"), finding.get("line_end")),
            "title": finding.get("title"),
            "body": finding.get("body"),
        }))
    lines.append("")
    lines.append(
        "Answer one JSON line per key finding: "
        '{"key":i,"rh":j|null,"match":"same|half|miss"}.'
    )
    lines.append("")
    return "\n".join(lines)


def parse_eval_matches(text, key_count, rh_count):
    """Parse eval matcher output into ``{key: (rh|None, match)}``.

    Invalid lines count as miss. Missing keys count as miss, but an
    answer without any line about a key gives ``{}``: it scored nothing.
    """
    mapping = {}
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
        if "key" not in obj:
            continue
        try:
            key = int(obj.get("key"))
        except (TypeError, ValueError, OverflowError):
            continue
        if key < 0 or key >= key_count or key in mapping:
            continue
        rh = obj.get("rh")
        match = str(obj.get("match") or "").strip().lower()
        if rh is None:
            rh_index = None
        else:
            try:
                rh_index = int(rh)
            except (TypeError, ValueError, OverflowError):
                mapping[key] = (None, "miss")
                continue
            if rh_index < 0 or rh_index >= rh_count:
                mapping[key] = (None, "miss")
                continue
        if match not in ("same", "half", "miss"):
            mapping[key] = (rh_index, "miss")
            continue
        if match in ("same", "half") and rh_index is None:
            mapping[key] = (None, "miss")
            continue
        mapping[key] = (rh_index, match)
    if mapping:
        for key in range(key_count):
            mapping.setdefault(key, (None, "miss"))
    return mapping


def _ask_matcher(engine, name, task, root, review_id, key_count, rh_count):
    """One matcher call, written to the call log: ``(result, started,
    mapping, why)``. ``mapping`` is empty when the call failed, and ``why``
    says why. A call that raises is a failed result. ``started`` leaves out
    the engine's wait before the call."""
    from . import calllog
    from .engines import EngineResult, failure_reason

    workdir = tempfile.mkdtemp(prefix="rh-eval-")
    started = time.perf_counter()
    try:
        result = engine.run(
            task, workdir, "none", None, None, EVAL_TASK_NAME)
    except Exception as exc:
        result = EngineResult(
            text="", seconds=0.0, rc=1, stderr_tail=str(exc)[-2000:])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    ended = time.perf_counter()
    rc = getattr(result, "rc", 0)
    text = getattr(result, "text", "") or ""
    why = failure_reason(result, rc, text)
    mapping = {} if why else parse_eval_matches(text, key_count, rh_count)
    calllog.record(
        root / ".radarhound" / "calls.jsonl",
        engine=getattr(engine, "name", name),
        model=None,
        effort=None,
        tools="none",
        seconds=getattr(result, "seconds", 0.0),
        rc=rc,
        task_chars=len(task),
        answer_chars=len(text),
        review_id=review_id,
        pass_name="match",
        usage=getattr(result, "usage", None),
        parsed=None if why else bool(mapping),
        error=why,
    )
    try:
        if float(getattr(result, "seconds", 0.0)) > 0:
            started = max(started, ended - float(result.seconds))
    except (TypeError, ValueError):
        pass
    if not mapping:
        why = why or "no line with a match"
    return result, started, mapping, why


def _eval_dir(root, run_id):
    return Path(root) / ".radarhound" / "eval" / run_id


def load_context_file(path):
    """Load a per-MR context file (B4); exit 2 when unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError:
        print(
            "radarhound: context file not found: %s" % (path,),
            file=sys.stderr,
        )
        raise SystemExit(2)
    except ValueError as exc:
        print(
            "radarhound: bad context file %s: %s" % (path, exc),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if not isinstance(data, dict):
        print(
            "radarhound: context file must hold a JSON object: %s"
            % (path,),
            file=sys.stderr,
        )
        raise SystemExit(2)
    return data


def _context_for_mr(context_map, mr_key):
    """Return ``(review_context, has_context)`` for one eval MR."""
    from . import mrcontext as mrcontext_mod

    if context_map is None:
        return None, False
    raw_entry = context_map.get(str(mr_key))
    if raw_entry is None:
        # Also try int key form (JSON keys are strings, but be lenient).
        try:
            raw_entry = context_map.get(int(mr_key))
        except (TypeError, ValueError):
            raw_entry = None
    if not isinstance(raw_entry, dict):
        return None, False
    raw_title = raw_entry.get("title") or ""
    raw_desc = raw_entry.get("description") or ""
    if not str(raw_title) and not str(raw_desc):
        return None, True
    clean_desc = mrcontext_mod.clean_description(str(raw_desc))
    return {"title": str(raw_title), "description": clean_desc}, True


def run_eval(root, key_path, cfg=None, mrs=None, no_memory=False,
             repeat=2, seed=1, allow_unverifiable=False, engines=None,
             memory_dir=None, context_file=None, parallel_mrs=1,
             hunt_mode=None, engine_choice=None):
    """Run the eval; returns ``(run_id, recalls)``.

    Writes ``.radarhound/eval/<run_id>/<mr>-r<k>.json`` + ``.md``,
    one line per repeat to ``.radarhound/eval.jsonl``, sampled
    ``extras.md``, and prints a per-MR table plus the mean and spread
    of recall. Exits 2/3 on key/sha/leakage problems, and 1 when an
    engine keeps failing: the run stops there, and the repeat it was in
    gets no recall (#316). ``context_file`` is an optional per-MR
    title/description JSON file (B4). ``engine_choice`` is ``{pass:
      engine}`` for this run (``--engine``, #90).
    """
    from threading import Lock

    from . import budget as budget_mod
    from . import config as config_mod
    from . import enginechoice
    from . import gitutil
    from . import output as output_mod
    from . import review as review_mod

    root = Path(root)
    if cfg is None:
        cfg = config_mod.load(root)
    if hunt_mode is not None:
        cfg.hunt_mode = hunt_mode
    # The matcher keeps the verify engine of the config: runs with other
    # engines are then scored by the same one.
    verify_name = getattr(cfg, "verify_engine", "claude") or "claude"
    enginechoice.use(root, cfg, engine_choice, cfg.hunt_mode, engines)
    try:
        repeat = int(repeat)
    except (TypeError, ValueError):
        repeat = 2
    if repeat < 1:
        repeat = 1
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        seed = 1

    key_data = load_key(key_path)
    if mrs is None:
        selected = sorted(key_data.keys(), key=lambda item: str(item))
    elif isinstance(mrs, str):
        selected = parse_mr_selection(key_data, mrs)
    else:
        wanted = {str(item) for item in mrs}
        selected = sorted(
            [key for key in key_data.keys() if str(key) in wanted],
            key=lambda item: str(item),
        )
    if not selected:
        print("radarhound: eval: no matching MRs in key", file=sys.stderr)
        raise SystemExit(2)
    entries = [(mr_key, key_data[mr_key]) for mr_key in selected]
    check_shas_exist(root, entries)
    if context_file is not None:
        context_map = load_context_file(context_file)
    else:
        context_map = None

    if no_memory:
        memory_lessons = []
        lessons_active = 0
        use_memory = False
    else:
        active = check_leakage_gate(
            root, selected, memory_dir, allow_unverifiable)
        memory_lessons = active
        lessons_active = len(active)
        use_memory = True

    decline_re = _decline_re()
    key_denominator = {}
    key_all = {}
    for mr_key, entry in entries:
        findings = (entry or {}).get("findings") or []
        key_all[mr_key] = list(findings)
        key_denominator[mr_key] = denominator_findings(
            findings, decline_re)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_id = stamp
    eval_dir = _eval_dir(root, run_id)
    eval_dir.mkdir(parents=True, exist_ok=True)

    from . import canary as canary_mod
    from . import engines as engines_mod

    canary_entries = canary_mod.read_canary(root)
    canary_mod.require_engine(canary_entries, verify_name, "matcher", False,
                              cfg=cfg,
                              engine=(engines or {}).get(verify_name))

    def _matcher_engine():
        if engines is not None and verify_name in engines:
            return engines[verify_name]
        return engines_mod.get_engine(verify_name, cfg)

    try:
        parallel_mrs = int(parallel_mrs)
    except (TypeError, ValueError):
        parallel_mrs = 1
    if parallel_mrs < 1:
        parallel_mrs = 1
    eval_jsonl = root / ".radarhound" / "eval.jsonl"
    recalls = []
    all_extras = []
    engine_notes = {}
    # Only the failure stop of a review's budget, for the matcher calls.
    streak = budget_mod.Budget(
        repeat * len(entries), 0,
        fail_streak_limit=getattr(cfg, "engine_fail_streak", 6))
    streak_lock = Lock()
    stopped = []
    for rep in range(1, repeat + 1):
        per_mr = {}
        total_real = 0
        total_score = 0.0
        total_minutes = 0.0
        total_calls = 0

        def _run_one(mr_key, entry):
            """Review and score one MR; None when an engine is failing."""
            if stopped:
                return None
            base = entry.get("base") or ""
            head = entry.get("head") or ""
            review_id = "%s-r%d" % (mr_key, rep)
            eval_review_context, has_context = _context_for_mr(
                context_map, mr_key)
            raw_dir = str(eval_dir / "raw" / review_id)
            try:
                result = review_mod.run_eval_review(
                    root, base, head, cfg, engines=engines,
                    memory_lessons=memory_lessons, review_id=review_id,
                    context=eval_review_context, raw_dir=raw_dir,
                    use_profile=not no_memory,
                )
            except gitutil.GitError as exc:
                stopped.append("MR %s: git error: %s" % (mr_key, exc))
                return None
            payload = result["payload"]
            # This note is about findings, not about an engine.
            unread = output_mod.source_unread_run_note(payload.get("findings"))
            chunks = result["chunks"]
            scope = result["scope"]
            rh_findings = result["findings"]
            json_path, md_path = output_mod.write_review(
                eval_dir, review_id, payload, chunks, scope)
            if result.get("failing"):
                stopped.append("MR %s: %s" % (mr_key, result["failing"]))
                return None
            # Matcher call on the config's verify_engine, tools off. A failed
            # one says nothing about the review, so it is never scored. A
            # review without findings misses all: nothing to ask.
            key_findings = key_all[mr_key]
            task = build_eval_matcher_task(key_findings, rh_findings)
            mapping = {}
            tries = 0
            while key_findings and rh_findings and not mapping:
                tries += 1
                mresult, started, mapping, why = _ask_matcher(
                    _matcher_engine(), verify_name, task, root, review_id,
                    len(key_findings), len(rh_findings))
                with streak_lock:
                    # An answer without a match counts as no answer.
                    streak.note_outcome(
                        getattr(mresult, "rc", 0), len(mapping), error=why,
                        seconds=getattr(mresult, "seconds", None),
                        started=started)
                    failing = streak.failing()
                if why and (failing or tries == MATCH_TRIES):
                    stopped.append("MR %s, matcher: %s" % (
                        mr_key, failing or "%d calls failed; last: %s"
                        % (tries, why)))
                    return None
            denom = key_denominator[mr_key]
            # Map each denominator item to its key position by object
            # identity, falling back to an equality scan.
            same = half = 0
            matched_rh = set()
            for key_index, finding in enumerate(key_findings):
                rh_index, match = mapping.get(
                    key_index, (None, "miss"))
                if match in ("same", "half") and rh_index is not None:
                    matched_rh.add(rh_index)
            for item in denom:
                try:
                    key_index = next(
                        idx for idx, cand in enumerate(key_findings)
                        if cand is item)
                except StopIteration:
                    key_index = None
                    for idx, cand in enumerate(key_findings):
                        if cand == item:
                            key_index = idx
                            break
                if key_index is None:
                    continue
                _rh, match = mapping.get(key_index, (None, "miss"))
                if match == "same":
                    same += 1
                elif match == "half":
                    half += 1
            real = len(denom)
            score = same + 0.5 * half
            extras_list = [
                rh_findings[idx] for idx in range(len(rh_findings))
                if idx not in matched_rh
            ]
            minutes = float(result["minutes"])
            calls = len(result["calls"]) + tries
            try:
                changed_paths = [item.path for item in result["scope"].files]
            except Exception:
                changed_paths = []
            try:
                outside_pct = outside_diff_cite_pct(
                    list(rh_findings),
                    list(result.get("refuted") or []),
                    changed_paths)
            except Exception:
                outside_pct = 0.0
            try:
                hunt_chars = hunt_task_chars(result.get("calls") or [])
            except Exception:
                hunt_chars = 0
            try:
                hunt_mins = hunt_minutes(result.get("calls") or [])
            except Exception:
                hunt_mins = 0.0
            try:
                mr_status = result.get("status", "reviewed")
            except Exception:
                mr_status = "reviewed"
            try:
                _hunt_mode = str(result.get("hunt_mode")
                                 or getattr(cfg, "hunt_mode", "sweep")
                                 or "sweep")
            except Exception:
                _hunt_mode = "sweep"
            if _hunt_mode not in ("sweep", "questions"):
                _hunt_mode = "sweep"
            try:
                _questions = list(result.get("questions") or [])
            except Exception:
                _questions = []
            if _hunt_mode == "questions":
                try:
                    _q_total = len(_questions)
                except Exception:
                    _q_total = 0
                try:
                    _q_kept = sum(1 for _q in _questions
                                   if isinstance(_q, dict) and _q.get("kept"))
                except Exception:
                    _q_kept = 0
                try:
                    _probe_findings = sum(
                        int(_q.get("probe_findings", 0) or 0)
                        for _q in _questions
                        if isinstance(_q, dict) and _q.get("kept"))
                except Exception:
                    _probe_findings = 0
                try:
                    _ask_secs = _stage_seconds(
                        result.get("calls") or [], ASK_STAGES)
                except Exception:
                    _ask_secs = 0.0
                try:
                    _probe_secs = _stage_seconds(
                        result.get("calls") or [],
                        ("probe", "probe-repair"))
                except Exception:
                    _probe_secs = 0.0
                _ask_mins = round(_ask_secs / 60.0, 2)
                _probe_mins = round(_probe_secs / 60.0, 2)
                _asked_any = 0
                _asked_kept = 0
                try:
                    _kept_qs = [_q for _q in _questions
                                if isinstance(_q, dict) and _q.get("kept")]
                except Exception:
                    _kept_qs = []
                for _item in denom or []:
                    try:
                        _kf = str(_item.get("file") or "")
                    except Exception:
                        _kf = ""
                    try:
                        _kl = _item.get("line")
                        _kl = int(_kl) if _kl is not None else None
                    except (TypeError, ValueError):
                        _kl = None

                    def _matches(_qlist):
                        for _qq in _qlist:
                            if not isinstance(_qq, dict):
                                continue
                            try:
                                if str(_qq.get("file") or "") != _kf:
                                    continue
                            except Exception:
                                continue
                            if _kl is None:
                                return True
                            try:
                                _ql = int(_qq.get("line"))
                            except (TypeError, ValueError):
                                continue
                            if abs(_ql - _kl) <= 15:
                                return True
                        return False

                    if _matches(_questions):
                        _asked_any += 1
                    if _matches(_kept_qs):
                        _asked_kept += 1
            else:
                _q_total = 0
                _q_kept = 0
                _probe_findings = 0
                _ask_mins = 0.0
                _probe_mins = 0.0
                _asked_any = None
                _asked_kept = None
            entry_result = {
                "real": real,
                "same": same,
                "half": half,
                "score": score,
                "rh_findings": len(rh_findings),
                "extras": len(extras_list),
                "minutes": minutes,
                "calls": calls,
                "context": bool(has_context),
                "outside_diff_cite_pct": outside_pct,
                "hunt_task_chars": hunt_chars,
                "hunt_minutes": hunt_mins,
                "status": mr_status,
                "hunt_mode": _hunt_mode,
                "questions_total": _q_total,
                "questions_kept": _q_kept,
                "probe_findings": _probe_findings,
                "ask_minutes": _ask_mins,
                "probe_minutes": _probe_mins,
                "key_asked_any": _asked_any,
                "key_asked_kept": _asked_kept,
                "engine_notes": [
                    note for note in payload.get("engine_notes") or []
                    if note != unread],
            }
            return (mr_key, entry_result, extras_list, real, score,
                    minutes, calls)

        from concurrent.futures import ThreadPoolExecutor as _Pool

        ordered_results = {}
        if parallel_mrs <= 1:
            for mr_key, entry in entries:
                scored = _run_one(mr_key, entry)
                if scored is None:
                    break
                _key, _entry_result, _extras, _real, _score, _mins, _calls = scored
                ordered_results[str(mr_key)] = (
                    _entry_result, _extras, _real, _score, _mins, _calls)
        else:
            pool = _Pool(max_workers=parallel_mrs)
            try:
                future_by_key = {
                    pool.submit(_run_one, mr_key, entry): mr_key
                    for mr_key, entry in entries
                }
                tmp_results = {}
                for future, mr_key in list(future_by_key.items()):
                    scored = future.result()
                    if scored is None:
                        continue
                    _key, _entry_result, _extras, _real, _score, _mins, _calls = scored
                    tmp_results[str(_key)] = (
                        _entry_result, _extras, _real, _score, _mins, _calls)
                for mr_key, _entry in entries:
                    if str(mr_key) in tmp_results:
                        ordered_results[str(mr_key)] = tmp_results[str(mr_key)]
            finally:
                pool.shutdown(wait=True)
        if stopped:
            # A recall over some of the MRs would compare with nothing.
            break
        for mr_key in selected:
            _entry_result, _extras, _real, _score, _mins, _calls = ordered_results[str(mr_key)]
            per_mr[str(mr_key)] = _entry_result
            total_real += _real
            total_score += _score
            total_minutes += _mins
            total_calls += _calls
            for note in _entry_result["engine_notes"]:
                engine_notes[note] = engine_notes.get(note, 0) + 1
            for extra in _extras:
                all_extras.append((mr_key, rep, extra))
        recall = (total_score / total_real) if total_real else 1.0
        recalls.append(recall)
        line = {
            "ts": _now(),
            "run_id": run_id,
            "key": str(key_path),
            "mrs": [str(item) for item in selected],
            "memory": bool(use_memory),
            "memory_dir": (".radarhound/memory" if memory_dir is None
                           else str(memory_dir)),
            "lessons_active": lessons_active,
            "repeat": rep,
            "per_mr": per_mr,
            "total_real": total_real,
            "total_score": total_score,
            "recall": recall,
            "minutes": total_minutes,
            "calls": total_calls,
            "engines": dict(engine_choice or {}),
        }
        eval_jsonl.parent.mkdir(parents=True, exist_ok=True)
        with open(eval_jsonl, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    # Extras sample: up to 10 across the whole run, stable with seed.
    sampled = list(all_extras)
    if len(sampled) > 10:
        rng = random.Random(seed)
        sampled = rng.sample(sampled, 10)
    extras_lines = ["# Eval extras (sampled, check by hand)", ""]
    for mr_key, rep, extra in sampled:
        extras_lines.append("## MR %s r%d %s:%s %s" % (
            mr_key, rep, extra.get("file", ""),
            extra.get("line_start", ""), extra.get("title", "")))
        extras_lines.append("")
        extras_lines.append(str(extra.get("body", "")))
        extras_lines.append("")
        extras_lines.append("verdict: %s" % extra.get("verdict", ""))
        extras_lines.append("")
    (eval_dir / "extras.md").write_text(
        "\n".join(extras_lines), encoding="utf-8")

    # Printed table per MR (last repeat) plus mean and spread.
    print("eval %s key %s memory %s lessons %d" % (
        run_id, key_path, "on" if use_memory else "off", lessons_active))
    for note in enginechoice.notes(engine_choice, "run"):
        print(note)
    # A run on other engines than another one does not compare with it.
    for note, count in engine_notes.items():
        print("engine note (%d of %d reviews): %s" % (
            count, len(recalls) * len(selected), note))
    last_line = None
    if recalls:
        try:
            last_line = json.loads(eval_jsonl.read_text(
                encoding="utf-8").strip().splitlines()[-1])
        except (OSError, ValueError, IndexError):
            last_line = None
    if last_line is not None:
        for mr_key in selected:
            info = (last_line.get("per_mr") or {}).get(str(mr_key)) or {}
            if str(info.get("hunt_mode") or "") == "questions":
                print("MR %s: real %s same %s half %s score %s rh %s extras %s outside %s hunt_chars %s hunt_min %s status %s asked %s/%s" % (
                    mr_key, info.get("real"), info.get("same"),
                    info.get("half"), info.get("score"),
                    info.get("rh_findings"), info.get("extras"),
                    info.get("outside_diff_cite_pct"),
                    info.get("hunt_task_chars"), info.get("hunt_minutes"),
                    info.get("status", "reviewed"),
                    info.get("key_asked_any"), info.get("key_asked_kept")))
            else:
                print("MR %s: real %s same %s half %s score %s rh %s extras %s outside %s hunt_chars %s hunt_min %s status %s" % (
                    mr_key, info.get("real"), info.get("same"),
                    info.get("half"), info.get("score"),
                    info.get("rh_findings"), info.get("extras"),
                    info.get("outside_diff_cite_pct"),
                    info.get("hunt_task_chars"), info.get("hunt_minutes"),
                    info.get("status", "reviewed")))
        try:
            incomplete = sorted(
                str(mr_key) for mr_key in selected
                if ((last_line.get("per_mr") or {}).get(str(mr_key)) or {}).get(
                    "status") == "incomplete")
        except Exception:
            incomplete = []
        print("incomplete MRs: [%s]" % ", ".join(incomplete))
    if recalls:
        print("mean recall %.3f spread %.3f over %d repeats" % (
            sum(recalls) / len(recalls), max(recalls) - min(recalls),
            len(recalls)))
    if stopped:
        print("radarhound: eval stopped (%s); %d of %d repeats finished"
              % (stopped[0], len(recalls), repeat), file=sys.stderr)
        raise SystemExit(1)
    return run_id, recalls


__all__ = [
    "build_eval_matcher_task",
    "check_leakage_gate",
    "check_shas_exist",
    "denominator_findings",
    "is_declined_key_finding",
    "key_title",
    "load_key",
    "parse_eval_matches",
    "parse_mr_selection",
    "run_eval",
]
