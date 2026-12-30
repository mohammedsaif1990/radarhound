"""Predict the source-text tests a change will break (B24, no model call).

Many tests read a production source file as TEXT and assert on it
(``assertThat(host).contains("...")``). When a change edits that text,
the test goes red at build time. This check is plain text, so it is
exact and needs no model call.

``stale_text_pins(root, scope, cfg)`` returns one finding dict per
stale string pin: a ``.contains("<lit>")`` whose literal is in the
base text but not in the head (watched) text, or a
``.doesNotContain("<lit>")`` whose literal is absent at base but
present at head. A ``.contains`` inside ``assertFalse(...)`` or
``that(...).isFalse()`` is a pin of the second kind (#367).

JavaScript and TypeScript tests are read too (#71):
``src.includes("...")`` and ``expect(src).toContain("...")``, when ``src``
is the text of a changed file (``readFileSync`` and its relatives).
"""

from __future__ import annotations

import posixpath
import re

#: Set to a note string when the candidate-file cap stops the scan,
#: else None. Read by ``run_review`` after the call so the info dict
#: can carry it. Reset on every call.
last_cap_note = None

#: ``.contains("...")`` / ``.doesNotContain("...")`` with a plain
#: ``"..."`` literal (escaped chars allowed inside).
_PIN_RE = re.compile(r"\.(contains|doesNotContain)\(\"((?:[^\"\\]|\\.)*)\"\)")

#: The test files that are read as JavaScript (#71).
_JS_EXTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
_JS_STRING = r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)"""
_JS_PIN_RE = re.compile(
    r"\.(includes?|toContain|contain)\(\s*" + _JS_STRING + r"\s*,?\s*\)",
    re.S)
#: The inside of a regular expression; a slash in brackets does not end it.
_JS_REGEX_BODY = r"(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+"
#: What is no code: a template may go over several lines, and a slash
#: after one of these characters opens a regular expression (28, 5b and
#: 7b are the three opening brackets).
_JS_NO_CODE_RE = re.compile(
    _JS_STRING + r"|//[^\n]*|/\*.*?\*/"
    r"|(?<=[\x28\x5b\x7b,=:!&|?;\n])[ \t]*/(?![/*])" + _JS_REGEX_BODY + "/", re.S)
#: A call that gives the text of a file, at the start of an expression. A
#: read from another object than ``fs`` (an archive, a file system in
#: memory) is none.
_JS_READ_RE = re.compile(
    r"\s*(?:await\s+)?(?:(?:(?:node|_)?[fF]s\w*|Deno)\s*\.\s*)?"
    r"(?:promises\s*\.\s*)?read(?:Text)?File(?:Sync)?\s*\(")
#: Where a variable gets another value than that of its declaration: an
#: assignment, a loop, a pattern, a parameter.
_JS_REBOUND = (
    r"(?<![\w$.])%(name)s(?:\s*(?:\+|&&|\|\||\?\?)?=(?!=)|\s+(?:of|in)\b)"
    r"|(?:\{|(?<![\w$)\]])\[)(?:[^{}\[\]=]*[^{}\[\]=\w$.])?%(name)s\b[^{}\[\]=]*[}\]]\s*=(?!=)"
    r"|\((?:[^()]*[^()\w$.])?%(name)s\b[^()]*\)\s*(?::[^=;{}()]*)?(?:=>|\{)")
#: A condition, which looks like the parameters of a function.
_JS_CONDITION_RE = re.compile(r"\b(?:if|while|switch)\s*\(")
#: What may stand before the first string of a path.
_JS_PATH_CALLS = (r"\s*(?:(?:[\w$]+\.)*(?:join|resolve|fileURLToPath|new\s+URL)"
                    r"\(\s*)*")

_UNESCAPES = {
    '"': '"',
    "'": "'",
    "`": "`",
    "\\": "\\",
    "$": "$",
    "n": "\n",
    "t": "\t",
}
_JS_UNESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
                   "v": "\v", "0": "\0", "\n": ""}
_JS_ESCAPE_RE = re.compile(
    r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})"
    r"|u\{0*([0-9a-fA-F]{1,5})\}|(.))", re.S)


def _basename(path):
    """Return the file name of a repo-relative path."""
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


def _unescape(raw):
    """Unescape ``\\\"``, ``\\\\``, ``\\$``, ``\\n`` and ``\\t``."""
    out = []
    idx = 0
    while idx < len(raw):
        char = raw[idx]
        if char == "\\" and idx + 1 < len(raw) and raw[idx + 1] in _UNESCAPES:
            out.append(_UNESCAPES[raw[idx + 1]])
            idx += 2
            continue
        out.append(char)
        idx += 1
    return "".join(out)


def _js_unescape(raw):
    """The value of a JavaScript string."""
    def char(match):
        number = match[1] or match[2] or match[3]
        return (chr(int(number, 16)) if number
                else _JS_UNESCAPES.get(match[4], match[4]))
    # Two escapes can stand for one character.
    return _JS_ESCAPE_RE.sub(char, raw).encode(
        "utf-16", "surrogatepass").decode("utf-16", "replace")


