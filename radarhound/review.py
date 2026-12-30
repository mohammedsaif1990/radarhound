"""Orchestration: scope -> router -> hunt -> verify -> findings -> output.

``run_review`` resolves the scope, decides, chunks the diff, runs the
hunt pass (first ``hunt_engines`` engine with a passing canary) and the
verify pass (``verify_engine``) inside one head Snapshot, folds the
verdicts into the findings store, and writes ``reviews/<id>.json`` +
``.md``. ``--dry-run`` prints the decision and chunks and writes
nothing. A hunt with no passing-canary engine, or any tools-on use
without a passing canary entry, stops with an error (exit 3) naming
``rh canary <engine>``.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil


def _read_state(state_file):
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(state_file, state):
    tmp = state_file.with_name(state_file.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    fsutil.replace_retry(tmp, state_file)


def _state_key_for(root, mr_branch, branch, head_ref, head_sha):
    """Return the ``state.json`` key for a run (B33).

    ``mr_branch`` wins, else an explicit ``branch``, else the scope
    key for ``head_ref``/``head_sha``.
    """
    if mr_branch:
        return mr_branch
    if branch is not None:
        return branch
    from . import scope as scope_mod

    return scope_mod.state_key(root, head_ref, head_sha)


def _count_lesson_hits(root, shown_ids, memory_dir=None):
    """Add a hit to each shown lesson, on a fresh read: a verdict given
    while the review ran keeps its count (#448)."""
    from . import feedback as feedback_mod
    from . import lessons as lessons_mod

    with feedback_mod.store_lock(root, memory_dir):
        lessons = lessons_mod.load_lessons(root, memory_dir)
        now = datetime.now(timezone.utc).isoformat()
        touched = False
        for lesson in lessons:
            if lesson.get("id") in shown_ids and not lesson.get("retired"):
                try:
                    lesson["hits"] = int(lesson.get("hits", 0)) + 1
                except (TypeError, ValueError):
                    lesson["hits"] = 1
                lesson["last_used"] = now
                touched = True
        if touched:
            lessons_mod.save_and_regenerate(root, lessons, memory_dir)


def _review_lock_limit_s(cfg):
    """Return the stale-lock age in seconds (ceiling + 10 minutes)."""
    try:
        ceiling = float(getattr(cfg, "max_minutes_ceiling", 240))
    except (TypeError, ValueError):
        ceiling = 240.0
    return (ceiling + 10.0) * 60.0


def _review_lock_hhmm(started):
    """Format an epoch ``started`` as local ``HH:MM``, the clock every
    other line uses (#51)."""
    try:
        return datetime.fromtimestamp(float(started)).strftime("%H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "?"


def _review_lock_age(started, now=None):
    """``"4 minutes ago"`` for an epoch ``started``, or ``"?"``."""
    try:
        started = float(started)
        seconds = (time.time() if now is None else now) - started
    except (TypeError, ValueError):
        return "?"
    # NaN or infinity from a hand-edited lock, a future start, or none.
    if not math.isfinite(seconds) or seconds < 0 or not started:
        return "?"
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute ago"
    if minutes < 120:
        return "%d minute%s ago" % (minutes, "" if minutes == 1 else "s")
    return "%d hours ago" % (minutes // 60)


def _review_lock_target(base=None, head=None, pr=None, mr=None,
                        scope_choice=None, full=False):
    """What the review holding the lock reviews, as ``rh review`` flags
    (#51): ``sys.argv`` is empty when the review runs from Python."""
    parts = []
    if pr is not None:
        parts.append("--pr %s" % pr)
    if mr is not None:
        parts.append("--mr %s" % mr)
    if base:
        parts.append("--base %s" % base)
    if head:
        parts.append("--head %s" % head)
    if scope_choice:
        parts.append("--scope %s" % scope_choice)
    if full:
        parts.append("--full")
    return " ".join(parts)


def _quote_arg(value):
    """``value`` as one word of a command line. Double quotes work in
    bash, PowerShell and cmd. A text with a character that bash changes
    inside them gets single quotes, which cmd does not read."""
    text = re.sub(r"[\r\n]+", " ", str(value))
    if re.fullmatch(r"[\w+=:./-][\w@+=:./-]*", text):
        return text
    if re.search(r'["$`!]|\\(\\|$)', text):
        return shlex.quote(text)
    return '"%s"' % text


def _flag_arg(name, value):
    """One flag of a command line. A blank value and one that starts
    with "-" need the "=" form, or argparse reads them wrong."""
    flag = "--" + name.replace("_", "-")
    if value is True:
        return flag
    text = str(value).strip()
    joiner = "=" if not text or text.startswith("-") else " "
    return flag + joiner + _quote_arg(value)


def _rerun_command(memory_dir=None, **flags):
    """The ``rh review`` command with the flags of this run (#327).

    ``flags`` maps each flag's name to its value: True for a switch that
    was given, None or False for a flag that was not, a dict for a flag
    that is given once per ``key=value``. The command line always passes a
    ``memory_dir``; its default is not named.
    """
    words = ["rh"]
    if memory_dir not in (None, ".radarhound/memory"):
        words.append(_flag_arg("memory_dir", memory_dir))
    words.append("review")
    for name, value in flags.items():
        if isinstance(value, dict):
            words += [_flag_arg(name, "%s=%s" % pair)
                      for pair in value.items()]
        elif value is not None and value is not False:
            words.append(_flag_arg(name, value))
    return " ".join(words)


def _finish_command(payload, flags):
    """The command that finishes this review (#327): ``--resume`` when
    only questions are open and it would pick this review up, else a new
    review with the run's own ``flags``."""
    from . import resume as resume_mod
    if (payload.get("status") == "incomplete"
            and payload.get("hunt_mode") == "questions"
            and all(flags.get(name) is None
                    for name in ("base", "head", "branch", "scope"))
            and resume_mod.refusal_reason(payload) is None
            and resume_mod.unanswered_ranks(payload.get("questions"))):
        # The other flags --resume refuses, or takes from this review.
        return _rerun_command(**dict(
            flags, resume=True, full=None, again=None, pre_existing=None,
            decided=None, engine=None))
    if flags.get("resume"):
        # It cannot be resumed again: review the same range anew.
        flags = dict(flags, resume=None,
                     full=payload.get("incremental") is False,
                     engine=payload.get("engine_choice"))
    return _rerun_command(**flags)


def _review_lock_holder(data):
    """The holder's flags from a lock payload: its command line when it
    has one (every flag), else ``target``, else ``"no arguments
    recorded"``."""
    data = data if isinstance(data, dict) else {}
    try:
        argv = " ".join(str(part) for part in (data.get("argv") or []))
    except Exception:
        argv = ""
    if argv.strip():
        return argv.strip()
    target = str(data.get("target") or "").strip()
    if target:
        return "review " + target
    return "no arguments recorded"


def _lock_host():
    """Who can see this process's pid: the host name, the OS family and,
    on Linux, the pid namespace and boot id. WSL and a container that
    share the host name differ in the rest, so neither judges the other's
    pid (#106)."""
    import socket
    try:
        name = socket.gethostname() or ""
    except OSError:
        name = ""
    if not name:
        return ""
    parts = [name, os.name]
    try:
        parts.append(os.readlink("/proc/self/ns/pid"))
    except (OSError, AttributeError, NotImplementedError):
        pass
    try:
        with open("/proc/sys/kernel/random/boot_id",
                  encoding="ascii") as handle:
            parts.append(handle.read().strip())
    except OSError:
        pass
    return "|".join(parts)


#: Largest pid any supported system hands out.
_PID_MAX = 2 ** 31 - 1


def _pid_running(pid):
    """True when ``pid`` is a running process here, False when it is not
    (or is a zombie nobody reaped), None when that cannot be told
    (#106). Never raises."""
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return None
    if pid <= 0 or pid > _PID_MAX:
        return None
    if pid == os.getpid():
        return True
    if os.name == "nt":
        # os.kill(pid, 0) would terminate the process on Windows.
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [
                wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                err = ctypes.get_last_error()
                if err == 87:   # ERROR_INVALID_PARAMETER: no such process
                    return False
                if err == 5:    # ERROR_ACCESS_DENIED: it exists
                    return True
                return None
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle,
                                                   ctypes.byref(code)):
                    return None
                return code.value == 259    # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return None
    try:
        with open("/proc/%d/stat" % pid, encoding="ascii",
                  errors="replace") as handle:
            # "pid (comm) S ...": the state follows the last ")".
            if handle.read().rpartition(")")[2].split()[:1] == ["Z"]:
                return False
    except OSError:
        pass
    return True


def _lock_holder_dead(data):
    """True when the lock was written where this process can see its pid
    (same :func:`_lock_host`) by a process that is no longer running. A
    lock with no host (older versions) or from elsewhere is left to the
    age limit."""
    if not isinstance(data, dict):
        return False
    host = data.get("host")
    if not host or host != _lock_host():
        return False
    return _pid_running(data.get("pid")) is False


_LOCK_CLOCK_SKEW_S = 60.0


def _review_lock_since(lock_path, data, now):
    """Epoch seconds the lock was taken: its ``started``, or the lock
    file's own time when that is missing, no usable number or more than a
    minute later than ``now`` (#316); 0.0 when neither can be read. A
    usable start wins over the file's time, which a share with a slow
    clock can set hours back; the minute covers a holder on another
    machine whose clock runs a little ahead."""
    try:
        since = float((data or {}).get("started", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        since = 0.0
    if not math.isfinite(since) or since < 0:
        since = 0.0
    if 0 < since <= now + _LOCK_CLOCK_SKEW_S:
        return since
    try:
        return lock_path.stat().st_mtime
    except OSError:
        return since


def _wait_for_review_lock(lock_path, limit_s, poll_s=10.0, sleep=None,
                           clock=None, err=None):
    if sleep is None:
        sleep = time.sleep
    if clock is None:
        clock = time.time
    if err is None:
        err = sys.stderr
    start = clock()
    first = True
    while lock_path.exists():
        now = clock()
        data, readable = _read_review_lock_info(lock_path)
        if readable and _lock_holder_dead(data):
            return None
        since = _review_lock_since(lock_path, data, now)
        if since and now - since > limit_s:
            return None
        if now - start >= limit_s:
            return "limit"
        if first:
            if readable:
                print("radarhound: waiting for the review running in this "
                      "repo (pid %s; %s)"
                      % ((data or {}).get("pid", "?"),
                         _review_lock_holder(data)),
                      file=err)
            else:
                print("radarhound: waiting for the review running in this "
                      "repo (pid %s; %s)" % ("?", "lock file unreadable"),
                      file=err)
            first = False
        sleep(poll_s)
    return None


def _read_review_lock_info(lock_path):
    """Return ``(data, readable)`` for a lock file.

    ``data`` is the parsed dict (or None); ``readable`` is False when
    the file is empty or unparseable.
    """
    try:
        text = lock_path.read_text(encoding="utf-8")
    except OSError:
        return None, False
    if not text.strip():
        return None, False
    try:
        data = json.loads(text)
    except ValueError:
        return None, False
    if not isinstance(data, dict):
        return None, False
    return data, True


def _write_review_lock_tmp(lock_path, payload):
    """Write the lock payload to a per-pid temp file; return its path."""
    tmp = lock_path.parent / ("review.lock.%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return tmp


def _link_or_fallback(tmp_path, lock_path, payload_text=None):
    """Atomically create ``lock_path`` from ``tmp_path``.

    Returns True when the lock was taken. Raises FileExistsError when
    a lock already exists. Other OSError values fall back to
    ``os.open(O_CREAT|O_EXCL|O_WRONLY)`` + write.
    """
    try:
        os.link(str(tmp_path), str(lock_path))
        return True
    except FileExistsError:
        raise
    except OSError:
        fd = os.open(str(lock_path),
                      os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, (payload_text or "").encode("utf-8"))
        finally:
            os.close(fd)
        return True


def _pre_existing_entry_lines(finding):
    """Render one pre-existing file entry (report shape, no body)."""
    from . import output as output_mod

    lines = []
    lines.append("### %s: %s" % (
        output_mod._shown_severity(finding), finding.get("title", "")))
    lines.append("")
    lines.append(output_mod._where(finding))
    lines.append("")
    lines.append("Trigger: %s" % finding.get("trigger", ""))
    lines.append("")
    if finding.get("unsure"):
        lines.append("Verdict: UNSURE (needs a human look)")
        if finding.get("unsure_why"):
            lines.append("Why unsure: %s" % finding["unsure_why"])
    elif finding.get("verdict"):
        lines.append("Verdict: %s" % finding.get("verdict"))
    _same_at = output_mod.same_at_line(finding)
    if _same_at:
        lines.append(_same_at)
    _unread = output_mod.source_unread_line(finding)
    if _unread:
        lines.append(_unread)
    if output_mod.new_code_note(finding):
        lines.append("Note: %s." % output_mod.new_code_note(finding))
    for entry in (finding.get("also") or []):
        if not isinstance(entry, dict):
            continue
        also_line = "Also: %s %s:%s %s" % (
            entry.get("severity", ""),
            entry.get("file", ""),
            entry.get("line_start", ""),
            entry.get("title", ""),
        )
        if entry.get("origin") == "pre-existing":
            also_line += " (pre-existing)"
        lines.append(also_line)
    return lines


def _finding_fingerprint(finding, snapshot):
    """Return the findings-store fingerprint for ``finding`` or None."""
    from . import findings as findings_mod

    try:
        file_path = str(finding.get("file", ""))
    except Exception:
        return None
    try:
        line_start = int(finding.get("line_start", 0))
    except (TypeError, ValueError):
        line_start = 0
    try:
        anchor_text, _digest = findings_mod.anchor_for(
            snapshot, file_path, line_start)
    except Exception:
        return None
    try:
        return findings_mod.fingerprint(
            file_path, finding.get("title", ""), anchor_text)
    except Exception:
        return None


def append_pre_existing_md(root, review_id, range_str, findings, snapshot):
    """Append pre-existing findings to ``.radarhound/pre-existing.md``.

    Only heads where the head and every ``also`` member are pre-existing
    are appended (one section per run, ``## <id> (<range>)``); a finding
    whose fingerprint is already in the file is not added again.
    For a fingerprint already logged under a DIFFERENT review id, the
    finding gets ``finding["repeat_of"]`` set to the first review id
    that logged it and is not appended again; a fingerprint already
    logged under the SAME review id (a re-run) is skipped with no
    ``repeat_of`` key. New fingerprints get no ``repeat_of`` key.
    Returns the number of entries added.
    """
    from . import output as output_mod

    heads = []
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        if "group" in finding and not finding.get("group_head"):
            continue
        try:
            if output_mod._head_is_preexisting(finding):
                heads.append(finding)
        except Exception:
            continue
    if not heads:
        return 0
    path = Path(root) / ".radarhound" / "pre-existing.md"
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        existing = ""
    fp_first = {}
    try:
        _current = None
        for _line in (existing or "").splitlines():
            if _line.startswith("## "):
                _rest = _line[3:].strip()
                _parts = _rest.split()
                _current = _parts[0] if _parts else None
            elif _line.startswith("fp: "):
                _fp_val = _line[4:].strip()
                if _fp_val and _current and _fp_val not in fp_first:
                    fp_first[_fp_val] = _current
    except Exception:
        fp_first = {}
    blocks = []
    for finding in heads:
        try:
            fp = finding.get("fp") or _finding_fingerprint(finding, snapshot)
        except Exception:
            fp = None
        if not fp:
            continue
        if fp in fp_first:
            if fp_first[fp] == review_id:
                try:
                    finding.pop("repeat_of", None)
                except Exception:
                    pass
                continue
            try:
                finding["repeat_of"] = fp_first[fp]
            except Exception:
                pass
            continue
        if ("fp: %s" % fp) in existing:
            try:
                finding.pop("repeat_of", None)
            except Exception:
                pass
            continue
        try:
            finding.pop("repeat_of", None)
        except Exception:
            pass
        entry = _pre_existing_entry_lines(finding) + ["", "fp: %s" % fp, ""]
        blocks.append("\n".join(entry).rstrip() + "\n")
        existing += "fp: %s" % fp
    if not blocks:
        return 0
    section = "## %s (%s)\n\n%s" % (
        review_id, range_str, "\n".join(blocks))
    try:
        if path.exists():
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("\n" + section)
        else:
            path.write_text(section, encoding="utf-8")
    except OSError:
        return 0
    return len(blocks)


def _range_commits(root, scope):
    """The commits of the reviewed range; none when git cannot say."""
    from . import gitutil

    try:
        return set(gitutil.run(
            ["rev-list", "%s..%s" % (scope.base_sha, scope.head_sha)],
            cwd=root).split())
    except gitutil.GitError:
        return set()


def _branch_reviews(reviews_dir, state_key, root=None, scope=None):
    """``{review id: the stored review}`` for every review of
    ``state_key`` (the branch), oldest first; the ids alone name its
    earlier reviews. An id starts with its second; after that comes a
    commit, which says nothing about the order, so the file's time does. A
    file that vanishes in the meantime is left out.

    A head given as a commit that no one branch points at leaves that
    commit id as the key, and the next commit has another one (#465).
    With ``root`` and ``scope``, such a review, this one or a stored one,
    also counts when its head is a commit of the reviewed range."""
    def age(path):
        try:
            return path.name[:15], path.stat().st_mtime_ns
        except OSError:
            return path.name[:15], 0

    out = {}
    try:
        paths = sorted(Path(reviews_dir).glob("*.json"), key=age)
    except OSError:
        return out
    commits = _range_commits(root, scope) if scope is not None else set()
    unnamed = scope is not None and state_key == scope.head_sha
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("id"):
            continue
        head = data.get("head_sha")
        if data.get("branch") == state_key or (
                isinstance(head, str) and head in commits
                and (unnamed or data.get("branch") == head)):
            out[str(data["id"])] = data
    return out


def _known_reviews(reviews_dir, branch_reviews, root, scope):
    """The ids of the reviews whose findings a new one may undo or repeat:
    those of the branch (``branch_reviews``), and those of any branch whose
    head is in the history of the reviewed commit, since their fixes are in
    this code: the branch this one was built on, or one merged before it.
    An id is a day, a time and the first seven characters of its head."""
    from . import gitutil

    known = set(branch_reviews)
    try:
        heads = {commit[:7] for commit in gitutil.run(
            ["rev-list", "--max-count=5000", scope.head_sha],
            cwd=root).split()}
        for path in Path(reviews_dir).glob("*.json"):
            if path.stem.split("-")[2:3] and path.stem.split("-")[2] in heads:
                known.add(path.stem)
    except (gitutil.GitError, OSError):
        pass
    return known


def _find_latest_reviewed_ancestor(root, head_sha, base_sha=None, key=None):
    """Return ``(head_sha, id)`` of the newest earlier review payload.

    Scans ``.radarhound/reviews/*.json`` newest first (by id) for a
    payload whose ``head_sha`` is an ancestor of ``head_sha`` and differs
    from it (and from ``base_sha``, the merge-base). With ``key`` (the
    state key, e.g. the branch), a payload recorded under another key is
    skipped: a review of another branch merged into this one is an
    ancestor too, but not a review of this branch. Returns None when
    there is none.
    """
    from . import gitutil
    from . import scope as scope_mod

    reviews_dir = Path(root) / ".radarhound" / "reviews"
    try:
        paths = sorted(reviews_dir.glob("*.json"), reverse=True)
    except OSError:
        return None
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        candidate = data.get("head_sha")
        rid = data.get("id")
        if not candidate or not rid or candidate == head_sha:
            continue
        if base_sha and candidate == base_sha:
            continue
        if base_sha and scope_mod.baseline_in_base(
                root, candidate, base_sha, head_sha):
            # A reused branch name: that review's head is in the base,
            # and `--base <it>` would review base commits (#66).
            continue
        other_key = data.get("branch")
        if key and other_key and other_key != key:
            continue
        try:
            gitutil.run(
                ["merge-base", "--is-ancestor", candidate, head_sha],
                cwd=str(root),
            )
        except gitutil.GitError:
            continue
        return (candidate, rid)
    return None


def _check_wide_range(root, scope, key=None):
    """Refuse (exit 2) a non-incremental auto run much wider than ever.

    Compares the merge-base range with the newest earlier reviewed head:
    when the range has more than 3x the files changed since that review
    (and more than 10), exits 2 before any engine call. A first review
    (no such payload) is never refused.
    """
    from . import gitutil

    found = _find_latest_reviewed_ancestor(
        root, scope.head_sha, getattr(scope, "base_sha", None), key)
    if found is None:
        return
    old_sha, rid = found
    try:
        raw = gitutil.run(
            ["diff", "-z", "--name-only", old_sha, scope.head_sha],
            cwd=str(root),
        )
    except gitutil.GitError:
        return
    changed = sum(1 for part in raw.split("\0") if part.strip() != "")
    total = len(scope.files or [])
    if total > 3 * changed and total > 10:
        print(
            "radarhound: the range from the merge-base has %d files, "
            "but %d changed since the review of %s (%s); pass --base %s "
            "to review only those, or --scope mr for the whole MR" % (
                total, changed, old_sha[:7], rid, old_sha[:7]),
            file=sys.stderr,
        )
        raise SystemExit(2)


#: The exit code when there is nothing new to review (#203): not a
#: review, so not 0, and not a refusal or a git error either.
EXIT_NOTHING_NEW = 4


def _fail(message, code=3):
    print("radarhound: %s" % message, file=sys.stderr)
    raise SystemExit(code)


def _spec_for(cfg, name):
    engines = getattr(cfg, "engines", None) or {}
    spec = engines.get(name)
    return spec if isinstance(spec, dict) else None


def _needs_canary(cfg, name):
    """Whether using ``name`` tools-on needs a passing canary entry."""
    spec = _spec_for(cfg, name)
    if spec is None:
        return True
    return spec.get("tools", "readonly") != "none"


def _check_canary(cfg, entries, name, role, engine=None):
    """Gate every engine use (exit 3 naming ``rh canary <engine>``).

    Any pass needs ``write_blocked`` and ``shell_blocked`` true;
    tools-on use (hunt, and verify when tools readonly) additionally
    needs ``find`` true. The entry must carry the current ``cmd_hash``.
    The message says which check failed.
    """
    from . import canary as canary_mod

    need_find = _needs_canary(cfg, name)
    canary_mod.require_engine(entries, name, role, need_find, cfg=cfg,
                              engine=engine)


def _warn_effort(cfg, entries, name):
    """Warn when the configured effort is outside the canary names."""
    from . import canary as canary_mod

    spec = _spec_for(cfg, name)
    effort = (spec or {}).get("effort")
    if effort is None or effort == "":
        return
    canary_mod.warn_if_effort_unknown(name, effort, (entries or {}).get(name))


def _build_engine(cfg, name, injected):
    from . import engines as engines_mod

    if injected is not None and name in injected:
        return injected[name]
    try:
        return engines_mod.get_engine(name, cfg)
    except ValueError as exc:
        _fail("%s (check hunt_engines/verify_engine)" % exc, code=2)
    return None  # pragma: no cover - _fail raises


def _engine_fallback(notes, message):
    """Say on stderr that a step did not run on its configured engine.

    ``notes`` (a list, or None) collects the same text for the report, so
    the report names the engine that really ran the step.
    """
    print("radarhound: %s" % message, file=sys.stderr)
    if notes is not None:
        notes.append(message)


def _add_classifier_note(notes):
    """Append the doc classifier's failure note, if any, to ``notes``
    (#45); every path that builds a payload calls this."""
    try:
        from . import doctype as doctype_mod
        note = doctype_mod.LAST_NOTE
    except Exception:
        note = None
    if note and note not in notes:
        notes.append(note)
    return notes


def _repeat_engine_notes(notes):
    """Repeat the engine notes as the review ends.

    Each note was printed when it happened, often many lines above the
    result, so a step that ran on another engine than the config asks
    for is said again next to the result.
    """
    for note in notes or []:
        print("radarhound: engine note: %s" % note, file=sys.stderr)


def _resolve_ask_engine(cfg, entries, injected, hunt_name, hunt_engine,
                        notes=None):
    """Resolve the questions-mode ask engine; fall back to hunt on failure."""
    import sys as _sys

    from . import canary as canary_mod

    try:
        ask_name = getattr(cfg, "ask_engine", "") or ""
    except Exception:
        ask_name = ""
    if not ask_name or ask_name == hunt_name:
        return hunt_name, hunt_engine
    try:
        from . import engines as engines_mod

        if injected is not None and ask_name in injected:
            ask_engine = injected[ask_name]
        else:
            ask_engine = engines_mod.get_engine(ask_name, cfg)
    except Exception as exc:
        _engine_fallback(
            notes, "ask_engine '%s' not usable (%s); asking on %s"
            % (ask_name, exc, hunt_name))
        return hunt_name, hunt_engine
    try:
        ok, message = canary_mod.engine_ok(
            entries, ask_name, "ask", False, cfg=cfg, engine=ask_engine)
    except Exception as exc:
        _engine_fallback(
            notes, "ask_engine '%s' not usable (%s); asking on %s"
            % (ask_name, exc, hunt_name))
        return hunt_name, hunt_engine
    if not ok:
        _engine_fallback(
            notes, "ask_engine '%s' not usable (%s); asking on %s"
            % (ask_name, message, hunt_name))
        return hunt_name, hunt_engine
    return ask_name, ask_engine


def _resolve_classifier_engine(cfg, entries, injected=None, notes=None):
    """The engine for tools-off classifier calls, or None.

    ``classifier_engine`` when its canary passes; otherwise the first hunt
    engine whose canary passes, with a note; otherwise None, and the
    callers fail open (the change is reviewed; docs with strong signals
    count as decisions, the rest as prose, #165).
    Before, a missing canary entry ended the review at once.
    """
    from . import canary as canary_mod

    def _usable(name):
        engine = injected.get(name) if isinstance(injected, dict) else None
        try:
            return canary_mod.engine_ok(
                entries, name, "classifier", False, cfg=cfg, engine=engine)
        except Exception as exc:
            return (False, str(exc))

    name = getattr(cfg, "classifier_engine", "claude") or "claude"
    ok, message = _usable(name)
    if ok:
        return name
    for other in getattr(cfg, "hunt_engines", None) or []:
        if other != name and _usable(other)[0]:
            _engine_fallback(
                notes, "classifier_engine '%s' not usable (%s); classifying "
                "on %s" % (name, message, other))
            return other
    _engine_fallback(
        notes, "classifier_engine '%s' not usable (%s); no other engine "
        "passed its canary, so docs were sorted by their signals alone"
        % (name, message))
    return None


_UNRESOLVED = object()


def _sibling_readonly(cfg, entries, ask_name, ask_engine, hunt_name):
    """Whether the sibling call may use read-only tools."""
    import sys as _sys

    try:
        if ask_name == hunt_name:
            return True
        from . import canary as canary_mod

        ok, message = canary_mod.engine_ok(
            entries, ask_name, "sibling", True, cfg=cfg,
            engine=ask_engine)
        if ok:
            return True
        print(
            "radarhound: sibling search runs without tools (%s)"
            % (message,),
            file=_sys.stderr,
        )
        return False
    except Exception as exc:
        try:
            print(
                "radarhound: sibling search runs without tools (%s)"
                % (exc,),
                file=_sys.stderr,
            )
        except Exception:
            pass
        return False


def _resolve_triage_engine(cfg, entries, injected, notes=None):
    """Resolve the questions-mode triage engine; None means rank by risk."""
    import sys as _sys

    from . import canary as canary_mod

    try:
        triage_name = getattr(cfg, "triage_engine", "") or ""
    except Exception:
        triage_name = ""
    if not triage_name:
        return None
    try:
        from . import engines as engines_mod

        if injected is not None and triage_name in injected:
            triage_engine = injected[triage_name]
        else:
            triage_engine = engines_mod.get_engine(triage_name, cfg)
    except Exception as exc:
        _engine_fallback(
            notes, "triage_engine '%s' not usable (%s); ranking by risk"
            % (triage_name, exc))
        return None
    try:
        ok, message = canary_mod.engine_ok(
            entries, triage_name, "triage", False, cfg=cfg,
            engine=triage_engine)
    except Exception as exc:
        _engine_fallback(
            notes, "triage_engine '%s' not usable (%s); ranking by risk"
            % (triage_name, exc))
        return None
    if not ok:
        _engine_fallback(
            notes, "triage_engine '%s' not usable (%s); ranking by risk"
            % (triage_name, message))
        return None
    return triage_name, triage_engine


def _resolve_hunt_engines(cfg, entries):
    """All usable hunt engines with a passing canary, in order."""
    from . import canary as canary_mod

    usable = []
    tried = []
    for name in getattr(cfg, "hunt_engines", None) or []:
        tried.append(name)
        spec = _spec_for(cfg, name)
        if spec is not None and spec.get("tools", "readonly") == "none":
            continue
        entry = (entries or {}).get(name)
        if canary_mod.canary_passes(entry):
            usable.append(name)
    return usable, tried


def _engines_without_canary(cfg, entries):
    """The engines this config uses (hunt, verify, ask, triage,
    classifier, distill, with blanks resolved as a review resolves them)
    that would not pass the canary gate, in that order (#122): one
    `rh canary` command checks them all. A tools-off hunt engine is left
    out: no canary makes it hunt."""
    from . import canary as canary_mod

    hunt = list(getattr(cfg, "hunt_engines", None) or [])
    names = canary_mod.configured_engines(cfg)
    distill = (getattr(cfg, "distill_engine", "") or
               canary_mod.engine_for_key(
                   "verify_engine", getattr(cfg, "verify_engine", "")))
    if distill and distill not in names:
        names.append(distill)
    missing = []
    for name in names:
        if name == "fake":
            continue
        spec = _spec_for(cfg, name)
        tools_off = spec is not None and spec.get("tools", "readonly") == "none"
        if name in hunt and tools_off and name not in names[len(hunt):]:
            continue
        need_find = name in hunt and not tools_off
        try:
            ok, _message = canary_mod.engine_ok(
                entries, name, "review", need_find, cfg=cfg)
        except Exception:
            ok = False
        if not ok:
            missing.append(name)
    return missing


def _canary_dir_note(root, tried):
    """Where the canary results were looked for, and another worktree of
    this repository that has a passing one (#302), which did not count
    here (#329)."""
    from . import canary as canary_mod
    from .engines import mask_home

    if root is None:
        return ""
    note = (" in %s (canary results are kept per directory, in "
            ".radarhound/canary.json" % mask_home(str(root)))
    for other in canary_mod.other_worktrees(root):
        found = canary_mod.read_canary(other)
        if any(canary_mod.canary_passes(found.get(name)) for name in tried):
            return note + (
                "; %s has a passing one, which `rh review` takes over only "
                "for the same engine command, for %d days, and when git "
                "does not track that file)"
                % (mask_home(other), canary_mod.ADOPT_MAX_DAYS))
    return note + ")"


def _adopt_canary(root, cfg):
    """Before a review, take over the passing canary results that other
    worktrees of this repository have and this one lacks (#329)."""
    from . import canary as canary_mod

    taken = canary_mod.adopt_from_worktrees(
        root, cfg, _engines_without_canary(cfg, canary_mod.read_canary(root)))
    for name, other in sorted(taken.items()):
        print("radarhound: %s passed its canary in %s with the same command; "
              "the result is taken over" % (name, other), file=sys.stderr)


def _pick_hunt_engine(cfg, entries, injected, root=None):
    """First hunt engine usable tools-on with a passing canary."""
    usable, tried = _resolve_hunt_engines(cfg, entries)
    if usable:
        return usable[0]
    if tried:
        missing = _engines_without_canary(cfg, entries) or list(tried)
        _fail(
            "no hunt engine with a passing canary (tried: %s)%s; run "
            "`rh canary %s` first: it checks every engine this config "
            "uses that has not passed yet"
            % (", ".join(tried), _canary_dir_note(root, tried),
               " ".join(missing))
        )
    _fail("no hunt engines configured; set hunt_engines")


def _review_status(chunks, verify_calls, probe_chunks=None):
    """Return ``(status, hunt_failures, verify_failures, hunt_skipped)``.

    With ``probe_chunks`` given, also account for probe chunks and
    return ``(status, hunt_failures, verify_failures, hunt_skipped,
    probe_failures, probe_skipped)``; a probe chunk ``failed``/
    ``unparsed``/``skipped`` makes the status ``"incomplete"``,
    exactly as a hunt chunk does.
    """
    hunt_failures = []
    hunt_skipped = []
    for number, chunk in enumerate(chunks, 1):
        try:
            hunt = dict(getattr(chunk, "hunt", {}) or {})
        except Exception:
            hunt = {}
        status = hunt.get("status", "")
        if status == "skipped":
            hunt_skipped.append(number)
        elif status == "failed":
            rc = int(hunt.get("rc", 0) or 0)
            reason = "rc" if rc != 0 else "empty"
            hunt_failures.append({
                "chunk": number,
                "engine": hunt.get("engine", ""),
                "rc": rc,
                "reason": reason,
            })
        elif status == "unparsed":
            hunt_failures.append({
                "chunk": number,
                "engine": hunt.get("engine", ""),
                "rc": int(hunt.get("rc", 0) or 0),
                "reason": "unparsed",
            })
    verify_failures = []
    for record in verify_calls or []:
        try:
            failed = bool(record.get("failed", False))
        except Exception:
            failed = False
        if failed:
            try:
                batch = int(record.get("batch", 0) or 0)
            except (TypeError, ValueError):
                batch = 0
            try:
                rc = int(record.get("rc", 0) or 0)
            except (TypeError, ValueError):
                rc = 0
            verify_failures.append({"batch": batch, "rc": rc})
    probe_failures = []
    probe_skipped = []
    if probe_chunks is not None:
        for number, chunk in enumerate(probe_chunks or [], 1):
            try:
                hunt = dict(getattr(chunk, "hunt", {}) or {})
            except Exception:
                hunt = {}
            status = hunt.get("status", "")
            if status == "skipped":
                probe_skipped.append(number)
            elif status == "failed":
                try:
                    rc = int(hunt.get("rc", 0) or 0)
                except (TypeError, ValueError):
                    rc = 0
                reason = "rc" if rc != 0 else "empty"
                probe_failures.append({
                    "question": number,
                    "engine": hunt.get("engine", ""),
                    "rc": rc,
                    "reason": reason,
                })
            elif status == "unparsed":
                try:
                    rc = int(hunt.get("rc", 0) or 0)
                except (TypeError, ValueError):
                    rc = 0
                probe_failures.append({
                    "question": number,
                    "engine": hunt.get("engine", ""),
                    "rc": rc,
                    "reason": "unparsed",
                })
    status = "reviewed"
    if (hunt_failures or hunt_skipped or verify_failures
            or probe_failures or probe_skipped):
        status = "incomplete"
    if probe_chunks is None:
        return status, hunt_failures, verify_failures, hunt_skipped
    return (status, hunt_failures, verify_failures, hunt_skipped,
            probe_failures, probe_skipped)


def _resolve_mr_scope(root, base_sha, head_sha, source_branch, full,
                      state):
    """Resolve the diff scope for ``rh review --mr``.

    Range is ``base_sha..head_sha``; incremental rules of B1a still
    apply, keyed by ``source_branch``.
    """
    from . import gitutil
    from . import scope as scope_mod

    stored = state or {}
    candidate = stored.get(source_branch)
    range_from = base_sha
    incremental = False
    baseline_note = ""
    if not full and isinstance(candidate, str) and candidate:
        try:
            gitutil.run(
                ["merge-base", "--is-ancestor", candidate, head_sha],
                cwd=str(root),
            )
            range_from = candidate
            incremental = True
        except gitutil.GitError:
            range_from = base_sha
            incremental = False
        if incremental and scope_mod.baseline_in_base(
                root, candidate, base_sha, head_sha):
            range_from = base_sha
            incremental = False
            baseline_note = scope_mod.STALE_BASELINE_NOTE
    files = scope_mod.changed_files(root, range_from, head_sha)
    base_only, starts = [], {}
    if incremental:
        files, base_only, starts, baseline_note = (
            scope_mod.drop_base_only(
                root, files, base_sha, range_from, head_sha))
    return scope_mod.Scope(
        base_sha=base_sha,
        head_sha=head_sha,
        range_from=range_from,
        files=files,
        incremental=incremental,
        base_only=base_only,
        baseline_note=baseline_note,
        starts=starts,
    )


def _fetch_gitlab_mr(cfg, mr, client):
    """Read GitLab MR ``mr``; exit 2 on a bad number or missing refs.

    Returns (number, mr data, diff_refs, base sha, head sha, source
    branch, client).
    """
    from . import gitlab as gitlab_mod

    try:
        mr_number = int(mr)
    except (TypeError, ValueError):
        print(
            "radarhound: bad MR number: %r" % (mr,),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if client is None:
        client = gitlab_mod.GlabClient()
    project = gitlab_mod._project_or_exit(cfg)
    try:
        mr_data = gitlab_mod.fetch_mr(client, project, mr_number)
    except gitlab_mod.GlabError as exc:
        print("radarhound: %s" % exc, file=sys.stderr)
        raise SystemExit(2)
    diff_refs = mr_data.get("diff_refs") or {}
    base_sha = diff_refs.get("base_sha") or ""
    head_sha = diff_refs.get("head_sha") or ""
    if not base_sha or not head_sha:
        print(
            "radarhound: MR !%d has no diff_refs; "
            "fetch the MR branch first" % mr_number,
            file=sys.stderr,
        )
        raise SystemExit(2)
    return (mr_number, mr_data, diff_refs, base_sha, head_sha,
            mr_data.get("source_branch") or "", client)


def _is_partial_payload(payload):
    from . import github as github_mod

    return github_mod.is_partial(payload)


def _earlier_run_note(payload):
    """`` (ran 2026-12-05 16:13, rh 0.1.8, 3 findings)``: when and with
    what the saved review ran, so a reader can tell a run they did not
    start from their own (#134). Empty when nothing is known; never
    raises."""
    try:
        parts = []
        rid = str(payload.get("id") or "")
        try:
            when = datetime.strptime(rid[:15], "%Y%m%d-%H%M%S")
            parts.append("ran %s" % when.strftime("%Y-%m-%d %H:%M"))
        except ValueError:
            pass
        version = payload.get("rh_version")
        if version:
            parts.append("rh %s" % version)
        findings = payload.get("findings")
        if isinstance(findings, list):
            parts.append("%d finding%s" % (len(findings),
                                           "" if len(findings) == 1 else "s"))
        return " (%s)" % ", ".join(parts) if parts else ""
    except Exception:
        return ""


def _post_review(target, payload, head_sha, quiet=True):
    """Post or update the review comment on ``target``, the ``PostTarget``
    of a pull or merge request. Returns (url, error); never raises.

    A review of only the latest push adds its own comment and never edits
    the whole-PR one, whose findings may still apply. With no new
    findings it still posts a short "no new findings" comment, so the PR
    shows the push was checked, unless ``quiet`` (``post_quiet_reviews``)
    is off (#101).
    """
    from . import github as github_mod

    partial = github_mod.is_partial(payload)
    if partial and not github_mod.has_news(payload):
        if (payload.get("status") or "reviewed") != "reviewed":
            # A docs-only or empty push: no code was reviewed to report on.
            print("radarhound: nothing in the latest commits needed a "
                  "review; nothing was posted on %s" % target.label,
                  file=sys.stderr)
            return None, None
        if not quiet:
            # The latest commits were reviewed; what is empty is the
            # findings (#101).
            print("radarhound: the latest commits have no new findings; "
                  "nothing was posted on %s "
                  "(post_quiet_reviews is off)" % target.label,
                  file=sys.stderr)
            return None, None
    try:
        url, updated = target.post(payload, head_sha)
    except target.error as exc:
        print("radarhound: the review is saved, but posting it to %s "
              "failed: %s" % (target.label, exc), file=sys.stderr)
        return None, str(exc)
    print("radarhound: %s the review comment on %s: %s"
          % ("updated" if updated else "posted", target.label, url or ""),
          file=sys.stderr)
    return url, None


_POST_PENDING = "post-pending.json"


def _read_pending(root):
    path = Path(root) / ".radarhound" / _POST_PENDING
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _pending_names(data, key):
    """The saved review file names pending under ``key``: bare ``*.json``
    names only, so a hand-edited file cannot point outside the reviews
    directory."""
    value = data.get(key)
    if not isinstance(value, list):
        return []
    return [name for name in value
            if isinstance(name, str) and name.endswith(".json")
            and name == Path(name).name and name not in ("", ".json")]


def _write_pending(root, data):
    """Write the pending file atomically. Returns False, after saying so,
    when it could not be written."""
    path = Path(root) / ".radarhound" / _POST_PENDING
    data = {key: value for key, value in data.items() if value}
    try:
        if not data:
            if path.exists():
                path.unlink()
            return True
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        fsutil.replace_retry(tmp, path)
        return True
    except OSError as exc:
        print("radarhound: could not write %s: %s" % (path, exc),
              file=sys.stderr)
        return False


def _mark_post_pending(root, target, json_path):
    """Remember a latest-push review whose post failed or was held (#27).

    Its state already moved to the new head, so the next run finds nothing
    new and would never post it; ``_retry_pending_posts`` does."""
    data = _read_pending(root)
    key = target.key
    names = _pending_names(data, key)
    name = Path(json_path).name
    if name not in names:
        names.append(name)
    data[key] = names
    if _write_pending(root, data):
        print("radarhound: the next --post run for %s posts it"
              % target.label, file=sys.stderr)
    else:
        print("radarhound: a later run will not post it; the review is "
              "saved in %s" % json_path, file=sys.stderr)


def _retry_pending_posts(root, target, quiet=True):
    """Post saved latest-push reviews whose post failed earlier (#27),
    oldest first; stop at the first that fails again. The file is
    rewritten after each post, so an interrupt does not post one twice.
    Returns the number still pending."""
    data = _read_pending(root)
    key = target.key
    names = _pending_names(data, key)
    if names != data.get(key):
        data[key] = names
        _write_pending(root, data)
    reviews = Path(root) / ".radarhound" / "reviews"
    left = list(names)
    for name in names:
        try:
            payload = json.loads((reviews / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            print("radarhound: posting review %s, whose post failed before"
                  % (payload.get("id") or name), file=sys.stderr)
            _url, error = _post_review(
                target, payload, str(payload.get("head_sha") or ""),
                quiet=quiet)
            if error is not None:
                break
        # Posted, or gone or unreadable: nothing left to post.
        left.remove(name)
        data[key] = left
        if not _write_pending(root, data):
            break
    return len(left)


def _check_head_present(root, head_sha):
    """Exit 2 unless ``head_sha`` exists locally (no fetch)."""
    from . import gitutil

    try:
        gitutil.run(
            ["cat-file", "-e", "%s^{commit}" % head_sha], cwd=str(root))
    except gitutil.GitError:
        print(
            "radarhound: head %s not in the local repo; "
            "fetch the MR branch first" % head_sha,
            file=sys.stderr,
        )
        raise SystemExit(2)


def _run_router_b_classifier(root, scope, cfg, engines,
                             classifier=_UNRESOLVED):
    """Run the router b classifier call; returns a promoted Decision.

    Fails open: an engine error, an unparseable answer or no usable
    classifier engine reviews anyway. ``classifier`` is the engine name
    from ``_resolve_classifier_engine`` (resolved here when not given).
    The call is logged with pass ``router``.
    """
    from . import calllog
    from . import router as router_mod

    base_decision = router_mod.decide(scope, cfg)
    if base_decision.review:
        return base_decision, False
    if callable(classifier):
        classifier = classifier()
    if classifier is _UNRESOLVED:
        from . import canary as canary_mod

        classifier = _resolve_classifier_engine(
            cfg, canary_mod.read_canary(root), engines)
    if classifier is None:
        reason = (
            "review: no classifier engine passed its canary; fail open; "
            "depth %s" % base_decision.depth)
        return Decision_review(base_decision, True, reason), True
    engine_name = classifier
    effort = getattr(cfg, "classifier_effort", "low") or "low"
    try:
        from . import engines as engines_mod

        if engines is not None and engine_name in engines:
            engine = engines[engine_name]
        else:
            engine = engines_mod.get_engine(engine_name, cfg)
    except Exception as exc:
        reason = (
            "review: router b classifier unavailable (%s); "
            "fail open; depth %s" % (exc, base_decision.depth))
        return Decision_review(base_decision, True, reason), True
    summary = router_mod.build_summary(root, scope, cfg)
    domains, problems = router_mod.classifier_domains(cfg)
    for problem in problems:
        print("review: %s" % problem, file=sys.stderr)
    domain_keys = [key for key, _q in domains]
    task = router_mod.build_classifier_task(summary, domains=domains)
    calls_file = Path(root) / ".radarhound" / "calls.jsonl"
    try:
        # Not in the checkout: an engine loads the agent config of the
        # folder it runs in, also of the change under review (#92).
        workdir = tempfile.mkdtemp(prefix="rh-router-")
        try:
            result = engine.run(task, workdir, "none", None, effort)
        finally:
            fsutil.remove_tree(workdir)
    except Exception as exc:
        from .engines import _scrub
        _raised = _scrub(str(exc).strip().splitlines()[0] if str(exc).strip()
                         else type(exc).__name__)[:160]
        try:
            calllog.record(
                calls_file,
                engine=engine_name,
                model=None,
                effort=effort,
                tools="none",
                seconds=0.0,
                rc=1,
                task_chars=len(task),
                answer_chars=0,
                review_id="router",
                pass_name="router",
                error=_raised,
            )
        except Exception:
            pass
        reason = (
            "review: router b classifier failed (%s; run `rh canary %s`); "
            "fail open; depth %s" % (_raised, engine_name,
                                     base_decision.depth))
        return Decision_review(base_decision, True, reason), True
    try:
        from .engines import failure_reason as _failure_reason
        _why = _failure_reason(result)
    except Exception:
        _why = None
    try:
        calllog.record(
            calls_file,
            engine=engine_name,
            model=None,
            effort=effort,
            tools="none",
            seconds=getattr(result, "seconds", 0.0),
            rc=getattr(result, "rc", 0),
            task_chars=len(task),
            answer_chars=len(getattr(result, "text", "") or ""),
            review_id="router",
            pass_name="router",
            usage=getattr(result, "usage", None),
            error=_why,
        )
    except Exception:
        pass
    if getattr(result, "rc", 0) != 0:
        # Say why and what to run, not a bare rc (#95).
        reason = (
            "review: router b classifier failed (%s; run `rh canary %s`); "
            "fail open; depth %s" % (
                _why or "rc %s" % getattr(result, "rc", 0), engine_name,
                base_decision.depth))
        return Decision_review(base_decision, True, reason), True
    probs = router_mod.parse_classifier_answer(
        getattr(result, "text", "") or "", keys=domain_keys)
    if probs is None:
        reason = (
            "review: router b classifier answer unparseable; fail open; "
            "depth %s" % base_decision.depth)
        return Decision_review(base_decision, True, reason), True
    keys = router_mod.promoted_keys(probs, keys=domain_keys)
    if keys:
        reason = (
            "review: router b promotes (%s); depth %s"
            % (", ".join(keys), base_decision.depth))
        return Decision_review(base_decision, True, reason), True
    return base_decision, True


def Decision_review(decision, review, reason):
    """Return a copy of ``decision`` with a new review flag/reason."""
    from .router import Decision

    return Decision(review=bool(review), depth=decision.depth, reason=reason)


def _load_description_file(path):
    """Read a description file; exit 2 naming it when missing."""
    candidate = Path(path)
    try:
        return candidate.read_text(encoding="utf-8")
    except OSError:
        print(
            "radarhound: description file not found: %s" % (path,),
            file=sys.stderr,
        )
        raise SystemExit(2)


def _build_review_context(title, description):
    """Build a context dict from title/description (cleaned) or None."""
    from . import mrcontext as mrcontext_mod

    has_title = title is not None and str(title) != ""
    has_desc = description is not None and str(description) != ""
    if not has_title and not has_desc:
        return None
    clean_desc = mrcontext_mod.clean_description(
        str(description or ""))
    return {"title": str(title or ""), "description": clean_desc}


def _doc_changed_lines(root, scope, paths):
    """``{path: (added lines, removed lines)}`` of the reviewed range for
    the changed docs ``paths`` (#165); a doc whose diff cannot be read is
    left out, so it is never taken for a copy."""
    from . import findings as findings_mod
    from . import gitutil as gitutil_mod

    start = (getattr(scope, "range_from", None)
             or getattr(scope, "base_sha", None))
    head = getattr(scope, "head_sha", None)
    starts = getattr(scope, "starts", None) or {}
    out = {}
    if not start or not head:
        return out
    for path in paths:
        try:
            diff = gitutil_mod.run(
                ["diff", "--no-color", "--no-ext-diff",
                 starts.get(path, start), head, "--", path], cwd=str(root))
        except Exception:
            continue
        out[path] = (findings_mod._diff_line_texts(diff, "+"),
                     findings_mod._diff_line_texts(diff, "-"))
    return out


def _classify_on_another_engine(root, pairs, cfg, engines, calls_file,
                                review_id, changed_lines, verdicts):
    """Classify again on the next engine whose canary passes for classifier
    use when the first one failed or was skipped at run time (#184): a
    canary can pass while every real call fails, for example on an
    account or quota error. Returns ``verdicts`` unchanged when the first
    engine worked or no other engine passes."""
    from . import canary as canary_mod
    from . import doctype as doctype_mod
    from . import engines as engines_mod

    status = doctype_mod.LAST_STATUS
    if not status or status[1] not in ("failed", "skipped"):
        return verdicts
    if "classifier" in getattr(cfg, "chosen_passes", ()):
        # #90: no engine takes over from one a person chose.
        return verdicts
    failed_name, failed_note = status[0], doctype_mod.LAST_NOTE
    failed_why = getattr(doctype_mod, "LAST_WHY", None)
    try:
        entries = canary_mod.read_canary(root)
    except Exception:
        return verdicts
    names = []
    for name in ([getattr(cfg, "classifier_engine", None)]
                 + list(getattr(cfg, "hunt_engines", None) or [])
                 + [getattr(cfg, "verify_engine", None)]):
        if name and name != failed_name and name not in names:
            names.append(name)
    for name in names:
        injected = engines.get(name) if isinstance(engines, dict) else None
        try:
            ok = canary_mod.engine_ok(entries, name, "classifier", False,
                                      cfg=cfg, engine=injected)[0]
        except Exception:
            ok = False
        if not ok:
            continue

        def _getter(name=name, injected=injected):
            if injected is not None:
                return injected
            return engines_mod.get_engine(
                name, cfg,
                timeout_s=getattr(cfg, "classifier_timeout_s", 180))

        again = doctype_mod.decide(
            pairs, cfg, _getter, repo=root, calls_file=calls_file,
            review_id=review_id, changed_by_path=changed_lines)
        if (doctype_mod.LAST_STATUS or ("", ""))[1] in ("failed",
                                                         "skipped"):
            continue
        # #251: say why the first engine failed, not only that it did.
        why_text = failed_why
        if status[1] == "failed" and failed_why in (None, "error"):
            why_text = ("the call raised before the engine answered; its "
                        "error is in .radarhound/calls.jsonl")
        doctype_mod.LAST_NOTE = "; ".join(part for part in (
            "classifier %s %s%s; classified on %s instead" % (
                failed_name, "failed" if status[1] == "failed"
                else "was skipped",
                " (%s)" % why_text if why_text else "", name),
            doctype_mod.LAST_NOTE) if part)
        return again
    doctype_mod.LAST_STATUS, doctype_mod.LAST_NOTE = status, failed_note
    doctype_mod.LAST_WHY = failed_why
    return verdicts


def _classify_changed_docs(root, scope, cfg, engines, calls_file, review_id,
                           classifier=_UNRESOLVED):
    """Classify changed docs files; return {path: Verdict}.

    ``classifier`` is the engine name from ``_resolve_classifier_engine``
    (resolved here when not given; None fails open)."""
    from . import doctype as doctype_mod
    from . import gitutil as gitutil_mod
    from . import router as router_mod

    doctype_mod.LAST_STATUS = None
    doctype_mod.LAST_NOTE = None
    doctype_mod.LAST_WHY = None
    doc_paths = [
        item.path for item in scope.files
        if router_mod.is_docs_file(item.path, cfg)
    ]
    if not doc_paths:
        return {}
    try:
        agent_allowed = bool(getattr(cfg, "review_agent_docs", False))
    except Exception:
        agent_allowed = False
    agent_off_paths = []
    for candidate_path in doc_paths:
        try:
            is_agent = router_mod.is_agent_doc(candidate_path)
        except Exception:
            is_agent = False
        if is_agent and not agent_allowed:
            agent_off_paths.append(candidate_path)
    agent_verdicts = {}
    for agent_path in agent_off_paths:
        try:
            agent_body = gitutil_mod.run(
                ["show", "%s:%s" % (scope.head_sha, agent_path)],
                cwd=str(root),
            )
            agent_score, agent_names = doctype_mod.signals(
                agent_path, agent_body, root)
        except Exception:
            agent_score, agent_names = (0, [])
        agent_verdicts[agent_path] = doctype_mod.Verdict(
            kind="prose", score=agent_score, signals=list(agent_names),
            by="signals", why="agent doc; review_agent_docs off",
        )
    history_verdicts = {}
    for history_path in doc_paths:
        if history_path in agent_verdicts:
            continue
        try:
            is_history = router_mod.is_history_doc(history_path, cfg)
        except Exception:
            is_history = False
        if not is_history:
            continue
        try:
            history_body = gitutil_mod.run(
                ["show", "%s:%s" % (scope.head_sha, history_path)],
                cwd=str(root),
            )
            history_score, history_names = doctype_mod.signals(
                history_path, history_body, root)
        except Exception:
            history_score, history_names = (0, [])
        history_verdicts[history_path] = doctype_mod.Verdict(
            kind="prose", score=history_score,
            signals=list(history_names),
            by="history", why="history doc (history_globs)",
        )
    remaining_paths = [p for p in doc_paths
                       if p not in agent_verdicts
                       and p not in history_verdicts]
    if not remaining_paths:
        merged_early = dict(agent_verdicts)
        merged_early.update(history_verdicts)
        return merged_early
    try:
        review_mode = getattr(cfg, "review_docs", "auto") or "auto"
    except Exception:
        review_mode = "auto"
    if review_mode == "none":
        out_none = dict(agent_verdicts)
        out_none.update(history_verdicts)
        for none_path in remaining_paths:
            try:
                none_body = gitutil_mod.run(
                    ["show", "%s:%s" % (scope.head_sha, none_path)],
                    cwd=str(root),
                )
                none_score, none_names = doctype_mod.signals(
                    none_path, none_body, root)
            except Exception:
                none_score, none_names = (0, [])
            out_none[none_path] = doctype_mod.Verdict(
                kind="prose", score=none_score, signals=list(none_names),
                by="signals", why="review_docs=none",
            )
        return out_none
    pairs = []
    for remaining_path in remaining_paths:
        try:
            remaining_body = gitutil_mod.run(
                ["show", "%s:%s" % (scope.head_sha, remaining_path)],
                cwd=str(root),
            )
        except Exception:
            remaining_body = ""
        pairs.append((remaining_path, remaining_body))
    if review_mode == "all":
        out_all = dict(agent_verdicts)
        out_all.update(history_verdicts)
        for all_path, all_body in pairs:
            try:
                all_score, all_names = doctype_mod.signals(
                    all_path, all_body, root)
            except Exception:
                all_score, all_names = (0, [])
            out_all[all_path] = doctype_mod.Verdict(
                kind="decision", score=all_score,
                signals=list(all_names), by="signals",
                why="review_docs=all",
            )
        return out_all

    def _engine_getter():
        from . import canary as canary_mod
        from . import engines as engines_mod

        classifier_name = classifier() if callable(classifier) else classifier
        if classifier_name is _UNRESOLVED:
            classifier_name = _resolve_classifier_engine(
                cfg, canary_mod.read_canary(root), engines)
        if classifier_name is None:
            # doctype.decide fails open: a doc with strong signals counts
            # as a decision, the rest as prose (#165).
            raise RuntimeError("no classifier engine passed its canary")
        if isinstance(engines, dict) and classifier_name in engines:
            return engines[classifier_name]
        try:
            classifier_timeout = getattr(cfg, "classifier_timeout_s", 180)
        except Exception:
            classifier_timeout = 180
        return engines_mod.get_engine(
            classifier_name, cfg, timeout_s=classifier_timeout)

    try:
        changed_lines = _doc_changed_lines(
            root, scope, [path for path, _b in pairs])
        auto_verdicts = doctype_mod.decide(
            pairs, cfg, _engine_getter, repo=root,
            calls_file=calls_file, review_id=review_id,
            changed_by_path=changed_lines,
        )
        auto_verdicts = _classify_on_another_engine(
            root, pairs, cfg, engines, calls_file, review_id,
            changed_lines, auto_verdicts)
        merged_verdicts = dict(agent_verdicts)
        merged_verdicts.update(history_verdicts)
        merged_verdicts.update(auto_verdicts)
        return merged_verdicts
    except SystemExit:
        raise
    except Exception:
        out_fallback = dict(agent_verdicts)
        out_fallback.update(history_verdicts)
        for fallback_path, fallback_body in pairs:
            try:
                fallback_score, fallback_names = doctype_mod.signals(
                    fallback_path, fallback_body, root)
            except Exception:
                # No score: review it rather than guess it is prose.
                fallback_score, fallback_names = (None, [])
            # The same rule as doctype.decide's own fail-open (#165).
            out_fallback[fallback_path] = doctype_mod._fail_open(
                fallback_score, fallback_names, "classifier unavailable")
        return out_fallback


def _drop_history_findings(findings, cfg):
    """Drop findings raised on history docs; return (kept, dropped) (B18).

    A finding drops only when its file is both a docs file and a
    history-doc match (``history_globs`` bites only on docs files; a
    non-docs path matching a history glob is still hunted as code).
    """
    from . import router as router_mod

    kept = []
    dropped = 0
    for finding in findings or []:
        try:
            path = finding.get("file", "") if isinstance(
                finding, dict) else ""
        except Exception:
            path = ""
        try:
            is_history = (
                router_mod.is_docs_file(path, cfg)
                and router_mod.is_history_doc(path, cfg)
            )
        except Exception:
            is_history = False
        if is_history:
            dropped += 1
            continue
        kept.append(finding)
    return kept, dropped


def _fetch_args(root, remote, branch):
    """The ``git fetch`` arguments for one branch of ``remote``, or None
    when ``branch`` is not a branch name git accepts.

    The branch goes in a full refspec after ``--``, so a name such as
    ``--upload-pack=...`` from ``--head``, ``--base`` or a config file is
    never read as an option, and the remote-tracking ref is updated even
    in a clone whose fetch refspec leaves the branch out (#167 review).
    """
    from . import gitutil

    remote, branch = str(remote or ""), str(branch or "")
    if not remote or not branch or remote.startswith("-"):
        return None
    try:
        gitutil.run(["check-ref-format", "refs/heads/" + branch],
                    cwd=str(root))
    except gitutil.GitError:
        return None
    return ["fetch", "-q", "--", remote,
            "+refs/heads/%s:refs/remotes/%s/%s" % (branch, remote, branch)]


def _no_branch_exit(ref):
    print("radarhound: %s does not name a branch git can fetch; pass "
          "--no-fetch to review the local copy" % ref, file=sys.stderr)
    raise SystemExit(2)


def _unfetched_base_note(root, base):
    """The note for a base no fetch can refresh (#292), or None.

    ``<name>/<branch>`` where ``<name>`` is no configured remote but
    ``refs/remotes/<name>/<branch>`` exists was copied in by hand or by
    another tool: ``_ensure_base_fresh`` cannot fetch it, so it may be
    behind its source with no other sign. A tag or a local branch of the
    same name is what git reads for ``base``, so there is no note then.
    """
    from . import gitutil

    base = str(base or "")
    if "/" not in base or base.startswith("refs/"):
        return None
    name = base.split("/", 1)[0]
    try:
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        return None
    if name in remotes:
        return None
    for ref, wanted in (("refs/tags/" + base, False),
                        ("refs/heads/" + base, False),
                        ("refs/remotes/" + base, True)):
        try:
            gitutil.run(["rev-parse", "--verify", "-q",
                         ref + "^{commit}"], cwd=str(root))
            found = True
        except gitutil.GitError:
            found = False
        if found != wanted:
            return None
    return ("base %s was not fetched: %s is not a configured remote, "
            "so it may be behind its source; update that ref, or pass "
            "--no-fetch to review it as it is" % (base, name))


def _branch_hidden_by_tag(root, name):
    """The full ref of the branch ``name`` when a tag has that name too,
    else "" (#316). Git takes the tag for the short name while the fetch
    moves the branch. Full refs and full commit ids are left alone; a
    shorter hex name is looked up, because git tries refs first for it."""
    from . import gitutil

    name = str(name or "")
    if not name or name.startswith("refs/") or re.match(
            r"^[0-9a-fA-F]{40}$", name):
        return ""

    def _exists(ref):
        try:
            gitutil.run(["rev-parse", "--verify", "-q", ref + "^{commit}"],
                        cwd=str(root))
            return True
        except gitutil.GitError:
            return False

    if _exists("refs/tags/" + name):
        for full in ("refs/heads/" + name, "refs/remotes/" + name):
            if _exists(full):
                return full
    return ""


def _refuse_tag_named_like_branch(root, name):
    """Exit 2 when ``name`` is a tag and also a branch (#316): the range
    would not be the one the report names. Called before the fetch, and
    after it for a remote branch that the clone did not have yet."""
    full = _branch_hidden_by_tag(root, name)
    if not full:
        return
    print("radarhound: %s is the name of a tag and of a branch, and git "
          "takes the tag; delete or rename the tag in this clone, or pass "
          "refs/tags/%s or %s (neither is fetched first)"
          % (name, name, full), file=sys.stderr)
    raise SystemExit(2)


def _ensure_base_fresh(root, base, no_fetch, head=None,
                       follow_upstream=False):
    """Fetch the base first (B11).

    ``base`` is the ref ``scope.resolve`` would use. Commit ids and
    refs without a remote or upstream need nothing. ``<remote>/<branch>``
    (split at the first ``/``) is fetched; a local branch with an
    upstream fetches the upstream and refuses (exit 2) when behind it.

    With ``follow_upstream`` (the base came from config, not ``--base``),
    a local base that is behind its upstream and has no commits of its
    own is replaced by the upstream, which is returned (#235): a review
    mirror nobody commits to falls behind on every push. Otherwise
    returns None and the base stays as given.
    """
    from . import gitutil

    if no_fetch or base is None:
        return
    base = str(base)
    if re.match(r"^[0-9a-fA-F]{7,40}$", base):
        try:
            gitutil.run(
                ["rev-parse", "--verify", "%s^{commit}" % base],
                cwd=str(root))
            return
        except gitutil.GitError:
            pass
    try:
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        remotes = []
    if "/" in base:
        maybe_remote, maybe_branch = base.split("/", 1)
        if maybe_remote in remotes:
            args = _fetch_args(root, maybe_remote, maybe_branch)
            if args is None:
                _no_branch_exit(base)
            try:
                gitutil.run(args, cwd=str(root))
            except gitutil.GitError as exc:
                first = (exc.stderr or "").strip().splitlines()
                if first and first[0].strip():
                    detail = first[0].strip()
                elif str(exc).strip():
                    detail = str(exc).strip().splitlines()[0]
                else:
                    detail = "fetch failed"
                print(
                    "radarhound: could not fetch %s (%s); %s"
                    % (base, detail, _source_tracking_hint(root, base)
                       or "pass --no-fetch to review against the local copy"),
                    file=sys.stderr,
                )
                raise SystemExit(2)
            _refuse_tag_named_like_branch(root, base)
            _refuse_if_behind_other_remote(
                root, base, maybe_remote, maybe_branch, remotes, head)
            return
    try:
        upstream = gitutil.run(
            ["rev-parse", "--symbolic-full-name", "%s@{upstream}" % base],
            cwd=str(root)).strip()
    except gitutil.GitError:
        return
    # The full name: the short one changes when a tag has it too (#316).
    for prefix in ("refs/heads/", "refs/remotes/"):
        if upstream.startswith(prefix):
            upstream = upstream[len(prefix):]
            break
    if "/" not in upstream:
        return
    _refuse_tag_named_like_branch(root, upstream)
    up_remote, up_branch = upstream.split("/", 1)
    if up_remote in remotes:
        args = _fetch_args(root, up_remote, up_branch)
        if args is None:
            _no_branch_exit(upstream)
        try:
            gitutil.run(args, cwd=str(root))
        except gitutil.GitError as exc:
            first = (exc.stderr or "").strip().splitlines()
            if first and first[0].strip():
                detail = first[0].strip()
            elif str(exc).strip():
                detail = str(exc).strip().splitlines()[0]
            else:
                detail = "fetch failed"
            print(
                "radarhound: could not fetch %s (%s); pass "
                "--no-fetch to review against the local copy"
                % (upstream, detail),
                file=sys.stderr,
            )
            raise SystemExit(2)
    try:
        count_raw = gitutil.run(
            ["rev-list", "--count", "%s..%s" % (base, upstream)],
            cwd=str(root)).strip()
    except gitutil.GitError:
        return
    try:
        behind = int(count_raw)
    except (TypeError, ValueError):
        return
    if behind > 0:
        try:
            ahead = int(gitutil.run(
                ["rev-list", "--count", "%s..%s" % (upstream, base)],
                cwd=str(root)).strip())
        except (gitutil.GitError, TypeError, ValueError):
            ahead = None
        if follow_upstream and ahead == 0 and not _is_ancestor(
                root, head or "HEAD", upstream):
            print(
                "radarhound: local %s is %d commits behind %s and has "
                "no commits of its own; reviewing against %s"
                % (base, behind, upstream, upstream),
                file=sys.stderr,
            )
            if up_remote in remotes:
                _refuse_if_behind_other_remote(
                    root, upstream, up_remote, up_branch, remotes, head)
            return upstream
        # A head the local base already holds is the stale checkout
        # itself: there, moving the base is still the advice (#227).
        if (follow_upstream and ahead == 0
                and _is_ancestor(root, head or "HEAD", upstream)
                and not _is_ancestor(root, head or "HEAD", base)):
            # Moving the base would not help: the head is in the
            # upstream already, so say that (#354).
            print(
                "radarhound: local %s is %d commits behind %s, and %s is "
                "already in %s (merged?), so %s cannot be its base; pass "
                "--base <commit before the work>, or pass --no-fetch to "
                "review against the local copy"
                % (base, behind, upstream, head or "HEAD", upstream,
                   upstream),
                file=sys.stderr,
            )
            raise SystemExit(2)
        print(
            "radarhound: local %s is %d commits behind %s; %s, pass "
            "--base %s, or pass --no-fetch to review against the local "
            "copy" % (base, behind, upstream,
                      _move_base_hint(root, base, upstream, ahead),
                      upstream),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if up_remote in remotes:
        _refuse_if_behind_other_remote(
            root, base, up_remote, up_branch, remotes, head)
    return None


def _is_ancestor(root, ref, other):
    """True when ``ref`` is already contained in ``other``."""
    from . import gitutil

    try:
        gitutil.run(["merge-base", "--is-ancestor", str(ref), str(other)],
                    cwd=str(root))
        return True
    except gitutil.GitError:
        return False


def _move_base_hint(root, base, upstream, ahead):
    """The command that brings local ``base`` up to ``upstream`` (#231).

    ``ahead`` None means the count could not be read: no command that
    could drop commits is offered then."""
    from . import gitutil

    if ahead is None:
        return "update it (fast-forward it, or merge or rebase it onto %s)" % (
            upstream)
    if ahead:
        return ("it has %d commits of its own: merge or rebase it onto %s"
                % (ahead, upstream))
    name = str(base)
    for prefix in ("refs/heads/", "heads/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    try:
        current = gitutil.checked_out_branch(root)
    except gitutil.GitError:
        current = ""
    if current == name:
        return "move it with `git merge --ff-only %s`" % upstream
    return "move it with `git branch -f %s %s`" % (name, upstream)


def _resolve_bare_head(root, head, no_fetch):
    """``--head <name>`` when the clone has no local ``<name>`` but a
    remote has it: use ``<remote>/<name>`` and say so (#231). A clone
    used only for reviews often has just the remote-tracking branches,
    and git's own "unknown revision" error did not say what to pass."""
    from . import gitutil

    if head is None:
        return head
    name = str(head)
    if not name or re.match(r"^[0-9a-fA-F]{7,40}$", name):
        return head
    try:
        gitutil.run(["rev-parse", "--verify", "-q", "%s^{commit}" % name],
                    cwd=str(root))
        return head
    except gitutil.GitError:
        pass
    try:
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        return head
    if not remotes or name.split("/", 1)[0] in remotes:
        return head
    remote = _branch_remote(root, name, remotes)
    if remote is None:
        return head
    candidate = "%s/%s" % (remote, name)
    if no_fetch:
        try:
            gitutil.run(["rev-parse", "--verify", "-q",
                         "refs/remotes/%s^{commit}" % candidate],
                        cwd=str(root))
        except gitutil.GitError:
            return head
    print("radarhound: no local branch %s; reviewing %s"
          % (name, candidate), file=sys.stderr)
    return candidate


def _ensure_head_fresh(root, head):
    """Fetch ``--head`` when it is ``<remote>/<branch>`` (#161).

    Without this the review read the local copy of the remote branch,
    which can predate the push it was asked to review. A local branch
    or a commit id is the user's own and is not fetched. Returns True
    when the head was fetched.
    """
    from . import gitutil

    if head is None or "/" not in str(head):
        return False
    head = str(head)
    try:
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        return False
    remote, branch = head.split("/", 1)
    if remote not in remotes or not branch:
        return False
    args = _fetch_args(root, remote, branch)
    if args is None:
        _no_branch_exit(head)
    try:
        gitutil.run(args, cwd=str(root))
    except gitutil.GitError as exc:
        first = (exc.stderr or "").strip().splitlines()
        if first and first[0].strip():
            detail = first[0].strip()
        elif str(exc).strip():
            detail = str(exc).strip().splitlines()[0]
        else:
            detail = "fetch failed"
        print(
            "radarhound: could not fetch %s (%s); pass "
            "--no-fetch to review the local copy" % (head, detail),
            file=sys.stderr,
        )
        raise SystemExit(2)
    _refuse_tag_named_like_branch(root, head)
    return True


def _refuse_missing_commit(root, head):
    """Exit 2 with a plain message when ``--head`` is a commit id the
    clone does not have (#283) or that fits several commits or tags
    (#316), instead of git's "ambiguous argument" text. Names, refs and
    ``None`` are left to the other checks."""
    from . import gitutil

    if head is None:
        return
    name = str(head)
    if not re.match(r"^[0-9a-fA-F]{7,40}$", name):
        return
    try:
        gitutil.run(["rev-parse", "--verify", "-q", "%s^{commit}" % name],
                    cwd=str(root))
        return
    except gitutil.GitError:
        pass
    try:
        found = gitutil.run(["rev-parse", "--disambiguate=%s" % name],
                            cwd=str(root)).split()
    except gitutil.GitError:
        found = []
    commits = 0
    for sha in found:
        # An annotated tag of a commit counts too: git reads it as one.
        try:
            gitutil.run(["rev-parse", "--verify", "-q", "%s^{commit}" % sha],
                        cwd=str(root))
            commits += 1
        except gitutil.GitError:
            pass
    if commits > 1:
        print("radarhound: commit %s is ambiguous; %d commits or tags in "
              "this clone start with it, so give more of the id"
              % (name, commits), file=sys.stderr)
        raise SystemExit(2)
    print("radarhound: commit %s is not in this clone; run git fetch "
          "here, or push the branch first, then run the review again"
          % name, file=sys.stderr)
    raise SystemExit(2)


def _warn_if_checkout_behind(root):
    """Fetch the checked-out branch's upstream and warn when the checkout
    is behind it (#295); it does not change what is reviewed."""
    from . import gitutil

    try:
        current = gitutil.checked_out_branch(root)
    except gitutil.GitError:
        return None
    if not current:
        return None
    try:
        up_remote = gitutil.run(
            ["config", "--get", "branch.%s.remote" % current],
            cwd=str(root)).strip()
        merge = gitutil.run(
            ["config", "--get", "branch.%s.merge" % current],
            cwd=str(root)).strip()
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        return None
    if up_remote not in remotes or not merge.startswith("refs/heads/"):
        return None
    up_branch = merge[len("refs/heads/"):]
    upstream = "%s/%s" % (up_remote, up_branch)
    args = _fetch_args(root, up_remote, up_branch)
    if args is None:
        return None
    try:
        gitutil.run(args, cwd=str(root), env=_quiet_fetch_env(root),
                    timeout=60)
    except gitutil.GitError:
        return None
    try:
        behind = int(gitutil.run(
            ["rev-list", "--count",
             "HEAD..refs/remotes/%s" % upstream],
            cwd=str(root)).strip() or 0)
    except (gitutil.GitError, ValueError):
        return None
    if behind == 0:
        return None
    note = ("the checkout %s is %d commit%s behind %s; reviewed the "
            "checkout as it is (run git pull, or pass --head refs/remotes/%s)"
            % (current, behind, "" if behind == 1 else "s", upstream,
               upstream))
    print("radarhound: %s" % note, file=sys.stderr)
    return note


def _branch_remote(root, name, remotes):
    """The remote a ``--head`` hint for branch ``name`` should name: the
    branch's configured upstream remote, else a remote that already has a
    copy of it, else ``origin``, else the only remote; None when unsure."""
    from . import gitutil

    try:
        upstream = gitutil.run(["config", "--get",
                                "branch.%s.remote" % name],
                               cwd=str(root)).strip()
    except gitutil.GitError:
        upstream = ""
    if upstream in remotes:
        return upstream
    for remote in remotes:
        try:
            gitutil.run(["rev-parse", "--verify", "-q",
                         "refs/remotes/%s/%s" % (remote, name)],
                        cwd=str(root))
            return remote
        except gitutil.GitError:
            pass
    if "origin" in remotes:
        return "origin"
    return remotes[0] if len(remotes) == 1 else None


def _refuse_branch_not_checked_out(root, branch, head):
    """Exit 2 when ``--branch`` names a branch other than the checked-out
    one and no ``--head`` is given (#227).

    ``--branch`` only sets the state key; the head is still the
    checkout. Read as "review this branch", it reviewed the wrong commits
    (an empty range when the named branch was not fetched) and wrote a
    clean-looking report. A detached checkout keeps the key when the named
    branch is unknown here or its tip is the checkout (CI); otherwise it
    is refused too (#298).
    ``refs/heads/<name>`` and ``<remote>/<name>`` name the branch
    ``<name>``; the key itself is left as given.
    """
    from . import gitutil

    if branch is None or head is not None:
        return
    if not str(branch).strip():
        print("radarhound: --branch is blank; give the state key's name "
              "or leave --branch out", file=sys.stderr)
        raise SystemExit(2)
    try:
        current = gitutil.checked_out_branch(root)
    except gitutil.GitError:
        current = ""
    try:
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        remotes = []
    name = str(branch)
    if name.startswith("refs/heads/"):
        name = name[len("refs/heads/"):]
    elif "/" in name and name.split("/", 1)[0] in remotes:
        name = name.split("/", 1)[1]
    if not current:
        try:
            head_sha = gitutil.run(["rev-parse", "--verify", "-q", "HEAD"],
                                   cwd=str(root)).strip()
        except gitutil.GitError:
            return
        candidates = []
        refs = ["refs/heads/%s" % name]
        refs.extend("refs/remotes/%s/%s" % (remote, name)
                    for remote in remotes)
        for ref in refs:
            try:
                resolved = gitutil.run(
                    ["rev-parse", "--verify", "-q", ref + "^{commit}"],
                    cwd=str(root)).strip()
            except gitutil.GitError:
                continue
            if not resolved:
                continue
            candidates.append(resolved)
        branch_sha = candidates[0] if candidates else None
        if not branch_sha or head_sha in candidates:
            return
        try:
            parents = gitutil.run(
                ["rev-list", "--parents", "-n", "1", head_sha],
                cwd=str(root)).split()[2:]
        except gitutil.GitError:
            parents = []
        if any(sha in candidates for sha in parents):
            return
        if not parents:
            # A shallow clone hides the head's parents (a CI merge
            # ref fetched at depth 1): they cannot be checked here.
            try:
                shallow = gitutil.run(
                    ["rev-parse", "--is-shallow-repository"],
                    cwd=str(root)).strip()
            except gitutil.GitError:
                shallow = ""
            if shallow == "true":
                return
        remote = _branch_remote(root, name, remotes)
        if remote is not None:
            how = "pass --head %s/%s (fetched first)" % (remote, name)
        else:
            how = "pass --head <remote>/%s (fetched first)" % name
        print(
            "radarhound: --branch %s only names the state key; the checkout "
            "is detached at %s, not at %s, so the checkout is what would "
            "be reviewed. To review %s %s, or pass --head HEAD to review "
            "the checkout under that key"
            % (branch, head_sha[:12], name, name, how),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if name == current:
        return
    remote = _branch_remote(root, name, remotes)
    if remote is not None:
        how = "pass --head %s/%s (fetched first)" % (remote, name)
    else:
        how = "pass --head <remote>/%s (fetched first)" % name
    print(
        "radarhound: --branch %s only names the state key; the checkout is "
        "%s, so that is what would be reviewed. To review %s %s, or pass "
        "--head HEAD to review the checkout under that key"
        % (branch, current, name, how),
        file=sys.stderr,
    )
    raise SystemExit(2)


def _refuse_empty_head(root, base, head):
    """Exit 2 when a fetched remote ``--head`` has no commits beyond the
    base (#161): an empty, clean report for a pushed branch reads as
    "reviewed, no problems" when nothing was looked at. A local head
    equal to the base is the user's to review."""
    from . import gitutil

    if head is None or base is None:
        return
    try:
        gitutil.run(["merge-base", "--is-ancestor", str(head), str(base)],
                    cwd=str(root))
    except gitutil.GitError:
        return
    print(
        "radarhound: %s has no commits that are not in %s; nothing to "
        "review (was the branch pushed and fetched?)" % (head, base),
        file=sys.stderr,
    )
    raise SystemExit(2)


def _quiet_fetch_env(root):
    """Environment for a fetch nobody asked for: no terminal, credential
    dialog or ssh passphrase prompt (#182 review). A user's own ssh
    command (``GIT_SSH_COMMAND``, ``GIT_SSH`` or ``core.sshCommand``) is
    kept."""
    from . import gitutil

    env = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    if not os.environ.get("GIT_SSH_COMMAND") and not os.environ.get("GIT_SSH"):
        try:
            own = gitutil.run(["config", "--get", "core.sshCommand"],
                              cwd=str(root)).strip()
        except gitutil.GitError:
            own = ""
        if not own:
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


def _merged_in_range(root, base, ref, head):
    """How many commits of ``ref`` that ``base`` lacks the review range
    would take in: all of them without ``head``, else only those ``head``
    contains (a branch cut from the old base takes in none). Raises
    ``gitutil.GitError`` when git cannot tell."""
    from . import gitutil

    tip = ref
    if head is not None:
        try:
            tip = gitutil.run(["merge-base", str(ref), str(head)],
                              cwd=str(root)).strip()
        except gitutil.GitError:
            return 0
        if not tip:
            return 0
    return int(gitutil.run(
        ["rev-list", "--count", "%s..%s" % (base, tip)],
        cwd=str(root)).strip())


def _refuse_if_behind_other_remote(root, base, remote, branch, remotes,
                                   head=None):
    """Exit 2 when ``base`` is behind ``branch`` on another remote.

    A clone whose ``origin`` is another local checkout can have a stale
    base branch there while the hosting remote is ahead; the range then
    takes in changes already merged there, and the review costs many
    times what the branch needs. Only remotes that already track the
    branch are fetched, with no password prompt and a time limit; one that
    cannot be reached is skipped. A copy that has diverged (a fork with
    commits of its own) is not "ahead" and is left alone, and so is a
    ``head`` that does not contain the newer commits.
    """
    from . import gitutil

    for other in remotes or []:
        if other == remote:
            continue
        ref = "%s/%s" % (other, branch)
        try:
            gitutil.run(["rev-parse", "--verify", "-q",
                         "refs/remotes/%s^{commit}" % ref], cwd=str(root))
        except gitutil.GitError:
            continue
        args = _fetch_args(root, other, branch)
        if args is None:
            continue
        try:
            gitutil.run(args, cwd=str(root), env=_quiet_fetch_env(root),
                        timeout=60)
        except gitutil.GitError:
            continue
        try:
            # The full name: a tag may have the short one (#316).
            full_ref = "refs/remotes/%s" % ref
            gitutil.run(["merge-base", "--is-ancestor", base, full_ref],
                        cwd=str(root))
        except gitutil.GitError:
            continue
        try:
            behind = _merged_in_range(root, base, full_ref, head)
        except (gitutil.GitError, TypeError, ValueError):
            continue
        if behind > 0:
            print(
                "radarhound: %s is %d commits behind %s, so the range "
                "would take in changes already merged there; pass --base "
                "%s, or --no-fetch to review against %s as it is"
                % (base, behind, ref, ref, base),
                file=sys.stderr,
            )
            raise SystemExit(2)
    _refuse_if_behind_checkout_upstream(root, base, remote, branch, head)


def _local_remote_dir(root, remote):
    """The folder of ``remote`` when its URL is a local path, else None."""
    from . import gitutil

    try:
        url = gitutil.run(["remote", "get-url", "--", remote],
                          cwd=str(root)).strip()
    except gitutil.GitError:
        return None
    return _local_dir(root, url)


def _local_dir(base_dir, url):
    """The folder ``url`` names when it is a local path or a ``file://``
    URL (resolved against ``base_dir`` when relative), else None."""
    url = str(url or "").strip()
    if url[:7].lower() == "file://":
        from urllib.parse import unquote, urlsplit

        try:
            parts = urlsplit(url)
        except ValueError:  # such as an unclosed [ in the host
            return None
        if parts.netloc.lower() not in ("", "localhost"):
            return None
        url = unquote(parts.path)
        if re.match(r"^/[A-Za-z]:", url):
            url = url[1:]
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", url):
        return None
    if not url:
        return None
    path = Path(url)
    if not path.is_absolute():
        path = Path(base_dir) / path
    return path.resolve() if path.is_dir() else None


def _source_tracking_hint(root, base):
    """What to pass where ``base`` is a remote-tracking ref of a local
    repository this clone was made from, which a clone does not copy
    (#484), else ""."""
    from . import gitutil

    ref = str(base)
    if not ref.startswith("refs/"):
        ref = "refs/remotes/" + ref
    if not ref.startswith("refs/remotes/"):
        return ""
    try:
        gitutil.run(["check-ref-format", ref], cwd=str(root))
        remotes = gitutil.run(["remote"], cwd=str(root)).split()
    except gitutil.GitError:
        return ""
    try:
        gitutil.run(["rev-parse", "--verify", "-q", ref + "^{commit}"],
                    cwd=str(root))
        return ""  # the clone has it: the fetch failed for another reason
    except gitutil.GitError:
        pass
    for remote in remotes:
        folder = _local_remote_dir(root, remote)
        if folder is None:
            continue
        try:
            sha = gitutil.run(["rev-parse", "--verify", "-q",
                               ref + "^{commit}"], cwd=str(folder)).strip()
        except gitutil.GitError:
            continue
        return ("%s is a remote-tracking ref of %s, which a clone does not "
                "copy; run git fetch %s %s in this clone, then pass --base %s"
                % (ref, folder, remote, ref, sha))
    return ""


def _refuse_if_behind_checkout_upstream(root, base, remote, branch,
                                        head=None):
    """Exit 2 when ``remote`` is another local checkout whose ``branch``
    is behind that checkout's own upstream (#180).

    The review clone knows only the checkout, so the #40 check above has
    no other remote to compare with. The upstream is read from the
    checkout's config and fetched into the review clone (a private ref,
    no prompt, a time limit); the checkout itself is not changed. When
    the upstream cannot be reached the review goes on and says that the
    check did not run. No upstream, a diverged copy, and a ``head`` that
    does not contain the newer commits are left alone.
    """
    from . import gitutil

    checkout = _local_remote_dir(root, remote)
    if checkout is None:
        return
    try:
        up_remote = gitutil.run(
            ["config", "--get", "branch.%s.remote" % branch],
            cwd=str(checkout)).strip()
        up_merge = gitutil.run(
            ["config", "--get", "branch.%s.merge" % branch],
            cwd=str(checkout)).strip()
    except gitutil.GitError:
        return
    if (not up_remote or up_remote == "." or up_remote.startswith("-")
            or not up_merge.startswith("refs/heads/")):
        return
    try:
        up_url = gitutil.run(["remote", "get-url", "--", up_remote],
                             cwd=str(checkout)).strip()
        upstream = "%s/%s" % (up_remote, up_merge[len("refs/heads/"):])
    except gitutil.GitError:
        # branch.<b>.remote may hold a URL instead of a remote name.
        up_url = up_remote
        upstream = "%s (%s)" % (up_merge[len("refs/heads/"):], up_remote)
    up_dir = _local_dir(checkout, up_url)
    if up_dir is not None:
        up_url = str(up_dir)
    args = _fetch_args(root, up_url, up_merge[len("refs/heads/"):])
    if not up_url or args is None:
        return
    ref = "refs/radarhound/upstream/%s/%s" % (remote, branch)
    try:
        gitutil.run(["check-ref-format", ref], cwd=str(root))
    except gitutil.GitError:
        return
    args[-1] = "+%s:%s" % (up_merge, ref)
    try:
        gitutil.run(args, cwd=str(root), env=_quiet_fetch_env(root),
                    timeout=60)
    except gitutil.GitError:
        from .engines import mask_home

        print(
            "radarhound: could not fetch %s, the upstream of %s in the "
            "checkout %s points to (%s), so it is not known whether the "
            "base %s is behind it; if the review takes in work already "
            "merged, update %s there"
            % (upstream, branch, remote, mask_home(str(checkout)), base,
               branch),
            file=sys.stderr,
        )
        return
    try:
        gitutil.run(["merge-base", "--is-ancestor", base, ref],
                    cwd=str(root))
        behind = _merged_in_range(root, base, ref, head)
    except (gitutil.GitError, TypeError, ValueError):
        return
    if behind > 0:
        from .engines import mask_home

        print(
            "radarhound: the base %s is this clone's copy of %s in the "
            "checkout %s points to (%s), and that %s is %d %s behind its "
            "own upstream %s, so the range would take in changes already "
            "merged there; to update %s, %s, or pass --no-fetch to review "
            "against %s as it is"
            % (base, branch, remote, mask_home(str(checkout)), branch,
               behind, "commit" if behind == 1 else "commits", upstream,
               branch,
               _update_hint(checkout, branch, up_remote,
                            up_merge[len("refs/heads/"):]),
               base),
            file=sys.stderr,
        )
        raise SystemExit(2)


def _update_hint(checkout, branch, up_remote, up_branch):
    """How to bring ``branch`` in ``checkout`` up to its upstream (#225).

    A fast-forward pull where the branch is checked out, in the checkout
    or another worktree of it (git will not fetch into a checked-out
    branch); else a fetch into the branch, which git refuses when it is
    not a fast-forward, so nothing is lost. The command carries no path:
    the path shown is masked, and a masked ``~`` does not run.
    """
    from . import gitutil

    try:
        current = gitutil.checked_out_branch(checkout)
    except gitutil.GitError:
        current = ""
    if current == branch:
        return "run `git pull --ff-only` in that checkout"
    try:
        listing = gitutil.run(["worktree", "list", "--porcelain"],
                              cwd=str(checkout))
    except gitutil.GitError:
        listing = ""
    if "branch refs/heads/%s" % branch in listing.splitlines():
        return ("run `git pull --ff-only` in the worktree of that "
                "checkout that has %s checked out" % branch)
    remote = '"%s"' % up_remote if " " in up_remote else up_remote
    return "run `git fetch %s %s:%s` in that checkout" % (
        remote, up_branch, branch)


def _latest_whole(key, candidate, root=None):
    """The note for ``--scope latest`` with nothing earlier to continue
    from (#179): the whole range is reviewed instead, and stderr and the
    report header say why."""
    from . import gitutil

    missing = False
    if candidate and root is not None:
        try:
            gitutil.run(["cat-file", "-e", "%s^{commit}" % candidate],
                        cwd=str(root))
        except gitutil.GitError:
            missing = True
    if missing:
        why = ("the commit the last review of '%s' ended at is not in this "
               "clone (a shallow clone, or pruned? fetch it to continue "
               "from it)" % (key,))
        note = "last reviewed commit not in this clone"
    elif candidate:
        why = ("the commit the last review of '%s' ended at is not in "
               "this branch (was it rebased?)" % (key,))
        note = "last reviewed commit not in the branch"
    else:
        why = "no earlier review under '%s'" % (key,)
        note = "no earlier review"
    print("radarhound: %s, so --scope latest takes the whole range"
          % why, file=sys.stderr)
    return note + ", so the whole range"


def _latest_state_error(key):
    """``--scope latest`` with no key to find the last review under:
    HEAD is detached and no ``--branch`` was given."""
    print(
        "radarhound: --scope latest needs the branch the last review ran "
        "under, and HEAD is detached; pass --branch <name>, or run with "
        "--scope mr",
        file=sys.stderr,
    )
    raise SystemExit(2)


def _own_calls(calls_file, review_id):
    """The entries of ``calls.jsonl`` that belong to this review. A line that
    cannot be read is left out: it must not end a review, nor hide the other
    calls (#415)."""
    try:
        entries = fsutil.read_json_lines(calls_file)[0]
    except (OSError, TypeError, ValueError):
        return []
    return [entry for entry in entries
            if entry.get("review_id") == review_id]


def _stage_engines(calls_file, review_id, stage):
    """Engines with a successful ``stage`` call in this review, in order."""
    names = []
    for entry in _own_calls(calls_file, review_id):
        if entry.get("stage") != stage:
            continue
        try:
            failed = int(entry.get("rc", 0) or 0) != 0
            # An empty answer is a failed call for every pass, also with
            # exit code 0; the chunk is then retried on the next engine.
            if "answer_chars" in entry and not int(
                    entry.get("answer_chars") or 0):
                failed = True
            # An answer that could not be read was not used either.
            if entry.get("parsed") is False:
                failed = True
        except (TypeError, ValueError):
            failed = True
        name = str(entry.get("engine") or "")
        if not failed and name and name not in names:
            names.append(name)
    return names


_SIGN_IN_HINT = re.compile(
    r"(?<![a-z])(?:o?auth(?!or(?![iz]))|login|credential|api key|"
    r"unauthori|forbidden|quota|billing|credit(?!or))")


def _stage_failure_text(calls_file, review_id, stage, engine):
    """How the failed ``stage`` calls of ``engine`` failed, or ""."""
    failed_count = 0
    total_seconds = 0.0
    last_error = ""
    for entry in _own_calls(calls_file, review_id):
        if (entry.get("stage") != stage
                or str(entry.get("engine") or "") != engine):
            continue
        try:
            failed = int(entry.get("rc", 0) or 0) != 0
            if "answer_chars" in entry and not int(
                    entry.get("answer_chars") or 0):
                failed = True
            if entry.get("parsed") is False:
                failed = True
        except (TypeError, ValueError):
            failed = True
        if not failed:
            continue
        failed_count += 1
        try:
            value = float(entry.get("seconds", 0.0) or 0.0)
            if math.isfinite(value):
                total_seconds += value
        except (TypeError, ValueError):
            pass
        raw_error = entry.get("error")
        if raw_error:
            collapsed = " ".join(str(raw_error).split())
            if collapsed:
                last_error = collapsed[:120]
    if not failed_count:
        return ""
    minutes = "%.1f" % (total_seconds / 60.0)
    plural = "" if failed_count == 1 else "s"
    lowered = last_error.lower()
    if _SIGN_IN_HINT.search(lowered):
        retry = "fix that before retrying"
    else:
        retry = "a retry may help"
    if last_error:
        return "%d failed call%s, %s min, last error: %s; %s" % (
            failed_count, plural, minutes, last_error, retry)
    return "%d failed call%s, %s min; %s" % (
        failed_count, plural, minutes, retry)


def _failed_stage_note(prefix, engine, failure, tail):
    """Render an "<prefix> calls failed on <engine>" engine note."""
    if failure:
        return "%s calls failed on %s (%s); %s" % (
            prefix, engine, failure, tail)
    return "%s calls failed on %s; %s" % (prefix, engine, tail)


def _time_by_pass_rows(calls_file, review_id):
    """Group ``calls.jsonl`` entries for ``review_id`` (B11, item 4).

    Keeps entries whose ``review_id`` equals this review's id, groups by
    ``stage`` when set else by ``pass``. Returns rows sorted by engine
    seconds, largest first.
    """
    groups = {}
    order = []
    for entry in _own_calls(calls_file, review_id):
        key = entry.get("stage") or entry.get("pass") or "?"
        try:
            secs = float(entry.get("seconds", 0.0) or 0.0)
        except (TypeError, ValueError):
            secs = 0.0
        if key not in groups:
            groups[key] = {"calls": 0, "seconds": 0.0}
            order.append(key)
        groups[key]["calls"] += 1
        groups[key]["seconds"] += secs
    rows = []
    for key in order:
        secs = groups[key]["seconds"]
        rows.append({
            "pass": key,
            "calls": groups[key]["calls"],
            "seconds": secs,
            "minutes": round(secs / 60.0, 1),
        })
    rows.sort(key=lambda row: row["seconds"], reverse=True)
    return rows


def _token_number(value):
    """Return ``value`` as a token count, or 0 when not numeric."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    return 0


def _token_totals(calls_file, review_id):
    """Sum token usage for ``review_id`` from ``calls.jsonl`` (B36).

    Same filter as :func:`_time_by_pass_rows` (entries whose
    ``review_id`` equals this review's id). A call counts in
    ``calls_with_usage`` when its entry has any of ``in_tokens``,
    ``out_tokens``, ``cache_read_tokens``, ``cache_write_tokens``,
    ``cost_usd``; a missing field counts as 0 and a non-numeric value
    is skipped (counts as 0). Returns None when no call has usage,
    else ``{"in", "out", "cache_read", "cache_write", "cost_usd",
    "calls_with_usage", "calls"}`` where ``calls`` is the number of
    this review's entries in ``calls.jsonl``; ``in`` sums
    ``in_tokens`` only (cache is NOT part of it) and ``cost_usd``
    sums over calls that have it (None when none do).
    """
    fields = ("in_tokens", "out_tokens", "cache_read_tokens",
              "cache_write_tokens", "cost_usd")
    in_n = 0
    out_n = 0
    read_n = 0
    write_n = 0
    cost = 0.0
    cost_seen = False
    with_usage = 0
    calls = 0
    for entry in _own_calls(calls_file, review_id):
        calls += 1
        if not any(field in entry for field in fields):
            continue
        with_usage += 1
        in_n += _token_number(entry.get("in_tokens"))
        out_n += _token_number(entry.get("out_tokens"))
        read_n += _token_number(entry.get("cache_read_tokens"))
        write_n += _token_number(entry.get("cache_write_tokens"))
        raw_cost = entry.get("cost_usd")
        if isinstance(raw_cost, bool):
            pass
        elif isinstance(raw_cost, (int, float)) and math.isfinite(raw_cost):
            cost += float(raw_cost)
            cost_seen = True
    if with_usage == 0:
        return None
    return {
        "in": in_n,
        "out": out_n,
        "cache_read": read_n,
        "cache_write": write_n,
        "cost_usd": cost if cost_seen else None,
        "calls_with_usage": with_usage,
        "calls": calls,
    }


def _effective_budgets(cfg, scope):
    """Return ``(call_budget, minute_budget)`` scaled by file count (B15).

    Falls back to the configured base values when scaling inputs
    are missing.
    """
    from . import budget as budget_mod

    try:
        n_files = len(scope.files)
    except Exception:
        n_files = 0
    try:
        call_budget = budget_mod.effective_max_calls(
            cfg.max_calls_per_review, cfg.calls_per_file,
            n_files, cfg.max_calls_ceiling)
    except Exception:
        call_budget = getattr(cfg, "max_calls_per_review", 40)
    try:
        minute_budget = budget_mod.effective_max_minutes(
            cfg.max_minutes, cfg.minutes_per_file,
            n_files, cfg.max_minutes_ceiling)
    except Exception:
        minute_budget = getattr(cfg, "max_minutes", 30)
    return call_budget, minute_budget


def _budget_payload_kwargs(cfg):
    """Return the budget detail kwargs for ``build_payload`` (B15)."""
    return {
        "call_budget_base": getattr(cfg, "max_calls_per_review", 40),
        "calls_per_file": getattr(cfg, "calls_per_file", 4),
        "max_calls_ceiling": getattr(cfg, "max_calls_ceiling", 1500),
        "minute_budget_base": getattr(cfg, "max_minutes", 30),
        "minutes_per_file": getattr(cfg, "minutes_per_file", 0.5),
        "minutes_per_question": getattr(cfg, "minutes_per_question", 2.0),
        "max_minutes_ceiling": getattr(cfg, "max_minutes_ceiling", 240),
        "merge_policy": getattr(cfg, "merge_policy", "ask"),
    }


def mode_filter(findings, mode):
    """Split ``findings`` into ``(shown, hidden)`` for a report mode.

    ``"hound"`` shows everything (today's behaviour); ``"scout"`` shows
    only material findings: Critical/Major severities, or code findings
    (a missing ``kind`` counts as code) with verdict CONFIRMED and
    stakes in ``findings.HARM_STAKES`` or None (unknown stakes is never
    taken as "no stakes"). A group goes with its head: when the head is
    hidden its members are hidden too; when it is shown so are they.
    """
    from . import findings as findings_mod
    items = list(findings or [])
    if mode != "scout":
        return list(items), []
    def _single_shown(finding):
        try:
            severity = finding.get("severity")
        except Exception:
            severity = None
        if severity in ("Critical", "Major"):
            return True
        try:
            kind = finding.get("kind")
        except Exception:
            kind = None
        if kind is not None and kind != "code":
            return False
        try:
            verdict = finding.get("verdict")
        except Exception:
            verdict = None
        if verdict != "CONFIRMED":
            return False
        try:
            stakes = finding.get("stakes")
        except Exception:
            stakes = None
        if stakes is None:
            return True
        return stakes in findings_mod.HARM_STAKES
    head_shown = {}
    for item in items:
        try:
            group = item.get("group")
        except Exception:
            group = None
        try:
            is_head = bool(item.get("group_head"))
        except Exception:
            is_head = False
        if group is not None and is_head:
            head_shown[group] = _single_shown(item)
    shown = []
    hidden = []
    for item in items:
        try:
            group = item.get("group")
        except Exception:
            group = None
        if group is not None and group in head_shown:
            show = head_shown[group]
        else:
            show = _single_shown(item)
        if show:
            shown.append(item)
        else:
            hidden.append(item)
    return shown, hidden


def _run_resumed_review(root, cfg, scope, state, state_file, head_ref,
                        scope_choice_str, scope_note, pre_existing_flag,
                        dry_run, engines, memory_dir, mr, pr,
                        post_target, mr_branch, mr_number, pr_number,
                        diff_refs, review_context, report_mode, started,
                        branch_arg, rerun_flags):
    """Finish the newest incomplete questions-mode review (``--resume``).

    Runs under the review lock through ``run_review``: selects the
    source review, applies the refusal rules (writing nothing when
    refused), rederives range/base/chunks from the source, runs only
    the unanswered probe work, and merges saved and new results. See
    ``radarhound/resume.py`` for the pure helpers this calls.
    """
    import dataclasses

    from . import budget as budget_mod
    from . import canary as canary_mod
    from . import chunking as chunking_mod
    from . import enginechoice as enginechoice_mod
    from . import findings as findings_mod
    from . import gitutil
    from . import output as output_mod
    from . import github as github_mod
    from . import resume as resume_mod
    from . import snapshot as snapshot_mod
    from .passes import verify as verify_mod

    reviews_dir = root / ".radarhound" / "reviews"
    reviews = resume_mod.load_reviews(reviews_dir)
    source = resume_mod.select_source(
        reviews, scope.head_sha, scope_choice_str)
    if source is None:
        _fail("no incomplete questions-mode review of this head and "
              "scope to resume")
    if pre_existing_flag is not None:
        try:
            source_pre = str(source.get("pre_existing") or "off")
        except Exception:
            source_pre = "off"
        if str(pre_existing_flag) != source_pre:
            _fail("--resume --pre-existing differs from the source "
                  "review (%s)" % source_pre, code=2)
    reason = resume_mod.refusal_reason(source, reviews)
    if reason is not None:
        _fail("cannot resume %s: %s" % (source.get("id"), reason),
              code=2)
    cfg.decided = list(source.get("decided") or [])
    # For the command that starts over: the file of the first part.
    rerun_flags = dict(rerun_flags, decided=source.get("decided_file"))
    # Step 1: rederive range, base_sha and chunks from the source.
    from . import scope as scope_mod
    key = scope_mod.state_key(root, head_ref, scope.head_sha)
    source_range_from = str(source.get("range_from") or "")
    if not source_range_from:
        _fail("cannot resume %s: cannot rebuild the scope of the source "
              "review" % source.get("id"), code=2)
    try:
        # The commit, not the name: a merge request's branch may be
        # missing here, and a tag of that name would win (#316).
        # The base of the source review, not the default one: it decides
        # which lines a merge of it brought in (#201).
        base = str(source.get("base_sha") or "")
        if base.startswith("-"):
            raise ValueError("the stored base reads as an option")
        scope = scope_mod.resolve(
            root, base if github_mod._has_commit(root, base) else None,
            scope.head_sha, False, {key: source_range_from}, key=key)
    except Exception:
        _fail("cannot resume %s: cannot rebuild the scope of the source "
              "review" % source.get("id"), code=2)
    try:
        _scope_field_names = {
            item.name for item in dataclasses.fields(scope)}
    except Exception:
        _scope_field_names = {"base_sha"}
    if "base_sha" in _scope_field_names:
        scope = dataclasses.replace(
            scope,
            base_sha=str(source.get("base_sha") or scope.base_sha or ""))
    if str(scope.range_from) != source_range_from:
        _fail("cannot resume %s: the range of the source review no "
              "longer resolves (now %s, was %s)"
              % (source.get("id"), scope.range_from,
                 source_range_from), code=2)
    diff_text_by_file = {}
    for item in scope.files:
        diff_text_by_file[item.path] = gitutil.run(
              ["diff", "%s..%s" % (scope.start_of(item.path), scope.head_sha),
             "--", item.path],
            cwd=root,
        )
    source_doc_verdicts = (
        source.get("doc_verdicts")
        if isinstance(source.get("doc_verdicts"), dict) else None)
    chunks = chunking_mod.make_chunks(
        scope, diff_text_by_file, cfg, source_doc_verdicts)
    reason = resume_mod.refusal_reason(
        source, reviews,
        current_chunk_files=[[str(name) for name in
                              (list(getattr(chunk, "files", [])) or [])]
                             for chunk in chunks])
    if reason is not None:
        _fail("cannot resume %s: %s" % (source.get("id"), reason),
              code=2)
    enginechoice_mod.use(root, cfg, source.get("engine_choice"), "questions",
                         engines)
    ranks = resume_mod.unanswered_ranks(source.get("questions"))
    if dry_run:
        # Report what would resume and write nothing: no review
        # files, no state, no calls log.
        print("would resume %s (%d unanswered of %d kept questions)" % (
            source.get("id"), len(ranks),
            sum(1 for item in (source.get("questions") or [])
                if isinstance(item, dict) and item.get("kept"))))
        print("range: %s..%s (%d files)" % (
            scope.range_from, scope.head_sha, len(scope.files)))
        print("chunks: %d" % len(chunks))
        return {
            "id": source.get("id"),
            "md": None,
            "json": None,
            "history_dropped": 0,
            "structure_pins": int(source.get("structure_pins") or 0),
            "structure_pins_note": None,
            "decision": None,
            "chunks": chunks,
            "scope": scope,
            "context": review_context,
            "doc_verdicts": None,
            "report_mode": report_mode,
            "mode_hidden": list(source.get("mode_hidden") or []),
            "resumed_from": source.get("id"),
            "unanswered_ranks": list(ranks),
            "status": source.get("status"),
        }

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_id = "%s-%s" % (stamp, scope.head_sha[:7])
    review_id = base_id
    suffix = 2
    while (reviews_dir / (review_id + ".json")).exists():
        review_id = "%s-%d" % (base_id, suffix)
        suffix += 1

    def minutes():
        return (time.monotonic() - started) / 60.0

    calls_file = root / ".radarhound" / "calls.jsonl"
    calls = []
    call_budget, minute_budget = _effective_budgets(cfg, scope)
    _resume_watch = None
    try:
        from . import sleepwatch as sleepwatch_mod
        _resume_watch = sleepwatch_mod.current()
    except Exception:
        _resume_watch = None
    budget = budget_mod.Budget(
        call_budget, minute_budget, started,
        fail_streak_limit=getattr(cfg, "engine_fail_streak", 6),
        slept=(_resume_watch.slept_seconds
               if _resume_watch is not None else None),
        clock=getattr(_resume_watch, "clock", None),
        last_wake=getattr(_resume_watch, "last_wake", None),
        overrun_grace_minutes=getattr(cfg, "overrun_grace_minutes", 5.0))
    try:
        from . import sleepwatch as sleepwatch_mod
        sleepwatch_mod.attach_budget(budget)
    except Exception:
        pass
    state_key = _state_key_for(root, mr_branch, branch_arg, head_ref,
                               scope.head_sha)

    entries = canary_mod.read_canary(root)
    usable_hunt, _tried = _resolve_hunt_engines(cfg, entries)
    if not usable_hunt:
        _pick_hunt_engine(cfg, entries, engines, root)
        usable_hunt = []
    hunt_name = usable_hunt[0]
    verify_name = getattr(cfg, "verify_engine", "claude") or "claude"
    hunt_engine = _build_engine(cfg, hunt_name, engines)
    verify_engine = _build_engine(cfg, verify_name, engines)
    _check_canary(cfg, entries, hunt_name, "hunt", engine=hunt_engine)
    _check_canary(cfg, entries, verify_name, "verify",
                  engine=verify_engine)
    fallback_engines = []
    for fallback_name in usable_hunt[1:]:
        fallback_engines.append(
            (fallback_name, _build_engine(cfg, fallback_name, engines)))
        _check_canary(cfg, entries, fallback_name, "hunt",
                      engine=fallback_engines[-1][1])
    try:
        from . import lessons as lessons_mod

        all_lessons = lessons_mod.load_lessons(root, memory_dir)
    except Exception:
        all_lessons = []

    raw_dir = str(reviews_dir / (review_id + ".raw"))
    saved_findings = [dict(item) for item in
                      (source.get("findings") or [])
                      if isinstance(item, dict)]
    new_probe_findings = []
    probe_records = []
    probe_chunks = []
    metas_by_rank = {}
    kept, refuted, verify_calls = [], [], []
    deduped_count = 0
    folded = {"findings": [], "suppressed": [],
              "still_open": [], "carried": []}
    _branch_review_ids = set()
    _earlier_reviews = {}
    if ranks:
        by_rank = {}
        for item in source.get("questions") or []:
            if not isinstance(item, dict):
                continue
            try:
                rank = int(item.get("rank"))
            except (TypeError, ValueError):
                continue
            if rank in ranks:
                by_rank[rank] = item
        ordered = [by_rank[rank] for rank in sorted(by_rank)]
        rank_map = resume_mod.position_to_rank_map(sorted(by_rank))
        probe_chunks_in = []
        for entry in ordered:
            try:
                source_number = int(entry.get("chunk", 1) or 1)
            except (TypeError, ValueError):
                source_number = 1
            if 1 <= source_number <= len(chunks):
                origin = chunks[source_number - 1]
            else:
                origin = chunks[0]
            probe_chunks_in.append(chunking_mod.Chunk(
                files=list(origin.files),
                diff_lines=origin.diff_lines))
        with snapshot_mod.Snapshot(root, head=scope.head_sha) as snap:
            from . import rules as rules_mod
            rules_cfg, config_changed = rules_mod.settings_at(
                root, cfg, scope.base_sha, scope.head_sha)
            try:
                if bool(getattr(rules_cfg, "project_rules", True)):
                    rules_obj = rules_mod.load_rules(
                        snap, rules_cfg, root=root, base=scope.base_sha,
                        head=scope.head_sha)
                else:
                    rules_obj = rules_mod.Rules(
                        [], [], [],
                        profile=rules_mod.load_profile(
                            root, rules_cfg, base=scope.base_sha))
            except Exception:
                rules_obj = rules_mod.Rules([], [], [])
            if config_changed:
                rules_obj.edited = sorted(
                    set(rules_obj.edited) | {rules_mod.CONFIG_PATH})
            _strip_agent_files(snap, cfg)
            new_probe_findings, probe_records, probe_chunks = \
                resume_mod.run_probe_stage(
                    ordered, probe_chunks_in, diff_text_by_file, scope,
                    hunt_engine, hunt_name, cfg, snap, budget,
                    calls_file, review_id, root=root, raw_dir=raw_dir,
                    fallback_engines=fallback_engines, rules=rules_obj,
                    rank_map=rank_map)
            calls.extend(probe_records)
            for position, chunk in enumerate(probe_chunks or [], 1):
                try:
                    rank = int(rank_map.get(position, position))
                except (TypeError, ValueError):
                    continue
                try:
                    metas_by_rank[rank] = dict(
                        getattr(chunk, "hunt", {}) or {},
                        file=(by_rank.get(rank) or {}).get("file"))
                except Exception:
                    pass
            try:
                findings_mod.flag_question_citations(
                    metas_by_rank.values(), snap)
            except Exception:
                pass
            try:
                findings_mod.relocate_diff_positions(
                    new_probe_findings,
                    {number: list(getattr(chunk, "files", []) or [])
                     for number, chunk in enumerate(chunks, 1)},
                    diff_text_by_file, snap)
            except Exception:
                pass
            exclusion = resume_mod.computed_exclusion_set(
                saved_findings, source.get("refuted"),
                source.get("suppressed"), source.get("tracked"),
                source.get("still_open"), source.get("mode_hidden"),
                snapshot_dir=snap)
            kept_new, _dropped = resume_mod.filter_new_findings(
                new_probe_findings, exclusion, snapshot_dir=snap)
            _earlier_reviews = _branch_reviews(
                reviews_dir, state_key, root, scope)
            _branch_review_ids = set(_earlier_reviews)
            _known_ids = _known_reviews(
                reviews_dir, _earlier_reviews, root, scope)
            try:
                findings_mod.attach_ruled_out(kept_new, _earlier_reviews)
                findings_mod.attach_earlier(
                    root / ".radarhound" / "findings.jsonl",
                    kept_new, snap, _known_ids)
            except Exception:
                pass
            try:
                _decision_depth = int(
                    (source.get("decision") or {}).get("depth") or 2)
            except (TypeError, ValueError):
                _decision_depth = 2
            deduped_new, deduped_count = findings_mod.dedupe(kept_new)
            kept, refuted, verify_calls = verify_mod.run_verify(
                deduped_new, _decision_depth, verify_engine,
                verify_name, cfg, snap, budget, calls_file, review_id,
                context=review_context, raw_dir=raw_dir,
                base_sha=scope.base_sha)
            calls.extend(verify_calls)
            findings_mod.correct_origins(
                kept, scope, diff_text_by_file,
                base_lines=findings_mod.base_line_counter(
                    root, getattr(scope, "base_sha", None)))
            kept, gone, merged = findings_mod.settle_deleted_files(
                kept, scope, root)
            refuted.extend(gone)
            deduped_count += merged
            try:
                findings_mod.flag_bad_citations(kept, snap,
                                                diff_text_by_file)
            except Exception:
                pass
            findings_mod.annotate_calls(kept)
            kept, _history_dropped = _drop_history_findings(kept, cfg)
            findings_mod.mark_changed_lines(kept, scope, diff_text_by_file)
            _carry_from = set(_branch_review_ids or set())
            _carry_from.discard(str(source.get("id") or ""))
            folded = findings_mod.apply_review(
                root / ".radarhound" / "findings.jsonl",
                review_id, kept,
                [item.path for item in scope.files], snap,
                carry_from=_carry_from or None,
                earlier_reviews=_known_ids)
    saved_ids = resume_mod.saved_fingerprints(
        saved_findings, source.get("refuted"), source.get("suppressed"),
        source.get("tracked"), source.get("still_open"),
        source.get("mode_hidden"))
    stripped_saved = resume_mod.strip_group_keys(saved_findings)
    new_shown = [dict(item) for item in folded.get("findings", [])
                 if isinstance(item, dict)]
    carried = resume_mod.filter_saved_duplicates(
        [item for item in folded.get("carried", [])
         if isinstance(item, dict)], saved_ids)
    still_open_new = resume_mod.filter_saved_duplicates(
        [item for item in folded.get("still_open", [])
         if isinstance(item, dict)], saved_ids)
    from .passes import group as group_mod
    from .passes import variants as variants_mod
    variants, variant_calls = None, []
    try:
        with snapshot_mod.Snapshot(root, head=scope.head_sha) as _snap2:
            snapshot_mod.strip_agent_files(_snap2, cfg)
            _grouped, grouping, group_calls = \
                group_mod.group_findings(
                    new_shown, verify_engine, verify_name, cfg,
                    _snap2, budget, calls_file, review_id,
                    raw_dir=raw_dir)
            # The saved findings lose their group numbers: the new ones
            # are numbered from one again.
            variants, variant_calls = variants_mod.find_variants(
                stripped_saved + new_shown, _earlier_reviews,
                root / ".radarhound" / "findings.jsonl", verify_engine,
                verify_name, cfg, _snap2, budget, calls_file, review_id,
                raw_dir=raw_dir, head_sha=scope.head_sha)
    except Exception as exc:
        from .engines import raised_reason

        print("radarhound: finding groups skipped (%s)" % exc,
              file=sys.stderr)
        _grouped, grouping, group_calls = list(new_shown), {
            "ran": False, "findings": 0, "groups": 0,
            "reason": raised_reason(exc)}, []
    calls.extend((group_calls or []) + variant_calls)
    try:
        findings_mod.record_groups(
            root / ".radarhound" / "findings.jsonl", new_shown,
            review_id)
    except Exception as exc:
        print("radarhound: could not store the finding groups (%s); "
              "give each finding its own verdict" % exc,
              file=sys.stderr)
        for _item in new_shown:
            if isinstance(_item, dict):
                _item["verdict_alone"] = True
    merged_questions = []
    for item in source.get("questions") or []:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        try:
            rank = int(entry.get("rank"))
        except (TypeError, ValueError):
            merged_questions.append(entry)
            continue
        meta = metas_by_rank.get(rank)
        if isinstance(meta, dict) and meta:
            entry["probe_status"] = meta.get("status")
            why = meta.get("no_defect_why")
            entry["no_defect_why"] = str(why) if why else None
            entry["bad_cites"] = meta.get("bad_cites")
        if rank in metas_by_rank:
            entry["probe_findings"] = sum(
                1 for finding in new_probe_findings
                if isinstance(finding, dict)
                and finding.get("question") == rank)
        merged_questions.append(entry)
    probe_failures, probe_skipped = resume_mod.recompute_probe_outcome(
        merged_questions, metas_by_rank)
    try:
        from . import doctype as _doctype_mod

        _classifier_status = _doctype_mod.LAST_STATUS
    except Exception:
        _classifier_status = None
    resumed_partial = {
        "calls": {"count": len(calls),
                  "seconds": sum(call.get("seconds", 0.0)
                                 for call in calls)},
        "minutes": minutes(),
        "deduped": int(deduped_count or 0),
        "history_dropped": 0,
        "pre_existing_repeats": 0,
        "slept_seconds": 0,
        "time_by_pass": _time_by_pass_rows(calls_file, review_id),
        "tokens": _token_totals(calls_file, review_id),
        "grouping": grouping,
        "call_budget": call_budget,
        "minute_budget": budget.max_minutes,
        "failure_kinds": dict(budget.failure_kinds),
        "budget_hit": budget.hit or budget.check(),
        "budget_overrun_minutes": round(budget.overrun_minutes(), 1),
        "findings": list(new_shown),
        "refuted": list(refuted or []),
        "suppressed": list(folded.get("suppressed") or []),
        "still_open": list(still_open_new or []),
        "carried": list(carried or []),
        "tracked": [],
        "mode_hidden": [],
        "hunt_failures": [],
        "verify_failures": [
            {"batch": int((record or {}).get("batch", 0) or 0),
             "rc": int((record or {}).get("rc", 0) or 0),
             "failed": True}
            for record in (verify_calls or [])
            if isinstance(record, dict) and record.get("failed")],
        "rules_errors": [],
        "questions": merged_questions,
        "probe_failures": probe_failures,
        "probe_skipped": probe_skipped,
        "engine_notes": [],
        "engines": {"hunt": hunt_name, "verify": verify_name,
                    "probe": hunt_name},
    }
    try:
        from . import __version__ as _running_version
    except Exception:
        _running_version = ""
    merged = resume_mod.merge_payload(
        source, resumed_partial, review_id, _running_version,
        all_lessons=all_lessons, resumed_ran_probe=True)
    try:
        _status, _hunt_failures, _verify_failures, _hunt_skipped, \
            _probe_failures_s, _probe_skipped_s = _review_status(
                chunks, merged.get("verify_failures"), probe_chunks
                if probe_chunks else [])
    except Exception:
        _status = merged.get("status")
    merged["status"] = _status
    merged["probe_failures"] = list(probe_failures)
    merged["probe_skipped"] = list(probe_skipped)
    shown_findings, hidden_findings = mode_filter(
        list(new_shown) + list(stripped_saved), report_mode)
    # Like the normal path, the report shows the mode-filtered
    # findings; saved entries keep last_review = the source id
    # because only new findings went through apply_review above.
    merged["findings"] = list(shown_findings)
    if variants:
        merged["variants"] = variants
    # The first run numbered its groups from 1, as this one does.
    merged["mode_hidden"] = list(resume_mod._union_by_fp(
        resume_mod.strip_group_keys(source.get("mode_hidden")),
        hidden_findings))
    try:
        merged["lesson_texts"] = output_mod.cited_lessons(
            merged, all_lessons)
        merged["lesson_facts"] = output_mod.fact_dates(
            merged["lesson_texts"], all_lessons)
    except Exception:
        pass
    try:
        _unread = output_mod.source_unread_run_note(
            merged.get("findings"))
    except Exception:
        _unread = None
    _engine_notes = [note for note in
                     (merged.get("engine_notes") or [])
                     if "could not read source" not in str(note)]
    if _unread and _unread not in _engine_notes:
        _engine_notes.append(_unread)
    _add_classifier_note(_engine_notes)
    if _engine_notes:
        merged["engine_notes"] = list(_engine_notes)
    merged["command"] = _finish_command(merged, rerun_flags)
    merged["decided"] = list(cfg.decided)
    json_path, md_path = output_mod.write_review(
        reviews_dir, review_id, merged, chunks, scope)
    if resume_mod.should_advance_state(merged):
        _remember_head(state, state_file, state_key, scope)
    posted_url, post_error = None, None
    if post_target is not None and merged.get("status") == "reviewed":
        posted_url, post_error = _post_review(
            post_target, merged, scope.head_sha,
            quiet=bool(getattr(cfg, "post_quiet_reviews", True)))
        if post_error is not None and _is_partial_payload(merged):
            _mark_post_pending(root, post_target, json_path)
    elif post_target is not None:
        print("radarhound: the resumed review is still incomplete; nothing "
              "was posted on %s" % post_target.label, file=sys.stderr)
    _repeat_engine_notes(_engine_notes)
    print(str(md_path))
    return {
        "id": review_id,
        "md": str(md_path),
        "json": str(json_path),
        "resumed_from": source.get("id"),
        "unanswered_ranks": list(ranks),
        "decision": None,
        "chunks": chunks,
        "scope": scope,
        "findings": list(shown_findings),
        "mode_hidden": list(merged.get("mode_hidden") or []),
        "report_mode": report_mode,
        "history_dropped": 0,
        "structure_pins": int(source.get("structure_pins") or 0),
        "structure_pins_note": None,
        "refuted": list(refuted or []),
        "suppressed": list(folded.get("suppressed") or []),
        "still_open": list(still_open_new or []),
        "tracked": [],
        "scope_choice": scope_choice_str,
        "calls": calls,
        "budget_hit": merged.get("budget_hit"),
        "failure_kinds": merged["failure_kinds"],
        "mr": None,
        "pr": pr_number,
        "posted_url": posted_url,
        "post_error": post_error,
        "diff_refs": diff_refs,
        "failed_calls": sum(
            1 for record in (calls or [])
            if isinstance(record, dict) and record.get("failed")),
        "context": review_context,
        "doc_verdicts": None,
        "status": merged.get("status"),
        "command": merged["command"],
        "hunt_failures": list(merged.get("hunt_failures") or []),
        "verify_failures": list(merged.get("verify_failures") or []),
        "hunt_skipped": list(merged.get("hunt_skipped") or []),
        "deduped": int(merged.get("deduped") or 0),
        "hunt_mode": "questions",
        "questions": list(merged_questions),
        "probe_failures": list(probe_failures),
        "probe_skipped": list(probe_skipped),
    }


def _commit_parent(root, head_ref):
    """``--scope commit`` (#286): the first parent of the head commit,
    found after the head is resolved and fetched. Exits 2 when the
    head has no parent or does not resolve.
    """
    from . import gitutil

    try:
        head_sha = gitutil.run(
            ["rev-parse", "--verify", "-q", "%s^{commit}" % head_ref],
            cwd=root).strip()
    except gitutil.GitError:
        print("radarhound: --scope commit needs a head commit; %s does "
              "not resolve in this clone" % head_ref, file=sys.stderr)
        raise SystemExit(2)
    try:
        parent = gitutil.run(
            ["rev-parse", "--verify", "-q", "%s^1^{commit}" % head_sha],
            cwd=root).strip()
    except gitutil.GitError:
        # The commit itself names its parents, also when a shallow
        # clone does not hold them; a root commit names none.
        try:
            header = gitutil.run(["cat-file", "commit", head_sha],
                                 cwd=root).split("\n\n", 1)[0]
        except gitutil.GitError:
            header = ""
        if "\nparent " in header:
            try:
                shallow = gitutil.run(
                    ["rev-parse", "--is-shallow-repository"],
                    cwd=root).strip()
            except gitutil.GitError:
                shallow = ""
            # An old git echoes the option back: then nobody knows.
            print("radarhound: --scope commit needs the parent of %s, "
                  "which this %s" % (head_ref, {
                      "true": "shallow clone does not hold; run "
                              "git fetch --deepen=1 first",
                      "false": "clone does not hold although it is not "
                               "shallow; run git fsck to see what is missing",
                  }.get(shallow, "clone does not hold; run "
                                 "git fetch --deepen=1 if it is shallow, "
                                 "else git fsck to see what is missing")),
                  file=sys.stderr)
            raise SystemExit(2)
        print("radarhound: --scope commit needs a head commit with a "
              "parent; %s has none" % head_ref, file=sys.stderr)
        raise SystemExit(2)
    print("radarhound: --scope commit reviews %s against its parent %s"
          % (head_sha[:7], parent[:7]), file=sys.stderr)
    return parent


def _remember_head(state, state_file, state_key, scope):
    if not scope.files:
        return
    state[state_key] = scope.head_sha
    _write_state(state_file, state)


def _strip_agent_files(snap, cfg):
    """Keep the engines from loading the agent config of the reviewed
    commit (#92). Returns ``{name: files moved}``; ends the review with
    exit 2, before any engine runs in the snapshot, when that fails."""
    from . import snapshot as snapshot_mod

    try:
        return snapshot_mod.strip_agent_files(snap, cfg)
    except (OSError, ValueError) as exc:
        print("radarhound: the agent config files of the reviewed commit "
              "could not be moved out of the engines' way (%s); no engine "
              "was started on it" % exc, file=sys.stderr)
        raise SystemExit(2)


def _run_review_impl(repo=None, base=None, head=None, full=False,
                     dry_run=False, engines=None, memory_dir=None,
                     mr=None, post=False, client=None, title=None,
                     description_file=None, context=None, hunt_mode=None,
                     no_fetch=False, branch=None, scope_choice=None,
                     pre_existing=None, report_mode=None, again=False,
                     pr=None, sleep_watch=None, force=False,
                     resume=False, engine_choice=None, decided=None,
                     fail_on=None):
    """Run the review flow. Returns an info dict.

    ``engines`` optionally injects ``{name: engine}`` instances (tests);
    names not injected are built from config. ``memory_dir`` is the
    global ``--memory-dir`` (lessons/feedback/learned memory). ``mr``
    is a GitLab MR number (``--mr``), ``pr`` a GitHub pull request
    number (``--pr``); with ``post`` the review is posted there as one
    comment.
    ``client`` injects a GlabClient or GhClient (tests).
    ``title``/``description_file`` supply local MR context (B4);
    ``context`` directly supplies ``{"title", "description"}``.
    ``engine_choice`` is ``{pass: engine}`` for this review (``--engine``).
    ``decided`` is the file of statements for the verify step (#25).
    ``fail_on`` changes nothing here: only the command that an incomplete
    review prints names it, and the command line acts on it.
    """
    from . import budget as budget_mod
    from . import canary as canary_mod
    from . import chunking as chunking_mod
    from . import config as config_mod
    from . import decided as decided_mod
    from . import enginechoice as enginechoice_mod
    from . import findings as findings_mod
    from . import gitutil
    from . import output as output_mod
    from . import project as project_mod
    from . import router as router_mod
    from . import scope as scope_mod
    from . import snapshot as snapshot_mod
    from .passes import hunt as hunt_mod
    from .passes import verify as verify_mod

    started = time.monotonic()
    rerun_flags = dict(
        memory_dir=memory_dir, pr=pr, mr=mr, base=base, head=head,
        branch=branch, full=full, again=again, resume=resume,
        scope=scope_choice if scope_choice != "auto" else None,
        hunt_mode=hunt_mode, mode=report_mode, pre_existing=pre_existing,
        title=title, description_file=description_file, decided=decided,
        engine=engine_choice, post=post, no_fetch=no_fetch, force=force,
        fail_on=fail_on)
    start = Path(repo) if repo is not None else Path.cwd()
    root = project_mod.find_root(start)
    cfg = config_mod.load(root)
    cfg.decided = decided_mod.load(root, decided)
    if hunt_mode is not None:
        cfg.hunt_mode = hunt_mode
    try:
        _effective_hunt_mode = str(getattr(cfg, "hunt_mode", "sweep") or "sweep")
    except Exception:
        _effective_hunt_mode = "sweep"
    if _effective_hunt_mode not in ("sweep", "questions"):
        print(
            "radarhound: warning: unknown hunt_mode %r, using 'sweep'"
            % (_effective_hunt_mode,),
            file=sys.stderr,
        )
        _effective_hunt_mode = "sweep"
        cfg.hunt_mode = "sweep"
    if report_mode is not None:
        _effective_report_mode = report_mode
    else:
        try:
            _effective_report_mode = str(
                getattr(cfg, "report_mode", "hound") or "hound")
        except Exception:
            _effective_report_mode = "hound"
    if _effective_report_mode not in ("hound", "scout"):
        print(
            "radarhound: config key 'report_mode' must be one of 'hound', "
            "'scout', got %r" % (_effective_report_mode,),
            file=sys.stderr,
        )
        raise SystemExit(2)
    _adopt_canary(root, cfg)
    if post and mr is None and pr is None:
        print(
            "radarhound: --post needs --pr (GitHub) or --mr (GitLab)",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if mr is not None and pr is not None:
        print(
            "radarhound: --mr and --pr cannot be used together",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if (mr is not None or pr is not None) and (
            base is not None or head is not None):
        print(
            "radarhound: --%s conflicts with --base/--head"
            % ("mr" if mr is not None else "pr"),
            file=sys.stderr,
        )
        raise SystemExit(2)

    if full and (scope_choice or "auto") == "latest":
        print(
            "radarhound: --full contradicts --scope latest",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if resume:
        from . import resume as _resume_mod

        _resume_mod.validate_resume_args(
            {"resume": True, "full": full, "base": base, "head": head,
             "branch": branch,
             "scope": scope_choice if scope_choice != "auto" else None,
             "scope_choice": None, "hunt_mode": hunt_mode,
             "again": again, "pre_existing": None,
             "engine_choice": engine_choice, "decided": decided},
        )
        if again:
            print("radarhound: --resume cannot be used with --again",
                  file=sys.stderr)
            raise SystemExit(2)
    enginechoice_mod.use(root, cfg, engine_choice, _effective_hunt_mode,
                         engines)
    _scope_choice_str = scope_choice or "auto"
    _scope_note = None
    _ref_notes = []  # #231/#235: refs swapped for their remote copies

    state_file = root / ".radarhound" / "state.json"
    state = _read_state(state_file)

    mr_number = None
    mr_branch = None
    diff_refs = None
    pr_number = None
    # Where --post writes; stays None without --post and on --dry-run.
    post_target = None
    _pending_left = 0
    if pr is not None:
        from . import github as github_mod

        try:
            pr_number = int(str(pr).lstrip("#"))
        except (TypeError, ValueError):
            print(
                "radarhound: bad pull request number: %r" % (pr,),
                file=sys.stderr,
            )
            raise SystemExit(2)
        if client is None:
            client = github_mod.GhClient()
        pr_repo = github_mod.repo_or_exit(root, cfg)
        try:
            (base_sha, head_sha, mr_branch, _pr_title,
             _pr_body) = github_mod.resolve_pr(
                 root, client, pr_repo, pr_number,
                 fetch=not (no_fetch or dry_run))
        except github_mod.GhError as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            raise SystemExit(2)
        mr_data = {"title": _pr_title, "description": _pr_body}
        if post and not dry_run:
            post_target = github_mod.PostTarget(client, pr_repo, pr_number)
    if mr is not None or pr is not None:
        if mr is not None:
            (mr_number, mr_data, diff_refs, base_sha, head_sha,
             mr_branch, client) = _fetch_gitlab_mr(cfg, mr, client)
            from . import gitlab as _gitlab_fetch_mod

            # After a push the new head is often not here yet; fetch it,
            # as --pr does, instead of stopping.
            _gitlab_fetch_mod.ensure_mr_commits(
                root, getattr(cfg, "gitlab_project", "") or "", mr_number,
                base_sha, head_sha, fetch=not (no_fetch or dry_run),
                target_branch=(mr_data or {}).get("target_branch") or "")
            if post and not dry_run:
                post_target = _gitlab_fetch_mod.PostTarget(
                    client, _gitlab_fetch_mod._project_or_exit(cfg),
                    mr_number, (mr_data or {}).get("web_url") or "")
        if post_target is not None:
            _pending_left = _retry_pending_posts(
                root, post_target,
                quiet=bool(getattr(cfg, "post_quiet_reviews", True)))
        _check_head_present(root, head_sha)
        if _scope_choice_str == "mr":
            _mr_full = True
        elif _scope_choice_str == "latest":
            if not mr_branch:
                print("radarhound: --scope latest needs the merge "
                      "request's source branch, and the host gave none; "
                      "run with --scope mr", file=sys.stderr)
                raise SystemExit(2)
            _candidate = state.get(mr_branch)
            _ok = False
            if isinstance(_candidate, str) and _candidate:
                try:
                    gitutil.run(
                        ["merge-base", "--is-ancestor",
                         _candidate, head_sha],
                        cwd=str(root),
                    )
                    _ok = True
                except gitutil.GitError:
                    _ok = False
            _mr_full = False
            if not _ok:
                _scope_note = _latest_whole(mr_branch, _candidate, root)
                _mr_full = True
        else:
            # The posted comment replaces the earlier one, so a posted
            # review covers the whole pull or merge request unless --scope
            # latest is asked.
            _mr_full = full or post
        scope = _resolve_mr_scope(
            root, base_sha, head_sha, mr_branch, _mr_full, state)
        # A PR's key is not a ref (github:owner/name#N); use the sha.
        head_ref = head_sha if pr is not None else (mr_branch or head_sha)
    else:
        _base_for_fetch = (
            base if base is not None
            else config_mod.load(root).target_branch)
        # Before the checks below hand the names to git.
        scope_mod.refuse_option("--head", head)
        if _scope_choice_str != "commit":
            scope_mod.refuse_option(
                "target_branch" if base is None else "--base",
                _base_for_fetch)
        _asked_head = head
        head = _resolve_bare_head(root, head, no_fetch)
        if head != _asked_head:
            _ref_notes.append("--head %s reviewed as %s (no local branch)"
                              % (_asked_head, head))
        _refuse_branch_not_checked_out(root, branch, head)
        _refuse_missing_commit(root, head)
        _refuse_tag_named_like_branch(root, head)
        if _scope_choice_str != "commit":
            _refuse_tag_named_like_branch(root, _base_for_fetch)
        if not no_fetch:
            # The head first: the stale-base checks ask whether the
            # range would take in newer base commits (#182 review).
            _head_fetched = _ensure_head_fresh(root, head)
            if head is None:
                _behind_note = _warn_if_checkout_behind(root)
                if _behind_note:
                    _ref_notes.append(_behind_note)
            _upstream_base = None
            if _scope_choice_str != "commit":
                _upstream_base = _ensure_base_fresh(
                    root, _base_for_fetch, False,
                    head=head if head is not None else "HEAD",
                    follow_upstream=base is None)
            if _upstream_base is not None:
                _ref_notes.append(
                    "base %s is behind %s with no commits of its own; "
                    "reviewed against %s" % (
                        _base_for_fetch, _upstream_base, _upstream_base))
                base = _base_for_fetch = _upstream_base
            _unfetched = None
            if _scope_choice_str != "commit":
                _unfetched = _unfetched_base_note(root, _base_for_fetch)
            if _unfetched is not None:
                print("radarhound: %s" % _unfetched, file=sys.stderr)
                _ref_notes.append(_unfetched)
            if _head_fetched and _scope_choice_str != "commit":
                _refuse_empty_head(root, _base_for_fetch, head)
        head_ref = head if head is not None else "HEAD"
        if branch is not None:
            _key = branch
            try:
                _head_tmp = gitutil.run(
                    ["rev-parse", head_ref], cwd=root).strip()
            except gitutil.GitError:
                _head_tmp = ""
        else:
            try:
                _head_tmp = gitutil.run(
                    ["rev-parse", head_ref], cwd=root).strip()
            except gitutil.GitError:
                _head_tmp = ""
            if _head_tmp:
                _key = scope_mod.state_key(root, head_ref, _head_tmp)
            else:
                _key = None
        if _scope_choice_str == "latest":
            _candidate = state.get(_key) if _key is not None else None
            _ok = False
            if (isinstance(_candidate, str) and _candidate
                    and _head_tmp):
                try:
                    gitutil.run(
                        ["merge-base", "--is-ancestor",
                         _candidate, _head_tmp],
                        cwd=root)
                    _ok = True
                except gitutil.GitError:
                    _ok = False
            _local_full = False
            if not _ok and (_key is None
                            or (branch is None and _key == _head_tmp)):
                _latest_state_error(_key)
            if not _ok:
                _scope_note = _latest_whole(_key, _candidate, root)
                _local_full = True
        elif _scope_choice_str == "mr":
            _local_full = True
        elif _scope_choice_str == "commit":
            base = _commit_parent(root, head_ref)
            _local_full = True
        else:
            _local_full = full
        scope = scope_mod.resolve(
            root, base, head_ref, _local_full, state, key=_key)
        if scope_choice is None and not full and not scope.incremental:
            _check_wide_range(root, scope, _key)

    _baseline_note = getattr(scope, "baseline_note", "") or ""
    if _baseline_note:
        print("radarhound: %s" % _baseline_note, file=sys.stderr)
        _scope_note = "; ".join(
            part for part in (_scope_note, _baseline_note) if part)
    _base_only = list(getattr(scope, "base_only", None) or [])
    if _base_only:
        # #187: the base was merged into the branch since the last
        # review; the files only that merge changed are not the branch's.
        _base_note = ("%d file%s changed only by merging the base into the "
                      "branch left out: %s" % (
                          len(_base_only),
                          "" if len(_base_only) == 1 else "s",
                          ", ".join(_base_only[:5])
                          + (", ..." if len(_base_only) > 5 else "")))
        print("radarhound: %s" % _base_note, file=sys.stderr)
        _scope_note = "; ".join(
            part for part in (_scope_note, _base_note) if part)
    if _ref_notes:
        _scope_note = "; ".join(
            part for part in (_ref_notes + [_scope_note]) if part)

    # A pull request comment run (--post) keeps the quiet skip below: a
    # CI rerun on the same head posts nothing and stays green.
    # --dry-run previews and --again asks for a run either way; both keep
    # their path. Commits that only merged the base are nothing new too.
    _nothing_new = getattr(scope, "incremental", False) and (
        (scope.range_from and scope.range_from == scope.head_sha)
        or (not scope.files and getattr(scope, "base_only", None)))
    if _nothing_new and not post and not dry_run and not again and not resume:
        # #203: nothing was committed since the last review of this
        # branch. Saying "skipped: 0 code lines" and exiting 0 read as a
        # clean pass; this is no review at all.
        _lag_hint = ""
        if pr is not None:
            _lag_hint = ("; %s is the head GitHub reported for the pull "
                         "request: if you pushed just now, GitHub may not "
                         "show the push yet, so run again in a minute"
                         % scope.head_sha[:7])
        _fail("no new commits since the last review of %s (head %s)%s: "
              "nothing to review; commit first, or pass --full to review "
              "the whole range again%s"
              % (_state_key_for(root, mr_branch, branch, head_ref,
                                scope.head_sha), scope.head_sha[:7],
                 " other than merging the base"
                 if scope.range_from != scope.head_sha else "",
                 _lag_hint),
              code=EXIT_NOTHING_NEW)

    if not again and not dry_run and not resume:
        _dup_reviews_dir = root / ".radarhound" / "reviews"
        _dup_state_key = _state_key_for(
            root, mr_branch, branch, head_ref, scope.head_sha)
        _dup_rng = "%s..%s" % (scope.range_from, scope.head_sha)
        _dup_match = None
        _dup_match_path = None
        try:
            _dup_paths = sorted(
                _dup_reviews_dir.glob("*.json"),
                key=lambda item: item.name, reverse=True)
        except OSError:
            _dup_paths = []
        for _dup_path in _dup_paths:
            try:
                _dup_data = json.loads(
                    _dup_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(_dup_data, dict):
                continue
            if (_dup_data.get("range") == _dup_rng
                    and _dup_data.get("status") == "reviewed"
                    and str(_dup_data.get("scope_choice") or "auto")
                    == _scope_choice_str):
                _dup_match = _dup_data
                _dup_match_path = _dup_path
                break
        if _dup_match is not None:
            _dup_posted, _dup_post_error = None, None
            if post_target is not None and _is_partial_payload(_dup_match):
                # A latest-push review always posts a NEW comment, so
                # posting a saved one again would add a copy of it.
                print("radarhound: this review of the latest push was "
                      "saved before; it is not posted again",
                      file=sys.stderr)
            elif post_target is not None:
                _dup_posted, _dup_post_error = _post_review(
                    post_target, _dup_match, scope.head_sha,
                    quiet=bool(getattr(cfg, "post_quiet_reviews", True)))
            try:
                if (_scope_choice_str != "commit"
                        and state.get(_dup_state_key) != scope.head_sha):
                    state[_dup_state_key] = scope.head_sha
                    _write_state(state_file, state)
            except (OSError, ValueError):
                pass
            print(
                "radarhound: range %s already reviewed in %s%s; no new "
                "review was run; its report is below; pass --again to "
                "review it again"
                % (_dup_rng, _dup_match.get("id"),
                   _earlier_run_note(_dup_match)))
            _dup_md = str(_dup_match_path.with_suffix(".md"))
            print(_dup_md)
            return {
                "id": _dup_match.get("id"),
                "md": _dup_md,
                "json": str(_dup_match_path),
                "history_dropped": 0,
                "already_reviewed": True,
                "status": "reviewed",
                "failed_calls": 0,
                "pr": pr_number,
                "posted_url": _dup_posted,
                "post_error": _dup_post_error,
            }

    # #220: a scope of thousands of files (an auto scope that reached back
    # to an old merge base) is refused before the first engine call, not
    # priced after the run. It comes after the saved-review lookup above,
    # which costs nothing and must still answer for a large range.
    # A file with no changed lines (a binary or empty file, a pure rename, a
    # mode change) gives the engines nothing to read, so it does not count
    # (#364).
    _scope_limit = int(getattr(cfg, "max_scope_files", 0) or 0)
    _sized = [item for item in scope.files if item.added or item.deleted]
    if (_scope_limit > 0 and len(_sized) > _scope_limit
            and not force and not dry_run):
        _removed = sum(1 for item in _sized if item.status == "D")
        _unread = len(scope.files) - len(_sized)
        _parts = []
        if _removed:
            _parts.append("%d of them deleted" % _removed)
        if _unread:
            _parts.append("%d more without changed lines, such as binary "
                          "files, not counted" % _unread)
        _detail = " (%s)" % "; ".join(_parts) if _parts else ""
        _narrow = ("narrow it (--base <ref>), "
                   if mr is None and pr is None else "")
        _fail("the scope holds %d files with changed lines%s, more than "
              "max_scope_files (%d), "
              "so it would cost far more than a normal review; %sraise "
              "max_scope_files in the config, or pass --force to review "
              "it anyway"
              % (len(_sized), _detail, _scope_limit, _narrow), code=2)

    try:
        _pre_existing_on = config_mod.effective_pre_existing_on(
            pre_existing, getattr(cfg, "pre_existing", "mr"),
            scope.incremental)
    except Exception:
        _pre_existing_on = True

    if context is not None:
        review_context = _build_review_context(
            (context or {}).get("title"), (context or {}).get("description"))
    elif mr is not None or pr is not None:
        mr_title_text = mr_data.get("title") or ""
        mr_desc_text = mr_data.get("description") or ""
        if title is not None:
            mr_title_text = title
        if description_file is not None:
            file_desc_text = _load_description_file(description_file)
            mr_desc_text = file_desc_text
        review_context = _build_review_context(mr_title_text, mr_desc_text)
    elif title is not None or description_file is not None:
        local_title_text = title or ""
        if description_file is not None:
            local_desc_text = _load_description_file(description_file)
        else:
            local_desc_text = ""
        review_context = _build_review_context(
            local_title_text, local_desc_text)
    else:
        review_context = None

    if resume:
        return _run_resumed_review(
            root=root, cfg=cfg, scope=scope, state=state,
            state_file=state_file, head_ref=head_ref,
            scope_choice_str=_scope_choice_str, scope_note=_scope_note,
            pre_existing_flag=pre_existing, dry_run=dry_run,
            engines=engines, memory_dir=memory_dir, mr=mr, pr=pr,
            post_target=post_target, mr_branch=mr_branch,
            mr_number=mr_number, pr_number=pr_number,
            diff_refs=diff_refs, review_context=review_context,
            report_mode=_effective_report_mode,
            started=started, branch_arg=branch, rerun_flags=rerun_flags)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_id = "%s-%s" % (stamp, scope.head_sha[:7])
    reviews_dir = root / ".radarhound" / "reviews"
    review_id = base_id
    suffix = 2
    while (reviews_dir / (review_id + ".json")).exists():
        review_id = "%s-%d" % (base_id, suffix)
        suffix += 1
    calls_file_early = root / ".radarhound" / "calls.jsonl"
    # The classifier engine is resolved once, on first use, so a fallback
    # gets one engine note however many classifier calls follow.
    _early_engine_notes = enginechoice_mod.notes(engine_choice)
    _classifier_memo = []

    def _classifier():
        if not _classifier_memo:
            _classifier_memo.append(_resolve_classifier_engine(
                cfg, canary_mod.read_canary(root), engines,
                notes=_early_engine_notes))
        return _classifier_memo[0]

    doc_verdicts = _classify_changed_docs(
        root, scope, cfg, engines, calls_file_early, review_id,
        classifier=_classifier)

    if getattr(cfg, "router", "docs") == "b":
        decision, _used = _run_router_b_classifier(
            root, scope, cfg, engines, classifier=_classifier)
        try:
            depth_only = router_mod.decide(scope, cfg, doc_verdicts).depth
        except Exception:
            depth_only = decision.depth
        if depth_only != decision.depth:
            decision = Decision_review(decision, decision.review, decision.reason)
            decision.depth = depth_only
    else:
        decision = router_mod.decide(scope, cfg, doc_verdicts)

    diff_text_by_file = {}
    for item in scope.files:
        text = gitutil.run(
            ["diff", "%s..%s" % (scope.start_of(item.path), scope.head_sha),
             "--", item.path],
            cwd=root,
        )
        diff_text_by_file[item.path] = text
    chunks = chunking_mod.make_chunks(scope, diff_text_by_file, cfg, doc_verdicts)
    # #148: repo paths cited on a changed doc's added lines that do not
    # exist at head, for every doc, prose or decision; no model call.
    from . import docrefs as docrefs_mod
    doc_missing_refs, doc_missing_total = docrefs_mod.find(
        root, scope.head_sha,
        [item.path for item in scope.files
         if router_mod.is_docs_file(item.path, cfg)],
        diff_text_by_file, base_sha=scope.range_from)

    verdict = "review" if decision.review else "skip"
    if dry_run:
        print(
            "decision: %s (depth %s)" % (verdict, decision.depth),
        )
        print(decision.reason)
        if not scope.files:
            print("empty range: no files changed in %s" % scope.range_from
                  + "..%s" % scope.head_sha)
        else:
            print("range: %s..%s (%d files)" % (
                scope.range_from,
                scope.head_sha,
                len(scope.files),
            ))
        print("chunks: %d" % len(chunks))
        for number, chunk in enumerate(chunks, 1):
            print(
                "chunk %d: %d diff lines: %s"
                % (number, chunk.diff_lines, ", ".join(chunk.files))
            )
        return {
            "id": review_id,
            "md": None,
            "json": None,
            "history_dropped": 0,
            "structure_pins": 0,
            "structure_pins_note": None,
            "decision": decision,
            "chunks": chunks,
            "scope": scope,
            "context": review_context,
            "doc_verdicts": doc_verdicts,
            "report_mode": _effective_report_mode,
            "mode_hidden": [],
        }

    def minutes():
        return (time.monotonic() - started) / 60.0

    calls_file = root / ".radarhound" / "calls.jsonl"
    calls = []
    call_budget, minute_budget = _effective_budgets(cfg, scope)
    budget = budget_mod.Budget(
        call_budget, minute_budget, started,
        fail_streak_limit=getattr(cfg, "engine_fail_streak", 6),
        slept=(sleep_watch.slept_seconds
               if sleep_watch is not None else None),
        clock=getattr(sleep_watch, "clock", None),
        last_wake=getattr(sleep_watch, "last_wake", None),
        overrun_grace_minutes=getattr(cfg, "overrun_grace_minutes", 5.0))
    if sleep_watch is not None:
        # A call run again after a sleep is held to this budget (#244).
        try:
            sleep_watch.budget = budget
        except Exception:
            pass

    state_key = _state_key_for(root, mr_branch, branch, head_ref,
                                 scope.head_sha)
    if not decision.review:
        _early_call, _early_minute = _effective_budgets(cfg, scope)
        payload = output_mod.build_payload(
            review_id, scope, decision, chunks, [], [], [], [], calls,
            None, {"hunt": "", "verify": ""}, minutes(), status="skipped",
            branch=state_key, context=review_context,
            head_ref=head_ref,
            doc_verdicts=doc_verdicts,
            tokens=_token_totals(calls_file, review_id),
            time_by_pass=_time_by_pass_rows(calls_file, review_id),
            hunt_mode=_effective_hunt_mode, questions=[],
            probe_failures=[], probe_skipped=[], rules_errors=[],
            scope_choice=_scope_choice_str, scope_note=_scope_note,
            pre_existing=("on" if _pre_existing_on else "off"),
            pre_existing_config=getattr(cfg, "pre_existing", "mr"),
            call_budget=_early_call, minute_budget=_early_minute,
            history_dropped=0,
            structure_pins=0,
            report_mode=_effective_report_mode,
            mode_hidden=[],
            **_budget_payload_kwargs(cfg),
        )
        payload["decided"] = list(cfg.decided)
        if doc_missing_refs:
            payload["doc_missing_refs"] = list(doc_missing_refs)
            payload["doc_missing_refs_total"] = doc_missing_total
        _add_classifier_note(_early_engine_notes)
        if _early_engine_notes:
            payload["engine_notes"] = list(_early_engine_notes)
        json_path, md_path = output_mod.write_review(
            reviews_dir, review_id, payload, chunks, scope)
        if scope.files and _scope_choice_str != "commit":
            state[state_key] = scope.head_sha
            _write_state(state_file, state)
        _repeat_engine_notes(_early_engine_notes)
        print(decision.reason)
        print(str(md_path))
        _skip_posted, _skip_post_error = None, None
        if post_target is not None:
            # A skipped review of the whole pull request still answers on
            # it, so the author is not left waiting for a comment that
            # never comes. A skipped look at only the latest push posts
            # nothing (see _post_review).
            _skip_posted, _skip_post_error = _post_review(
                post_target, payload, scope.head_sha,
                quiet=bool(getattr(cfg, "post_quiet_reviews", True)))
        return {
            "pr": pr_number,
            "posted_url": _skip_posted,
            "post_error": _skip_post_error,
            "id": review_id,
            "md": str(md_path),
            "json": str(json_path),
            "history_dropped": 0,
            "structure_pins": 0,
            "structure_pins_note": None,
            "decision": decision,
            "chunks": chunks,
            "scope": scope,
            "findings": [],
            "refuted": [],
            "suppressed": [],
            "still_open": [],
            "calls": calls,
            "budget_hit": None,
            "context": review_context,
            "doc_verdicts": doc_verdicts,
            "report_mode": _effective_report_mode,
            "mode_hidden": [],
        }

    entries = canary_mod.read_canary(root)
    usable_hunt, _tried = _resolve_hunt_engines(cfg, entries)
    if not usable_hunt:
        _pick_hunt_engine(cfg, entries, engines, root)
        usable_hunt = []
    hunt_name = usable_hunt[0]
    verify_name = getattr(cfg, "verify_engine", "claude") or "claude"
    hunt_engine = _build_engine(cfg, hunt_name, engines)
    verify_engine = _build_engine(cfg, verify_name, engines)
    _check_canary(cfg, entries, hunt_name, "hunt", engine=hunt_engine)
    _check_canary(cfg, entries, verify_name, "verify",
                  engine=verify_engine)
    _warn_effort(cfg, entries, hunt_name)
    _warn_effort(cfg, entries, verify_name)
    try:
        _ask_mode = str(getattr(cfg, "hunt_mode", "sweep") or "sweep")
    except Exception:
        _ask_mode = "sweep"
    _engine_notes = list(_early_engine_notes)
    if _ask_mode == "questions":
        ask_name, ask_engine = _resolve_ask_engine(
            cfg, entries, engines, hunt_name, hunt_engine,
            notes=_engine_notes)
        triage_pair = _resolve_triage_engine(
            cfg, entries, engines, notes=_engine_notes)
        try:
            _sibling_step_on = bool(
                getattr(cfg, "sibling_step", True)) and _pre_existing_on
        except Exception:
            _sibling_step_on = _pre_existing_on
        if _sibling_step_on:
            sibling_readonly = _sibling_readonly(
                cfg, entries, ask_name, ask_engine, hunt_name)
        else:
            sibling_readonly = False
    else:
        ask_name, ask_engine = hunt_name, hunt_engine
        triage_pair = None
        sibling_readonly = False
    fallback_engines = []
    for fallback_name in usable_hunt[1:]:
        fallback_engines.append(
            (fallback_name, _build_engine(cfg, fallback_name, engines)))
        _check_canary(cfg, entries, fallback_name, "hunt",
                      engine=fallback_engines[-1][1])
        _warn_effort(cfg, entries, fallback_name)

    from . import lessons as lessons_mod

    try:
        all_lessons = lessons_mod.load_lessons(root, memory_dir)
    except Exception:
        all_lessons = []

    raw_dir = str(reviews_dir / (review_id + ".raw"))
    grouping = None
    with snapshot_mod.Snapshot(root, head=scope.head_sha) as snap:
        from . import rules as rules_mod
        rules_cfg, config_changed = rules_mod.settings_at(
            root, cfg, scope.base_sha, scope.head_sha)
        try:
            if bool(getattr(rules_cfg, "project_rules", True)):
                rules_obj = rules_mod.load_rules(
                    snap, rules_cfg, root=root, base=scope.base_sha,
                    head=scope.head_sha)
            else:
                rules_obj = rules_mod.Rules(
                    [], [], [], profile=rules_mod.load_profile(
                        root, rules_cfg, base=scope.base_sha))
        except Exception:
            try:
                rules_obj = rules_mod.Rules(
                    [], [], [], profile=rules_mod.load_profile(
                        root, rules_cfg, base=scope.base_sha))
            except Exception:
                rules_obj = rules_mod.Rules([], [], [])
        if config_changed:
            rules_obj.edited = sorted(
                set(rules_obj.edited) | {rules_mod.CONFIG_PATH})
        try:
            rules_errors = list(getattr(rules_obj, "errors", []) or [])
        except Exception:
            rules_errors = []
        rules_changed = list(getattr(rules_obj, "edited", []) or [])
        agent_files = _strip_agent_files(snap, cfg)
        if _effective_hunt_mode == "questions":
            from .passes import questions as questions_mod

            (hunt_findings, hunt_calls, questions_list,
             probe_chunks) = questions_mod.run_questions(
                chunks, diff_text_by_file, scope, hunt_engine,
                hunt_name, cfg, snap, budget, calls_file, review_id,
                all_lessons=all_lessons, context=review_context,
                doc_verdicts=doc_verdicts, root=root,
                raw_dir=raw_dir, fallback_engines=fallback_engines,
                rules=rules_obj,
                ask_engine=(ask_name, ask_engine),
                triage_engine=triage_pair,
                sibling_readonly=sibling_readonly,
                pre_existing_on=_pre_existing_on,
            )
        else:
            hunt_findings, hunt_calls = hunt_mod.run_hunt(
                chunks, diff_text_by_file, scope, hunt_engine, hunt_name,
                cfg, snap, budget, calls_file, review_id,
                all_lessons=all_lessons, context=review_context,
                doc_verdicts=doc_verdicts, root=root,
                raw_dir=raw_dir, fallback_engines=fallback_engines,
                rules=rules_obj,
                pre_existing_on=_pre_existing_on,
            )
            questions_list = []
            probe_chunks = []
        calls.extend(hunt_calls)
        try:
            # Cites that are positions in the hunter's diff, mapped back
            # to file lines before dedupe and verify read them (#114).
            findings_mod.relocate_diff_positions(
                hunt_findings,
                {number: list(getattr(chunk, "files", []) or [])
                 for number, chunk in enumerate(chunks, 1)},
                diff_text_by_file, snap)
        except Exception as exc:
            _engine_notes.append(
                "cited lines were not mapped from the diff to the file "
                "(%s)" % type(exc).__name__)
        deduped_findings, deduped_count = findings_mod.dedupe(hunt_findings)
        _earlier_reviews = _branch_reviews(
            reviews_dir, state_key, root, scope)
        _branch_review_ids = set(_earlier_reviews)
        _known_ids = _known_reviews(
            reviews_dir, _earlier_reviews, root, scope)
        try:
            findings_mod.attach_ruled_out(deduped_findings, _earlier_reviews)
            findings_mod.attach_earlier(
                root / ".radarhound" / "findings.jsonl",
                deduped_findings, snap, _known_ids)
        except Exception:
            pass
        kept, refuted, verify_calls = verify_mod.run_verify(
            deduped_findings, decision.depth, verify_engine, verify_name,
            cfg, snap, budget, calls_file, review_id,
            context=review_context, raw_dir=raw_dir,
            base_sha=scope.base_sha,
        )
        calls.extend(verify_calls)
        findings_mod.correct_origins(
            kept, scope, diff_text_by_file,
            base_lines=findings_mod.base_line_counter(
                root, getattr(scope, "base_sha", None)))
        kept, gone, merged = findings_mod.settle_deleted_files(
            kept, scope, root)
        refuted.extend(gone)
        deduped_count += merged
        try:
            findings_mod.flag_bad_citations(kept, snap, diff_text_by_file)
        except Exception:
            pass
        try:
            findings_mod.flag_question_citations(questions_list, snap)
        except Exception:
            pass
        findings_mod.annotate_calls(kept)
        kept, history_dropped = _drop_history_findings(kept, cfg)
        structure_pins = 0
        structure_pins_note = None
        try:
            if bool(getattr(cfg, "structure_pins", True)):
                from . import structure as structure_mod
                _structure_findings = structure_mod.stale_text_pins(
                    root, scope, cfg)
                kept.extend(_structure_findings)
                structure_pins = len(_structure_findings)
                structure_pins_note = structure_mod.last_cap_note
        except Exception as exc:
            print("radarhound: structure pins failed: %s" % exc,
                  file=sys.stderr)
        try:
            from . import workers as workers_mod
            kept.extend(workers_mod.entry_export_findings(root, scope))
        except Exception as exc:
            print("radarhound: worker entry check failed: %s" % exc,
                  file=sys.stderr)
            _engine_notes.append(
                "worker entry check failed (%s)" % type(exc).__name__)
        findings_mod.mark_changed_lines(kept, scope, diff_text_by_file)
        # After the line marks: a file that does not parse is not about
        # whether the change added the line the checker stopped at.
        try:
            from . import parsecheck as parsecheck_mod
            broken, unparsed = parsecheck_mod.parse_findings(root, scope, cfg)
            kept.extend(broken)
            _engine_notes.extend(unparsed)
        except Exception as exc:
            print("radarhound: parse check failed: %s" % exc,
                  file=sys.stderr)
            _engine_notes.append(
                "parse check failed (%s)" % type(exc).__name__)
        _pre_range = "%s..%s" % (scope.range_from, scope.head_sha)
        if not _pre_existing_on:
            append_pre_existing_md(
                root, review_id, _pre_range, kept, snap)
            kept = [finding for finding in kept
                    if not output_mod._head_is_preexisting(finding)]
        if _scope_choice_str == "latest" and scope.incremental:
            _carry_from = _branch_review_ids
        else:
            _carry_from = None
        folded = findings_mod.apply_review(
            root / ".radarhound" / "findings.jsonl",
            review_id,
            kept,
            [item.path for item in scope.files],
            snap,
            carry_from=_carry_from,
            earlier_reviews=_known_ids,
        )
        # Each suppressed finding shows why it was declined (#57).
        from . import feedback as feedback_mod
        feedback_mod.annotate_declined(
            folded.get("suppressed"),
            feedback_mod.decline_reasons(root, memory_dir))
        from . import backlog as backlog_mod
        try:
            _backlog_files = list(getattr(cfg, "backlog_files", []) or [])
        except TypeError:
            _backlog_files = []
        try:
            _backlog_min = int(getattr(cfg, "backlog_match_min", 2))
        except (TypeError, ValueError):
            _backlog_min = 2
        tracked = []
        if _backlog_files:
            try:
                _backlog_rows = backlog_mod.load_rows(root, _backlog_files)
            except OSError:
                _backlog_rows = []
            if _backlog_rows:
                _untracked = []
                for _finding in folded["findings"]:
                    _row_id = backlog_mod.match(
                        _finding, _backlog_rows, _backlog_min)
                    if _row_id is not None:
                        _finding["tracked_row"] = _row_id
                        if _finding.get("severity") != "Critical":
                            tracked.append(_finding)
                            continue
                    _untracked.append(_finding)
                folded["findings"] = _untracked
                if tracked:
                    _tracked_fps = {
                        item.get("fp") for item in tracked
                        if isinstance(item, dict)
                    }
                    folded["still_open"] = [
                        item for item in folded.get("still_open", [])
                        if not (isinstance(item, dict)
                                and item.get("fp") in _tracked_fps)
                    ]
        folded["tracked"] = tracked
        from .passes import group as group_mod

        _grouped, grouping, group_calls = group_mod.group_findings(
            folded["findings"], verify_engine, verify_name, cfg, snap,
            budget, calls_file, review_id, raw_dir=raw_dir,
        )
        calls.extend(group_calls)
        try:
            findings_mod.record_groups(
                root / ".radarhound" / "findings.jsonl", folded["findings"],
                review_id)
        except Exception as exc:
            print("radarhound: could not store the finding groups (%s); "
                  "give each finding its own verdict" % exc, file=sys.stderr)
            # The report then lists every finding for a verdict.
            for _item in folded["findings"]:
                if isinstance(_item, dict):
                    _item["verdict_alone"] = True
        from .passes import variants as variants_mod

        variants, variant_calls = variants_mod.find_variants(
            folded["findings"], _earlier_reviews,
            root / ".radarhound" / "findings.jsonl", verify_engine,
            verify_name, cfg, snap, budget, calls_file, review_id,
            raw_dir=raw_dir, head_sha=scope.head_sha)
        calls.extend(variant_calls)
        # Findings of earlier reviews in files this range changed (#268).
        # Their calls are no verify calls: an answer that does not come
        # leaves them open and the review complete. Last, so that the
        # new findings get the budget first.
        folded["carried"], folded["carried_gone"], _recheck_calls = (
            verify_mod.recheck_carried(
                folded["carried"], verify_engine, verify_name, cfg, snap,
                budget, calls_file, review_id, context=review_context,
                raw_dir=raw_dir, base_sha=scope.base_sha))
        calls.extend(_recheck_calls)
        if _pre_existing_on:
            append_pre_existing_md(
                root, review_id, _pre_range, folded["findings"], snap)

    try:
        shown_ids = set()
        try:
            per_chunk = int(getattr(cfg, "lessons_max_per_chunk", 30))
        except (TypeError, ValueError):
            per_chunk = 30
        try:
            max_chars = int(getattr(cfg, "lessons_max_chars", 6000))
        except (TypeError, ValueError):
            max_chars = 6000
        for chunk in chunks:
            for lesson in lessons_mod.select_for_chunk(
                    all_lessons, list(chunk.files), per_chunk, max_chars):
                shown_ids.add(lesson.get("id"))
        if shown_ids:
            _count_lesson_hits(root, shown_ids, memory_dir)
    except OSError as exc:
        print("radarhound: the lesson hits of this review were not counted: "
              "%s" % exc, file=sys.stderr)
    except Exception:
        pass

    budget_hit = budget.hit or budget.check()
    if _effective_hunt_mode == "questions":
        (status, hunt_failures, verify_failures, hunt_skipped,
         probe_failures, probe_skipped) = _review_status(
            chunks, verify_calls, probe_chunks)
    else:
        status, hunt_failures, verify_failures, hunt_skipped = _review_status(
            chunks, verify_calls)
        probe_failures = []
        probe_skipped = []
        questions_list = []
    try:
        _rules_errors_out = list(rules_errors or [])
    except Exception:
        _rules_errors_out = []
    _time_rows = _time_by_pass_rows(calls_file, review_id)
    try:
        from . import doctype as _status_doctype_mod

        _classifier_status = _status_doctype_mod.LAST_STATUS
    except Exception:
        _classifier_status = None
    # B20: the report mode filters WHAT is shown (scout hides non-material
    # findings); the store above already ran and keeps everything, and the
    # pre-existing append stays unfiltered (a separate record, not the
    # report). The eval path below is NOT filtered (it scores the hunt).
    shown_findings, hidden_findings = mode_filter(
        folded["findings"], _effective_report_mode)
    payload = output_mod.build_payload(
        review_id, scope, decision, chunks, shown_findings, refuted,
        folded["suppressed"], folded["still_open"], calls, budget_hit,
        {"hunt": hunt_name, "verify": verify_name}, minutes(),
        branch=state_key, context=review_context,
        head_ref=head_ref,
        tokens=_token_totals(calls_file, review_id),
        doc_verdicts=doc_verdicts, status=status,
        hunt_failures=hunt_failures, verify_failures=verify_failures,
        hunt_skipped=hunt_skipped, deduped=deduped_count,
        hunt_mode=_effective_hunt_mode, questions=questions_list,
        probe_failures=probe_failures, probe_skipped=probe_skipped,
        rules_errors=_rules_errors_out, grouping=grouping,
        scope_choice=_scope_choice_str, scope_note=_scope_note,
        time_by_pass=_time_rows,
        carried=folded.get("carried"),
        carried_gone=folded.get("carried_gone"),
        tracked=folded.get("tracked"),
        pre_existing=("on" if _pre_existing_on else "off"),
        pre_existing_config=getattr(cfg, "pre_existing", "mr"),
        call_budget=call_budget, minute_budget=budget.max_minutes,
        budget_overrun_minutes=round(budget.overrun_minutes(), 1),
        classifier_status=_classifier_status,
        history_dropped=history_dropped,
        structure_pins=structure_pins,
        report_mode=_effective_report_mode,
        mode_hidden=hidden_findings,
        **_budget_payload_kwargs(cfg),
    )
    if variants:
        payload["variants"] = variants
    payload["failure_kinds"] = dict(budget.failure_kinds)
    payload["command"] = _finish_command(payload, rerun_flags)
    payload["decided"] = list(cfg.decided)
    payload["decided_file"] = decided and str(decided)
    if doc_missing_refs:
        payload["doc_missing_refs"] = list(doc_missing_refs)
        payload["doc_missing_refs_total"] = doc_missing_total
    if agent_files:
        payload["agent_files"] = agent_files
    if rules_changed:
        payload["rules_changed"] = rules_changed
    # What a bare "L29" in a verdict or finding is (#226).
    _lesson_texts = output_mod.cited_lessons(payload, all_lessons)
    if _lesson_texts:
        payload["lesson_texts"] = _lesson_texts
        payload["lesson_facts"] = output_mod.fact_dates(
            _lesson_texts, all_lessons)
    if _effective_hunt_mode == "questions":
        payload["raised_limits"] = config_mod.raised_question_limits(cfg)
        # The engines whose ask calls succeeded, from the call log: a
        # failed ask call is retried on the next hunt engine, so the
        # engine chosen before the run is not always the one that asked.
        _ask_used = _stage_engines(calls_file, review_id, "ask")
        # Empty when no ask call succeeded; the header then says "none".
        payload["engines"]["ask"] = "+".join(_ask_used)
        _ask_others = [name for name in _ask_used if name != ask_name]
        if _ask_others:
            _engine_notes.append(
                _failed_stage_note(
                    "ask", ask_name,
                    _stage_failure_text(
                        calls_file, review_id, "ask", ask_name),
                    "%s wrote those questions" % ", ".join(_ask_others)))
    # The same for the hunt step (the probes, in questions mode): after
    # two failures in a row the next hunt engine takes over.
    _hunt_used = _stage_engines(
        calls_file, review_id,
        "probe" if _effective_hunt_mode == "questions" else "hunt")
    if _hunt_used:
        payload["engines"]["hunt"] = "+".join(_hunt_used)
        _hunt_others = [name for name in _hunt_used if name != hunt_name]
        if _hunt_others:
            _engine_notes.append(
                _failed_stage_note(
                    "hunt", hunt_name,
                    _stage_failure_text(
                        calls_file, review_id,
                        "probe" if _effective_hunt_mode == "questions" else "hunt",
                        hunt_name),
                    "%s answered those" % ", ".join(_hunt_others)))
    # #207: say so once for the run, not only on each finding; #251:
    # name the findings and what the verifier wanted, from the findings
    # the report lists (not those dropped or moved out after verify).
    _unread = output_mod.source_unread_run_note(payload.get("findings"))
    if _unread:
        _engine_notes.append(_unread)
    _add_classifier_note(_engine_notes)
    if _engine_notes:
        payload["engine_notes"] = list(_engine_notes)
    if engine_choice:
        payload["engine_choice"] = dict(engine_choice)  # for --resume
    _slept_s = 0.0
    if sleep_watch is not None:
        try:
            _slept_s = float(sleep_watch.slept_seconds())
        except Exception:
            _slept_s = 0.0
    if _slept_s >= 60:
        # Engine calls that were running are past their timeout on wake,
        # so the failures below are the sleep's, not the engine's.
        payload["slept_seconds"] = int(round(_slept_s))
        from . import sleepwatch as _sleepwatch_mod

        print("radarhound: the computer slept for %s during this review"
              % _sleepwatch_mod.minutes_text(_slept_s), file=sys.stderr)
    json_path, md_path = output_mod.write_review(
        reviews_dir, review_id, payload, chunks, scope)
    # Only once the report that says so is saved (#268).
    findings_mod.settle_carried(
        root / ".radarhound" / "findings.jsonl", review_id,
        folded["carried_gone"])

    if (_scope_choice_str != "commit"
            and str(status) == "reviewed"):
        _remember_head(state, state_file, state_key, scope)

    posted_url = None
    post_error = None
    if (post_target is not None and _pending_left
            and _is_partial_payload(payload)):
        # An older latest-push review is still not posted: this one waits
        # behind it, so the comments keep their order (#27).
        print("radarhound: an earlier review of %s is still not posted; "
              "this one is held behind it" % post_target.label,
              file=sys.stderr)
        post_error = "an earlier review is still not posted"
        _mark_post_pending(root, post_target, json_path)
    elif post_target is not None:
        posted_url, post_error = _post_review(
            post_target, payload, scope.head_sha,
            quiet=bool(getattr(cfg, "post_quiet_reviews", True)))
        if post_error is not None and _is_partial_payload(payload):
            _mark_post_pending(root, post_target, json_path)
    def _call_failed(record):
        if isinstance(record, dict) and "failed" in record:
            return bool(record.get("failed"))
        try:
            return int((record or {}).get("rc", 0) or 0) != 0
        except Exception:
            return False

    failed_calls = sum(
        1 for record in (calls or []) if _call_failed(record))
    if failed_calls:
        print(
            "radarhound: review %s: %d calls failed"
            % (review_id, failed_calls),
            file=sys.stderr,
        )
    _repeat_engine_notes(_engine_notes)
    print(str(md_path))
    try:
        _summary = output_mod.incomplete_summary(payload)
    except Exception:
        _summary = None
    return {
        "id": review_id,
        "md": str(md_path),
        "json": str(json_path),
        "unanswered": _summary[0] if _summary else 0,
        "asked": _summary[1] if _summary else 0,
        "unit": _summary[2] if _summary else None,
        "incomplete_reason": _summary[3] if _summary else None,
        "slept_seconds": payload.get("slept_seconds", 0),
        "decision": decision,
        "chunks": chunks,
        "scope": scope,
        "findings": shown_findings,
        "mode_hidden": hidden_findings,
        "report_mode": _effective_report_mode,
        "history_dropped": history_dropped,
        "structure_pins": structure_pins,
        "structure_pins_note": structure_pins_note,
        "refuted": refuted,
        "suppressed": folded["suppressed"],
        "still_open": folded["still_open"],
        "carried": list(folded.get("carried") or []),
        "tracked": list(folded.get("tracked") or []),
        "scope_choice": _scope_choice_str,
        "calls": calls,
        "budget_hit": budget_hit,
        "failure_kinds": payload["failure_kinds"],
        "mr": mr_number,
        "pr": pr_number,
        "posted_url": posted_url,
        "post_error": post_error,
        "diff_refs": diff_refs,
        "failed_calls": failed_calls,
        "context": review_context,
        "doc_verdicts": doc_verdicts,
        "doc_missing_refs": doc_missing_refs,
        "status": status,
        "command": payload["command"],
        "hunt_failures": hunt_failures,
        "verify_failures": verify_failures,
        "hunt_skipped": hunt_skipped,
        "deduped": deduped_count,
        "hunt_mode": _effective_hunt_mode,
        "questions": list(questions_list),
        "probe_failures": list(probe_failures),
        "probe_skipped": list(probe_skipped),
    }


def _preload_modules():
    """Import every radarhound module now (#125). Most imports are inside
    functions; an upgrade or reinstall during a review removed the files
    under it, and the first late import failed half way through."""
    import importlib
    import pkgutil

    from . import __path__ as _pkg_path

    for info in pkgutil.walk_packages(_pkg_path, __package__ + "."):
        importlib.import_module(info.name)
    # The prompts too: each pass reads its own late (#173).
    from . import bundled
    bundled.preload()


_SWEPT = False


def _sweep_old_temp_folders():
    """Once per process, remove the temporary folders earlier runs left
    behind and say how many (#366)."""
    global _SWEPT
    if _SWEPT:
        return
    _SWEPT = True
    try:
        from . import tempsweep

        removed = tempsweep.sweep_if_due()
    except Exception:
        return
    if removed:
        print("radarhound: removed %d old temporary folder%s left by "
              "earlier runs" % (removed, "" if removed == 1 else "s"),
              file=sys.stderr)


def run_review(repo=None, base=None, head=None, full=False, dry_run=False,
               engines=None, memory_dir=None, mr=None, post=False,
               client=None, title=None, description_file=None,
               context=None, hunt_mode=None, no_fetch=False,
               branch=None, scope_choice=None, pre_existing=None,
               report_mode=None, again=False, pr=None, force=False,
               resume=False, wait_lock=False, engine_choice=None,
               decided=None, fail_on=None):
    """Run the review flow, one at a time per repo (B33).

    Takes ``.radarhound/review.lock`` unless ``dry_run`` is set;
    exits 3 when another review holds it. With wait_lock it waits for that review first. ``again`` re-reviews a
    range that already has a reviewed report. ``resume`` finishes the
    newest incomplete questions-mode review of the same range/head.
    """
    _preload_modules()
    if dry_run:
        return _run_review_impl(
            repo=repo, base=base, head=head, full=full,
            dry_run=dry_run, engines=engines,
            memory_dir=memory_dir, mr=mr, post=post, client=client,
            title=title, description_file=description_file,
            context=context, hunt_mode=hunt_mode, no_fetch=no_fetch,
            branch=branch, scope_choice=scope_choice,
            pre_existing=pre_existing, report_mode=report_mode,
            again=again, pr=pr, force=force, resume=resume,
            engine_choice=engine_choice, decided=decided, fail_on=fail_on)
    _sweep_old_temp_folders()
    from . import config as config_mod
    from . import project as project_mod

    start = Path(repo) if repo is not None else Path.cwd()
    root = project_mod.find_root(start)
    cfg = config_mod.load(root)
    (root / ".radarhound").mkdir(parents=True, exist_ok=True)
    lock_path = root / ".radarhound" / "review.lock"
    limit_s = _review_lock_limit_s(cfg)
    _wait_end = None
    if wait_lock:
        _wait_end = _wait_for_review_lock(lock_path, limit_s)
    payload = {"pid": os.getpid(), "host": _lock_host(),
               "started": time.time(),
               "argv": list(sys.argv[1:]),
               "target": _review_lock_target(
                   base=base, head=head, pr=pr, mr=mr,
                   scope_choice=scope_choice, full=full)}
    payload_text = json.dumps(payload) + "\n"
    tmp_path = None
    try:
        tmp_path = _write_review_lock_tmp(lock_path, payload)
    except OSError:
        tmp_path = None
    acquired = False
    if tmp_path is not None:
        try:
            _link_or_fallback(tmp_path, lock_path, payload_text)
            acquired = True
        except FileExistsError:
            acquired = False
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass
    else:
        try:
            fd = os.open(str(lock_path),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload_text.encode("utf-8"))
            finally:
                os.close(fd)
            acquired = True
        except FileExistsError:
            acquired = False
    if not acquired:
        data, readable = _read_review_lock_info(lock_path)
        stale = False
        dead = readable and _lock_holder_dead(data)
        _since = _review_lock_since(lock_path, data, time.time())
        if dead:
            stale = True
        elif _since and (time.time() - _since) > limit_s:
            stale = True
        if stale and readable:
            # Another run may have replaced the same stale lock a moment
            # ago; only remove the one that was judged.
            _again, _ = _read_review_lock_info(lock_path)
            if _again != data:
                stale = False
        if stale:
            if readable:
                _pid = (data or {}).get("pid", "?")
                _hhmm = _review_lock_hhmm(_since)
            else:
                _pid = "?"
                _hhmm = "?"
            print("radarhound: replacing a stale review lock "
                  "(pid %s, started %s%s)"
                  % (_pid, _hhmm,
                     "; that process is no longer running" if dead else ""),
                  file=sys.stderr)
            try:
                lock_path.unlink()
            except OSError:
                pass
            try:
                _tmp2 = _write_review_lock_tmp(lock_path, payload)
                try:
                    _link_or_fallback(_tmp2, lock_path, payload_text)
                    acquired = True
                except FileExistsError:
                    acquired = False
                finally:
                    try:
                        _tmp2.unlink()
                    except OSError:
                        pass
            except OSError:
                acquired = False
        if not acquired:
            if wait_lock and _wait_end != "limit":
                return run_review(
                    repo=repo, base=base, head=head, full=full,
                    dry_run=dry_run, engines=engines,
                    memory_dir=memory_dir, mr=mr, post=post, client=client,
                    title=title, description_file=description_file,
                    context=context, hunt_mode=hunt_mode, no_fetch=no_fetch,
                    branch=branch, scope_choice=scope_choice,
                    pre_existing=pre_existing, report_mode=report_mode,
                    again=again, pr=pr, force=force, resume=resume,
                    wait_lock=True, engine_choice=engine_choice,
                    decided=decided, fail_on=fail_on)
            data2, readable2 = _read_review_lock_info(lock_path)
            if readable2:
                _pid2 = (data2 or {}).get("pid", "?")
                _started2 = _review_lock_since(lock_path, data2, time.time())
                _when2 = "%s, %s" % (_review_lock_hhmm(_started2),
                                     _review_lock_age(_started2))
                _holder2 = _review_lock_holder(data2)
            else:
                _pid2 = "?"
                _when2 = "?"
                _holder2 = "lock file unreadable"
            print("radarhound: another review is running in this repo "
                  "(pid %s, started %s; %s); wait for it, or delete "
                  ".radarhound/review.lock if that run died, or rerun with "
                  "--wait to start when it ends"
                  % (_pid2, _when2, _holder2),
                  file=sys.stderr)
            raise SystemExit(3)
    from . import progress
    from . import running as running_mod
    from . import sleepwatch

    running_path = running_mod.register(root, payload.get("target"),
                                        limit_s=limit_s)
    try:
        with sleepwatch.SleepWatch() as _sleep_watch, progress.Progress():
            return _run_review_impl(
                repo=repo, base=base, head=head, full=full,
                dry_run=dry_run, engines=engines,
                memory_dir=memory_dir, mr=mr, post=post, client=client,
                title=title, description_file=description_file,
                context=context, hunt_mode=hunt_mode, no_fetch=no_fetch,
                branch=branch, scope_choice=scope_choice,
                pre_existing=pre_existing, report_mode=report_mode,
                again=again, pr=pr, sleep_watch=_sleep_watch, force=force,
                resume=resume, engine_choice=engine_choice,
                decided=decided, fail_on=fail_on)
    finally:
        running_mod.unregister(running_path)
        try:
            current, ok = _read_review_lock_info(lock_path)
            if ok and isinstance(current, dict) and current.get(
                    "pid") == os.getpid():
                lock_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def run_eval_review(repo, base_sha, head_sha, cfg, engines=None,
                    memory_lessons=None, review_id="eval", context=None,
                    raw_dir=None, use_profile=True):
    """Run one full eval review without touching state/findings/lessons.

    Returns its dict with ``payload``, ``chunks``, ``scope``,
    ``findings``, ``refuted``, ``calls``, ``minutes`` plus ``status``
    and ``hunt_failures``/``verify_failures`` lists. Router is forced
    to review (an eval never skips); depth comes from the router. No
    ``state.json``, ``findings.jsonl`` or lesson ``hits``/``last_used``
    writes happen here. ``context`` is the optional MR context (B4).
    """
    import time as _time

    from . import budget as budget_mod
    from . import canary as canary_mod
    from . import chunking as chunking_mod
    from . import gitutil
    from . import output as output_mod
    from . import router as router_mod
    from . import scope as scope_mod
    from . import snapshot as snapshot_mod
    from .passes import hunt as hunt_mod
    from .passes import verify as verify_mod

    started = _time.monotonic()
    root = Path(repo) if repo is not None else Path.cwd()
    files = scope_mod.changed_files(root, base_sha, head_sha)
    scope = scope_mod.Scope(
        base_sha=base_sha,
        head_sha=head_sha,
        range_from=base_sha,
        files=files,
        incremental=False,
    )
    calls_file = Path(root) / ".radarhound" / "calls.jsonl"
    # Engine notes, as in a review: which step ran on another engine.
    _eval_notes = []
    _eval_classifier_memo = []

    def _eval_classifier():
        if not _eval_classifier_memo:
            from . import canary as _eval_canary_mod

            _eval_classifier_memo.append(_resolve_classifier_engine(
                cfg, _eval_canary_mod.read_canary(root), engines,
                notes=_eval_notes))
        return _eval_classifier_memo[0]

    eval_verdicts = _classify_changed_docs(
        root, scope, cfg, engines, calls_file, review_id,
        classifier=_eval_classifier)
    decision = router_mod.decide(scope, cfg, eval_verdicts)
    decision = Decision_review(decision, True, decision.reason)

    def _minutes():
        return (_time.monotonic() - started) / 60.0

    diff_text_by_file = {}
    for item in scope.files:
        diff_text_by_file[item.path] = gitutil.run(
            ["diff", "%s..%s" % (base_sha, head_sha), "--", item.path],
            cwd=root,
        )
    chunks = chunking_mod.make_chunks(
        scope, diff_text_by_file, cfg, eval_verdicts)
    calls = []
    _eval_call, _eval_minute = _effective_budgets(cfg, scope)
    budget = budget_mod.Budget(
        _eval_call, _eval_minute, started,
        fail_streak_limit=getattr(cfg, "engine_fail_streak", 6),
        overrun_grace_minutes=getattr(cfg, "overrun_grace_minutes", 5.0))
    entries = canary_mod.read_canary(root)
    usable_hunt, _tried = _resolve_hunt_engines(cfg, entries)
    if not usable_hunt:
        _pick_hunt_engine(cfg, entries, engines, root)
    hunt_name = usable_hunt[0]
    verify_name = getattr(cfg, "verify_engine", "claude") or "claude"
    hunt_engine = _build_engine(cfg, hunt_name, engines)
    verify_engine = _build_engine(cfg, verify_name, engines)
    _check_canary(cfg, entries, hunt_name, "hunt", engine=hunt_engine)
    _check_canary(cfg, entries, verify_name, "verify",
                  engine=verify_engine)
    try:
        _ask_eval_mode = str(getattr(cfg, "hunt_mode", "sweep") or "sweep")
    except Exception:
        _ask_eval_mode = "sweep"
    from . import config as _eval_config_mod
    try:
        _pre_eval_on = _eval_config_mod.effective_pre_existing_on(
            None, getattr(cfg, "pre_existing", "mr"), False)
    except Exception:
        _pre_eval_on = True
    if _ask_eval_mode == "questions":
        ask_eval_name, ask_eval_engine = _resolve_ask_engine(
            cfg, entries, engines, hunt_name, hunt_engine,
            notes=_eval_notes)
        triage_eval_pair = _resolve_triage_engine(
            cfg, entries, engines, notes=_eval_notes)
        try:
            _sibling_eval_step_on = bool(
                getattr(cfg, "sibling_step", True)) and _pre_eval_on
        except Exception:
            _sibling_eval_step_on = _pre_eval_on
        if _sibling_eval_step_on:
            sibling_eval_readonly = _sibling_readonly(
                cfg, entries, ask_eval_name, ask_eval_engine, hunt_name)
        else:
            sibling_eval_readonly = False
    else:
        ask_eval_name, ask_eval_engine = hunt_name, hunt_engine
        triage_eval_pair = None
        sibling_eval_readonly = False
    fallback_engines = []
    for fallback_name in usable_hunt[1:]:
        fallback_engines.append(
            (fallback_name, _build_engine(cfg, fallback_name, engines)))
        _check_canary(cfg, entries, fallback_name, "hunt",
                      engine=fallback_engines[-1][1])
    try:
        lessons_list = list(memory_lessons or [])
    except Exception:
        lessons_list = []
    try:
        _effective_hunt_mode = str(
            getattr(cfg, "hunt_mode", "sweep") or "sweep")
    except Exception:
        _effective_hunt_mode = "sweep"
    if _effective_hunt_mode not in ("sweep", "questions"):
        print(
            "radarhound: warning: unknown hunt_mode %r, using 'sweep'"
            % (_effective_hunt_mode,),
            file=sys.stderr,
        )
        _effective_hunt_mode = "sweep"
    grouping = None
    with snapshot_mod.Snapshot(root, head=head_sha) as snap:
        from . import rules as rules_mod
        rules_cfg, config_changed = rules_mod.settings_at(
            root, cfg, scope.base_sha, scope.head_sha)
        try:
            if bool(getattr(rules_cfg, "project_rules", True)):
                rules_obj = rules_mod.load_rules(
                    snap, rules_cfg, root=root, base=scope.base_sha,
                    head=scope.head_sha)
            else:
                rules_obj = rules_mod.Rules(
                    [], [], [], profile=rules_mod.load_profile(
                        root, rules_cfg, base=scope.base_sha))
        except Exception:
            try:
                rules_obj = rules_mod.Rules(
                    [], [], [], profile=rules_mod.load_profile(
                        root, rules_cfg, base=scope.base_sha))
            except Exception:
                rules_obj = rules_mod.Rules([], [], [])
        if config_changed:
            rules_obj.edited = sorted(
                set(rules_obj.edited) | {rules_mod.CONFIG_PATH})
        if not use_profile:
            try:
                import dataclasses as _dataclasses

                rules_obj = _dataclasses.replace(rules_obj, profile="")
            except Exception:
                try:
                    rules_obj.profile = ""
                except Exception:
                    pass
        try:
            rules_errors = list(getattr(rules_obj, "errors", []) or [])
        except Exception:
            rules_errors = []
        _strip_agent_files(snap, cfg)
        if _effective_hunt_mode == "questions":
            from .passes import questions as questions_mod

            (hunt_findings, hunt_calls, questions_list,
             probe_chunks) = questions_mod.run_questions(
                chunks, diff_text_by_file, scope, hunt_engine,
                hunt_name, cfg, snap, budget, calls_file, review_id,
                all_lessons=lessons_list, context=context,
                doc_verdicts=eval_verdicts, root=root,
                raw_dir=raw_dir, fallback_engines=fallback_engines,
                rules=rules_obj,
                ask_engine=(ask_eval_name, ask_eval_engine),
                triage_engine=triage_eval_pair,
                sibling_readonly=sibling_eval_readonly,
                pre_existing_on=_pre_eval_on,
            )
        else:
            hunt_findings, hunt_calls = hunt_mod.run_hunt(
                chunks, diff_text_by_file, scope, hunt_engine, hunt_name,
                cfg, snap, budget, calls_file, review_id,
                all_lessons=lessons_list, context=context,
                doc_verdicts=eval_verdicts, root=root,
                raw_dir=raw_dir, fallback_engines=fallback_engines,
                rules=rules_obj,
                pre_existing_on=_pre_eval_on,
            )
            questions_list = []
            probe_chunks = []
        calls.extend(hunt_calls)
        from . import findings as findings_mod

        try:
            # Cites that are positions in the hunter's diff, mapped back
            # to file lines before dedupe and verify read them (#114).
            findings_mod.relocate_diff_positions(
                hunt_findings,
                {number: list(getattr(chunk, "files", []) or [])
                 for number, chunk in enumerate(chunks, 1)},
                diff_text_by_file, snap)
        except Exception as exc:
            _eval_notes.append(
                "cited lines were not mapped from the diff to the file "
                "(%s)" % type(exc).__name__)
        deduped_findings, deduped_count = findings_mod.dedupe(hunt_findings)
        kept, refuted, verify_calls = verify_mod.run_verify(
            deduped_findings, decision.depth, verify_engine, verify_name,
            cfg, snap, budget, calls_file, review_id,
            context=context, raw_dir=raw_dir,
            base_sha=base_sha,
        )
        calls.extend(verify_calls)
        findings_mod.correct_origins(
            kept, scope, diff_text_by_file,
            base_lines=findings_mod.base_line_counter(
                root, getattr(scope, "base_sha", None)))
        kept, gone, merged = findings_mod.settle_deleted_files(
            kept, scope, root)
        refuted.extend(gone)
        deduped_count += merged
        try:
            findings_mod.flag_bad_citations(kept, snap, diff_text_by_file)
        except Exception:
            pass
        findings_mod.annotate_calls(kept)
        kept, history_dropped = _drop_history_findings(kept, cfg)
        findings_mod.mark_changed_lines(kept, scope, diff_text_by_file)
        from .passes import group as group_mod

        _grouped, grouping, group_calls = group_mod.group_findings(
            kept, verify_engine, verify_name, cfg, snap, budget,
            calls_file, review_id, raw_dir=raw_dir,
        )
        calls.extend(group_calls)
    minutes = _minutes()
    branch = ""
    try:
        branch = scope_mod.state_key(root, "HEAD", head_sha)
    except Exception:
        branch = ""
    if _effective_hunt_mode == "questions":
        (status, hunt_failures, verify_failures, hunt_skipped,
         probe_failures, probe_skipped) = _review_status(
            chunks, verify_calls, probe_chunks)
    else:
        status, hunt_failures, verify_failures, hunt_skipped = _review_status(
            chunks, verify_calls)
        probe_failures = []
        probe_skipped = []
        questions_list = []
    try:
        _rules_errors_out = list(rules_errors or [])
    except Exception:
        _rules_errors_out = []
    try:
        from . import doctype as _eval_status_doctype_mod

        _eval_classifier_status = _eval_status_doctype_mod.LAST_STATUS
    except Exception:
        _eval_classifier_status = None
    payload = output_mod.build_payload(
        review_id, scope, decision, chunks, list(kept), list(refuted),
        [], [], calls, budget.hit or budget.check(),
        {"hunt": hunt_name, "verify": verify_name}, minutes,
        branch=branch, context=context, doc_verdicts=eval_verdicts,
        tokens=_token_totals(calls_file, review_id),
        time_by_pass=_time_by_pass_rows(calls_file, review_id),
        status=status, hunt_failures=hunt_failures,
        verify_failures=verify_failures, hunt_skipped=hunt_skipped,
        deduped=deduped_count,
        hunt_mode=_effective_hunt_mode, questions=questions_list,
        probe_failures=probe_failures, probe_skipped=probe_skipped,
        rules_errors=_rules_errors_out, grouping=grouping,
        pre_existing=("on" if _pre_eval_on else "off"),
        pre_existing_config=getattr(cfg, "pre_existing", "mr"),
        call_budget=_eval_call, minute_budget=budget.max_minutes,
        budget_overrun_minutes=round(budget.overrun_minutes(), 1),
        classifier_status=_eval_classifier_status,
        history_dropped=history_dropped,
        **_budget_payload_kwargs(cfg),
    )
    # #207: say so once for the run, not only on each finding; #251:
    # name the findings and what the verifier wanted, from the findings
    # the report lists (not those dropped or moved out after verify).
    _unread = output_mod.source_unread_run_note(payload.get("findings"))
    if _unread:
        _eval_notes.append(_unread)
    _add_classifier_note(_eval_notes)
    payload["failure_kinds"] = dict(budget.failure_kinds)
    if _eval_notes:
        payload["engine_notes"] = list(_eval_notes)
    try:
        _eval_summary = output_mod.incomplete_summary(payload)
    except Exception:
        _eval_summary = None
    return {
        "payload": payload,
        "failing": budget.failing(),
        "unanswered": _eval_summary[0] if _eval_summary else 0,
        "asked": _eval_summary[1] if _eval_summary else 0,
        "unit": _eval_summary[2] if _eval_summary else None,
        "incomplete_reason": _eval_summary[3] if _eval_summary else None,
        "chunks": chunks,
        "scope": scope,
        "findings": list(kept),
        "history_dropped": history_dropped,
        "refuted": list(refuted),
        "calls": list(calls),
        "minutes": minutes,
        "decision": decision,
        "doc_verdicts": eval_verdicts,
        "status": status,
        "hunt_failures": list(hunt_failures),
        "verify_failures": list(verify_failures),
        "hunt_skipped": list(hunt_skipped),
        "deduped": int(deduped_count),
        "hunt_mode": _effective_hunt_mode,
        "questions": list(questions_list),
        "probe_failures": list(probe_failures),
        "probe_skipped": list(probe_skipped),
    }
