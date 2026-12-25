"""Related code pack: the code a changed line depends on (B6).

Every hunt task for a code chunk carries, under a fixed char budget,
the code its changed lines depend on, chosen by deterministic rules
from the head snapshot; the same inputs always give the same pack.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2, "R4": 3, "R5": 4}

CODE_GLOBS = [
    "*.kt",
    "*.kts",
    "*.java",
    "*.php",
    "*.py",
    "*.js",
    "*.ts",
    "*.tsx",
    "*.go",
    "*.jsx",
    "*.mjs",
    "*.cjs",
    "*.rb",
    "*.cs",
    "*.rs",
    "*.swift",
    "*.c",
    "*.h",
    "*.cc",
    "*.cpp",
    "*.hpp",
    "*.scala",
    "*.dart",
    "*.m",
    "*.mm",
    "*.vue",
    "*.svelte",
]

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_WORD_RE = re.compile(r"\b([A-Za-z_]\w*)\b")
_DOT_FIELD_RE = re.compile(r"\.([A-Za-z_]\w*)(?!\s*\()")
_ASSIGN_NAME_RE = re.compile(r"\b([A-Za-z_]\w*)\s*=(?!=)")
_ASSIGN_LINE_RE = re.compile(
    r"^\s*(?:(?:val|var|let|const)\s+)?\$?(\w+)\s*=(?!=)")


@dataclass
class Item:
    rule: str
    path: str
    start: int
    end: int
    symbol: str = ""


@dataclass
class Pack:
    text: str
    items: list
    stats: dict


def _ext_of(path):
    text = str(path).replace("\\", "/")
    base = text.rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return "." + base.rsplit(".", 1)[-1].lower()


def _start_pattern(ext):
    if ext in (".kt", ".kts"):
        return re.compile(r"^\s*(?:\w+\s+)*fun\s+\w*")
    if ext == ".java":
        return re.compile(r"^\s*.*\(.*[{(]\s*$")
    if ext == ".php":
        return re.compile(r"^\s*(?:\w+\s+)*function\s+\w*")
    if ext == ".py":
        return re.compile(r"^\s*(?:async\s+)?def\s+\w+")
    if ext in (".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs"):
        return re.compile(
            r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\b"
            r"|^\s*[\w$]+\s*\([^()]*\)\s*\{\s*$")
    if ext == ".go":
        return re.compile(r"^\s*func\b")
    return None


def _is_java_start(line):
    stripped = line.strip()
    if not stripped or "(" not in stripped:
        return False
    for kw in ("if", "for", "while", "switch", "catch", "return"):
        if stripped == kw or stripped.startswith(kw + " ") or \
                stripped.startswith(kw + "("):
            return False
    return stripped.endswith("{") or stripped.endswith("(")


def _is_start_line(line, ext):
    pat = _start_pattern(ext)
    if pat is None:
        return False
    if ext == ".java":
        if not pat.match(line):
            return False
        return _is_java_start(line)
    return bool(pat.match(line))


def _indent_of(line):
    stripped = line.lstrip(" \t")
    return len(line) - len(stripped)


def _func_name_from_start(line, ext):
    text = line.strip()
    match = re.search(r"\bfun\s+(?:<[^>]*>\s*)?(\w+)", text)
    if match:
        return match.group(1)
    match = re.search(r"\bfunction\s+(\w+)", text)
    if match:
        return match.group(1)
    match = re.search(r"\bdef\s+(\w+)", text)
    if match:
        return match.group(1)
    match = re.search(r"\bfunc\s+(?:\([^)]*\)\s*)?(\w+)", text)
    if match:
        return match.group(1)
    match = re.search(r"\bfunction\s*(\w+)?", text)
    if match and match.group(1):
        return match.group(1)
    match = re.match(r"\s*([\w$]+)\s*\(.*\)\s*\{\s*$", line)
    if match:
        return match.group(1)
    words = re.findall(r"[A-Za-z_]\w*", text)
    if words:
        return words[0]
    return ""


def _strip_for_braces(line):
    out = []
    index = 0
    quote = None
    while index < len(line):
        char = line[index]
        if quote is not None:
            if char == "\\" and index + 1 < len(line):
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("\"", "'"):
            quote = char
            index += 1
            continue
        if char == "/" and index + 1 < len(line) and \
                line[index + 1] == "/":
            break
        out.append(char)
        index += 1
    return "".join(out)


def _old_brace_end(lines, start):
    total = len(lines)
    stripped = _strip_for_braces(lines[start - 1])
    depth = stripped.count("{") - stripped.count("}")
    if depth <= 0:
        depth = 0
        end = start
        for cur in range(start + 1, total + 1):
            chunk = _strip_for_braces(lines[cur - 1])
            depth += chunk.count("{") - chunk.count("}")
            if depth <= 0:
                end = cur
                break
            end = cur
        if depth > 0:
            end = total
        return end
    end = total
    for cur in range(start + 1, total + 1):
        chunk = _strip_for_braces(lines[cur - 1])
        depth += chunk.count("{") - chunk.count("}")
        if depth <= 0:
            end = cur
            break
    return end


def _expression_end(lines, start, start_indent):
    total = len(lines)
    end = total
    for cur in range(start + 1, total + 1):
        text = lines[cur - 1]
        if text.strip() == "":
            continue
        if _indent_of(text) <= start_indent:
            end = cur - 1
            break
    return end


def _function_end(lines, start, ext):
    total = len(lines)
    start_text = lines[start - 1]
    start_indent = _indent_of(start_text)
    symbol = _func_name_from_start(start_text, ext) or ""
    if ext == ".py":
        return (_expression_end(lines, start, start_indent), symbol)
    stripped_start = _strip_for_braces(start_text)
    if "(" not in stripped_start:
        return (_old_brace_end(lines, start), symbol)
    depth = 0
    found_open = False
    close_line = None
    close_col = None
    for lineno in range(start, total + 1):
        stripped = _strip_for_braces(lines[lineno - 1])
        if not found_open:
            try:
                pos = stripped.index("(")
            except ValueError:
                continue
            found_open = True
            depth = 1
            for idx in range(pos + 1, len(stripped)):
                char = stripped[idx]
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        close_line = lineno
                        close_col = idx
                        break
            if close_line is not None:
                break
            continue
        for idx, char in enumerate(stripped):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    close_line = lineno
                    close_col = idx
                    break
        if close_line is not None:
            break
    if close_line is None:
        return (_old_brace_end(lines, start), symbol)
    limit = min(total, close_line + 10)
    for lineno in range(close_line, limit + 1):
        stripped = _strip_for_braces(lines[lineno - 1])
        begin = close_col + 1 if lineno == close_line else 0
        segment = stripped[begin:]
        brace_pos = segment.find("{")
        eq_pos = segment.find("=")
        if brace_pos == -1 and eq_pos == -1:
            continue
        if brace_pos != -1 and (eq_pos == -1 or brace_pos < eq_pos):
            brace_col = begin + brace_pos
            depth = 0
            for idx in range(brace_col, len(stripped)):
                if stripped[idx] == "{":
                    depth += 1
                elif stripped[idx] == "}":
                    depth -= 1
                    if depth == 0:
                        return (lineno, symbol)
            for following in range(lineno + 1, total + 1):
                chunk = _strip_for_braces(lines[following - 1])
                for char in chunk:
                    if char == "{":
                        depth += 1
                    elif char == "}":
                        depth -= 1
                        if depth == 0:
                            return (following, symbol)
            return (total, symbol)
        end = total
        for cur in range(lineno + 1, total + 1):
            text = lines[cur - 1]
            if text.strip() == "":
                continue
            if _indent_of(text) <= start_indent:
                end = cur - 1
                break
        return (end, symbol)
    return (close_line, symbol)


def enclosing(lines, lo, hi, ext, fun_cap=160, window=30):
    total = len(lines)
    if total <= 0:
        return (1, 0, "", True)
    lo = max(1, min(lo, total))
    hi = max(1, min(hi, total))
    if lo > hi:
        lo, hi = hi, lo
    for cur in range(lo, 0, -1):
        if _is_start_line(lines[cur - 1], ext):
            try:
                end, symbol = _function_end(lines, cur, ext)
            except Exception:
                continue
            if end >= hi:
                return (cur, end, symbol, False)
            continue
    return (max(1, lo - window),
            min(total, hi + window), "", True)


_STOP_CACHE = None


def load_stop_words():
    global _STOP_CACHE
    if _STOP_CACHE is not None:
        return _STOP_CACHE
    from . import bundled
    words = set()
    try:
        text = bundled.text("related_stop.txt")
    except OSError:
        _STOP_CACHE = words
        return words
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        words.add(line.strip())
    _STOP_CACHE = words
    return words


def _parse_diff_ranges(diff_text):
    ranges = []
    current = None
    for raw in (diff_text or "").splitlines():
        if raw.startswith("@@"):
            match = _HUNK_RE.match(raw)
            if not match:
                current = None
                continue
            start = int(match.group(1))
            count_raw = match.group(2)
            if count_raw is None:
                count = 1
            else:
                count = int(count_raw)
            if count == 0:
                anchor = max(1, start)
                current = {"lo": anchor, "hi": anchor,
                           "added": [], "removed": []}
            else:
                current = {"lo": start, "hi": start + count - 1,
                           "added": [], "removed": []}
            ranges.append(current)
            continue
        if current is None:
            continue
        if raw.startswith("+++") or raw.startswith("---"):
            continue
        if raw.startswith("+"):
            current["added"].append(raw[1:])
        elif raw.startswith("-"):
            current["removed"].append(raw[1:])
    return ranges


def _is_grep_empty_error(exc):
    try:
        code = getattr(exc, "returncode", None)
    except Exception:
        code = None
    if code is not None:
        try:
            stderr = getattr(exc, "stderr", "") or ""
        except Exception:
            stderr = ""
        return code == 1 and str(stderr).strip() == ""
    try:
        stderr = getattr(exc, "stderr", "") or ""
    except Exception:
        stderr = ""
    message = str(exc) if exc is not None else ""
    return "exit 1" in message and str(stderr).strip() == ""


def _parse_grep_output(output, head_sha):
    hits = []
    for raw in (output or "").splitlines():
        line = raw.rstrip("\n")
        if not line:
            continue
        if head_sha and line.startswith(str(head_sha) + ":"):
            line = line[len(str(head_sha)) + 1:]
        parts = line.split(":", 2)
        if len(parts) < 3:
            continue
        path_text = parts[0].replace("\\", "/").strip()
        try:
            lineno = int(parts[1].strip())
        except (TypeError, ValueError):
            continue
        hits.append((path_text, lineno, parts[2]))
    hits.sort(key=lambda item: (item[0], item[1], item[2]))
    return hits


def _changed_mentions(changed_lines, symbol):
    if not symbol:
        return 0
    pattern = re.compile(r"\b" + re.escape(symbol) + r"\b")
    count = 0
    for text in changed_lines or []:
        if pattern.search(text or ""):
            count += 1
    return count


def _empty_stats():
    return {"items": 0, "chars": 0, "files": 0, "dropped": 0,
            "by_rule": {}, "symbols": [], "errors": [],
            "grep_calls": 0}


def _cfg_int(cfg, name, default):
    try:
        value = getattr(cfg, name, default)
        return int(value)
    except (TypeError, ValueError):
        return default


def _cfg_bool(cfg, name, default=True):
    try:
        value = getattr(cfg, name, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes"):
                return True
            if lowered in ("false", "0", "no"):
                return False
        return bool(value)
    except Exception:
        return default


def build_pack(root, head_sha, range_from, chunk_files, cfg, git=None,
                 starts=None):
    """``starts`` names the files whose diff starts elsewhere than at
    ``range_from`` (see ``scope.Scope``)."""
    from . import gitutil as gitutil_mod
    from . import router as router_mod

    if not head_sha or not range_from:
        return Pack(text="", items=[],
                    stats={"errors": ["no head"], "grep_calls": 0})
    try:
        if not _cfg_bool(cfg, "related_code", False):
            return Pack(text="", items=[], stats=_empty_stats())
    except Exception:
        pass
    max_chars = _cfg_int(cfg, "related_max_chars", 60000)
    fun_cap = _cfg_int(cfg, "related_fun_cap", 160)
    fun_full = _cfg_int(cfg, "related_fun_full", 60)
    fun_ctx = _cfg_int(cfg, "related_fun_ctx", 12)
    window = _cfg_int(cfg, "related_window", 30)
    max_symbols = _cfg_int(cfg, "related_symbols", 14)
    per_symbol = _cfg_int(cfg, "related_hits_per_symbol", 6)
    max_hits = _cfg_int(cfg, "related_max_hits", 60)
    if fun_cap <= 0:
        fun_cap = 160
    if fun_full <= 0:
        fun_full = 60
    if fun_ctx < 0:
        fun_ctx = 12
    if window < 0:
        window = 30
    if max_chars <= 0:
        max_chars = 60000
    if git is None:
        def _default_git(args):
            return gitutil_mod.run(list(args), cwd=root)
        git = _default_git
    code_files = []
    for path in list(chunk_files or []):
        text_path = str(path).replace("\\", "/")
        try:
            if router_mod.is_docs_file(text_path, cfg):
                continue
        except Exception:
            pass
        try:
            if router_mod.is_test_file(text_path, cfg):
                continue
        except Exception:
            pass
        code_files.append(text_path)
    code_files.sort(key=lambda item: (item, len(item)))
    if not code_files:
        return Pack(text="", items=[], stats=_empty_stats())
    show_cache = {}

    def _show(path_text):
        if path_text in show_cache:
            return show_cache[path_text]
        out = git(["show", "%s:%s" % (head_sha, path_text)])
        lines = str(out or "").splitlines()
        show_cache[path_text] = lines
        return lines

    errors = []
    per_file = {}
    r1_cands = []
    r2_cands = []
    global_changed = []
    changed_by_path = {}
    r1_names = set()
    seq = 0
    end_cache = {}

    def _cached_end(path_text, lines, start, ext):
        key = (path_text, start)
        if key in end_cache:
            return end_cache[key]
        end, sym = _function_end(lines, start, ext)
        end_cache[key] = (end, sym)
        return (end, sym)

    def _enclosing_cached(path_text, lines, lo, hi, ext):
        total = len(lines)
        if total <= 0:
            return (1, 0, "", True)
        lo = max(1, min(lo, total))
        hi = max(1, min(hi, total))
        if lo > hi:
            lo, hi = hi, lo
        for cur in range(lo, 0, -1):
            if _is_start_line(lines[cur - 1], ext):
                try:
                    end, sym = _cached_end(path_text, lines, cur, ext)
                except Exception:
                    continue
                if end >= hi:
                    return (cur, end, sym, False)
                continue
        return (max(1, lo - window),
                min(total, hi + window), "", True)
    for path_text in code_files:
        try:
            diff_text = git(["diff", "-U0",
                             "%s..%s" % ((starts or {}).get(
                                 path_text, range_from), head_sha),
                             "--", path_text])
        except Exception as exc:
            errors.append("diff %s: %s" % (path_text, exc))
            continue
        ranges = _parse_diff_ranges(diff_text or "")
        if not ranges:
            continue
        try:
            lines = _show(path_text)
        except Exception:
            continue
        total = len(lines)
        if total <= 0:
            continue
        ext = _ext_of(path_text)
        file_changed = []
        for entry in ranges:
            file_changed.extend(entry.get("added") or [])
            file_changed.extend(entry.get("removed") or [])
        global_changed.extend(file_changed)
        changed_by_path[path_text] = [(e["lo"], e["hi"]) for e in ranges]
        per_file[path_text] = {"lines": lines, "ext": ext,
                               "ranges": ranges}
        for entry in ranges:
            lo = entry["lo"]
            hi = entry["hi"]
            try:
                fstart, fend, sym, is_window = _enclosing_cached(
                    path_text, lines, lo, hi, ext)
            except Exception as exc:
                errors.append("R1 %s: %s" % (path_text, exc))
                fstart, fend, sym = None, None, ""
                continue
            if fstart is None:
                continue
            fstart = max(1, min(fstart, total))
            fend = max(1, min(fend, total))
            if fstart > fend:
                fstart, fend = fend, fstart
            if sym:
                r1_names.add(sym)
            if not is_window and (fend - fstart + 1) > fun_full:
                head_end = min(total, fstart + 14)
                r1_cands.append({"rule": "R1", "path": path_text,
                                 "start": fstart, "end": head_end,
                                 "symbol": sym or "", "seq": seq})
                seq += 1
                win_lo = max(fstart, lo - fun_ctx)
                win_hi = min(fend, hi + fun_ctx)
                if win_lo <= win_hi:
                    r1_cands.append({"rule": "R1", "path": path_text,
                                     "start": win_lo, "end": win_hi,
                                     "symbol": sym or "", "seq": seq})
                    seq += 1
            else:
                r1_cands.append({"rule": "R1", "path": path_text,
                                 "start": fstart, "end": fend,
                                 "symbol": sym or "", "seq": seq})
                seq += 1
        for entry in ranges:
            lo = entry["lo"]
            try:
                fstart, fend, _sym, _is_win = _enclosing_cached(
                    path_text, lines, lo, lo, ext)
            except Exception:
                continue
            scope_lo = max(1, fstart)
            scope_hi = min(total, max(fend, lo - 1))
            idents = sorted(set(_WORD_RE.findall(" ".join(
                entry.get("added") or []))))
            for ident in idents:
                if not ident:
                    continue
                found = None
                for cur in range(min(lo - 1, total), scope_lo - 1, -1):
                    if cur < 1:
                        break
                    text = lines[cur - 1]
                    match = _ASSIGN_LINE_RE.match(text)
                    if match and match.group(1) == ident:
                        found = cur
                        break
                if found is not None:
                    end = min(total, found + 3)
                    r2_cands.append({"rule": "R2", "path": path_text,
                                     "start": found, "end": end,
                                     "symbol": ident, "seq": seq})
                    seq += 1
    r1_cands.sort(key=lambda item: (item["path"], item["start"],
                                    item["end"], item["rule"],
                                    item["symbol"], item["seq"]))
    r2_cands.sort(key=lambda item: (item["path"], item["start"],
                                    item["end"], item["rule"],
                                    item["symbol"], item["seq"]))
    stop_words = load_stop_words()
    called = set()
    for text in global_changed:
        for name in _CALL_RE.findall(text or ""):
            if len(name) >= 4 and name not in stop_words:
                called.add(name)
    _camel_re = re.compile(r"^[a-z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*$")
    _quoted_re = re.compile(r'"([^"]+)"')
    _decl_re = re.compile(r"\b(?:val|var|let|const)\s+([A-Za-z_]\w*)")
    _trailing_cache = {}
    field_cands = set()
    declared_names = set()
    for text in global_changed:
        line = text or ""
        for name in _DOT_FIELD_RE.findall(line):
            if len(name) >= 2 and name not in stop_words:
                field_cands.add(name)
        for decl in _decl_re.findall(line):
            declared_names.add(decl)
        for match in _ASSIGN_NAME_RE.finditer(line):
            name = match.group(1)
            if len(name) < 2:
                continue
            prefix = line[:match.end() - 1]
            depth = prefix.count("(") - prefix.count(")")
            accepted = depth > 0
            if not accepted:
                stripped = line.strip()
                pat = _trailing_cache.get(name)
                if pat is None:
                    pat = re.compile(r"^" + re.escape(name) +
                                     r"\s*=.*,$")
                    _trailing_cache[name] = pat
                if pat.match(stripped):
                    accepted = True
            if accepted and name not in stop_words:
                field_cands.add(name)
        for quoted in _quoted_re.findall(line):
            if _camel_re.match(quoted):
                if len(quoted) >= 2 and quoted not in stop_words:
                    field_cands.add(quoted)
    field_names = set(
        name for name in field_cands if name not in declared_names)
    from . import router as _router_mod

    def _is_test(path_text):
        try:
            return bool(_router_mod.is_test_file(path_text, cfg))
        except Exception:
            return False

    _all_candidates = sorted(
        set(called)
        | set(name for name in r1_names if name)
        | set(field_names))
    _grep_map: dict = {name: [] for name in _all_candidates}
    _grep_count: dict = {name: 0 for name in _all_candidates}
    _grep_calls = 0
    _candidate_set = set(_all_candidates)
    _use_pcre = [True]
    _pcre_prefix = "(?<![A-Za-z0-9_])(?:"
    _pcre_suffix = ")(?![A-Za-z0-9_])"

    def _pcre_pattern(_names):
        _ordered = sorted(_names, key=lambda _n: (-len(_n), _n))
        return (_pcre_prefix +
                "|".join(re.escape(_n) for _n in _ordered) +
                _pcre_suffix)

    def _run_grep(_flags, _names, _paths):
        if _use_pcre[0]:
            _pattern = _pcre_pattern(_names)
            _pargs = (["grep"] + list(_flags) + ["-P", _pattern,
                                                head_sha, "--"] +
                      list(_paths))
            try:
                return git(_pargs)
            except Exception as _pex:
                if _is_grep_empty_error(_pex):
                    raise
                errors.append(
                    "grep: -P unavailable, fixed-string fallback")
                _use_pcre[0] = False
        _fargs = ["grep"] + list(_flags) + ["-w", "-F"]
        for _nm in _names:
            _fargs.extend(["-e", _nm])
        _fargs.extend([head_sha, "--"] + list(_paths))
        return git(_fargs)

    for _gi in range(0, len(_all_candidates), 200):
        _group = _all_candidates[_gi:_gi + 200]
        try:
            _grep_calls += 1
            _out = _run_grep(["-h", "-o"], _group, CODE_GLOBS)
        except Exception as _gexc:
            if _is_grep_empty_error(_gexc):
                continue
            errors.append("grep: %s" % _gexc)
            continue
        for _raw in (_out or "").splitlines():
            _line = _raw
            if head_sha and _line.startswith(str(head_sha) + ":"):
                _line = _line[len(str(head_sha)) + 1:]
            _s = _line.strip()
            if _s in _candidate_set:
                _grep_count[_s] = _grep_count.get(_s, 0) + 1

    _incap_names = sorted(
        [n for n in _all_candidates
         if 1 <= _grep_count.get(n, 0) <= max_hits])
    _over_names = sorted(
        [n for n in _all_candidates
         if _grep_count.get(n, 0) > max_hits])

    def _attrib_group(_group, _parsed):
        if not _group:
            return
        _ordered = sorted(_group, key=lambda n: (-len(n), n))
        _alt = "|".join(re.escape(n) for n in _ordered)
        _pat = re.compile(r"(?<![A-Za-z0-9_])(?:" + _alt +
                          r")(?![A-Za-z0-9_])")
        for _hp, _hl, _ht in _parsed:
            _text = _ht or ""
            _found = set()
            for _m in _pat.finditer(_text):
                _found.add(_m.group(0))
            for _nm in _found:
                _grep_map[_nm].append((_hp, _hl, _ht))

    for _gi in range(0, len(_incap_names), 200):
        _group = _incap_names[_gi:_gi + 200]
        try:
            _grep_calls += 1
            _out = _run_grep(["-n"], _group, CODE_GLOBS)
        except Exception as _gexc:
            if _is_grep_empty_error(_gexc):
                continue
            errors.append("grep: %s" % _gexc)
            continue
        _parsed = _parse_grep_output(_out or "", head_sha)
        _attrib_group(_group, _parsed)

    _local_existing = []
    for _p in code_files:
        try:
            _ = _show(_p)
        except Exception:
            continue
        _local_existing.append(_p)

    for _gi in range(0, len(_over_names), 200):
        _group = _over_names[_gi:_gi + 200]
        if not _local_existing:
            continue
        for _pi in range(0, len(_local_existing), 50):
            _pg = _local_existing[_pi:_pi + 50]
            _specs = [":(literal)" + _p for _p in _pg]
            try:
                _grep_calls += 1
                _out = _run_grep(["-n"], _group, _specs)
            except Exception as _gexc:
                if _is_grep_empty_error(_gexc):
                    continue
                errors.append("grep: %s" % _gexc)
                continue
            _parsed = _parse_grep_output(_out or "", head_sha)
            _attrib_group(_group, _parsed)

    def _grep_symbol(symbol):
        return list(_grep_map.get(symbol, []))

    def _inside_changed(path_text, lineno):
        for alo, ahi in changed_by_path.get(path_text, []):
            if alo <= lineno <= ahi:
                return True
        return False

    code_files_set = set(code_files)
    chunk_dirs = set()
    for _p in code_files:
        if "/" in _p:
            chunk_dirs.add(_p.rsplit("/", 1)[0])
        else:
            chunk_dirs.add("")

    def _hit_rank(path_text):
        if path_text in code_files_set:
            return 0
        _d = path_text.rsplit("/", 1)[0] if "/" in path_text else ""
        if _d in chunk_dirs:
            return 1
        return 2

    def _ordered_hits(entries):
        return sorted(entries, key=lambda item: (
            _hit_rank(item[0]),
            1 if _is_test(item[0]) else 0,
            item[0], item[1], item[2]))

    r3_list = []
    try:
        for name in sorted(called):
            weight = _changed_mentions(global_changed, name)
            if name in r1_names:
                weight += 3
            try:
                hits = _grep_symbol(name)
            except Exception as exc:
                errors.append("R3 %s: %s" % (name, exc))
                continue
            total_hits = _grep_count.get(name, 0)
            if total_hits == 0:
                continue
            start_hits = []
            for hit_path, hit_line, hit_text in hits:
                hit_ext = _ext_of(hit_path)
                if not _is_start_line(hit_text or "", hit_ext):
                    continue
                start_hits.append((hit_path, hit_line, hit_text))
            if total_hits > max_hits:
                local_hits = [h for h in start_hits
                              if h[0] in code_files_set]
                if not 1 <= len(local_hits) <= max_hits:
                    continue
                hits_used = len(local_hits)
                use_hits = local_hits
            else:
                hits_used = len(hits)
                use_hits = start_hits
            if not use_hits:
                continue
            bodies = []
            for hit_path, hit_line, _t in use_hits:
                hit_ext = _ext_of(hit_path)
                try:
                    hlines = _show(hit_path)
                except Exception:
                    continue
                if not hlines:
                    continue
                try:
                    fstart, fend, _s, _is_win = _enclosing_cached(
                        hit_path, hlines, hit_line, hit_line, hit_ext)
                except Exception:
                    continue
                fstart = max(1, min(fstart, len(hlines)))
                fend = max(1, min(fend, len(hlines)))
                if fstart > fend:
                    fstart, fend = fend, fstart
                if (fend - fstart + 1) > 60:
                    fend = min(len(hlines), fstart + 59)
                bodies.append((hit_path, fstart, fend))
            bodies = _ordered_hits(bodies)
            bodies = bodies[:per_symbol] if per_symbol > 0 else []
            if not bodies:
                continue
            score = weight / math.sqrt(hits_used) if hits_used else 0.0
            r3_list.append({
                "rule": "R3", "symbol": name, "weight": weight,
                "hits": hits_used, "score": score, "bodies": bodies})
    except Exception as exc:
        errors.append("R3: %s" % exc)
    r4_list = []
    try:
        for name in sorted(r1_names):
            if not name:
                continue
            weight = _changed_mentions(global_changed, name) + 3
            try:
                hits = _grep_symbol(name)
            except Exception as exc:
                errors.append("R4 %s: %s" % (name, exc))
                continue
            total_hits = _grep_count.get(name, 0)
            if total_hits == 0:
                continue
            filtered = []
            for hit_path, hit_line, hit_text in hits:
                if _inside_changed(hit_path, hit_line):
                    continue
                hit_ext = _ext_of(hit_path)
                if _is_start_line(hit_text or "", hit_ext):
                    continue
                filtered.append((hit_path, hit_line, hit_text))
            if total_hits > max_hits:
                local_hits = [h for h in filtered
                              if h[0] in code_files_set]
                if not 1 <= len(local_hits) <= max_hits:
                    continue
                hits_used = len(local_hits)
                use_hits = local_hits
            else:
                hits_used = len(hits)
                use_hits = filtered
            if not use_hits:
                continue
            sites = []
            for hit_path, hit_line, _t in use_hits:
                try:
                    hlines = _show(hit_path)
                except Exception:
                    continue
                if not hlines:
                    continue
                start = max(1, hit_line - 6)
                end = min(len(hlines), hit_line + 6)
                sites.append((hit_path, start, end))
            sites = _ordered_hits(sites)
            sites = sites[:per_symbol] if per_symbol > 0 else []
            if not sites:
                continue
            score = weight / math.sqrt(hits_used) if hits_used else 0.0
            r4_list.append({
                "rule": "R4", "symbol": name, "weight": weight,
                "hits": hits_used, "score": score, "bodies": sites})
    except Exception as exc:
        errors.append("R4: %s" % exc)
    r5_list = []
    try:
        for name in sorted(field_names):
            weight = _changed_mentions(global_changed, name)
            if name in r1_names:
                weight += 3
            try:
                hits = _grep_symbol(name)
            except Exception as exc:
                errors.append("R5 %s: %s" % (name, exc))
                continue
            total_hits = _grep_count.get(name, 0)
            if total_hits == 0:
                continue
            dot_pat = re.compile(r"\." + re.escape(name) +
                                 r"(?!\s*\()")
            assign_pat = re.compile(r"\b" + re.escape(name) +
                                    r"\s*=(?!=)")
            quoted_sub = '"%s"' % name
            filtered = []
            for hit_path, hit_line, hit_text in hits:
                if _inside_changed(hit_path, hit_line):
                    continue
                text = hit_text or ""
                if not dot_pat.search(text) and \
                        not assign_pat.search(text) and \
                        quoted_sub not in text:
                    continue
                filtered.append((hit_path, hit_line, hit_text))
            if total_hits > max_hits:
                local_hits = [h for h in filtered
                              if h[0] in code_files_set]
                if not 1 <= len(local_hits) <= max_hits:
                    continue
                hits_used = len(local_hits)
                use_hits = local_hits
            else:
                hits_used = len(hits)
                use_hits = filtered
            if not use_hits:
                continue
            sites = []
            for hit_path, hit_line, _t in use_hits:
                try:
                    hlines = _show(hit_path)
                except Exception:
                    continue
                if not hlines:
                    continue
                start = max(1, hit_line - 6)
                end = min(len(hlines), hit_line + 6)
                sites.append((hit_path, start, end))
            sites = _ordered_hits(sites)
            sites = sites[:per_symbol] if per_symbol > 0 else []
            if not sites:
                continue
            score = weight / math.sqrt(hits_used) if hits_used else 0.0
            r5_list.append({
                "rule": "R5", "symbol": name, "weight": weight,
                "hits": hits_used, "score": score, "bodies": sites})
    except Exception as exc:
        errors.append("R5: %s" % exc)
    for _lst in (r3_list, r4_list, r5_list):
        _lst.sort(key=lambda entry: (
            -float(entry.get("score") or 0.0),
            entry.get("symbol") or ""))
    taken_entries = []
    _p3 = _p4 = _p5 = 0
    while True:
        if max_symbols >= 0 and len(taken_entries) >= max_symbols:
            break
        _added = False
        if _p3 < len(r3_list):
            if max_symbols < 0 or len(taken_entries) < max_symbols:
                taken_entries.append(r3_list[_p3])
                _added = True
            _p3 += 1
            if max_symbols >= 0 and len(taken_entries) >= max_symbols:
                break
        if _p4 < len(r4_list):
            if max_symbols < 0 or len(taken_entries) < max_symbols:
                taken_entries.append(r4_list[_p4])
                _added = True
            _p4 += 1
            if max_symbols >= 0 and len(taken_entries) >= max_symbols:
                break
        if _p5 < len(r5_list):
            if max_symbols < 0 or len(taken_entries) < max_symbols:
                taken_entries.append(r5_list[_p5])
                _added = True
            _p5 += 1
            if max_symbols >= 0 and len(taken_entries) >= max_symbols:
                break
        if not _added:
            break
    ranked_cands = []
    for entry in taken_entries:
        for hit_path, hit_start, hit_end in entry.get("bodies") or []:
            ranked_cands.append({"rule": entry["rule"],
                                 "path": hit_path,
                                 "start": hit_start, "end": hit_end,
                                 "symbol": entry["symbol"], "seq": seq})
            seq += 1
    candidates = list(r1_cands) + list(r2_cands) + list(ranked_cands)
    by_path = {}
    for cand in candidates:
        by_path.setdefault(cand["path"], []).append(cand)
    merged = []
    for path_text in sorted(by_path):
        group = sorted(by_path[path_text],
                       key=lambda item: (item["start"], item["end"],
                                         RULE_ORDER.get(item["rule"], 9),
                                         item["symbol"], item["seq"]))
        cur = None
        for cand in group:
            if cur is None:
                cur = dict(cand)
                cur["min_seq"] = cand["seq"]
                continue
            if cand["start"] <= cur["end"] + 4:
                cur["end"] = max(cur["end"], cand["end"])
                best = cur
                other = cand
                if RULE_ORDER.get(other["rule"], 9) < RULE_ORDER.get(
                        best["rule"], 9):
                    cur["rule"] = other["rule"]
                    cur["symbol"] = other["symbol"]
                cur["min_seq"] = min(cur.get("min_seq", best["seq"]),
                                     other["seq"])
            else:
                merged.append(cur)
                cur = dict(cand)
                cur["min_seq"] = cand["seq"]
        if cur is not None:
            merged.append(cur)
    _share_r1 = max_chars * 30 // 100
    _share_r2 = max_chars * 10 // 100
    _share_r3 = max_chars * 20 // 100
    _share_r4 = max_chars * 20 // 100
    _share_r5 = max_chars * 20 // 100
    _shares = {"R1": _share_r1, "R2": _share_r2, "R3": _share_r3,
               "R4": _share_r4, "R5": _share_r5}
    _remainder = max_chars - (_share_r1 + _share_r2 + _share_r3 +
                              _share_r4 + _share_r5)
    _shares["R1"] += _remainder
    _rr_file_order = []
    _seen_rr = set()
    for _raw_p in list(chunk_files or []):
        _p = str(_raw_p).replace("\\", "/")
        if _p in code_files_set and _p not in _seen_rr:
            _seen_rr.add(_p)
            _rr_file_order.append(_p)
    for _p in sorted(code_files_set):
        if _p not in _seen_rr:
            _seen_rr.add(_p)
            _rr_file_order.append(_p)
    _by_rule_merged = {"R1": [], "R2": [], "R3": [], "R4": [], "R5": []}
    for _item in merged:
        _r = _item.get("rule")
        if _r in _by_rule_merged:
            _by_rule_merged[_r].append(_item)
    _ordered_by_rule = {}
    for _rule in ("R1", "R2"):
        _items = _by_rule_merged.get(_rule, [])
        _per_file = {}
        for _it in _items:
            _per_file.setdefault(_it["path"], []).append(_it)
        for _plist in _per_file.values():
            _plist.sort(key=lambda _it: (
                _it["start"], _it["end"], _it.get("symbol") or "",
                _it.get("min_seq", 0)))
        _ordered = []
        _max_n = max([len(_v) for _v in _per_file.values()] or [0])
        for _idx in range(_max_n):
            for _f in _rr_file_order:
                _lst = _per_file.get(_f)
                if _lst is not None and _idx < len(_lst):
                    _ordered.append(_lst[_idx])
        _ordered_by_rule[_rule] = _ordered
    for _rule in ("R3", "R4", "R5"):
        _items = sorted(_by_rule_merged.get(_rule, []),
                        key=lambda _it: (
                            _it.get("min_seq", 0), _it["path"],
                            _it["start"], _it["end"],
                            _it.get("symbol") or ""))
        _ordered_by_rule[_rule] = _items
    accepted = []
    accepted_files = set()
    total_chars = 0
    dropped = 0
    file_first_seq = {}
    _rule_used = {"R1": 0, "R2": 0, "R3": 0, "R4": 0, "R5": 0}
    _rule_chars = {"R1": 0, "R2": 0, "R3": 0, "R4": 0, "R5": 0}
    _deferred = []

    def _cost_for(_item):
        _path_text = _item["path"]
        try:
            _hlines = _show(_path_text)
        except Exception:
            return None
        if not _hlines:
            return None
        _start = max(1, min(_item["start"], len(_hlines)))
        _end = max(1, min(_item["end"], len(_hlines)))
        if _start > _end:
            _start, _end = _end, _start
        _cost = 0
        if _path_text not in accepted_files:
            _cost += len("### %s\n" % _path_text)
        _cost += len("%d-%d (%s %s)\n" % (
            _start, _end, _item["rule"], _item.get("symbol") or ""))
        for _lineno in range(_start, _end + 1):
            _cost += len("%d: %s\n" % (_lineno, _hlines[_lineno - 1]))
        return (_cost, _start, _end)

    for _rule in ("R1", "R2", "R3", "R4", "R5"):
        _share = _shares.get(_rule, 0)
        for _item in _ordered_by_rule.get(_rule, []):
            _res = _cost_for(_item)
            if _res is None:
                continue
            _cost, _start, _end = _res
            if _rule_used[_rule] + _cost <= _share:
                _rule_used[_rule] += _cost
                _rule_chars[_rule] += _cost
                total_chars += _cost
                accepted_files.add(_item["path"])
                if _item["path"] not in file_first_seq:
                    file_first_seq[_item["path"]] = _item.get("min_seq", 0)
                accepted.append({"rule": _item["rule"],
                                 "path": _item["path"],
                                 "start": _start, "end": _end,
                                 "symbol": _item.get("symbol") or "",
                                 "seq": _item.get("min_seq", 0)})
            else:
                _deferred.append(_item)
    for _item in _deferred:
        _res = _cost_for(_item)
        if _res is None:
            continue
        _cost, _start, _end = _res
        if total_chars + _cost <= max_chars:
            _rule = _item.get("rule")
            _rule_chars[_rule] = _rule_chars.get(_rule, 0) + _cost
            total_chars += _cost
            accepted_files.add(_item["path"])
            if _item["path"] not in file_first_seq:
                file_first_seq[_item["path"]] = _item.get("min_seq", 0)
            accepted.append({"rule": _item["rule"], "path": _item["path"],
                             "start": _start, "end": _end,
                             "symbol": _item.get("symbol") or "",
                             "seq": _item.get("min_seq", 0)})
        else:
            dropped += 1
    file_order = sorted(accepted_files,
                        key=lambda path_text: (
                            file_first_seq.get(path_text, 0), path_text))
    grouped = {path_text: [] for path_text in file_order}
    for item in accepted:
        grouped[item["path"]].append(item)
    for path_text in file_order:
        grouped[path_text].sort(key=lambda item: (
            item["start"], item["end"], RULE_ORDER.get(item["rule"], 9),
            item["symbol"], item["seq"]))
    lines_out = []
    final_items = []
    for path_text in file_order:
        lines_out.append("### %s\n" % path_text)
        hlines = show_cache.get(path_text) or []
        for item in grouped[path_text]:
            lines_out.append("%d-%d (%s %s)\n" % (
                item["start"], item["end"], item["rule"],
                item.get("symbol") or ""))
            for lineno in range(item["start"], item["end"] + 1):
                text = ""
                if 1 <= lineno <= len(hlines):
                    text = hlines[lineno - 1]
                lines_out.append("%d: %s\n" % (lineno, text))
            final_items.append(Item(rule=item["rule"], path=path_text,
                                    start=item["start"], end=item["end"],
                                    symbol=item.get("symbol") or ""))
    text = "".join(lines_out)
    by_rule = {}
    for item in final_items:
        by_rule[item.rule] = by_rule.get(item.rule, 0) + 1
    taken_symbols = ["%s:%s" % (entry["rule"], entry["symbol"])
                     for entry in taken_entries]
    by_share = {}
    for _rule in ("R1", "R2", "R3", "R4", "R5"):
        by_share[_rule] = [_rule_chars.get(_rule, 0),
                           _shares.get(_rule, 0)]
    stats = {"items": len(final_items), "chars": len(text),
             "files": len(file_order), "dropped": dropped,
             "by_rule": dict(sorted(by_rule.items())),
             "symbols": list(taken_symbols),
             "by_share": dict(sorted(by_share.items())),
             "grep_calls": _grep_calls}
    if errors:
        stats["errors"] = list(errors)
    else:
        stats["errors"] = []
    return Pack(text=text, items=final_items, stats=stats)
