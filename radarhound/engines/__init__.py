"""Engines: adapter protocol, registry, and command templates (B1b).

B1a shipped only the :class:`Engine` protocol and the fake engine. B1b
adds command-template engines (see :mod:`radarhound.engines.template`):
every real CLI (muse, opencode, claude, agy, codex, gemini, qwen, kilo)
runs from its shipped argv template, overridable key-by-key under
``[engines.<name>]`` in ``config.toml``. Every engine call goes through
``calllog.record`` (recorded by the orchestration layer, which owns the
calls file and review id).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class EngineResult:
    text: str
    seconds: float = 0.0
    rc: int = 0
    stderr_tail: str = ""
    usage: dict | None = None


def mask_home(text):
    """``text`` with the user's home folder written as ``~`` (#146), in
    any spelling an error message uses (backslashes, forward slashes,
    doubled backslashes, any case), and only as a whole path part: a
    sibling folder whose name starts with the user's name is left alone."""
    import re
    from pathlib import Path

    text = str(text)
    try:
        home = str(Path.home())
    except Exception:
        return text
    if len(home) < 4:
        return text
    back, fwd = chr(92), "/"
    variants = {home, home.replace(back, fwd), home.replace(back, back * 2),
                home.replace(fwd, back)}
    for variant in sorted(variants, key=len, reverse=True):
        text = re.sub(re.escape(variant) + r"(?![\w.-])", "~", text,
                      flags=re.IGNORECASE)
    return text


#: Keys and tokens by their shape, and what a name like API_KEY is set to.
#: The value has a digit and is no call or attribute (28 and 5b are the
#: opening brackets), so words about a key and code that reads one stay.
_KEY_RE = re.compile(
    r"\b(?:(?:sk|pk|rk)(?:-|_live_|_test_)|gh[opsu]_|github_pat_|glpat-"
    r"|xox[abpr]-)(?=[\w-]*\d)[\w-]{8,}"
    r"|\beyJ[\w-]{6,}(?:\.[\w-]+)+|\bAKIA[0-9A-Z]{16}\b"
    r"|(?P<name>(?i:bearer[ \t]+"
    r"|(?:token|key|secret|password)[^\w\n]{0,3}[:=][^\w\n]{0,3}))"
    r"(?=[\w+/-]*\d)(?![\w+/=-]*(?:\x28|[.\x5b]\w))[\w+/=-]{8,}"
)


def mask_private(text):
    """``text`` of an engine as it may be posted: the home folder is ``~``,
    and a key or token is ``***``."""
    return _KEY_RE.sub(lambda found: (found["name"] or "") + "***",
                       mask_home(text))


# The extensions right after a run: ".py", ".test.tsx".
_EXTENSIONS = re.compile(r"(?:\.\w+)+")


def _long_run(found):
    """``***`` for a run long enough to be a secret, unless the run and the
    extensions after it name a file that is here (#453): the text alone does
    not tell a path from a secret."""
    run = found.group(0)
    extensions = _EXTENSIONS.match(found.string, found.end())
    if extensions:
        from ..snapshot import plain_path

        name = run + extensions.group(0)
        if plain_path(".", name) and os.path.isfile(name):
            return run
    return "***"


def _scrub(line):
    """Mask what must not leave the machine in a posted comment: keys and
    tokens, the user's home folder, and @mentions; and keep Markdown out."""
    import re

    text = mask_home(str(line))
    # sk-..., ghp_..., glpat-..., xoxb-..., "Bearer x", key=..., token: ...
    text = re.sub(r"(?i)\b(bearer|token|api[_-]?key|key|secret|password)"
                  r"(\s*[:=]\s*|\s+)\S+", r"\1\2***", text)
    text = re.sub(r"\b(sk|pk|rk|ghp|gho|ghs|ghu|glpat|xox[abpr])[-_]"
                  r"[A-Za-z0-9_\-]{6,}", r"\1-***", text)
    text = re.sub(r"\b[A-Za-z0-9_\-+/]{32,}={0,2}", _long_run, text)
    # A name with spaces counts only when a folder follows it.
    text = re.sub(r"(?i)(?:\b[A-Z]:)?[\\/]+(?:Users|home)[\\/]+[^\\/\s:]+"
                  r"(?:(?: (?-i:[A-Z])[^\\/\s:]*){1,3}(?=[\\/]))?",
                  "~", text)
    text = re.sub(r"(^|\s)@(?=\w)", r"\1@​", text)
    # The line lands in Markdown (report, PR comment) next to the note's
    # own `rh canary` span: no code spans, links, tags, tables or #refs.
    text = text.translate(str.maketrans("`[]<>|", "'()‹›/"))
    text = re.sub(r"#(?=\d)", "#​", text)
    return text


def raised_reason(exc):
    """Why a call that raised (it never ran, or died in our code) failed:
    "could not run: <first line>", scrubbed. Never "exit N": no process
    exited."""
    try:
        text = str(exc).strip()
        first = text.splitlines()[0] if text else type(exc).__name__
        return "could not run: %s" % _scrub(first)[:200]
    except Exception:
        return "could not run"