def _has_unescaped_dollar(raw):
    """True when ``raw`` holds a Kotlin ``$`` template (B24).

    A ``$`` preceded by an escape (``\\$``) is a literal dollar; any
    other ``$`` starts a template, and such literals are skipped.
    """
    idx = 0
    while idx < len(raw):
        char = raw[idx]
        if char == "\\":
            idx += 2
            continue
        if char == "$":
            return True
        idx += 1
    return False


def _show_text(root, sha, path):
    """Return ``git show <sha>:<path>`` text, or ``""`` on failure."""
    from . import gitutil

    try:
        return gitutil.run(["show", "%s:%s" % (sha, path)], cwd=root)
    except Exception:
        return ""


def _names_file(test, text, path):
    """True when a string literal in ``text``, the text of the test file
    ``test``, ends with the name of ``path``."""
    return any(_basename(path) + quote in text
                 for quote in ("\"'`" if test.endswith(_JS_EXTS) else '"'))


def _js_file_read(subject, text, code, pos):
    """The file whose text ``subject`` is at ``pos``: ``(start, path)``,
    or None. ``start`` is "test" for a path from the folder of the test
    file, "run" for one from the folder that the tests run in, and "" when
    a variable holds the folders before ``path``.

    ``subject`` is a read call, or a variable declared as one. A text that
    is cut or changed after the read gives None, and so does a variable that
    may have another value at ``pos``. ``code`` is ``_only_code(text)``.
    """
    if _IDENT_RE.match(subject):
        # A declaration whose block ends before ``pos`` is another variable.
        starts = [match.end() for match in re.finditer(
            r"\b(?:const|let|var)\s+%s\s*(?::\s*\w+\s*)?=(?!=)" % subject,
            code[:pos]) if not 0 <= _bracket(code, match.end(), 1) < pos]
        if not starts or re.search(
                _JS_REBOUND % {"name": subject},
                _JS_CONDITION_RE.sub(" ", code[starts[-1]:pos])):
            return None
        text, code = text[starts[-1]:], code[starts[-1]:]
    else:
        text, code = subject, _only_code(subject, True)
    read = _JS_READ_RE.match(code)
    end = _bracket(code, read.end(), 1) if read else -1
    if end < 0 or re.match(
            r"(?:\s*\.\s*toString\([^()]*\))*\s*(?!\.\s*toString\()[.?\[(+]",
            code[end + 1:]):
        return None
    text, code = text[read.end():end], code[read.end():end]
    parts = [match for match in _JS_NO_CODE_RE.finditer(text) if match[1]]
    while parts and "." not in _basename(parts[-1][1][1:-1]):
        parts.pop()  # the encoding
    if not parts:
        return None
    lead = code[:parts[0].start()]
    start = ""
    of_test = r"(?:__dirname|import\.meta\.dirname)\s*,\s*|(?<=URL.)\s*"
    if re.fullmatch(r"\s*(?:(?:\w+\.)*fileURLToPath\(\s*)?"
                    r"(?:require|import\.meta)\.resolve\(\s*", lead):
        first = parts[0][1][1:]
        if re.search(r"\bpaths\b", code) or not first.startswith(
                (".", "${__dirname}/")):
            return None  # another folder, or a file of a package
        start = "test" if first[0] == "." else "run"
    elif re.fullmatch(_JS_PATH_CALLS + "(?:" + of_test + ")", lead) and (
            "URL(" not in lead or "import.meta.url" in code):
        start = "test"
    elif re.fullmatch(_JS_PATH_CALLS + r"(?:process\.cwd\(\)\s*,\s*)?", lead):
        start = "run"
    path = ""
    for number, part in enumerate(parts):
        if number:
            gap = code[parts[number - 1].end():part.start()].strip()
            if gap[:1] != "," or gap[-1:] != ",":
                return None
            if gap != ",":  # a folder in a variable
                start = path = ""
        path += "/" + part[1][1:-1]
    if start == "run" and path.startswith("/${__dirname}/"):
        start, path = "test", path[len("/${__dirname}"):]
    if "${" in path:
        start, path = "", re.sub(r".*\$\{[^/]*", "", path, flags=re.S)
    return start, posixpath.normpath(path.lstrip("/"))


def _js_path(read, test, paths):
    """Which of ``paths`` the test file ``test`` reads, or None; ``read``
    is what ``_js_file_read`` gives. A path from the folder of the test is
    exact. Of any other only the end is sure, so just one file may end with
    it, or just one that lies next to or above the test when the path is
    from the folder that the tests run in."""
    if read is None:
        return None
    start, path = read
    if start == "test":
        fits = [posixpath.normpath(posixpath.join(
            posixpath.dirname(test), path))]
    else:
        end = "/" + re.sub(r"^(?:\.\./)+", "", path)
        fits = [item for item in paths if ("/" + item).endswith(end)]
        if start == "run" and len(fits) > 1:
            fits = [item for item in fits
                    if test.startswith(item[:len(item) - len(end) + 1])]
    return fits[0] if len(fits) == 1 and fits[0] in paths else None


