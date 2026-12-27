"""``rh review --decided FILE``: facts the repository does not show (#25).

A change deletes a script, and the review reports that the scheduled job
which runs it breaks; but the job is gone from the server. Whoever starts
the review can say so in a text file. Only the verify step reads the
statements, so every finding that one of them settles can be listed.
"""

import os
import re
import sys
from pathlib import Path

from . import config as config_mod

#: The statements go into every verify call.
MAX_STATEMENTS = 20
MAX_CHARS = 500


def _statements(text):
    """One statement per line. Blank lines and headings do not count, and
    a list mark before a statement is cut."""
    lines = (re.sub(r"^\s*[-*+]\s+", "", line) for line in text.splitlines())
    return [" ".join(line.split()) for line in lines
            if line.strip() and not re.match(r"\s*#{1,6}(\s|$)", line)]


def load(root, path):
    """The statements in the file ``path``, none without a path. Exits with
    2 on a file that cannot be used."""
    if path is None:
        return []

    def refuse(why):
        print("radarhound: --decided %s: %s" % (path, why), file=sys.stderr)
        raise SystemExit(2)

    full = Path(os.path.realpath(path))
    try:
        found = _statements(full.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        refuse("cannot be read as UTF-8 text (%s)" % exc)
    # Asked in the folder of the file, which can lie in a submodule. Git
    # gives no answer for a file outside every repository.
    known = config_mod._in_git(full.parent, ":(icase,literal)" + full.name)
    if known is None and config_mod._holds(
            os.path.realpath(str(root)), str(full)):
        refuse("git does not say whether it has this file")
    if known:
        refuse("git has this file, so a change could excuse itself with it; "
               "use a file that is not in git")
    if not found:
        refuse("holds no statement; write one per line")
    if len(found) > MAX_STATEMENTS:
        refuse("holds %d statements, more than %d"
               % (len(found), MAX_STATEMENTS))
    for number, statement in enumerate(found, 1):
        if len(statement) > MAX_CHARS:
            refuse("statement %d has %d characters, more than %d"
                   % (number, len(statement), MAX_CHARS))
    return found