# Checked against what claude, codex and opencode print offline (#328).
# Codex names no cause, only "error sending request for url (...)".
_NETWORK_MARKERS = (
    "enotfound", "eai_again", "getaddrinfo", "econnrefused",
    "econnreset", "etimedout", "name or service not known",
    "temporary failure in name resolution", "could not resolve host",
    "network is unreachable", "unable to connect", "connection error",
    "error sending request",
)

# How an answer that is an engine's own error starts (#316): "API Error:
# ...", "[ERROR] ...", "Failed to connect ...", or a JSON object with an
# "error" key. A sentence about the code that quotes ECONNRESET starts
# otherwise; so only words that engines put there may stand before
# "error:", or one other word, with or without "API" on either side.
_ERROR_ANSWER = re.compile(
    r"\W*(?:(?:(?:(?:anthropic|api|claude|codex|connection|dns|fetch|gemini"
    r"|http|internal|network|openai|proxy|request|server|socket|timeout"
    r"|unexpected)\s+){0,4}|(?:api\s+)?[\w.-]+\s+(?:api\s+)?)"
    r"[\w.]*error\s*[:(\]]"
    r"|error connecting\b|failed to (?:connect|fetch)\b|fetch failed\b"
    r"|unable to connect\b|network is unreachable\b|dial tcp\b"
    r"|request to \S+ failed\b|(?:curl: \(\d+\) )?could not resolve host\b"
    r"|connection error\W*$|(?:getaddrinfo|connect)\s+e[a-z_]+\b)"
    r"|\{.*\"error\"", re.IGNORECASE)


#: The exit code Windows gives a process that found no memory. A start that
#: the system refuses for the same reason gets it on every platform (#21).
NO_MEMORY_RC = 0xC0000017
#: Windows ends a process that cannot start with one of these: no memory,
#: the commit limit, a library that failed to load (seen when memory is out).
_NO_START_CODES = (NO_MEMORY_RC, 0xC000012D, 0xC0000142)
NO_START = "cannot start: out of memory"


def _network_failure(line, answer=""):
    """True when the engine's last stderr line, or a one-line answer,
    names a DNS or connection error, which no retry inside the run can
    fix (#320). A JSON-mode engine puts its error in the answer. Earlier
    stderr lines, longer answers and answers that do not start like an
    error are not searched: a recovered retry or quoted code is not the
    cause."""
    try:
        text = str(line or "")
        short = str(answer or "").strip()
        if (len(short) <= 300 and "\n" not in short
                and _ERROR_ANSWER.match(short)):
            text += "\n" + short
        text = text.lower()
        return any(marker in text for marker in _NETWORK_MARKERS)
    except Exception:
        return False


# No part runs over a line end or gives characters back one at a time, so a
# long run of blank lines or spaces is read once.
_NAMED_ERROR = re.compile(
    r"(?m)^[^\S\n]*((?:[A-Z]\w*)?(?:Error|Exception)(?: \[\w+\])?: +\S.*)$")


def buried_error(stderr):
    """The last ``SomeError: message`` line of ``stderr`` when its last
    line is an object printed as text, which names nothing, else ""
    (#451). Color codes are not part of the text."""
    from .template import strip_ansi

    stderr = strip_ansi(stderr).rstrip()
    if not stderr.endswith("[object Object]"):
        return ""
    found = [line.rstrip() for line in _NAMED_ERROR.findall(stderr)]
    found = [line for line in found if not line.endswith("[object Object]")]
    return found[-1] if found else ""


#: A frame of a Node stack trace: indented, "at", and a place at its end.
_STACK_FRAME = re.compile(
    r"\s+at (?![\d:]+\s*$)\S.*"
    r"(?::\d+:\d+\)?|\(native\)|\(<anonymous>\)|\(index \d+\))\s*$")
#: The line Node prints under the trace of an error that nothing caught.
_NODE_VERSION = re.compile(r"Node\.js v\d+\.\d+\.\d+\s*$")


def _block_start(kept):
    """The index of the stack frame that opens the block of an error's own
    properties, when that block ends ``kept``, else None. Node prints the
    frame with " {" at its end, the properties indented and then "}". A
    block with a quoted message is left to the reading of error objects."""
    if not kept or kept[-1].rstrip() != "}":
        return None
    for index in range(len(kept) - 2, -1, -1):
        line = kept[index].rstrip()
        if line.endswith(" {") and _STACK_FRAME.match(line[:-2]):
            block = "\n".join(kept[index + 1:])
            return None if '"message"' in block else index
        if not line[:1].isspace():
            break
    return None