def _pin_lines(text, js):
    """Yield ``(line number, line, offset, matches)``: the assertions of a
    test file and the offset of their positions in ``text``."""
    if js:
        lines = text.split("\n")
        for match in _JS_PIN_RE.finditer(text):
            number = text.count("\n", 0, match.start()) + 1
            yield number, lines[number - 1], 0, [match]
        return
    offset = 0
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        if '"""' not in line:
            yield number, line, offset, _PIN_RE.finditer(line)
        offset += len(line)


def _collect_pins(test_text):
    """Yield ``(line_number, method, literal, raw_line)`` per assertion.

    Only assertions on one line with a plain ``"..."`` literal; lines
    holding a raw ``\"\"\"`` string are skipped, as is any literal
    with an unescaped ``$`` template. ``literal`` is unescaped.
    """
    pins = []
    for number, line in enumerate(test_text.splitlines(), 1):
        if '"""' in line:
            continue
        for match in _PIN_RE.finditer(line):
            raw = match.group(2)
            if _has_unescaped_dollar(raw):
                continue
            pins.append((number, match.group(1), _unescape(raw), line.strip()))
    return pins


#: Scope-chain step names, longest first so the regex prefers
#: ``substringAfterLast`` over its ``substringAfter`` prefix.
_SCOPE_OP_RE = re.compile(
    r'\.\s*(substringAfterLast|substringBeforeLast|substringAfter|substringBefore)'
    r'\s*\(\s*"((?:[^"\\]|\\.)*)"\s*\)')

_VAL_RE = re.compile(r"^\s*val\s+([A-Za-z_]\w*)\s*=\s*(.*)$")

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")

_LEAD_IDENT_RE = re.compile(r"^([A-Za-z_]\w*)\s*(.*)$", re.DOTALL)


def _parse_ops_rest(suffix):
    """Parse ``.func("lit")...`` into ``[(func, raw, delim)]`` or None.

    Returns None when the remainder is not a clean chain of plain
    literals (non-literal argument, disallowed call, ``$`` template,
    or trailing tokens).
    """
    ops = []
    remaining = suffix.strip()
    if remaining == "":
        return ops
    while True:
        remaining = remaining.lstrip()
        if remaining == "":
            break
        if not remaining.startswith("."):
            return None
        match = _SCOPE_OP_RE.match(remaining)
        if not match:
            return None
        raw = match.group(2)
        if _has_unescaped_dollar(raw):
            return None
        ops.append((match.group(1), raw, _unescape(raw)))
        remaining = remaining[match.end():]
    return ops


def _apply_scope_ops(text, ops):
    """Apply Kotlin substringAfter/Before(-Last) steps to ``text``."""
    cur = text
    for func, _raw, delim in ops:
        if func == "substringAfter":
            idx = cur.find(delim)
            cur = cur[idx + len(delim):] if idx != -1 else cur
        elif func == "substringBefore":
            idx = cur.find(delim)
            cur = cur[:idx] if idx != -1 else cur
        elif func == "substringAfterLast":
            idx = cur.rfind(delim)
            cur = cur[idx + len(delim):] if idx != -1 else cur
        else:  # substringBeforeLast
            idx = cur.rfind(delim)
            cur = cur[:idx] if idx != -1 else cur
    return cur


def _collect_scope_defs(test_text):
    """Split test ``val`` definitions into valid scopes and unknowns.

    Returns ``(valid, unknown)`` where ``valid`` maps a name to
    ``(root, ops, chain_text)`` with ``ops`` resolved through named
    scopes, and ``unknown`` is the set of names whose chain cannot
    be read (non-literal argument or disallowed call).
    """
    raw_defs = {}
    pending_other = {}
    for line in test_text.splitlines():
        match = _VAL_RE.match(line)
        if not match:
            continue
        name, rhs = match.group(1), match.group(2).strip()
        if rhs.endswith(";"):
            rhs = rhs[:-1].strip()
        if '"""' in line:
            lead = _LEAD_IDENT_RE.match(rhs)
            if lead and lead.group(2).strip() != "":
                suffix = rhs[len(lead.group(1)):].strip() if rhs.startswith(lead.group(1)) else lead.group(2).strip()
                if suffix.startswith("."):
                    raw_defs[name] = ("unknown",)
                else:
                    pending_other[name] = lead.group(1)
            continue
        lead = _LEAD_IDENT_RE.match(rhs)
        if not lead:
            continue
        root, _rest = lead.group(1), lead.group(2)
        suffix = rhs[len(root):].strip() if rhs.startswith(root) else lead.group(2).strip()
        if suffix == "":
            continue
        if not suffix.startswith("."):
            pending_other[name] = root
            continue
        ops = _parse_ops_rest(suffix)
        if ops is None or len(ops) == 0:
            raw_defs[name] = ("unknown",)
            continue
        raw_defs[name] = ("valid", root, ops, suffix, rhs)
    valid = {}
    unknown = {name for name, entry in raw_defs.items() if entry[0] == "unknown"}

    def resolve(name, stack):
        if name in valid:
            return valid[name]
        if name in unknown:
            return None
        entry = raw_defs.get(name)
        if entry is None or entry[0] != "valid":
            return None
        _kind, root, ops, suffix, rhs = entry
        if root in stack:
            unknown.add(name)
            return None
        if root in unknown:
            unknown.add(name)
            return None
        if root in raw_defs and raw_defs[root][0] == "valid":
            parent = resolve(root, stack + [name])
            if parent is None:
                unknown.add(name)
                return None
            proot, pops, pchain = parent
            resolved = (proot, list(pops) + list(ops), pchain + suffix)
            valid[name] = resolved
            return resolved
        resolved = (root, list(ops), rhs)
        valid[name] = resolved
        return resolved

    for name in list(raw_defs):
        if raw_defs[name][0] == "valid":
            resolve(name, [])
    for name, root in pending_other.items():
        if name in valid or name in unknown:
            continue
        if root in valid or root in unknown or root in pending_other:
            seen = {name}
            cur = root
            while cur in pending_other and cur not in seen:
                seen.add(cur)
                cur = pending_other[cur]
            if cur in valid or cur in unknown:
                unknown.add(name)
    for name in list(unknown):
        valid.pop(name, None)
    return valid, unknown


