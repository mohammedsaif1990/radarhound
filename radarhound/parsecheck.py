"""A changed file that does not parse (#494, no model call).

A review can read a file, report defects in it and not see that none of it
loads: a line break typed into a quoted string ends the whole script. Each
changed file is checked where a checker is at hand: Python is compiled by
this interpreter, JavaScript goes to ``node --check`` when node is installed.
Nothing of the file is run. A file that is new, or loaded before, and does
not load now is a finding. One whose older text did not load or could not be
checked, and a new Python 2 file, are only named, as is every file that is
left unchecked. Where a project states no minimum Python, only an error of
every version is a finding: the file may be written for a newer one.
"""

from __future__ import annotations

import io
import os
import platform
import re
import subprocess
import sys
import tempfile
import tokenize
import warnings

from .router import is_docs_file
from .structure import _only_code, _show_text

_PYTHON = (".py", ".pyw")
_JAVASCRIPT = (".js", ".cjs", ".mjs")
#: A longer file is generated or vendored.
_MAX_CHARS = 1_000_000
#: JSX (a closing or a self-closing tag) or a decorator in code: a dialect
#: that node cannot read.
_DIALECT = re.compile(r"(?m)</[A-Za-z>]|/>|^\s*@[A-Za-z_$]")
#: Files under these folders, or of a template, may be broken on purpose.
_SAMPLES = re.compile(
    r"(?i)(?:^|/)(?:fixtures?|testdata|test_data|__snapshots__|samples?"
    r"|examples?|templates?)/|\{\{")
#: What no newer Python accepts either.
_EVERY_PYTHON = (
    "unterminated ", "was never closed", "unmatched ", "unexpected indent",
    "unindent does not match", "expected an indented block", "expected ':'",
    "outside function", "outside loop", "not properly in loop",
    "Missing parentheses in call to")
#: What Python 3 says about a statement of Python 2.
_PYTHON2 = ("Missing parentheses in call to",
            "exception types must be parenthesized")
#: Where a project says which Python it needs.
_PYTHON_STATED = ("pyproject.toml", "setup.cfg", "setup.py")
_MINIMUM = r"\s*=\s*[\"']?[^\"'\n]*?(?:>=|~=|==|\^|~|>)\s*3\.(\d+)"
_NEEDS_PYTHON = re.compile(
    r"(?m)^\s*(?:requires-python|python_requires)" + _MINIMUM)
#: Poetry states it in the table of the project's own dependencies: the same
#: line in another table is of a development environment.
_POETRY_PYTHON = re.compile(
    r"(?m)^\[tool\.poetry\.dependencies\].*\n(?:(?!\[).*\n)*?python" + _MINIMUM)
_NEEDS_NODE = re.compile(
    r"\"engines\"\s*:\s*\{[^}]*?\"node\"\s*:\s*\""
    r"\s*(?:>=|\^|~|>|=)?\s*v?(\d+)")
#: What a file that Git LFS keeps holds in Git: not its text.
_LFS = b"version https://git-lfs.github.com/spec/"
_NODE_LINE = re.compile(r"(?:script\.cjs|module\.mjs):(\d+)")
_NODE_MESSAGE = re.compile(r"(?m)^(SyntaxError: .+?)\r?$")


class _Unchecked(Exception):
    """The checker could not run: the file is neither fine nor broken."""


class _Dialect(_Unchecked):
    """JSX, Flow or a decorator, which node does not read."""


def _node(root):
    """The node of ``PATH``, or None. No relative folder and no folder of the
    reviewed checkout is searched: a file of the change must not be run."""
    name = "node.exe" if os.name == "nt" else "node"
    inside = os.path.normcase(os.path.realpath(str(root))) + os.sep
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        path = os.path.join(folder, name)
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            continue
        if not os.path.normcase(os.path.realpath(path)).startswith(inside):
            return path
    return None


