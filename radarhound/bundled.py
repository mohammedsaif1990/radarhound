"""The files shipped in ``radarhound/resources``, read once (#173).

A review reads its prompts at the start (:func:`preload`) and keeps them,
so an upgrade or reinstall while it runs, which removes those files, no
longer ends it half way. A file not preloaded is read on first use, as
before.
"""

from pathlib import Path

DIR = Path(__file__).resolve().parent / "resources"

_TEXT = {}


def preload():
    """Read every shipped resource file now; returns how many."""
    try:
        paths = [path for path in DIR.iterdir() if path.is_file()]
    except OSError:
        return 0
    for path in paths:
        try:
            _TEXT[path.name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return len(_TEXT)


def text(name):
    """The text of ``resources/<name>``; raises OSError when it cannot
    be read and was not preloaded."""
    if name not in _TEXT:
        _TEXT[name] = (DIR / name).read_text(encoding="utf-8")
    return _TEXT[name]