#: Strings, characters, `names` and comments: brackets in them do not count.
_NO_CODE_RE = re.compile(
    r'"""(?:.|\n)*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\''
    r"|`[^`\n]*`|//[^\n]*|/\*(?:.|\n)*?\*/")
#: The calls that take the searched text, or a condition about it.
_THAT_RE = re.compile(r"(?:assertT|expectT|t)hat|expect")
_TRUE_RE = re.compile(
    r"(?:XCT)?[Aa]ssert(?:True)?|check|#?require|#expect|ok")
_FALSE_RE = re.compile(r"(?:XCT)?[Aa]ssertFalse")
_IS_BOOL_RE = re.compile(
    r"\)\s*\.\s*(?:is(?:EqualTo\(\s*)?|to(?:Be|Equal|StrictEqual)\(?\s*)"
    r"(true|truthy|false|falsy)\b", re.IGNORECASE)


def _only_code(text, js=False, strings=False):
    """``text`` with every comment blanked, and every string, too, unless
    ``strings``; same length."""
    def blank(match):
        part = match.group()
        if strings and not re.match(r"/[/*]", part):
            return part
        return re.sub(r"[^\n]", " ", part)

    return (_JS_NO_CODE_RE if js else _NO_CODE_RE).sub(blank, text)


def _bracket(code, pos, step):
    """Where the bracket around ``pos`` opens (``step`` -1) or closes (1),
    or -1."""
    inner, outer = (")]}", "([{") if step < 0 else ("([{", ")]}")
    depth = 0
    pos += min(step, 0)
    while 0 <= pos < len(code):
        if code[pos] in outer:
            if not depth:
                return pos
            depth -= 1
        elif code[pos] in inner:
            depth += 1
        pos += step
    return -1


def _name_before(code, pos):
    """``(start, name)`` of the name in front of ``pos``."""
    end = len(code[:pos].rstrip())
    name = re.search(r"#?\w*\Z", code[max(0, end - 100):end]).group()
    return end - len(name), name


def _read_assertion(text, code, start, end):
    """``(wanted, subject)`` of the ``.contains("...")`` at ``start:end``.

    ``wanted`` says whether the test wants the text to be there; it is None
    when the assertion around it cannot be read (an ``if``, a ``val``, a
    condition inside a lambda). ``subject`` is the expression whose text is
    searched. ``text`` has its comments blanked, ``code`` its strings, too
    (``_only_code``).
    """
    pos = start
    wanted = True
    while True:
        close = len(code[:pos].rstrip()) - 1
        called = code[close:close + 1] == ")"
        if called:
            pos = max(0, _bracket(code, close, -1))
        opened = pos
        pos, name = _name_before(code, pos)
        if called and _THAT_RE.fullmatch(name):
            return wanted, text[opened + 1:close].strip()
        before = code[:pos].rstrip()
        if name == "not" and (called or before.endswith(".")):
            wanted = not wanted
        if not name or not before.endswith("."):
            break
        pos = len(before.rstrip(".?!"))
    subject = text[pos:start].strip()
    while code[pos - 1:pos] == "!":
        wanted = not wanted
        pos -= 1
    opened = _bracket(code, pos, -1)
    if (not name or opened < 0
            or code[:pos].rstrip()[-1] not in "({,"
            or code[end:].lstrip()[:1] not in (")", "}", ",")):
        return None, None
    # The "!" of a Rust macro: assert!(...).
    name = _name_before(code[:opened].rstrip("!"), opened)[1]
    if _TRUE_RE.fullmatch(name):
        return wanted, subject
    if _FALSE_RE.fullmatch(name):
        return not wanted, subject
    result = _IS_BOOL_RE.match(code, _bracket(code, end, 1))
    if result and _THAT_RE.fullmatch(name):
        return wanted == (result.group(1)[0] in "tT"), subject
    return None, None