def _python_error(data):
    """``(line, message)`` when Python cannot load ``data``, else None. It is
    compiled, never run: a ``return`` outside a function parses and still
    does not load. The bytes are read as the file's own coding line says."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(data, "<changed file>", "exec", dont_inherit=True)
    except SyntaxError as exc:
        return (exc.lineno or 1, "SyntaxError: %s" % exc.msg)
    except (ValueError, RecursionError, MemoryError) as exc:
        raise _Unchecked("Python gave %s" % type(exc).__name__)
    return None


def _node_env():
    return {key: value for key, value in os.environ.items()
            if key.upper() != "NODE_OPTIONS"}


def _node_version(node):
    """``v20.1.0`` of ``node``, or "" when it does not say."""
    try:
        done = subprocess.run(
            [node, "--version"], cwd=tempfile.gettempdir(), env=_node_env(),
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("ascii", "replace").strip()


def _node_error(node, path, data):
    """``(line, message)`` when node reads ``data`` neither as a script nor
    as a module, else None. The file is checked, never run."""
    names = ["script.cjs", "module.mjs"]
    if path.endswith(".cjs"):
        names = names[:1]
    elif path.endswith(".mjs"):
        names = names[1:]
    errors = []
    try:
        # A scanner that holds the file must not cost the answer.
        with tempfile.TemporaryDirectory(
                prefix="rh-parse-", ignore_cleanup_errors=True) as folder:
            for name in names:
                with open(os.path.join(folder, name), "wb") as handle:
                    handle.write(data.removeprefix(b"\xef\xbb\xbf"))
                done = subprocess.run(
                    [node, "--check", name], cwd=folder, env=_node_env(),
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                if done.returncode == 0:
                    return None
                errors.append(done.stderr.decode("utf-8", "replace"))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise _Unchecked("`node --check` gave %s" % type(exc).__name__)
    # A file with an import or an export is meant as a module. One that a
    # comment or a string holds, and ``import(...)``, do not make it one.
    code = _only_code(data.decode("utf-8", "replace"), js=True)
    module = re.search(r"(?m)^\s*(?:import\b(?!\s*\()|export\b)", code)
    error = errors[-1] if module else errors[0]
    # Node prints the source line first: its own message is the last one.
    line, messages = _NODE_LINE.search(error), _NODE_MESSAGE.findall(error)
    if not messages:
        raise _Unchecked("`node --check` failed without a syntax error")
    return (int(line.group(1)) if line else 1, messages[-1])


def _blob(root, sha, path):
    """The bytes of the regular file ``path`` at ``sha``, or None. The blob
    of a symbolic link is only its target, not the text of a file."""
    from . import gitutil

    try:
        entry = gitutil.run(["ls-tree", sha, "--", path], cwd=root).split()
    except Exception:
        return None
    if not entry or entry[0] not in ("100644", "100755"):
        return None
    done = subprocess.run(["git", "cat-file", "blob", entry[2]],
                          cwd=str(root), capture_output=True)
    return done.stdout if done.returncode == 0 else None


def _not_utf8(path, data):
    """True when ``data`` is not UTF-8 and nothing in the file says how to
    read it: a Python file may name its coding."""
    if path.lower().endswith(_PYTHON):
        try:
            coding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
            if not coding.startswith("utf-8"):
                return False
        except SyntaxError:
            pass
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _checker(path, node, version):
    """``(check, name of the checker)`` for ``path``, or None."""
    lower = path.lower()
    if lower.endswith(_PYTHON):
        return _python_error, "Python %s" % platform.python_version()
    if lower.endswith(_JAVASCRIPT) and node:
        def check(data):
            text = data.decode("utf-8", "replace")
            if "@flow" in text or _DIALECT.search(_only_code(text, js=True)):
                raise _Dialect("JSX, Flow or a decorator")
            return _node_error(node, lower, data)
        return check, "`node --check` of Node %s" % (version or "(unknown)")
    return None


def parse_findings(root, scope, cfg=None):
    """``(findings, notes)`` for the changed files that do not parse."""
    files = [item for item in getattr(scope, "files", None) or []
             if item.status != "D"]
    node = _node(root)
    findings, notes = [], []
    paths = [item.path.lower() for item in files]
    # An older checker would refuse syntax that the project may use.
    skip, version, stated = (), "", []
    if not node and any(path.endswith(_JAVASCRIPT) for path in paths):
        notes.append("JavaScript files were not parsed: node is not installed")
    if any(path.endswith(_PYTHON) for path in paths):
        stated = [int(minor) for name in _PYTHON_STATED
                  for text in [_show_text(root, scope.head_sha, name)]
                  for pattern in (_NEEDS_PYTHON, _POETRY_PYTHON)
                  for minor in pattern.findall(text)]
    if node and any(path.endswith(_JAVASCRIPT) for path in paths):
        version = _node_version(node)
        need = _NEEDS_NODE.search(
            _show_text(root, scope.head_sha, "package.json"))
        have = re.match(r"v(\d+)", version)
        if need and not (have and int(have.group(1)) >= int(need.group(1))):
            skip += _JAVASCRIPT
            notes.append(
                "JavaScript files were not parsed: the project needs Node %s, "
                "this node is %s" % (need.group(1), version or "unknown"))
    dialects = []
    for item in files:
        checker = _checker(item.path, node, version)
        if not checker or item.path.lower().endswith(skip):
            continue
        check, name = checker
        data = _blob(root, scope.head_sha, item.path)
        if not data:
            continue
        if data.startswith(_LFS):
            notes.append(
                "%s: syntax not checked (a Git LFS pointer)" % item.path)
            continue
        if len(data.decode("utf-8", "replace")) > _MAX_CHARS:
            notes.append("%s: syntax not checked (over %d characters)"
                         % (item.path, _MAX_CHARS))
            continue
        try:
            error = check(data)
            if error is None:
                continue
        except _Dialect:
            dialects.append(item.path)
            continue
        except _Unchecked as exc:
            notes.append("%s: syntax not checked (%s)" % (item.path, exc))
            continue
        # A file in another encoding with no coding line is not judged.
        if _not_utf8(item.path, data):
            notes.append(
                "%s: syntax not checked (the file is not UTF-8)" % item.path)
            continue
        line, message = error
        # An error at the end of a text may name the line after it.
        line = min(line, len(data.splitlines()) or 1)
        # What stood where the diff of the file starts: the base, and in a
        # later review what was reviewed last. A link and a Git LFS
        # pointer are not an earlier text of the file.
        old_path = item.old_path or item.path
        # A renamed file is read as what it was, not as what it is now. A
        # name with no checker leaves no earlier text to read.
        earlier = _checker(old_path, node, version)
        before = []
        for sha in (scope.start_of(item.path),) if earlier else ():
            old = _blob(root, sha, old_path)
            if old is not None and not old.startswith(_LFS):
                before.append(old)
        parsed, unknown = False, None
        for old in before:
            try:
                parsed = parsed or earlier[0](old) is None
            except _Unchecked as exc:
                unknown = exc
        if before and not parsed:
            if unknown:
                notes.append(
                    "%s does not parse (%s, line %d: %s), and the version "
                    "before could not be checked (%s)"
                    % (item.path, name, line, message, unknown))
            else:
                notes.append(
                    "%s does not parse, and did not before this change either "
                    "(%s, line %d: %s)" % (item.path, name, line, message))
            continue
        if not before and any(sign in message for sign in _PYTHON2):
            notes.append(
                "%s does not parse; it looks like Python 2 or a newer Python "
                "(%s, line %d: %s)" % (item.path, name, line, message))
            continue
        if _SAMPLES.search(item.path):
            notes.append(
                "%s does not parse; it looks like a sample or a template "
                "(%s, line %d: %s)" % (item.path, name, line, message))
            continue
        # The review does not read such a path as code.
        if cfg is not None and is_docs_file(item.path, cfg):
            notes.append(
                "%s does not parse; it counts as a document, not as code "
                "(%s, line %d: %s)" % (item.path, name, line, message))
            continue
        # Python 3.7 made names of older Python into keywords, and a newer
        # Python than this one may add syntax.
        newer = bool(stated) and max(stated) > sys.version_info[1]
        if (item.path.lower().endswith(_PYTHON)
                and (not stated or newer or min(stated) < 7)
                and not any(sign in message for sign in _EVERY_PYTHON)):
            if newer:
                why = ("the project needs Python 3.%d, so it may be written "
                       "for a newer one" % max(stated))
            elif stated:
                why = ("the project allows Python 3.%d, so it may be written "
                       "for an older one" % min(stated))
            else:
                why = ("no minimum Python is stated in its root "
                       "pyproject.toml, setup.cfg or setup.py, so it may be "
                       "written for a newer one")
            notes.append("%s does not parse with %s (line %d: %s); %s"
                         % (item.path, name, line, message, why))
            continue
        was = ("The version before this change parses."
               if before else "The file is new.")
        findings.append({
            "file": item.path,
            "line_start": line,
            "line_end": line,
            "severity": "Critical",
            "kind": "code",
            "verdict": "CONFIRMED",
            "origin": "introduced",
            "stakes": "users",
            "visible": True,
            "likelihood": "common",
            "cost": "quick",
            "call": "fix now",
            "title": "This file does not parse: %s" % message,
            "trigger": "Loading or running %s." % item.path,
            "body": "%s stops at line %d with \"%s\", so nothing in the file "
                    "runs. %s" % (name, line, message, was),
            "evidence": ["%s:%d" % (item.path, line)],
            "no_model": True,
        })
    if dialects:
        shown = ", ".join(dialects[:5])
        if len(dialects) > 5:
            shown += " and %d more" % (len(dialects) - 5)
        notes.append(
            "syntax not checked in %s (JSX, Flow or a decorator, which "
            "`node --check` does not read)" % shown)
    return findings, notes
