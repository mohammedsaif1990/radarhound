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
_SOURCE = (".js", ".mjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
#: A string, or a comma before a closing bracket, which a JSONC config may
#: hold; a comma inside a string is part of it.
_STRING_OR_COMMA = re.compile(r'''("(?:[^"\\\n]|\\.)*")|,(?=\s*[}\]])''')
#: A number or a bigint, in each way JavaScript writes one.
_NUMBER = (r"[-+]?(?:0[xX][\da-fA-F_]+n?|0[bB][01_]+n?|0[oO][0-7_]+n?"
           r"|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][-+]?\d+)?n?)")
_VALUE = (
    r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`"""
    r"|%s(?:[ \t]*\*[ \t]*%s)*|true|false)" % (_NUMBER, _NUMBER))
#: A named export that is a string, a number or a boolean, and nothing more.
_EXPORT = re.compile(
    r"^export[ \t]+(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)"
    r"(?:[ \t]*:[^=\n]+)?[ \t]*=\s*" + _VALUE +
    r"(?:[ \t]+as[ \t]+const)?[ \t\r]*(?=;|$)"
    # An operator or a bracket on the next line carries the value on.
    r"(?!\s*(?:!=|in\b|instanceof\b|[-+*/%&|^?.(\[<>=`]))", re.MULTILINE)


def _mains(path, text):
    """The ``main`` of the config ``text`` of the file ``path`` and of each of
    its environments; nothing for a text that cannot be read."""
    text = text.lstrip("\ufeff")  # the mark some Windows editors write
    try:
        if path.endswith(".toml"):
            data = tomllib.loads(text)
        else:
            data = json.loads(_STRING_OR_COMMA.sub(
                lambda match: match.group(1) or "",
                _only_code(text, js=True, strings=True)))
        env = data.get("env")
    except (ValueError, AttributeError, RecursionError):
        return []
    tables = [data] + (list(env.values()) if isinstance(env, dict) else [])
    return [table["main"] for table in tables
            if isinstance(table, dict) and isinstance(table.get("main"), str)]


def _entries(root, sha):
    """``{entry file: folder of its config}`` of the Worker configs at
    ``sha``."""
    listing = gitutil.run(
        ["ls-tree", "-r", "--name-only", "-z", sha], cwd=root)
    entries = {}
    for path in listing.split("\0"):
        if posixpath.basename(path) not in _CONFIGS:
            continue
        for main in _mains(path, _show_text(root, sha, path)):
            folder = posixpath.dirname(path)
            entries[posixpath.normpath(posixpath.join(folder, main))] = folder
    return entries


def _plain_exports(text):
    """``{name: line}`` of the plain values that ``text`` exports."""
    text = text.lstrip("\ufeff")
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
    # What stood before is what stood at the start of this review's range
    # (in an incremental review the last reviewed commit) or at its base,
    # which may have been merged in since.
    before_shas = [scope.range_from, scope.base_sha]
    old_entries = {}
    if entries:
        for sha in before_shas:
            old_entries.update(_entries(root, sha))
    findings = []
    for path in sorted(entries):
        item = changed.get(path)
        old = (item.old_path if item else None) or path
        sources = []  # a file that was no entry: every value is new to it
        if old in old_entries:
            if item is None:
                continue
            sources = [old]
        elif item is not None and item.status == "A":
            # An entry that moved and changed too much to be told as moved.
            sources = [gone.path for gone in files if gone.status == "D"
                       and old_entries.get(gone.path) == entries[path]]
        before = {}
        for source in sources:
            for sha in before_shas:
                before.update(_plain_exports(_show_text(root, sha, source)))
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
                         "`%s` as a plain value" % name,
                "trigger": "Starting the Worker with this file as its main.",
                "body": "The Workers runtime takes every named export of the "
                        "entry module for a handler or a class, so a string, "
                        "number or boolean stops the server from starting. "
                        "The type check and a dry run do not see it. Move "
                        "`%s` to another module and import it here." % name,
                "evidence": ["export of %s" % name, path],
                "no_model": True,
            })
    return findings