def _resolve_subject(subject, valid, unknown):
    """Classify an ``assertThat`` subject.

    Returns ``("scoped", ops, chain)``, ``("whole",)`` (keep B24's
    whole-text check), or ``("skip",)`` (unknown scope: no finding).
    """
    stripped = subject.strip()
    if _IDENT_RE.match(stripped):
        if stripped in unknown:
            return ("skip",)
        if stripped in valid:
            _root, ops, chain = valid[stripped]
            return ("scoped", ops, chain)
        return ("whole",)
    lead = _LEAD_IDENT_RE.match(stripped)
    if not lead:
        return ("whole",)
    root = lead.group(1)
    suffix = stripped[len(root):].strip() if stripped.startswith(root) else lead.group(2).strip()
    if suffix == "" or not suffix.startswith("."):
        return ("whole",)
    ops = _parse_ops_rest(suffix)
    if ops is None or len(ops) == 0:
        return ("skip",)
    if root in unknown:
        return ("skip",)
    if root in valid:
        _proot, pops, pchain = valid[root]
        return ("scoped", list(pops) + list(ops), pchain + suffix)
    return ("scoped", list(ops), stripped)


#: Source extensions that mark a string literal as a file read (B29).
_SOURCE_EXTS = (".kt", ".java", ".kts", ".xml", ".py", ".php")

#: Plain ``"..."`` literals (escaped chars allowed inside).
_LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _collect_val_files(test_text):
    """Map test ``val`` names to the source basename they read (B29).

    For every ``val NAME = RHS`` line, when RHS holds a string
    literal ending in a source extension, ``NAME`` maps to that
    literal's basename (the last one when several). Plain aliases
    (``val b = a``) and scoped chains
    (``val s = a.substringAfter(...)``) follow their root name;
    a cycle maps to nothing.
    """
    direct = {}
    alias = {}
    for line in test_text.splitlines():
        match = _VAL_RE.match(line)
        if not match:
            continue
        name, rhs = match.group(1), match.group(2).strip()
        if rhs.endswith(";"):
            rhs = rhs[:-1].strip()
        lits = [
            m.group(1) for m in _LITERAL_RE.finditer(rhs)
            if m.group(1).endswith(_SOURCE_EXTS)]
        if lits:
            direct[name] = _basename(_unescape(lits[-1]))
            continue
        lead = _LEAD_IDENT_RE.match(rhs)
        if not lead:
            continue
        root = lead.group(1)
        if _IDENT_RE.match(rhs.strip()):
            alias[name] = root
            continue
        suffix = (rhs[len(root):].strip() if rhs.startswith(root)
                  else lead.group(2).strip())
        if suffix.startswith(".") or suffix.startswith("("):
            alias[name] = root
    try:
        valid, _unknown = _collect_scope_defs(test_text)
    except Exception:
        valid = {}

    def resolve_root(cur, seen):
        while cur not in direct:
            if cur in seen:
                return None
            seen.add(cur)
            if cur in valid:
                cur = valid[cur][0]
                continue
            if cur in alias:
                cur = alias[cur]
                continue
            return None
        return cur

    for name in list(alias):
        if name in direct:
            continue
        target = resolve_root(alias[name], {name})
        if target is not None:
            direct[name] = direct[target]
    for name, entry in list(valid.items()):
        if name in direct:
            continue
        target = resolve_root(entry[0], {name})
        if target is not None:
            direct[name] = direct[target]
    return direct


def _subject_file(subject, val_files, valid_scopes):
    """Return the basename the assert subject reads, or None (B29)."""
    stripped = subject.strip()
    if not stripped:
        return None
    if _IDENT_RE.match(stripped):
        if stripped in val_files:
            return val_files[stripped]
        if stripped in valid_scopes:
            return val_files.get(valid_scopes[stripped][0])
        lits = [
            m.group(1) for m in _LITERAL_RE.finditer(stripped)
            if m.group(1).endswith(_SOURCE_EXTS)]
        if lits:
            return _basename(_unescape(lits[-1]))
        return None
    lead = _LEAD_IDENT_RE.match(stripped)
    if not lead:
        return None
    root = lead.group(1)
    rest = (stripped[len(root):].strip() if stripped.startswith(root)
            else lead.group(2).strip())
    if rest.startswith("."):
        if root in val_files:
            return val_files[root]
        if root in valid_scopes:
            return val_files.get(valid_scopes[root][0])
        return None
    lits = [
        m.group(1) for m in _LITERAL_RE.finditer(stripped)
        if m.group(1).endswith(_SOURCE_EXTS)]
    if lits:
        return _basename(_unescape(lits[-1]))
    return None


def _names_in(code):
    """The names ``code`` uses, without those after a dot."""
    return set(re.findall(r"(?<![\w.])[A-Za-z_]\w*", code))


def _expression_start(code, end):
    """Where the call chain that ends at ``end`` starts."""
    while True:
        pos = len(code[:end].rstrip())
        while code[pos - 1:pos] in (")", "]", "}"):
            pos = len(code[:max(0, _bracket(code, pos - 1, -1))].rstrip())
        pos = _name_before(code, pos)[0]
        before = code[:pos].rstrip()
        if not before.endswith("."):
            return pos
        end = len(before.rstrip(".?!"))