def _error_line(tail):
    """The line of ``tail`` that names the error: the last one with a
    word in it, or the last message of an error object that an engine
    prints over several lines (#427). The frames of a stack trace that
    ends the output, the properties Node prints after the last of them and
    the Node version under all of it name no error (#499, #520)."""
    kept = [line for line in tail.splitlines() if line.strip()]
    while len(kept) > 1:
        if _STACK_FRAME.match(kept[-1]) or _NODE_VERSION.match(kept[-1]):
            kept.pop()
            continue
        start = _block_start(kept)
        if start is None:
            break
        kept[start:] = [kept[start].rstrip()[:-2]]
    lines = [line.strip() for line in kept]
    if lines and not re.search(r"\w", lines[-1]):
        # Only in the object that ends the output: it starts at the last
        # line that is not indented and ends with an opening bracket.
        last_object = re.split(r"(?m)^(?=\S).*[{]\s*$", tail)[-1]
        messages = re.findall(r'"message"\s*:\s*"((?:[^"\\]|\\.)+)"',
                              last_object)
        if messages:
            return messages[-1]
        lines = [line for line in lines if re.search(r"\w", line)]
    return lines[-1] if lines else ""


def failure_reason(result, rc=None, answer=None):
    """One short line on why an engine call failed, or None when it did
    not: "timed out", "exit 2: <last stderr line>", "empty answer" or
    :data:`NO_START`. An engine that exits with an error and says why only
    in its answer gets that one line.

    ``result`` is the :class:`EngineResult` (or None when the call
    raised); ``rc`` and ``answer`` override its fields. Never raises.
    """
    try:
        if rc is None:
            rc = getattr(result, "rc", None)
        if answer is None:
            answer = getattr(result, "text", "") or ""
        tail = str(getattr(result, "stderr_tail", "") or "")
        last = _scrub(_error_line(tail))[:200]
        try:
            code = int(rc)
        except (TypeError, ValueError):
            code = None
        if code == 124:
            reason = "timed out"
        elif code is None:
            reason = "no exit code"
        elif code & 0xFFFFFFFF in _NO_START_CODES:
            reason = NO_START
        elif code != 0:
            reason = "exit %d" % code
        elif not str(answer).strip():
            reason = "empty answer"
        else:
            return None
        if _network_failure(last, answer):
            reason = "network error"
        said = str(answer).strip()
        if (not last and code and code != 124 and reason != NO_START
                and len(said) <= 300 and len(said.splitlines()) == 1):
            last = _scrub(said)[:200]
        return "%s: %s" % (reason, last) if last else reason
    except Exception:
        return None


class Engine(Protocol):
    """One model-CLI adapter."""

    name: str

    def run(
        self,
        task: str,
        workdir: Path,
        tools: str,
        model: str | None,
        effort: str | None,
        task_name: str | None = None,
    ) -> EngineResult:
        """Run the engine on ``task`` in ``workdir`` and return the result."""
        ...  # pragma: no cover - protocol


#: Test registry: ``register(name, engine)`` installs an instance that
#: :func:`get_engine` returns for ``name`` (B2: tests install a
#: FakeEngine under "opencode" or any configured name).
_REGISTRY = {}


def register(name, engine):
    """Install ``engine`` under ``name`` for :func:`get_engine`."""
    _REGISTRY[name] = engine
    return engine


def unregister(name):
    """Remove a :func:`register` entry (missing names are ignored)."""
    _REGISTRY.pop(name, None)


def get_engine(name, cfg=None, timeout_s=None):
    """Return the engine adapter called ``name``.

    ``"fake"`` gives the B1a fake engine (tests only), unless a test
    registered an instance under that name. Any other name resolves
    through the command-template registry: the merged
    ``[engines.<name>]`` spec from ``cfg`` when present, else the
    shipped default for that engine. Unknown names raise ValueError.
    ``timeout_s`` overrides ``cfg.engine_timeout_s`` when given (B16:
    the doc classifier passes its own timeout).
    """
    if name in _REGISTRY:
        return _REGISTRY[name]
    if name == "fake":
        from .fake import FakeEngine

        return FakeEngine()
    from .template import SHIPPED_ENGINES, TemplateEngine

    spec = None
    if cfg is not None:
        engines = getattr(cfg, "engines", None) or {}
        if name in engines:
            spec = engines[name]
            # Every engine a run calls is built here, so an overridden
            # shipped command is warned about once, when it is used (#49).
            try:
                from .. import config as config_mod
                config_mod.warn_engine_overrides(cfg, [name])
            except Exception:
                pass
    if spec is None:
        if name not in SHIPPED_ENGINES:
            raise ValueError("unknown engine: %r" % (name,))
        from .template import shipped_default

        spec = shipped_default(name)
    if timeout_s is None:
        timeout = getattr(cfg, "engine_timeout_s", 1500)
    else:
        timeout = timeout_s
    inline_max = getattr(cfg, "inline_max_chars", 30000)
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        timeout = 1500
    try:
        inline_max = int(inline_max)
    except (TypeError, ValueError):
        inline_max = 30000
    return TemplateEngine(
        name, spec, timeout_s=timeout, inline_max_chars=inline_max)


__all__ = ["Engine", "EngineResult", "get_engine", "register", "unregister"]
