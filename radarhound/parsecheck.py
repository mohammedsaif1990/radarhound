"""A changed file that does not parse (#494, no model call).

A review can read a file, report defects in it and not see that none of it
loads: a line break typed into a quoted string ends the whole script. Each
changed file is parsed where a checker is at hand: Python by this
interpreter, JavaScript by ``node --check`` when node is installed. A file
that parsed before and does not now is a finding. One that did not parse
before either is only named: it may be in a dialect the checker cannot read.
"""

from __future__ import annotations

import ast
import os
import platform
import re
import subprocess
import sys
import tempfile
import warnings

from .structure import _only_code, _show_text

_PYTHON = (".py", ".pyw")
_JAVASCRIPT = (".js", ".cjs", ".mjs")
#: A longer file is generated or vendored.
_MAX_CHARS = 1_000_000
#: JSX (a closing or a self-closing tag) or a decorator in code: a dialect
#: that node cannot read.
_DIALECT = re.compile(r"(?m)</[A-Za-z>]|/>|^\s*@[A-Za-z_$]")
#: Files under these folders may be broken on purpose.
_SAMPLES = re.compile(r"(?i)(?:^|/)(?:fixtures?|testdata|__snapshots__)/")
_NEEDS = re.compile(
    r"(?m)^\s*requires-python\s*=\s*[\"'][^\"'\n]*?(?:>=|~=|==)\s*3\.(\d+)")
_NODE_LINE = re.compile(r"(?:script\.cjs|module\.mjs):(\d+)")
_NODE_MESSAGE = re.compile(r"(?m)^(SyntaxError: .+?)\r?$")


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


def _python_error(text):
    """``(line, message)`` when Python cannot parse ``text``, else None."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(text.lstrip("\ufeff"))
    except SyntaxError as exc:
        return (exc.lineno or 1, "SyntaxError: %s" % exc.msg)
    except (ValueError, RecursionError, MemoryError):
        return None
    return None


def _node_error(node, path, text):
    """``(line, message)`` when node reads ``text`` neither as a script nor
    as a module, else None. The file is checked, never run."""
    names = ["script.cjs", "module.mjs"]
    if path.endswith(".cjs"):
        names = names[:1]
    elif path.endswith(".mjs"):
        names = names[1:]
    env = {key: value for key, value in os.environ.items()
           if key.upper() != "NODE_OPTIONS"}
    errors = []
    try:
        with tempfile.TemporaryDirectory(prefix="rh-parse-") as folder:
            for name in names:
                with open(os.path.join(folder, name), "w", encoding="utf-8",
                          newline="") as handle:
                    handle.write(text.lstrip("\ufeff"))
                done = subprocess.run(
                    [node, "--check", name], cwd=folder, env=env,
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                if done.returncode == 0:
                    return None
                errors.append(done.stderr.decode("utf-8", "replace"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    # A file with an import or an export is meant as a module.
    module = re.search(r"(?m)^\s*(?:import|export)\b", text)
    error = errors[-1] if module else errors[0]
    line, message = _NODE_LINE.search(error), _NODE_MESSAGE.search(error)
    if not message:
        return None  # node failed for another reason
    return (int(line.group(1)) if line else 1, message.group(1))


def _checker(path, node):
    """``(check, name of the checker)`` for ``path``, or None."""
    lower = path.lower()
    if lower.endswith(_PYTHON):
        return _python_error, "Python %s" % platform.python_version()
    if lower.endswith(_JAVASCRIPT) and node:
        def check(text):
            if "@flow" in text or _DIALECT.search(_only_code(text, js=True)):
                return None
            return _node_error(node, lower, text)
        return check, "`node --check`"
    return None


def parse_findings(root, scope):
    """``(findings, notes)`` for the changed files that do not parse."""
    files = [item for item in getattr(scope, "files", None) or []
             if item.status != "D"]
    node = _node(root)
    findings, notes = [], []
    # An older interpreter would refuse syntax that the project may use.
    needs = _NEEDS.search(_show_text(root, scope.head_sha, "pyproject.toml"))
    older = bool(needs) and int(needs.group(1)) > sys.version_info[1]
    if older and any(item.path.lower().endswith(_PYTHON) for item in files):
        notes.append(
            "Python files were not parsed: the project needs Python 3.%s, "
            "radarhound runs on %s"
            % (needs.group(1), platform.python_version()))
    for item in files:
        checker = _checker(item.path, node)
        if not checker or (older and item.path.lower().endswith(_PYTHON)):
            continue
        check, name = checker
        text = _show_text(root, scope.head_sha, item.path)
        if not text or len(text) > _MAX_CHARS:
            continue
        error = check(text)
        if error is None:
            continue
        line, message = error
        # What stood at the start of this review's range, or at its base.
        before = [old for old in (
            _show_text(root, sha, item.old_path or item.path)
            for sha in (scope.range_from, scope.base_sha)) if old]
        if before and all(check(old) is not None for old in before):
            notes.append(
                "%s does not parse, and did not before this change either "
                "(%s, line %d: %s)" % (item.path, name, line, message))
            continue
        if _SAMPLES.search(item.path):
            notes.append(
                "%s does not parse; it is under a folder of samples "
                "(%s, line %d: %s)" % (item.path, name, line, message))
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
    return findings, notes