def _expression_end(text, code, pos):
    """Where the expression at ``pos`` ends: at the end of a line, outside
    brackets, that the next line does not go on. ``text`` and ``code`` as for
    ``_read_assertion``."""
    pos += len(text[pos:]) - len(text[pos:].lstrip())
    while pos < len(code) and code[pos] not in ";)]}":
        if code[pos] == "\n" and not (
                text[:pos].rstrip().endswith(tuple("+-=.,:&|"))
                or re.match(r"\s*(?:\?*[.:]|[+&|]|else\b)", code[pos:])):
            break
        if code[pos] in "([{":
            pos = _bracket(code, pos + 1, 1)
            if pos < 0:
                return len(code)
        pos += 1
    return pos


# These run their block once, on the value itself: no loop.
_ONE_VALUE = ("let", "also", "use", "run", "apply", "takeIf", "takeUnless")


def _loop_source(code, opened):
    """``(names, start, end)`` of the block that opens at ``opened``: the
    names it gives to the items of ``code[start:end]``, a list it loops over
    or the value a lambda is called on. The parameters of a function come from
    nowhere (0, 0). No names when it is none of these."""
    if code[opened] != "{":
        return set(), 0, 0
    head = re.split(r"\bfun\b", re.split(r"[{}]", code[:opened])[-1])
    after = _bracket(head[-1], head[-1].find("(") + 1, 1)
    if head[1:] and "=" not in head[-1][after:]:
        return _names_in(head[-1]), 0, 0
    pos = len(code[:opened].rstrip())
    if code[pos - 1:pos] == ")":
        start = _bracket(code, pos - 1, -1)
        head = re.match(r"(.*?)(?:\bin\b|:)", code[start + 1:pos - 1], re.S)
        if head and _name_before(code, start)[1] == "for":
            return _names_in(head[1]), start + 1 + head.end(), pos - 1
        return set(), 0, 0
    pos, called = _name_before(code, pos)
    before = code[:pos].rstrip()
    names = re.match(r"\s*([\w\s,:()?<>.]*?)->", code[opened + 1:])
    # The value of these two is "this"; "it" is still that of a block outside.
    if not before.endswith(".") or not names and called in ("run", "apply"):
        return set(), 0, 0
    end = len(before.rstrip(".?!"))
    return (_names_in(names[1]) if names else {"it"},
            _expression_start(code, end), end)


def _in_function(code, pos):
    """Whether ``pos`` stands in a block, other than the body of a class."""
    opened = _bracket(code, pos, -1)
    return opened >= 0 and not re.search(
        r"\b(?:class|object|interface)\b",
        re.split(r"[{}]", code[:opened])[-1])


def _block_files(subject, text, code, pos, known):
    """The base names of the files whose text ``subject`` at ``pos`` can be:
    all that it names, that the blocks around it give to its names (a
    ``val``, or the list that a loop goes over), or that the one ``val`` of
    such a name outside a function does. None when nothing says it, an empty
    set when the subject comes from a loop whose files cannot be read.
    ``text`` and ``code`` as for ``_read_assertion``; ``known`` are the base
    names of the changed files, which can end in anything."""
    def files(part):
        names = {_basename(_unescape(match[1]))
                 for match in _LITERAL_RE.finditer(part)}
        return {name for name in names
                if name in known or name.endswith(_SOURCE_EXTS)}

    found = files(subject)

    names = _names_in(_only_code(subject))
    vals = [(match.start(), match[1], match.end())
            for match in re.finditer(r"\bval\s+(\w+)[^=\n]*=(?!=)", code)]
    looped = False
    while True:
        opened = _bracket(code, pos, -1)
        near = [val for val in vals if opened < val[0] < pos
                and val[1] in names and _bracket(code, val[0], -1) == opened]
        if near:
            pos, name, start = near[-1]
            bound, end = {name}, _expression_end(text, code, start)
        elif opened < 0:
            break
        else:
            pos = opened
            bound, start, end = _loop_source(code, opened)
            if not bound & names:
                continue
            looped = looped or end > 0 and _name_before(
                code, opened)[1] not in _ONE_VALUE
        found |= files(text[start:end])
        names = (names - bound) | _names_in(code[start:end])
    vals = [val for val in vals
            if val[1] in names and not _in_function(code, val[0])]
    every = [name for _start, name, _end in vals]
    for _start, name, start in vals:
        if every.count(name) == 1:
            found |= files(text[start:_expression_end(text, code, start)])
    return found or (set() if looped else None)


def _grep_candidate_paths(root, head_sha, basenames):
    """Run one ``git grep`` for the watched basenames.

    Returns the raw path list, ``[]`` on no match (exit 1), or None
    when the caller should keep the per-file path.
    """
    from . import gitutil

    args = ["grep", "-l", "-F"]
    for name in basenames:
        for quote in "\"'`":
            args += ["-e", name + quote]
    args += [head_sha, "--"]
    try:
        out = gitutil.run(args, cwd=root)
    except Exception as exc:
        if getattr(exc, "returncode", None) == 1:
            return []
        return None
    prefix = head_sha + ":"
    paths = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(prefix):
            path = line[len(prefix):].strip()
        else:
            path = line
        if path:
            paths.append(path)
    return paths


