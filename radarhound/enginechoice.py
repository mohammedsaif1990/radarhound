"""Engines chosen for one review: ``rh review --engine PASS=ENGINE`` (#90).

The config names the engine of each pass. A choice replaces it for one
review only, or for one run of ``rh eval``; the config file is not changed.

``--profile NAME`` takes several choices at once from the config table
``[engine_profiles.NAME]``.
"""

from __future__ import annotations

import sys

# The pass a user names -> the config key it stands for.
KEYS = {
    "hunt": "hunt_engines",
    "verify": "verify_engine",
    "ask": "ask_engine",
    "triage": "triage_engine",
    "classifier": "classifier_engine",
}


def _fail(text, code=2, flag="--engine"):
    print("radarhound: %s: %s" % (flag, text), file=sys.stderr)
    raise SystemExit(code)


def parse(items):
    """``{pass: engine}`` from the ``PASS=ENGINE`` texts of the command
    line; ends the run (exit 2) on any other text."""
    choice = {}
    for item in items or []:
        step, _, name = str(item).partition("=")
        step, name = step.strip(), name.strip()
        if step not in KEYS or not name:
            _fail("%r is not PASS=ENGINE with a pass of %s"
                  % (item, ", ".join(KEYS)))
        if step in choice:
            _fail("the pass %s is given twice" % step)
        choice[step] = name
    return choice


def with_profile(cfg, name, choice):
    """``choice`` on top of the passes that the profile ``name`` sets; ends
    the run (exit 2) when the config has no such profile or it is wrong."""
    if name is None:
        return choice
    profiles = cfg.engine_profiles
    if not isinstance(profiles, dict) or name not in profiles:
        known = profiles if isinstance(profiles, dict) else {}
        _fail("no profile %r in the config, which has: %s"
              % (name, ", ".join(known) or "none"), flag="--profile")
    profile = profiles[name]
    if not isinstance(profile, dict) or not profile or not all(
            step in KEYS and isinstance(engine, str) and engine
            for step, engine in profile.items()):
        _fail("[engine_profiles.%s] must name an engine for one or more of "
              "the passes %s, and nothing else" % (name, ", ".join(KEYS)),
              flag="--profile")
    return {**profile, **choice}


def use(root, cfg, choice, hunt_mode, injected=None):
    """Put the chosen engines into ``cfg``, the config of this review.

    A chosen engine that cannot run ends the review here, before its first
    engine call: the fallback a config engine has would answer another
    question than the one asked. A chosen hunt engine is the only one, and
    ``cfg.chosen_passes`` tells the ask and classifier passes the same.
    """
    from . import canary as canary_mod
    from . import engines as engines_mod
    from .review import _needs_canary

    choice = choice or {}
    # A resumed review reads its choice from a file.
    if not isinstance(choice, dict) or not all(
            step in KEYS and isinstance(name, str)
            for step, name in choice.items()):
        _fail("%r is no choice of engines" % (choice,))
    entries = canary_mod.read_canary(root) if choice else {}
    for step, name in choice.items():
        if step in ("ask", "triage") and hunt_mode != "questions":
            _fail("the pass %s runs only with --hunt-mode questions" % step)
        try:
            engine = (injected or {}).get(name) or engines_mod.get_engine(
                name, cfg)
        except ValueError as exc:
            _fail("%s=%s: %s" % (step, name, exc))
        needs_tools = step == "hunt" or (
            step == "verify" and _needs_canary(cfg, name))
        ok, message = canary_mod.engine_ok(
            entries, name, step, needs_tools, cfg=cfg, engine=engine)
        if not ok:
            _fail(message, code=3)
        setattr(cfg, KEYS[step], [name] if step == "hunt" else name)
    cfg.chosen_passes = frozenset(choice)


def notes(choice, what="review"):
    """The engine note of the report that names the choice, in a list."""
    if not choice:
        return []
    return ["chosen on the command line for this %s: %s" % (
        what, ", ".join("%s=%s" % pair for pair in choice.items()))]
