"""``rh review --resume`` helpers (round 244r, member core).

Pure helpers so ``tests/test_resume.py`` can pin the plan without
engines or git. The review wiring in ``review.py`` calls these under
the review lock through the questions-mode ``run_review`` path.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

UNANSWERED_STATUSES = ("skipped", "failed", "unparsed", None)


def _scope_str(value):
    try:
        return str(value or "auto")
    except Exception:
        return "auto"


def select_source(reviews, head_sha, scope_choice="auto"):
    """Newest incomplete questions-mode review for this head and scope.

    ``reviews`` is a list of payload dicts. Matches status
    ``"incomplete"``, ``hunt_mode`` ``"questions"``, ``head_sha`` equal
    to ``HEAD`` and the same scope choice. Reviewed, sweep-mode and
    other-head reviews are ignored. Newest means largest ``id`` (the
    ``YYYYMMDD-HHMMSS-sha`` stamp sorts lexically).
    """
    want_scope = _scope_str(scope_choice)
    best = None
    for item in reviews or []:
        if not isinstance(item, dict):
            continue
        if item.get("status") != "incomplete":
            continue
        if str(item.get("hunt_mode") or "sweep") != "questions":
            continue
        if str(item.get("head_sha") or "") != str(head_sha or ""):
            continue
        if _scope_str(item.get("scope_choice")) != want_scope:
            continue
        if best is None or str(item.get("id") or "") > str(
                best.get("id") or ""):
            best = item
    return best


def load_reviews(reviews_dir):
    """Load every ``*.json`` payload under ``reviews_dir`` (never raises)."""
    out = []
    try:
        paths = sorted(Path(reviews_dir).glob("*.json"),
                       key=lambda item: item.name)
    except OSError:
        return out
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def select_source_from_dir(reviews_dir, head_sha, scope_choice="auto"):
    """File-backed :func:`select_source` for the review wiring."""
    return select_source(load_reviews(reviews_dir), head_sha, scope_choice)


def _chunk_file_sets(payload):
    """Sorted file list per chunk for ``payload`` (never raises)."""
    sets = []
    for chunk in (payload or {}).get("chunks") or []:
        try:
            files = sorted(str(name) for name in
                           ((chunk or {}).get("files") or []))
        except Exception:
            files = []
        sets.append(files)
    return sets


def refusal_reason(source, reviews=None, current_chunk_files=None):
    """Why ``source`` cannot be resumed, or None when it can.

    Refuses when a newer ``reviewed`` review with the same range
    string exists, when ``hunt_skipped``, ``hunt_failures`` or
    ``verify_failures`` is non-empty, or when the current chunk
    file-sets differ from the source chunks. Nothing is written by
    this helper; the caller stops before any write.
    """
    source = source if isinstance(source, dict) else {}
    try:
        same_range = str(source.get("range") or "")
        source_id = str(source.get("id") or "")
    except Exception:
        same_range, source_id = "", ""
    for item in reviews or []:
        if not isinstance(item, dict):
            continue
        if item.get("status") != "reviewed":
            continue
        try:
            if (str(item.get("range") or "") == same_range and same_range
                    and str(item.get("id") or "") > source_id):
                return "newer reviewed review of the same range exists"
        except Exception:
            continue
    try:
        if list(source.get("hunt_skipped") or []):
            return "source hunt_skipped is non-empty"
    except Exception:
        pass
    try:
        if list(source.get("hunt_failures") or []):
            return "source hunt_failures is non-empty"
    except Exception:
        pass
    try:
        if list(source.get("verify_failures") or []):
            return "source verify_failures is non-empty"
    except Exception:
        pass
    if current_chunk_files is not None:
        try:
            want = [sorted(str(name) for name in (group or []))
                    for group in current_chunk_files]
        except Exception:
            want = None
        if want is not None and want != _chunk_file_sets(source):
            return "current chunk file-sets differ from the source"
    return None


def unanswered_ranks(questions):
    """Ranks of kept questions whose probe did not answer.

    Unanswered means probe_status in ``{skipped, failed, unparsed,
    None}``; answered means ``"ok"``. Returns sorted rank ints.
    """
    ranks = []
    for entry in questions or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("kept") is False:
            continue
        try:
            rank = int(entry.get("rank"))
        except (TypeError, ValueError):
            continue
        if entry.get("probe_status") in ("skipped", "failed",
                                         "unparsed", None):
            ranks.append(rank)
    return sorted(ranks)


def validate_resume_args(args, source_pre_existing=None):
    """Reject flag combinations the plan's Flags section forbids.

    ``args`` is a namespace or dict with the review flags. Raises
    ``SystemExit(2)`` on ``--resume`` with ``--full``, ``--base``,
    ``--head``, ``--branch``, ``--scope``, ``--hunt-mode sweep``, a
    ``--pre-existing`` value differing from the source, or ``--again``.
    Returns None when the combination is allowed.
    """
    import sys

    def _get(name):
        try:
            if isinstance(args, dict):
                return args.get(name)
            return getattr(args, name, None)
        except Exception:
            return None

    def _fail(text):
        print("radarhound: %s" % text, file=sys.stderr)
        raise SystemExit(2)

    if not _get("resume"):
        return None
    if _get("full"):
        _fail("--resume cannot be used with --full")
    if _get("base") is not None or _get("head") is not None:
        _fail("--resume cannot be used with --base/--head")
    if _get("branch") is not None:
        _fail("--resume cannot be used with --branch")
    if _get("scope") is not None and _get("scope_choice") is None:
        # cli.py uses ``scope``; run_review uses ``scope_choice``.
        _fail("--resume cannot be used with --scope")
    if _get("scope_choice") is not None:
        _fail("--resume cannot be used with --scope")
    if str(_get("hunt_mode") or "") == "sweep":
        _fail("--resume cannot be used with --hunt-mode sweep")
    if _get("again"):
        _fail("--resume cannot be used with --again")
    if _get("engine_choice"):
        _fail("--resume cannot be used with --engine: a resumed review keeps "
              "the engines of its first part")
    if _get("profile") is not None:
        _fail("--resume cannot be used with --profile: a resumed review "
              "keeps the engines of its first part")
    if _get("decided") is not None:
        _fail("--resume cannot be used with --decided: a resumed review keeps "
              "the statements of its first part")
    pre = _get("pre_existing")
    if (pre is not None and source_pre_existing is not None
            and str(pre) != str(source_pre_existing)):
        _fail("--resume --pre-existing differs from the source review")
    return None


# --- Probe stage (Do 3) -------------------------------------------------


def position_to_rank_map(ranks):
    """Map probe positions (1..n) to saved ranks for a sparse resume.

    ``ranks`` is the ordered list of resumed ranks; position ``i``
    (1-based) ran rank ``ranks[i - 1]``.
    """
    return {pos: int(rank) for pos, rank in enumerate(ranks or [], 1)}


def with_rank_labels(findings, rank, source_chunk):
    """Relabel probe findings from a position to their saved rank.

    Sets ``question`` to the saved rank and ``chunk`` to the source
    chunk number (output-edge mapping only; the probe ran positions
    1..n inside as today).
    """
    out = []
    for finding in findings or []:
        try:
            entry = dict(finding)
        except Exception:
            continue
        entry["question"] = int(rank)
        try:
            entry["chunk"] = int(source_chunk)
        except (TypeError, ValueError):
            pass
        out.append(entry)
    return out


def raw_name_for_rank(rank):
    """Raw-file base name for a saved rank (``probe-<rank>.txt``)."""
    return "probe-%d.txt" % int(rank)


def recheck_raw_path(raw_dir, rank):
    """Recheck raw-file path for a saved rank (labelled by rank)."""
    return str(Path(raw_dir) / "recheck" / raw_name_for_rank(rank))


def run_probe_stage(questions_subset, chunks, diff_text_by_file, scope,
                    engine, engine_name, cfg, snapshot, budget, calls_file,
                    review_id, root=None, raw_dir=None, fallback_engines=None,
                    rules=None, pre_existing_on=True, rank_map=None,
                    runner=None):
    """Run the probe step on positions 1..n, mapping ranks at the edges.

    ``questions_subset`` is in probe order; ``rank_map`` maps probe
    position to saved rank (defaults to identity, the normal path).
    Raw files are renamed from position names to rank names so raw
    files are named by saved rank, including the recheck dir. Returns
    ``(findings, call_records, probe_chunks)`` with findings carrying
    the saved rank in ``question``.
    """
    from .passes import hunt as hunt_mod

    call = runner or hunt_mod.run_hunt
    probe_chunks = list(chunks or [])
    raw, records = call(
        probe_chunks, diff_text_by_file, scope, engine, engine_name, cfg,
        snapshot, budget, calls_file, review_id,
        all_lessons=None, context=None,
        doc_verdicts=None, root=root, raw_dir=raw_dir,
        fallback_engines=fallback_engines, stage="probe",
        probe_questions=list(questions_subset or []), rules=rules,
        pre_existing_on=pre_existing_on)
    mapping = dict(rank_map or {})
    findings = []
    for finding in raw or []:
        try:
            position = int((finding or {}).get("chunk", 0) or 0)
        except (TypeError, ValueError):
            continue
        rank = int(mapping.get(position, position) or 0)
        if rank <= 0:
            continue
        entry = dict(finding)
        entry["question"] = rank
        findings.append(entry)
    if raw_dir:
        _rename_raw_by_rank(raw_dir, mapping)
    return findings, list(records or []), probe_chunks


def _rename_raw_by_rank(raw_dir, mapping):
    """Rename probe raw files from position names to saved rank names.

    Reads every position file first, then writes each rank file, so a
    rank that collides with another position's name still gets the
    right position's answer. Covers the recheck dir too.
    """
    for base in (Path(raw_dir), Path(raw_dir) / "recheck"):
        try:
            if not base.is_dir():
                continue
        except OSError:
            continue
        staged = {}
        for position, rank in (mapping or {}).items():
            try:
                position, rank = int(position), int(rank)
            except (TypeError, ValueError):
                continue
            if position == rank:
                continue
            try:
                old = base / ("probe-%d.txt" % position)
                if old.is_file():
                    staged[rank] = old.read_bytes()
            except OSError:
                continue
        for rank, content in staged.items():
            try:
                (base / raw_name_for_rank(rank)).write_bytes(content)
            except OSError:
                continue


# --- Merge (Do 4) --------------------------------------------------------


def _num(value):
    """A missing or None count as 0 (plan: counts sum with None as 0)."""
    try:
        if value is None:
            return 0
        if isinstance(value, bool):
            return int(value)
        return int(value) if isinstance(value, int) else float(value or 0)
    except (TypeError, ValueError):
        return 0


def saved_fingerprints(*collections):
    """Union of ``fp`` values across saved finding collections."""
    fps = set()
    for collection in collections:
        for item in collection or []:
            if isinstance(item, dict) and item.get("fp"):
                fps.add(str(item.get("fp")))
    return fps


def computed_exclusion_set(saved, refuted, suppressed, tracked, still_open,
                           mode_hidden, snapshot_dir=None):
    """Exclusion fps from every saved store, computing missing ones.

    Entries that already carry ``fp`` are used as they are; entries
    without one are fingerprinted with
    ``fingerprint(anchor_for(snapshot))`` exactly as ``attach_earlier``
    does (findings.py). ``snapshot_dir`` may be None when every entry
    already has an ``fp``.
    """
    from . import findings as findings_mod

    fps = set()
    for collection in (saved, refuted, suppressed, tracked, still_open,
                       mode_hidden):
        for item in collection or []:
            if not isinstance(item, dict):
                continue
            fp = item.get("fp")
            if fp:
                fps.add(str(fp))
                continue
            if snapshot_dir is None:
                continue
            try:
                anchor_text, _sha = findings_mod.anchor_for(
                    snapshot_dir, str(item.get("file", "")),
                    int(item.get("line_start", 0) or 0))
                fps.add(str(findings_mod.fingerprint(
                    str(item.get("file", "")), item.get("title", ""),
                    anchor_text)))
            except Exception:
                continue
    return fps


def filter_new_findings(new_findings, exclusion_fps, snapshot_dir=None):
    """Drop new findings whose fingerprint is already settled.

    Returns ``(kept, dropped)``. Saved findings need no re-verify, so
    callers run verify only on ``kept`` (``verify_calls == 0`` for the
    saved set holds because the saved set never reaches verify).
    Probe findings carry no ``fp`` until ``apply_review`` sets it, so
    with ``snapshot_dir`` their fingerprint is computed the same way
    ``computed_exclusion_set`` fingerprints saved entries (never
    written back into the item); without it they are kept.
    """
    from . import findings as findings_mod

    excluded = {str(fp) for fp in exclusion_fps or set()}
    kept, dropped = [], []
    for item in new_findings or []:
        try:
            fp = str((item or {}).get("fp") or "")
        except Exception:
            fp = ""
        if not fp and snapshot_dir is not None:
            try:
                fp = str(findings_mod.fingerprint(
                    str(item.get("file", "")),
                    item.get("title", ""),
                    findings_mod.anchor_for(
                        snapshot_dir,
                        str(item.get("file", "")),
                        int(item.get("line_start", 0) or 0))[0]))
            except Exception:
                fp = ""
        if fp and fp in excluded:
            dropped.append(item)
        else:
            kept.append(item)
    return kept, dropped


def strip_group_keys(findings):
    """Return saved findings without ``group``/``group_head`` keys."""
    out = []
    for item in findings or []:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        entry.pop("group", None)
        entry.pop("group_head", None)
        out.append(entry)
    return out


def filter_saved_duplicates(items, saved_fps):
    """Drop carried/still_open entries whose fp is already saved."""
    excluded = {str(fp) for fp in saved_fps or set()}
    out = []
    for item in items or []:
        try:
            fp = str((item or {}).get("fp") or "")
        except Exception:
            fp = ""
        if fp and fp in excluded:
            continue
        out.append(item)
    return out


def merge_time_by_pass(*row_lists):
    """Merge time_by_pass rows per pass key, summing calls and minutes."""
    merged = {}
    order = []
    for rows in row_lists:
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("pass") or "?")
            if key not in merged:
                merged[key] = {"pass": key, "calls": 0, "seconds": 0.0,
                               "minutes": 0.0}
                order.append(key)
            merged[key]["calls"] += int(_num(row.get("calls")))
            try:
                merged[key]["seconds"] += float(row.get("seconds") or 0)
            except (TypeError, ValueError):
                pass
            try:
                merged[key]["minutes"] += float(row.get("minutes") or 0)
            except (TypeError, ValueError):
                pass
    rows = [merged[key] for key in order]
    rows.sort(key=lambda row: row["seconds"], reverse=True)
    return rows


def merge_tokens(source, resumed, calls):
    """Sum the token totals of two runs; None when neither has any (#375).

    ``calls`` is the merged call count: a run without token usage has no
    totals, but its calls count too.
    """
    parts = [part for part in (source, resumed) if isinstance(part, dict)]
    if not parts:
        return None
    merged = {key: sum(int(_num(part.get(key))) for part in parts)
              for key in ("in", "out", "cache_read", "cache_write",
                          "calls_with_usage")}
    costs = [_num(part.get("cost_usd")) for part in parts
             if part.get("cost_usd") is not None]
    merged["cost_usd"] = sum(costs) if costs else None
    merged["calls"] = calls
    return merged


def merge_grouping(*groupings):
    """Merge grouping dicts: findings/groups summed, ran ORed. The reason is
    the last one that the report shows, else that of the last part."""
    from .output import QUIET_GROUPING

    reasons = [""] + [str(group.get("reason") or "")
                      for group in groupings if isinstance(group, dict)]
    reason = ([text for text in reasons if text not in QUIET_GROUPING]
              or reasons)[-1]
    findings = sum(int(_num((group or {}).get("findings"))) or 0
                   for group in groupings if isinstance(group, dict))
    groups = sum(int(_num((group or {}).get("groups"))) or 0
             for group in groupings if isinstance(group, dict))
    ran = any(bool((group or {}).get("ran")) for group in groupings
              if isinstance(group, dict))
    return {"ran": bool(ran), "findings": int(findings),
            "groups": int(groups), "reason": reason}


def _union_by_fp(*lists):
    """Union saved entries, deduped by fp (or rank for questions)."""
    out = []
    seen = set()
    for items in lists:
        for item in items or []:
            if isinstance(item, dict) and item.get("fp"):
                key = ("fp", str(item.get("fp")))
            elif isinstance(item, dict) and item.get("rank") is not None:
                try:
                    key = ("rank", int(item.get("rank")),
                           str(item.get("q") or ""),
                           str(item.get("file") or ""))
                except (TypeError, ValueError):
                    key = ("id", id(item))
            else:
                out.append(item)
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out


def _merged_engines(source, resumed, resumed_ran_probe):
    engines = dict((source or {}).get("engines") or {})
    if resumed_ran_probe:
        for key in ("hunt", "verify", "probe"):
            try:
                value = (resumed or {}).get("engines", {}).get(key)
            except Exception:
                value = None
            if value:
                engines[key] = value
    return engines


def merge_payload(source, resumed, new_review_id, running_version,
                  all_lessons=None, resumed_ran_probe=True):
    """Merge a resumed run's partial payload onto its source payload.

    Follows the plan's payload merge rules: counts summed (None as 0),
    time_by_pass and grouping merged, lists unioned, budget fields from
    the resumed run, source-kept pins/ask/classifier, recomputed
    lesson texts and unread-run note, and recomputed status.
    """
    from . import output as output_mod

    source = source if isinstance(source, dict) else {}
    resumed = resumed if isinstance(resumed, dict) else {}

    def _calls(part):
        calls = part.get("calls") or {}
        return output_mod.call_totals(
            int(_num(calls.get("count"))), float(_num(calls.get("seconds"))),
            part.get("time_by_pass"))

    source_count, source_seconds = _calls(source)
    resumed_count, resumed_seconds = _calls(resumed)
    merged_calls = {
        "count": source_count + resumed_count,
        "seconds": source_seconds + resumed_seconds,
    }
    for key in ("minutes", "tokens", "deduped", "history_dropped",
                "pre_existing_repeats", "slept_seconds"):
        merged_calls[key] = _num(source.get(key)) + _num(resumed.get(key))
    merged = dict(source)
    merged["id"] = new_review_id
    merged["calls"] = merged_calls
    # Counts the report reads elsewhere also live on the payload top
    # level on some runs; keep both merged the same way.
    for key in ("minutes", "deduped", "history_dropped",
                "pre_existing_repeats", "slept_seconds"):
        try:
            sval, rval = source.get(key), resumed.get(key)
            if isinstance(sval, (dict, list)) or isinstance(
                    rval, (dict, list)):
                merged[key] = rval if rval is not None else sval
            else:
                merged[key] = _num(sval) + _num(rval)
        except Exception:
            pass
    merged["tokens"] = merge_tokens(
        source.get("tokens"), resumed.get("tokens"), merged_calls["count"])
    merged["time_by_pass"] = merge_time_by_pass(
        source.get("time_by_pass"), resumed.get("time_by_pass"))
    merged["grouping"] = merge_grouping(
        source.get("grouping"), resumed.get("grouping"))
    for key in ("call_budget", "minute_budget", "call_budget_base",
                "minute_budget_base", "calls_per_file", "minutes_per_file",
                "minutes_per_question", "max_calls_ceiling",
                "max_minutes_ceiling", "budget_overrun_minutes"):
        if resumed.get(key) is not None:
            merged[key] = resumed.get(key)
    _source_minutes = source.get("minute_budget")
    _merged_minutes = merged.get("minute_budget")
    if (isinstance(_source_minutes, (int, float))
            and not isinstance(_source_minutes, bool)
            and isinstance(_merged_minutes, (int, float))
            and not isinstance(_merged_minutes, bool)
            and math.isfinite(_source_minutes)
            and resumed.get("budget_hit") is None
            and _source_minutes > _merged_minutes):
        merged["minute_budget"] = _source_minutes
    merged["budget_hit"] = (resumed.get("budget_hit")
                            if resumed.get("budget_hit") is not None
                            else source.get("budget_hit"))
    merged["failure_kinds"] = (resumed.get("failure_kinds")
                               or source.get("failure_kinds") or {})
    for key in ("findings", "refuted", "suppressed", "still_open",
                "carried", "tracked", "mode_hidden", "hunt_failures",
                "verify_failures", "rules_errors"):
        merged[key] = _union_by_fp(source.get(key), resumed.get(key))
    if resumed_ran_probe and isinstance(resumed.get("questions"), list):
        # The resumed run recomputes probe outcome on the merged
        # question list (using ranks); taking the union would double
        # the source rows.
        merged["questions"] = list(resumed.get("questions") or [])
        merged["probe_failures"] = list(
            resumed.get("probe_failures") or [])
        merged["probe_skipped"] = list(resumed.get("probe_skipped") or [])
    else:
        for key in ("probe_failures", "probe_skipped", "questions"):
            merged[key] = _union_by_fp(source.get(key), resumed.get(key))
    merged["engine_notes"] = _union_by_fp(
        [note for note in (source.get("engine_notes") or [])
         if "could not read source" not in str(note)],
        [note for note in (resumed.get("engine_notes") or [])
         if "could not read source" not in str(note)])
    try:
        merged["lesson_texts"] = output_mod.cited_lessons(
            merged, all_lessons or [])
        merged["lesson_facts"] = output_mod.fact_dates(
            merged["lesson_texts"], all_lessons)
    except Exception:
        pass
    try:
        unread = output_mod.source_unread_run_note(merged.get("findings"))
    except Exception:
        unread = None
    if unread and unread not in merged["engine_notes"]:
        merged["engine_notes"] = list(
            merged["engine_notes"] or []) + [unread]
    # From the source, unchanged: a resume skips structure pins and
    # makes no ask calls, so the source values stay.
    for key in ("structure_pins", "classifier_status", "doc_missing_refs",
                "doc_missing_refs_total", "files", "incremental", "scope",
                "decision", "scope_choice", "scope_note", "report_mode",
                "doc_verdicts", "pre_existing", "pre_existing_config",
                "context", "branch", "hunt_skipped"):
        if key in source:
            merged[key] = source[key]
    try:
        engines = _merged_engines(source, resumed, resumed_ran_probe)
        engines["ask"] = (source.get("engines") or {}).get("ask", "")
        merged["engines"] = engines
    except Exception:
        pass
    merged["rh_version"] = running_version
    # The kept answers came from the source's version, and from those
    # it had kept itself (#497).
    earlier = source.get("kept_versions")
    earlier = list(earlier) if isinstance(earlier, list) else []
    earlier.append(source.get("rh_version"))
    merged["kept_versions"] = sorted(
        {str(item) for item in earlier
         if item and str(item) != str(running_version)})
    try:
        from .review import _review_status as _status_fn
        chunks = source.get("_chunks_objects")
        if chunks is None:
            raise TypeError("no chunk objects")
        merged["status"] = _status_fn(
            chunks, merged.get("verify_failures"),
            merged.get("probe_chunks_objects"))[0]
    except Exception:
        dirty = bool(merged.get("hunt_failures")
                     or merged.get("verify_failures")
                     or merged.get("hunt_skipped")
                     or merged.get("probe_failures")
                     or merged.get("probe_skipped"))
        merged["status"] = "incomplete" if dirty else "reviewed"
    return merged


def should_advance_state(merged_payload):
    """State advances only when the resumed run completed reviewed."""
    try:
        return str((merged_payload or {}).get("status")) == "reviewed"
    except Exception:
        return False


def recompute_probe_outcome(questions, metas_by_rank):
    """Recompute probe failures/skips from the merged question list.

    Uses saved ranks (not probe positions). ``metas_by_rank`` maps a
    rank to its probe chunk's hunt metadata; entries without live meta
    fall back to their stored ``probe_status``. Returns
    ``(probe_failures, probe_skipped)`` shaped like
    ``_review_status`` rows, with ``question`` set to the rank.
    """
    metas = metas_by_rank if isinstance(metas_by_rank, dict) else {}
    failures, skipped = [], []
    for entry in questions or []:
        if not isinstance(entry, dict) or entry.get("kept") is False:
            continue
        try:
            rank = int(entry.get("rank"))
        except (TypeError, ValueError):
            continue
        meta = metas.get(rank)
        if not isinstance(meta, dict):
            meta = {}
        status = meta.get("status", entry.get("probe_status"))
        if status == "skipped":
            skipped.append(rank)
            continue
        if status not in ("failed", "unparsed"):
            continue
        try:
            rc = int(meta.get("rc", 0) or 0)
        except (TypeError, ValueError):
            rc = 0
        if status == "failed":
            reason = "rc" if rc != 0 else "empty"
        else:
            reason = "unparsed"
        failures.append({
            "question": rank,
            "engine": str(meta.get("engine", "") or ""),
            "rc": rc,
            "reason": reason,
        })
    return failures, sorted(skipped)