def stale_text_pins(root, scope, cfg):
    """Return stale source-text pin findings (B24).

    Changed non-test source files (not deleted) give the watched
    basenames; candidate tests are head files matching ``test_globs``
    whose head text names one of those basenames inside a string
    literal. At most ``structure_pins_max_files`` candidates are
    examined; over the cap the scan stops and ``last_cap_note`` is
    set. Returns ``[]`` when ``structure_pins`` is off.
    """
    global last_cap_note
    last_cap_note = None
    try:
        if not bool(getattr(cfg, "structure_pins", True)):
            return []
    except Exception:
        return []
    try:
        max_files = int(getattr(cfg, "structure_pins_max_files", 300))
    except (TypeError, ValueError):
        max_files = 300
    if max_files < 0:
        max_files = 0
    from . import gitutil
    from . import router as router_mod

    base_sha = scope.base_sha
    head_sha = scope.head_sha
    changed = []
    for item in list(getattr(scope, "files", []) or []):
        try:
            status = getattr(item, "status", "M")
        except Exception:
            status = "M"
        if status == "D":
            continue
        try:
            path = item.path
        except Exception:
            continue
        try:
            if router_mod.is_test_file(path, cfg):
                continue
        except Exception:
            continue
        changed.append(item)
    if not changed:
        return []
    basenames = []
    for item in changed:
        name = _basename(item.path)
        if name and name not in basenames:
            basenames.append(name)
    grep_paths = _grep_candidate_paths(root, head_sha, basenames)
    head_texts = {}
    examined = []
    capped = False
    if grep_paths is None:
        try:
            listing = gitutil.run(
                ["ls-tree", "-r", "--name-only", head_sha], cwd=root)
        except Exception:
            return []
        candidates = []
        for path in listing.splitlines():
            path = path.strip()
            if not path:
                continue
            try:
                if not router_mod.is_test_file(path, cfg):
                    continue
            except Exception:
                continue
            candidates.append(path)
        for path in candidates:
            if len(examined) >= max_files:
                capped = True
                break
            text = _show_text(root, head_sha, path)
            head_texts[path] = text
            if any(_names_file(path, text, name) for name in basenames):
                examined.append(path)
        if capped:
            last_cap_note = (
                "structure pins: stopped after %d of %d candidate test "
                "files (structure_pins_max_files=%d)"
                % (max_files, len(candidates), max_files))
    else:
        hits = []
        for path in grep_paths:
            try:
                if not router_mod.is_test_file(path, cfg):
                    continue
            except Exception:
                continue
            hits.append(path)
        for path in hits:
            if len(examined) >= max_files:
                capped = True
                break
            text = _show_text(root, head_sha, path)
            head_texts[path] = text
            if any(_names_file(path, text, name) for name in basenames):
                examined.append(path)
        if capped:
            last_cap_note = (
                "structure pins: stopped after %d of %d candidate test "
                "files (structure_pins_max_files=%d)"
                % (max_files, len(hits), max_files))
    watched = {}
    for item in changed:
        watched[item.path] = _show_text(root, head_sha, item.path)
    base = {}
    for item in changed:
        try:
            status = getattr(item, "status", "M")
        except Exception:
            status = "M"
        if status == "A":
            base[item.path] = ""
            continue
        try:
            old = getattr(item, "old_path", None) or item.path
        except Exception:
            old = item.path
        base[item.path] = _show_text(root, base_sha, old)
    findings = []
    tracked = None
    for path in examined:
        text = head_texts[path]
        js = path.endswith(_JS_EXTS)
        named = [item for item in changed
                   if _names_file(path, text, item.path)]
        if not named:
            continue
        watched_text = "\n".join(watched[item.path] for item in named)
        base_text = "\n".join(base[item.path] for item in named)
        try:
            valid_scopes, unknown_scopes = _collect_scope_defs(text)
        except Exception:
            valid_scopes, unknown_scopes = {}, set()
        try:
            val_files = _collect_val_files(text)
        except Exception:
            val_files = {}
        code = _only_code(text, js)
        words = _only_code(text, js, strings=True)
        for number, line, line_start, matches in _pin_lines(text, js):
            for pin_match in matches:
                raw = pin_match.group(2)
                method = pin_match.group(1)
                if js:
                    if raw[0] == "`" and "${" in raw:
                        continue
                    raw, method = raw[1:-1], "contains"
                elif _has_unescaped_dollar(raw):
                    continue
                literal = _js_unescape(raw) if js else _unescape(raw)
                if literal not in base_text and literal not in watched_text:
                    continue
                raw_line = line.strip()
                pin_start = line_start + pin_match.start()
                if code[pin_start] != ".":
                    continue  # in a comment
                wanted, subject = _read_assertion(
                    words, code, pin_start, line_start + pin_match.end())
                if method == "contains":
                    if wanted is None:
                        continue
                    if not wanted:
                        method = "doesNotContain"
                if subject is None or js:
                    scope_kind = ("whole",)
                else:
                    try:
                        scope_kind = _resolve_subject(
                            subject, valid_scopes, unknown_scopes)
                    except Exception:
                        scope_kind = ("whole",)
                if scope_kind[0] == "skip":
                    continue
                pin_named = named
                pin_watched = watched_text
                pin_base = base_text
                if subject is not None:
                    try:
                        if js:
                            tracked = tracked or gitutil.run(
                                ["ls-tree", "-r", "--name-only", "-z",
                                 head_sha], cwd=root).split("\0")
                            target = _js_path(_js_file_read(
                                subject, text, code, pin_start),
                                path, tracked)
                        else:
                            target = _block_files(
                                subject, words, code, pin_start,
                                {_basename(item.path) for item in named})
                            if target is None:
                                name = _subject_file(
                                    subject, val_files, valid_scopes)
                                target = {name} if name else None
                    except Exception:
                        target = None
                    if js and target is None:
                        continue  # not the text of a file
                    if target is not None:
                        narrowed = [
                            item for item in named
                            if (item.path == target if js
                                else _basename(item.path) in target)]
                        if not narrowed:
                            continue
                        pin_named = narrowed
                        pin_watched = "\n".join(
                            watched[item.path] for item in narrowed)
                        pin_base = "\n".join(
                            base[item.path] for item in narrowed)
                if scope_kind[0] == "scoped":
                    _ops, chain = scope_kind[1], scope_kind[2]
                    scoped_base = _apply_scope_ops(pin_base, _ops)
                    scoped_head = _apply_scope_ops(pin_watched, _ops)
                    if method == "contains":
                        if (literal not in scoped_base
                                or literal in scoped_head):
                            continue
                        blamed = None
                        for item in pin_named:
                            try:
                                s_base = _apply_scope_ops(
                                    base[item.path], _ops)
                                s_head = _apply_scope_ops(
                                    watched[item.path], _ops)
                            except Exception:
                                continue
                            if (literal in s_base
                                    and literal not in s_head):
                                blamed = item
                                break
                        if blamed is None:
                            blamed = pin_named[0]
                        verb = "contains"
                        trigger = ("The change removed this text from %s"
                                   % _basename(blamed.path))
                    else:
                        if (literal in scoped_base
                                or literal not in scoped_head):
                            continue
                        blamed = None
                        for item in pin_named:
                            try:
                                s_base = _apply_scope_ops(
                                    base[item.path], _ops)
                                s_head = _apply_scope_ops(
                                    watched[item.path], _ops)
                            except Exception:
                                continue
                            if (literal not in s_base
                                    and literal in s_head):
                                blamed = item
                                break
                        if blamed is None:
                            blamed = pin_named[0]
                        verb = "no"
                        trigger = ("The change added this text to %s"
                                   % _basename(blamed.path))
                    short = literal[:80]
                    base_body = (
                        'The test asserts .%s("%s"), but %s (%s). '
                        'Expected literal: "%s".'
                        % (method, short,
                           trigger[0].lower() + trigger[1:],
                           blamed.path, literal))
                    findings.append({
                        "file": path,
                        "line_start": number,
                        "line_end": number,
                        "severity": "Major",
                        "kind": "test",
                        "verdict": "CONFIRMED",
                        "origin": "introduced",
                        "stakes": "none",
                        "visible": True,
                        "likelihood": "common",
                        "cost": "quick",
                        "call": "fix now",
                        "title": (
                            'Source-text test will fail: %s:%d expects %s "%s" '
                            "in %s (scoped)" % (path, number, verb, short,
                                                 _basename(blamed.path))),
                        "trigger": trigger,
                        "evidence": [raw_line, blamed.path],
                        "body": base_body + " Scope: %s." % (
                            " ".join(chain.split())[:120]),
                        "structure_pin": True,
                    })
                    continue
                if method == "contains":
                    if literal not in pin_base or literal in pin_watched:
                        continue
                    blamed = None
                    for item in pin_named:
                        if (literal in base[item.path]
                                and literal not in watched[item.path]):
                            blamed = item
                            break
                    if blamed is None:
                        blamed = pin_named[0]
                    verb = "contains"
                    trigger = ("The change removed this text from %s"
                               % _basename(blamed.path))
                else:
                    if literal in pin_base or literal not in pin_watched:
                        continue
                    blamed = None
                    for item in pin_named:
                        if (literal not in base[item.path]
                                and literal in watched[item.path]):
                            blamed = item
                            break
                    if blamed is None:
                        blamed = pin_named[0]
                    verb = "no"
                    trigger = ("The change added this text to %s"
                               % _basename(blamed.path))
                short = literal[:80]
                findings.append({
                    "file": path,
                    "line_start": number,
                    "line_end": number,
                    "severity": "Major",
                    "kind": "test",
                    "verdict": "CONFIRMED",
                    "origin": "introduced",
                    "stakes": "none",
                    "visible": True,
                    "likelihood": "common",
                    "cost": "quick",
                    "call": "fix now",
                    "title": (
                        'Source-text test will fail: %s:%d expects %s "%s" '
                        "in %s" % (path, number, verb, short,
                                   _basename(blamed.path))),
                    "trigger": trigger,
                    "evidence": [raw_line, blamed.path],
                    "body": (
                        'The test asserts .%s("%s"), but %s (%s). '
                        'Expected literal: "%s".'
                        % (method, short,
                           trigger[0].lower() + trigger[1:],
                           blamed.path, literal)),
                    "structure_pin": True,
                })
    findings.sort(key=lambda finding: (
        str(finding.get("file", "")), int(finding.get("line_start", 0))))
    return findings
