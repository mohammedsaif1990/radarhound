"""A Worker's entry file that exports a plain value (#450, no model call).

The Workers runtime reads every named export of the entry module as a
handler or a class. A string, number or boolean there stops the server from
starting, and neither the type check nor a dry run sees it, so this is read
from the text.
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib

from . import gitutil
from .structure import _only_code, _show_text

_CONFIGS = ("wrangler.toml", "wrangler.json", "wrangler.jsonc")
_SOURCE = (".js", ".mjs", ".jsx", ".ts", ".mts", ".tsx")
#: A comma before a closing bracket, which a JSONC config may hold.
_TRAILING_COMMA = re.compile(r",(?=\s*[}\]])")
_NUMBER = r"-?\d[\d_.]*(?:e\d+)?"
_VALUE = (
    r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`"""
    r"|%s(?:[ \t]*\*[ \t]*%s)*|true|false)" % (_NUMBER, _NUMBER))
#: A named export that is a string, a number or a boolean, and nothing more.
_EXPORT = re.compile(
    r"^export[ \t]+(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)"
    r"(?:[ \t]*:[^=\n]+)?[ \t]*=\s*" + _VALUE +
    r"(?:[ \t]+as[ \t]+const)?[ \t\r]*(?=;|//|$)", re.MULTILINE)


def _mains(path, text):
    """The ``main`` of the config ``text`` of the file ``path`` and of each of
    its environments; nothing for a text that cannot be read."""
    try:
        if path.endswith(".toml"):
            data = tomllib.loads(text)
        else:
            data = json.loads(_TRAILING_COMMA.sub(
                "", _only_code(text, js=True, strings=True)))
        tables = [data] + list((data.get("env") or {}).values())
    except (ValueError, AttributeError):
        return []
    return [table["main"] for table in tables
            if isinstance(table, dict) and isinstance(table.get("main"), str)]


def _entries(root, sha):
    """The entry files that the Worker configs at ``sha`` name."""
    listing = gitutil.run(
        ["ls-tree", "-r", "--name-only", "-z", sha], cwd=root)
    entries = set()
    for path in listing.split("\0"):
        if posixpath.basename(path) not in _CONFIGS:
            continue
        for main in _mains(path, _show_text(root, sha, path)):
            entries.add(posixpath.normpath(
                posixpath.join(posixpath.dirname(path), main)))
    return entries


def _plain_exports(text):
    """``{name: line}`` of the plain values that ``text`` exports."""
    code = _only_code(text, js=True)  # no comment and no string
    return {match.group(1): text.count("\n", 0, match.start()) + 1
            for match in _EXPORT.finditer(
                _only_code(text, js=True, strings=True))
            if code.startswith("export", match.start())}


def entry_export_findings(root, scope):
    """One finding for each plain value that the change adds to the exports
    of a Worker's entry file, or that a file holds which the change makes
    the entry file."""
    files = getattr(scope, "files", None) or []
    changed = {item.path: item for item in files
               if item.status != "D" and item.path.endswith(_SOURCE)}
    if not changed and not any(
            posixpath.basename(item.path) in _CONFIGS for item in files):
        return []
    entries = _entries(root, scope.head_sha)
    old_entries = _entries(root, scope.base_sha) if entries else set()
    findings = []
    for path in sorted(entries):
        item = changed.get(path)
        old = (item.old_path if item else None) or path
        before = {}  # a file that was no entry: every value is new to it
        if old in old_entries:
            if item is None:
                continue
            before = _plain_exports(_show_text(root, scope.base_sha, old))
        now = _plain_exports(_show_text(root, scope.head_sha, path))
        for name, line in now.items():
            if name in before:
                continue
            findings.append({
                "file": path,
                "line_start": line,
                "line_end": line,
                "severity": "Major",
                "kind": "code",
                "verdict": "CONFIRMED",
                "origin": "introduced",
                "stakes": "none",
                "visible": True,
                "likelihood": "common",
                "cost": "quick",
                "call": "fix now",
                "title": "The Worker will not start: its entry file exports "
                         "%s as a plain value" % name,
                "trigger": "Starting the Worker with this file as its main.",
                "body": "The Workers runtime takes every named export of the "
                        "entry module for a handler or a class, so a string, "
                        "number or boolean stops the server from starting. "
                        "The type check and a dry run do not see it. Move "
                        "%s to another module and import it here." % name,
                "evidence": ["export of %s" % name, path],
                "no_model": True,
            })
    return findings
