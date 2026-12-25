"""A Worker's entry file that exports a plain value (#450, no model call).

The Workers runtime reads every named export of the entry module as a
handler or a class. A string, number or boolean there stops the server from
starting, and neither the type check nor a dry run sees it, so this is read
from the text.
"""

from __future__ import annotations

import posixpath
import re

from . import gitutil
from .structure import _show_text

_CONFIGS = ("wrangler.toml", "wrangler.json", "wrangler.jsonc")
_SOURCE = (".js", ".mjs", ".jsx", ".ts", ".mts", ".tsx")
#: ``main = "x"`` of TOML, ``"main": "x"`` of JSON.
_MAIN = re.compile(
    r"""(?:^[ \t]*main[ \t]*=|"main"[ \t]*:)[ \t]*["']([^"'\n]+)["']""",
    re.MULTILINE)
_NUMBER = r"-?\d[\d_.]*(?:e\d+)?"
_VALUE = (
    r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`"""
    r"|%s(?:[ \t]*\*[ \t]*%s)*|true|false)" % (_NUMBER, _NUMBER))
#: A named export that is a string, a number or a boolean, and nothing more.
_EXPORT = re.compile(
    r"^export[ \t]+(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)"
    r"(?:[ \t]*:[^=\n]+)?[ \t]*=\s*" + _VALUE +
    r"(?:[ \t]+as[ \t]+const)?[ \t\r]*(?=;|//|$)", re.MULTILINE)


def _entries(root, sha):
    """The entry files that the Worker configs at ``sha`` name."""
    listing = gitutil.run(
        ["ls-tree", "-r", "--name-only", "-z", sha], cwd=root)
    entries = set()
    for path in listing.split("\0"):
        if posixpath.basename(path) not in _CONFIGS:
            continue
        for main in _MAIN.findall(_show_text(root, sha, path)):
            entries.add(posixpath.normpath(
                posixpath.join(posixpath.dirname(path), main)))
    return entries


def _plain_exports(text):
    """``{name: line}`` of the plain values that ``text`` exports."""
    return {match.group(1): text.count("\n", 0, match.start()) + 1
            for match in _EXPORT.finditer(text)}


def entry_export_findings(root, scope):
    """One finding for each plain value that the change adds to the exports
    of a Worker's entry file."""
    changed = [item for item in getattr(scope, "files", None) or []
               if item.status != "D" and item.path.endswith(_SOURCE)]
    if not changed:
        return []
    entries = _entries(root, scope.head_sha)
    findings = []
    for item in changed:
        if item.path not in entries:
            continue
        # A new file has no text at base, so nothing counts as old.
        before = _plain_exports(_show_text(
            root, scope.base_sha, item.old_path or item.path))
        now = _plain_exports(_show_text(root, scope.head_sha, item.path))
        for name, line in now.items():
            if name in before:
                continue
            findings.append({
                "file": item.path,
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
                "evidence": ["export of %s" % name, item.path],
                "no_model": True,
            })
    return findings
