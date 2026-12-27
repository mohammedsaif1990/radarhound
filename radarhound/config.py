"""Configuration: defaults, TOML loading, and glob matching (B1b).

Standard library only (``tomllib`` to read TOML). Unknown config keys
print a warning on stderr and are ignored; wrong types print an error
naming the key and exit with code 2.
"""

from __future__ import annotations

import copy
import difflib
import fnmatch
import os
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import fsutil
from . import gitutil
from .engines.template import SHIPPED_ENGINES


@dataclass
class Config:
    target_branch: str = "main"
    router: str = "docs"
    high_risk: list = field(default_factory=list)
    code_lines_deep: int = 300
    docs_globs: list = field(default_factory=list)
    history_globs: list = field(default_factory=list)
    test_globs: list = field(default_factory=list)
    backlog_files: list = field(default_factory=list)
    backlog_match_min: int = 2
    structure_pins: bool = True
    structure_pins_max_files: int = 300
    review_agent_docs: bool = False
    keep_agent_files: bool = False
    review_test_only: bool = True
    chunk_diff_lines: int = 1200
    parallel: int = 3
    max_calls_per_review: int = 40
    max_scope_files: int = 500
    max_minutes: int = 30
    calls_per_file: int = 4
    max_calls_ceiling: int = 1500
    minutes_per_file: float = 0.5
    minutes_per_question: float = 2.0
    overrun_grace_minutes: float = 5.0
    max_minutes_ceiling: int = 240
    engine_fail_streak: int = 6
    hunt_engines: list = field(default_factory=list)
    verify_engine: str = "claude"
    engine_timeout_s: int = 1500
    canary_timeout_s: int = 300
    inline_max_chars: int = 30000
    lessons_max_per_chunk: int = 30
    lessons_max_chars: int = 6000
    distill_engine: str = "claude"
    distill_every: int = 5
    distill_batch: int = 40
    gitlab_project: str = ""
    github_repo: str = ""
    post_quiet_reviews: bool = True
    review_bot_users: list = field(default_factory=list)
    repo_label: str = "app"
    classifier_engine: str = "claude"
    ask_engine: str = "claude-opus"
    spec_globs: list = field(default_factory=list)
    project_profile: bool = True
    profile_max_chars: int = 6000
    read_dirs: list = field(default_factory=list)
    classifier_effort: str = "low"
    classifier_timeout_s: int = 180
    classifier_breaker: bool = True
    repo_description: str = ""
    router_b_domains: list = field(default_factory=list)
    review_round_minutes: int = 15
    paid_reviewer_monthly_usd: int = 60
    paid_reviewer_target_usd: int = 30
    replace_gate: float = 0.80
    subscription_engines: list = field(default_factory=list)
    context_max_chars: int = 8000
    review_docs: str = "auto"
    doc_classify_max_chars: int = 60000
    related_code: bool = False
    verify_reserve_pct: int = 25
    related_max_chars: int = 60000
    related_fun_cap: int = 160
    related_fun_full: int = 60
    related_fun_ctx: int = 12
    related_window: int = 30
    related_symbols: int = 14
    related_hits_per_symbol: int = 6
    related_max_hits: int = 60
    report_mode: str = "hound"
    merge_policy: str = "ask"
    hunt_mode: str = "questions"
    questions_per_mr: int = 15
    questions_per_chunk: int = 6
    questions_per_file: int = 3
    ask_claims_per_file: int = 3
    ask_max_per_chunk: int = 40
    triage_engine: str = "claude-opus"
    sibling_step: bool = True
    pre_existing: str = "mr"
    sibling_max_guards: int = 4
    sibling_max_sites: int = 12
    sibling_max_chars: int = 40000
    sibling_max_claims: int = 12
    group_findings: bool = True
    group_max_findings: int = 150
    probe_group_max: int = 3
    probe_group_lines: int = 60
    project_rules: bool = True
    rules_yaml: bool = True
    rules_yaml_file: str = ".review-rules.yaml"
    rules_files: list = field(default_factory=list)
    rules_max_chars: int = 40000
    engines: dict = field(default_factory=dict)
    engine_profiles: dict = field(default_factory=dict)


def default_config():
    """Return a Config with the defaults (B1a core plus B1b engines)."""
    return Config(
        target_branch="main",
        router="docs",
        high_risk=[],
        code_lines_deep=300,
        docs_globs=[
            "**/*.md",
            "**/*.txt",
            "docs/**",
            "**/CHANGELOG*",
        ],
        history_globs=[],
        test_globs=[
            "**/test/**",
            "**/tests/**",
            "**/__tests__/**",
            "**/androidTest/**",
            "**/*Test.*",
            "**/*Tests.*",
            "**/*_test.*",
            "**/test_*.*",
            "**/*.test.*",
            "**/*.spec.*",
        ],
        backlog_files=[],
        backlog_match_min=2,
        structure_pins=True,
        structure_pins_max_files=300,
        review_agent_docs=False,
        keep_agent_files=False,
        review_test_only=True,
        chunk_diff_lines=1200,
        parallel=3,
        max_calls_per_review=40,
        max_scope_files=500,
        max_minutes=30,
        calls_per_file=4,
        max_calls_ceiling=1500,
        minutes_per_file=0.5,
        minutes_per_question=2.0,
        overrun_grace_minutes=5.0,
        max_minutes_ceiling=240,
        engine_fail_streak=6,
        hunt_engines=["claude"],
        verify_engine="claude",
        engine_timeout_s=1500,
        canary_timeout_s=300,
        inline_max_chars=30000,
        lessons_max_per_chunk=30,
        lessons_max_chars=6000,
        distill_engine="claude",
        ask_engine="claude-opus",
        spec_globs=[],
        project_profile=True,
        profile_max_chars=6000,
        read_dirs=[],
        distill_every=5,
        distill_batch=40,
        gitlab_project="",
        github_repo="",
        post_quiet_reviews=True,
        review_bot_users=[],
        repo_label="app",
        classifier_engine="claude",
        classifier_effort="low",
        classifier_timeout_s=180,
        classifier_breaker=True,
        repo_description="",
        router_b_domains=[],
        review_round_minutes=15,
        paid_reviewer_monthly_usd=60,
        paid_reviewer_target_usd=30,
        replace_gate=0.80,
        subscription_engines=["muse", "opencode", "claude", "claude-opus", "agy"],
        context_max_chars=8000,
        review_docs="auto",
        doc_classify_max_chars=60000,
        related_code=False,
        verify_reserve_pct=25,
        related_max_chars=60000,
        related_fun_cap=160,
        related_fun_full=60,
        related_fun_ctx=12,
        related_window=30,
        related_symbols=14,
        related_hits_per_symbol=6,
        related_max_hits=60,
        report_mode="hound",
        merge_policy="ask",
        hunt_mode="questions",
        questions_per_mr=15,
        questions_per_chunk=6,
        questions_per_file=3,
        ask_claims_per_file=3,
        ask_max_per_chunk=40,
        triage_engine="claude-opus",
        sibling_step=True,
        pre_existing="mr",
        sibling_max_guards=4,
        sibling_max_sites=12,
        sibling_max_chars=40000,
        sibling_max_claims=12,
        group_findings=True,
        group_max_findings=150,
        probe_group_max=3,
        probe_group_lines=60,
        project_rules=True,
        rules_yaml=True,
        rules_yaml_file=".review-rules.yaml",
        rules_files=["CLAUDE.md"],
        rules_max_chars=40000,
        engines=copy.deepcopy(SHIPPED_ENGINES),
    )


def toml_str(value) -> str:
    """Return ``value`` as a TOML basic string including the quotes.

    Escapes ``\\`` and ``"``, writes ``\\n``, ``\\r`` and ``\\t`` for
    newline, carriage return and tab, and writes every other control
    character (below 0x20 or equal to 0x7F) as ``\\uXXXX``.
    """
    text = str(value)
    out = ['"']
    for char in text:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append("\\u%04X" % code)
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def _toml_list(items):
    return "[" + ", ".join(toml_str(item) for item in items) + "]"


def _fmt_value(value):
    """Format a top-level config value as TOML (like ``render_toml``)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "%s" % value
    if isinstance(value, list):
        return _toml_list(value)
    return toml_str(value)


def _engine_toml(name, spec):
    lines = ["[engines.%s]" % name]
    lines.append(
        "cmd_tools = %s  # argv with {placeholders} when tools are on"
        % _toml_list(spec["cmd_tools"])
    )
    lines.append(
        "cmd_notools = %s  # argv with {placeholders} when tools are off"
        % _toml_list(spec["cmd_notools"])
    )
    lines.append('model = "%s"  # model id ("%s" omits -m style flags)'
                 % (spec["model"], "empty"))
    lines.append('effort = "%s"  # reasoning effort' % spec["effort"])
    lines.append('tools = "%s"  # "readonly" | "none" (what the canary proved)'
                 % spec["tools"])
    lines.append("output_json = %s  # parse the CLI's JSON output for token usage"
                 % ("true" if spec.get("output_json", False) else "false"))
    if spec.get("env"):
        lines.append("[engines.%s.env]" % name)
        for key, value in spec["env"].items():
            lines.append('%s = "%s"' % (key, value))
    if spec.get("stdin") is not None:
        lines.append('stdin = "%s"  # sent to the process stdin'
                     % spec["stdin"])
    if spec.get("stdin_ok"):
        lines.append("stdin_ok = true  # long inline tasks go on stdin")
    if spec.get("untested"):
        lines.append("untested = true  # template only, never run here")
    if spec.get("experimental"):
        lines.append("experimental = true  # not a default; run rh canary first")
    return "\n".join(lines)


def raised_question_limits(cfg):
    """The question limits ``cfg`` sets above their defaults (#501)."""
    defaults = default_config()
    raised = []
    for name in ("questions_per_mr", "questions_per_file"):
        try:
            value = int(getattr(cfg, name))
        except (AttributeError, TypeError, ValueError):
            continue
        default = getattr(defaults, name)
        if value > default:
            raised.append("%s %d (default %d)" % (name, value, default))
    return raised


def _default_toml():
    head = """\
target_branch = "main"          # base for merge-base when --base is not given
router = "docs"                 # "docs" | "a" | "b"
high_risk = []                  # glob list, e.g. ["**/sync/**", "**/*Invoice*"]
code_lines_deep = 300           # more code lines than this means a deep review
docs_globs = ["**/*.md", "**/*.txt", "docs/**", "**/CHANGELOG*"]  # docs file globs
history_globs = []  # docs that record past rounds; never reviewed, never a finding source
test_globs = ["**/test/**", "**/tests/**", "**/__tests__/**", "**/androidTest/**", "**/*Test.*", "**/*Tests.*", "**/*_test.*", "**/test_*.*", "**/*.test.*", "**/*.spec.*"]  # test file globs
backlog_files = []  # markdown backlog files, repo-relative; a finding that matches a row is listed as tracked, not raised
backlog_match_min = 2  # shared identifiers needed to call a finding tracked
structure_pins = true       # predict source-text tests a change will break (no model call)
structure_pins_max_files = 300  # max candidate test files examined for stale text pins
review_agent_docs = false       # AGENTS.md, CLAUDE.md, .claude/** reviewed as code when true
keep_agent_files = false        # true: engines load the agent config of the reviewed commit (CLAUDE.md, .claude/, opencode.json, ...); only for code you trust
review_test_only = true         # review a range that changes only test files (light, unless high-risk)
chunk_diff_lines = 1200         # max diff lines per chunk
parallel = 3                    # parallel engine calls per review
max_calls_per_review = 40       # engine call budget per review
max_scope_files = 500           # refuse a review of more files with changed lines than this unless --force; a binary file or a pure rename has none (0 = off)
max_minutes = 30                # wall-clock budget per review in minutes
calls_per_file = 4              # extra engine calls per changed file (0 = off)
max_calls_ceiling = 1500        # hard cap for the scaled call budget
minutes_per_file = 0.5          # extra wall-clock minutes per changed file (0 = off)
minutes_per_question = 2.0        # extra wall-clock minutes per probe question kept (0 = off)
overrun_grace_minutes = 5.0         # minutes a running engine call may run past max_minutes (0 = off)
max_minutes_ceiling = 240       # hard cap for the scaled time budget
engine_fail_streak = 6          # consecutive failed engine calls that stop scheduling (0 = off)
hunt_engines = ["claude"]  # hunt engines in order, first passing canary wins
verify_engine = "claude"      # verify engine (tools readonly)
engine_timeout_s = 1500         # per engine call timeout in seconds
canary_timeout_s = 300          # per canary call timeout in seconds
inline_max_chars = 30000        # max task chars passed on a command line
lessons_max_per_chunk = 30      # max lessons shown per hunt chunk (plan: top 30)
lessons_max_chars = 6000        # max lesson-line chars per hunt chunk
distill_engine = "claude"     # engine for distillation (tools off)
ask_engine = "claude-opus"  # engine for questions-mode ask (tools off)
spec_globs = []             # spec file globs discovered by rh init
distill_every = 5               # run distillation after this many undistilled feedback items
distill_batch = 40              # feedback items per distill engine call
gitlab_project = ""             # GitLab project path, e.g. "group/project"
github_repo = ""                # GitHub owner/name for --pr; empty: taken from the origin remote
post_quiet_reviews = true       # --post --scope latest with no new findings still comments "no new findings"
review_bot_users = []  # usernames of review bots; rh learn --from-gitlab and --from-github read their findings
repo_label = "app"              # the <repo> part of a lesson/feedback source id
classifier_engine = "claude"  # engine for router b classifier (tools off)
classifier_effort = "low"       # effort for router b classifier
classifier_timeout_s = 180    # per doc-classifier call timeout in seconds
classifier_breaker = true     # skip the classifier after its last 3 calls failed
repo_description = ""           # one-line repo description for router b summary
router_b_domains = []  # extra router b domains, "key: yes/no question" (rh init fills them from the profile)
review_round_minutes = 15           # minutes saved per avoided round of the paid reviewer
paid_reviewer_monthly_usd = 60     # current paid reviewer plan cost per month
paid_reviewer_target_usd = 30      # cheaper paid reviewer plan cost per month
replace_gate = 0.8              # recall needed to pay off (move to the cheaper plan)
subscription_engines = ["muse", "opencode", "claude", "claude-opus", "agy"]  # engines on paid subscriptions (extra model cost 0)
context_max_chars = 8000      # max MR description chars in the hunt task
review_docs = "auto"          # "auto" | "all" | "none": which doc files are reviewed
doc_classify_max_chars = 60000  # total excerpt chars per doc-classify call
related_code = false          # related-code pack in hunt tasks; off: eval6 showed no gain
verify_reserve_pct = 25       # percent of budget reserved for verify (hunt stops early)
related_max_chars = 60000     # max related-code chars per chunk
related_fun_cap = 160         # kept for compatibility; no longer sizes the R1 window
related_fun_full = 60         # function lines before the head-15 plus context cut
related_fun_ctx = 12          # context lines each side of each changed range in a long function
related_window = 30           # context lines each side when no function matches
related_symbols = 14          # max ranked R3/R4/R5 symbols per chunk
related_hits_per_symbol = 6   # max hits kept per ranked symbol
related_max_hits = 60         # symbols with more head hits are skipped
report_mode = "hound"  # "hound": every real finding, test and doc notes; "scout": material only
merge_policy = "ask"  # "ask": the owner approves every merge; "clean": a clean review needs no owner step
hunt_mode = "questions"       # "sweep" | "questions": questions mode asks then probes
questions_per_mr = 15         # claims kept for probing (by triage or by risk) per review
questions_per_chunk = 6       # min claims asked per chunk
questions_per_file = 3        # max kept questions per file in the first rank walk
ask_claims_per_file = 3       # claims asked per changed file in a chunk
ask_max_per_chunk = 40        # max claims asked per chunk
triage_engine = "claude-opus"  # engine that picks the claims to probe (tools off); "" = rank by risk
sibling_step = true           # ask about same-kind sites when the diff adds a guard
pre_existing = "mr"          # "always" | "mr" | "never": report pre-existing defects always, on first reviews, or never
sibling_max_guards = 4        # guards followed per review
sibling_max_sites = 12        # sites shown per guard
sibling_max_chars = 40000     # site text per guard
sibling_max_claims = 12        # claims per guard when the sibling call searches with tools
group_findings = true           # one call merges findings that describe the same defect
group_max_findings = 150        # no group call above this many findings
probe_group_max = 3           # claims checked in one probe call (1 = one claim per call)
probe_group_lines = 60        # claims this many lines apart or sharing a look_at symbol may share a probe
project_rules = true          # load the rules YAML + guideline files per review
rules_yaml = true        # read reviews.path_instructions + knowledge_base.code_guidelines.filePatterns
rules_yaml_file = ".review-rules.yaml"  # repo-relative YAML file that rules_yaml reads
rules_files = ["CLAUDE.md"]  # extra guideline files (repo-relative globs)
rules_max_chars = 40000       # max project-rules chars per chunk task
project_profile = true        # include .radarhound/project.md in review tasks
profile_max_chars = 6000      # max project-profile chars per chunk task
read_dirs = []                # folders outside the repository that the verify step may read (a second repository, a dependency cache); none with secrets
"""
    shipped = default_config().engines
    parts = [head]
    parts.append(
        "# Engine profiles: engines for several passes under one name, "
        "for one run with\n"
        "# rh review --profile cross\n"
        "#\n"
        "# [engine_profiles.cross]\n"
        '# hunt = "claude"\n'
        '# verify = "codex"'
    )
    parts.append(
        "# Engine overrides: uncomment only to change a command; "
        "rh canary must pass again after any change"
    )
    for name in shipped:
        block = _engine_toml(name, shipped[name])
        commented = "\n".join(
            "# " + line if line.strip() else "#"
            for line in block.splitlines()
        )
        parts.append(commented)
    return "\n\n".join(parts) + "\n"


#: The exact text ``rh init`` writes to ``.radarhound/config.toml``.
#: Top-level defaults are uncommented with trailing ``#`` comments;
#: engine overrides are commented out (``# [engines.*]``).
DEFAULT_TOML = _default_toml()

_KNOWN_TYPES = {
    "target_branch": "str",
    "router": "str",
    "high_risk": "strlist",
    "code_lines_deep": "int",
    "docs_globs": "strlist",
    "history_globs": "strlist",
    "test_globs": "strlist",
    "backlog_files": "strlist",
    "backlog_match_min": "int",
    "structure_pins": "bool",
    "structure_pins_max_files": "int",
    "review_agent_docs": "bool",
    "keep_agent_files": "bool",
    "review_test_only": "bool",
    "chunk_diff_lines": "int",
    "parallel": "int",
    "max_calls_per_review": "int",
    "max_scope_files": "int",
    "max_minutes": "int",
    "calls_per_file": "int",
    "max_calls_ceiling": "int",
    "minutes_per_file": "float",
    "minutes_per_question": "float",
    "overrun_grace_minutes": "float",
    "max_minutes_ceiling": "int",
    "engine_fail_streak": "int",
    "hunt_engines": "strlist",
    "verify_engine": "str",
    "engine_timeout_s": "int",
    "canary_timeout_s": "int",
    "inline_max_chars": "int",
    "lessons_max_per_chunk": "int",
    "lessons_max_chars": "int",
    "distill_engine": "str",
    "ask_engine": "str",
    "spec_globs": "strlist",
    "distill_every": "int",
    "distill_batch": "int",
    "gitlab_project": "str",
    "github_repo": "str",
    "post_quiet_reviews": "bool",
    "review_bot_users": "strlist",
    "repo_label": "str",
    "classifier_engine": "str",
    "classifier_effort": "str",
    "classifier_timeout_s": "int",
    "classifier_breaker": "bool",
    "repo_description": "str",
    "router_b_domains": "strlist",
    "review_round_minutes": "int",
    "paid_reviewer_monthly_usd": "int",
    "paid_reviewer_target_usd": "int",
    "replace_gate": "float",
    "subscription_engines": "strlist",
    "context_max_chars": "int",
    "review_docs": "str",
    "doc_classify_max_chars": "int",
    "related_code": "bool",
    "verify_reserve_pct": "int",
    "related_max_chars": "int",
    "related_fun_cap": "int",
    "related_fun_full": "int",
    "related_fun_ctx": "int",
    "related_window": "int",
    "related_symbols": "int",
    "related_hits_per_symbol": "int",
    "related_max_hits": "int",
    "report_mode": "str",
    "merge_policy": "str",
    "hunt_mode": "str",
    "questions_per_mr": "int",
    "questions_per_chunk": "int",
    "questions_per_file": "int",
    "ask_claims_per_file": "int",
    "ask_max_per_chunk": "int",
    "triage_engine": "str",
    "sibling_step": "bool",
    "pre_existing": "str",
    "sibling_max_guards": "int",
    "sibling_max_sites": "int",
    "sibling_max_chars": "int",
    "sibling_max_claims": "int",
    "group_findings": "bool",
    "group_max_findings": "int",
    "probe_group_max": "int",
    "probe_group_lines": "int",
    "project_rules": "bool",
    "rules_yaml": "bool",
    "rules_yaml_file": "str",
    "rules_files": "strlist",
    "rules_max_chars": "int",
    "project_profile": "bool",
    "profile_max_chars": "int",
    "read_dirs": "strlist",
}

#: Allowed values for the enum config keys (B30). ``load`` checks these
#: with the same messages and exits as before; ``hunt_mode`` keeps its
#: fallback to ``"sweep"``.
CHOICES = {
    "router": ("docs", "a", "b"),
    "review_docs": ("auto", "all", "none"),
    "report_mode": ("hound", "scout"),
    "merge_policy": ("ask", "clean"),
    "pre_existing": ("always", "mr", "never"),
    "hunt_mode": ("sweep", "questions"),
}

_ENGINE_TYPES = {
    "cmd_tools": "strlist",
    "cmd_notools": "strlist",
    "model": "str",
    "effort": "str",
    "tools": "str",
    "env": "strmap",
    "stdin": "str",
    "stdin_ok": "bool",
    "untested": "bool",
    "experimental": "bool",
    "start_gap_seconds": "float",
    "output_json": "bool",
}


def render_toml(overrides: dict) -> str:
    """Return ``_default_toml()`` with top-level keys replaced in place.

    Only keys present in ``overrides`` are replaced; the trailing
    comments stay. Engine blocks are untouched.
    """
    text = _default_toml()
    if not overrides:
        return text
    import re as _re

    _fmt = _fmt_value

    lines = text.splitlines()
    out = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("[") or stripped.startswith("#"):
            out.append(line)
            continue
        if "=" not in line:
            out.append(line)
            continue
        name = line.split("=", 1)[0].strip()
        if name in overrides:
            _m = _re.match(r"^(.*?)(\s+#.*)?$", line.split("=", 1)[1])
            comment = ""
            if _m is not None and _m.group(2):
                comment = _m.group(2)
                if not comment.startswith(" "):
                    comment = " " + comment
            # Preserve one space before an inline comment.
            if comment and not comment.startswith("  ") and not comment.startswith(" "):
                comment = " " + comment
            out.append("%s = %s%s" % (name, _fmt(overrides[name]), comment))
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def _describe(value):
    if isinstance(value, bool):
        return "boolean %r" % value
    if isinstance(value, str):
        return "string %r" % value
    return "%r" % (value,)


def _check_type(key, value):
    kind = _KNOWN_TYPES[key]
    if kind == "str":
        ok = isinstance(value, str)
        want = "a string"
    elif kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
        want = "an integer"
    elif kind == "float":
        ok = (isinstance(value, (int, float))
              and not isinstance(value, bool))
        want = "a number"
    elif kind == "bool":
        ok = isinstance(value, bool)
        want = "a boolean"
    elif kind == "strlist":
        ok = isinstance(value, list) and all(
            isinstance(item, str) for item in value
        )
        want = "a list of strings"
    else:  # pragma: no cover - defensive
        ok = False
        want = "a known type"
    if not ok:
        print(
            "radarhound: config key '%s' must be %s, got %r"
            % (key, want, value),
            file=sys.stderr,
        )
        raise SystemExit(2)


def _check_engine_type(dotted, value):
    kind = _ENGINE_TYPES[dotted.rsplit(".", 1)[-1]]
    if kind == "str":
        ok = isinstance(value, str)
        want = "a string"
    elif kind == "float":
        ok = (isinstance(value, (int, float))
              and not isinstance(value, bool))
        want = "a number"
    elif kind == "bool":
        ok = isinstance(value, bool)
        want = "a boolean"
    elif kind == "strlist":
        ok = isinstance(value, list) and all(
            isinstance(item, str) for item in value
        )
        want = "a list of strings"
    elif kind == "strmap":
        ok = isinstance(value, dict) and all(
            isinstance(key, str) and isinstance(item, str)
            for key, item in value.items()
        )
        want = "a table of strings"
    else:  # pragma: no cover - defensive
        ok = False
        want = "a known type"
    if not ok:
        print(
            "radarhound: config key '%s' must be %s, got %s"
            % (dotted, want, _describe(value)),
            file=sys.stderr,
        )
        raise SystemExit(2)


_WARNED = set()


def _warn_once(text):
    """Print a config warning once per process: the config is loaded
    several times in one review (#49)."""
    if text in _WARNED:
        return
    _WARNED.add(text)
    print(text, file=sys.stderr)


#: The engine keys that say which program runs, in which form and with
#: what.
_RUN_KEYS = ("cmd_tools", "cmd_notools", "env", "tools", "stdin")


def _merge_engines(cfg, table, root):
    if not isinstance(table, dict):
        print(
            "radarhound: config key 'engines' must be a table, got %s"
            % _describe(table),
            file=sys.stderr,
        )
        raise SystemExit(2)
    for name, override in table.items():
        dotted = "engines.%s" % name
        if not isinstance(override, dict):
            print(
                "radarhound: config key '%s' must be a table, got %s"
                % (dotted, _describe(override)),
                file=sys.stderr,
            )
            raise SystemExit(2)
        new = name not in cfg.engines
        merged = {} if new else copy.deepcopy(cfg.engines[name])
        refused = False
        for key, value in override.items():
            key_dotted = "%s.%s" % (dotted, key)
            if key not in _ENGINE_TYPES:
                _warn_once(
                    "radarhound: warning: unknown config key '%s' ignored"
                    % key_dotted)
                continue
            _check_engine_type(key_dotted, value)
            # A program to run counts only from the user's own file: in a
            # committed one, whoever can change it could run anything.
            why = (_came_with_repository(root)
                   if key in _RUN_KEYS and value != merged.get(key) else "")
            if why:
                _warn_once("radarhound: warning: %s is not used: %s"
                           % (key_dotted, why))
                refused = True
                continue
            merged[key] = copy.deepcopy(value)
        # An override of a shipped command is warned about where it is
        # used (warn_engine_overrides), not on every load (#49).
        # A new engine without its command is no engine at all.
        if not (new and refused):
            cfg.engines[name] = merged


_WARNED_OVERRIDES = set()


def warn_engine_overrides(cfg, names=None):
    """Warn on stderr for shipped engine command overrides in ``cfg``.

    Compares ``cfg.engines`` against :data:`SHIPPED_ENGINES` key by key;
    when a shipped engine overrides ``cmd_tools``, ``cmd_notools`` or
    ``env``, prints a stderr warning naming the engine and key.
    ``engines.get_engine`` calls it for each engine it builds, and ``rh
    canary`` for all, so a stale project config cannot silently keep an
    unsafe command. ``names``, when given, limits the warnings to those
    engines; each warning is printed once per process (#49).
    """
    engines = getattr(cfg, "engines", None) or {}
    wanted = None if names is None else {str(name) for name in names if name}
    for name, spec in engines.items():
        if name not in SHIPPED_ENGINES:
            continue
        if wanted is not None and name not in wanted:
            continue
        if not isinstance(spec, dict):
            continue
        shipped = SHIPPED_ENGINES.get(name) or {}
        for key in ("cmd_tools", "cmd_notools", "env"):
            if key in spec and spec.get(key) != shipped.get(key):
                seen = (name, key, repr(spec.get(key)))
                if seen in _WARNED_OVERRIDES:
                    continue
                _WARNED_OVERRIDES.add(seen)
                print(
                    "radarhound: warning: engines.%s.%s overrides the "
                    "shipped default; run `rh canary %s` again after any "
                    "change" % (name, key, name),
                    file=sys.stderr,
                )


_CHECKED_TARGETS = set()

#: Branch names listed at most in the missing-target warning.
TARGET_LIST_MAX = 10


def branch_list(root):
    """Local and remote-tracking branch names, at most
    :data:`TARGET_LIST_MAX` of them, joined for a message."""
    prefixes = ("refs/heads/", "refs/remotes/")
    try:
        refs = gitutil.run(
            ["for-each-ref", "--format=%(refname)", *prefixes], cwd=root,
        ).splitlines()
    except gitutil.GitError:
        refs = []
    available = sorted({
        ref.removeprefix(prefix) for ref in refs for prefix in prefixes
        if ref.startswith(prefix) and not ref.endswith("/HEAD")})
    shown = ", ".join(available[:TARGET_LIST_MAX]) or "(none)"
    if len(available) > TARGET_LIST_MAX:
        shown += " and %d more" % (len(available) - TARGET_LIST_MAX)
    return shown


def check_target_branch(root, branch=None):
    """Warn once when the configured ``target_branch`` names nothing in
    this clone (#88). Called where the value is shown or set, not on
    every load: a ``--mr``/``--pr``/``--base`` review does not use it,
    and a review that does fails with the same text (scope.resolve)."""
    if branch is None:
        branch = load(root).target_branch
    _warn_missing_target_branch(root, branch)


def _warn_missing_target_branch(root, branch):
    """Warn once when ``target_branch`` names nothing a review can use.

    The review runs ``git merge-base <target_branch> HEAD``, which takes
    a branch, a tag or a commit id, and fetches ``<remote>/<branch>``
    first; so the check is the same, with no fetch (#88). Outside a git
    repository nothing is checked. Only when it fails are the branches
    listed, at most :data:`TARGET_LIST_MAX` of them.
    """
    try:
        key = (str(Path(root).resolve()), str(branch))
    except (OSError, ValueError):
        key = (str(root), str(branch))
    if key in _CHECKED_TARGETS:
        return
    _CHECKED_TARGETS.add(key)
    try:
        gitutil.run(["rev-parse", "--git-dir"], cwd=root)
    except gitutil.GitError:
        # Config files can also be loaded outside a Git working tree.
        return
    try:
        gitutil.run(["rev-parse", "--verify", "--quiet",
                     "%s^{commit}" % branch], cwd=root)
        return
    except gitutil.GitError:
        pass
    try:
        remotes = gitutil.run(["remote"], cwd=root).split()
    except gitutil.GitError:
        remotes = []
    if "/" in branch and branch.split("/", 1)[0] in remotes:
        # Not fetched yet; a review fetches <remote>/<branch> first.
        return
    shown = branch_list(root)
    _warn_once(
        "radarhound: warning: target_branch %r is not a branch, tag or "
        "commit in this clone; branches: %s" % (branch, shown)
    )


def _in_git(root, pathspec):
    """The files that git has at ``pathspec``, or None without an answer."""
    try:
        return gitutil.run(["ls-files", "-z", "--", pathspec],
                           cwd=root).split("\0")[:-1]
    except gitutil.GitError:
        return None


def _came_with_repository(root):
    """Why the config file is not the user's own (git has it, or does not
    say for a repository), or "" when it is."""
    came = _in_git(root, ":(icase).radarhound")
    if came is None:
        if any((folder / ".git").exists()
               for folder in (root.resolve(), *root.resolve().parents)):
            return "git does not say whether it has the config file"
    elif {name.lower() for name in came} & {
            ".radarhound", ".radarhound/config.toml"}:
        return "it counts only in a config file that git does not have"
    return ""


def _holds(folder, inner):
    """Whether ``inner`` is ``folder`` or lies in it (both real paths)."""
    try:
        return os.path.commonpath([folder, inner]) == folder
    except ValueError:
        return False  # another drive


def _usable_read_dirs(root, entries):
    """The folders of ``read_dirs`` as full paths (#204, #384); a relative
    one starts at ``root``. A config file that came with the repository
    names none: whoever can change that file could name any folder of the
    user's computer. A folder that cannot be used is named and left out: a
    missing one, one that holds the home folder, the snapshots of other
    reviews or this repository, and one with files of the repository (an
    engine would see the working files, not the reviewed commit)."""
    if not entries:
        return []
    came = _in_git(root, ":(icase).radarhound")
    if came is None:
        _warn_once("radarhound: warning: read_dirs is not used: git does not "
                   "say whether it has the config file")
        return []
    if {name.lower() for name in came} & {
            ".radarhound", ".radarhound/config.toml"}:
        _warn_once("radarhound: warning: read_dirs is not used: it counts "
                   "only in a config file that git does not have")
        return []
    top = os.path.realpath(str(root))
    held = ((os.path.realpath(os.path.expanduser("~")),
             "holds your home folder"),
            (os.path.realpath(tempfile.gettempdir()),
             "holds the snapshots of other reviews"),
            (top, "holds this repository"))
    folders = []
    for entry in entries:
        folder = os.path.realpath(
            os.path.join(str(root), os.path.expanduser(entry)))
        why = ""
        if not entry.strip() or not os.path.isdir(folder):
            why = "is not a folder"
        for inner, words in held:
            if _holds(folder, inner):
                why = why or words
        if not why and _holds(top, folder):
            # A submodule is one entry with the name of the folder.
            inside = os.path.relpath(folder, top).replace(os.sep, "/")
            came = _in_git(root, ":(icase,literal)" + inside)
            if came is None:
                why = "could not be checked with git"
            elif {name.lower() for name in came} - {inside.lower()}:
                why = "holds files of this repository"
        if why:
            _warn_once("radarhound: warning: read_dirs: '%s' %s; left out"
                       % (entry, why))
        elif folder not in folders:
            folders.append(folder)
    return folders


def load(root=None):
    """Load and merge config: defaults plus ``.radarhound/config.toml``."""
    root = Path(root) if root is not None else Path.cwd()
    cfg = default_config()
    path = root / ".radarhound" / "config.toml"
    if not path.exists():
        return cfg
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except SystemExit:
        raise
    except Exception as exc:
        print("radarhound: error reading config: %s" % exc, file=sys.stderr)
        raise SystemExit(2)
    if not isinstance(data, dict):  # pragma: no cover - defensive
        print(
            "radarhound: config key '<file>' must hold a TOML table",
            file=sys.stderr,
        )
        raise SystemExit(2)
    for key, value in data.items():
        if key == "engines":
            _merge_engines(cfg, value, root)
            continue
        if key == "engine_profiles":
            # Checked where a profile is used (enginechoice.with_profile).
            cfg.engine_profiles = value
            continue
        if key not in _KNOWN_TYPES:
            _warn_once(
                "radarhound: warning: unknown config key '%s' ignored" % key)
            continue
        _check_type(key, value)
        setattr(cfg, key, value)
    if cfg.router not in CHOICES["router"]:
        print(
            "radarhound: config key 'router' must be one of %s, got %r"
            % (", ".join("'%s'" % c for c in CHOICES["router"]), cfg.router),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if cfg.review_docs not in CHOICES["review_docs"]:
        print(
            "radarhound: config key 'review_docs' must be one of %s, "
            "got %r"
            % (", ".join("'%s'" % c for c in CHOICES["review_docs"]),
               cfg.review_docs),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if cfg.report_mode not in CHOICES["report_mode"]:
        print(
            "radarhound: config key 'report_mode' must be one of %s, "
            "got %r"
            % (", ".join("'%s'" % c for c in CHOICES["report_mode"]),
               cfg.report_mode),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if cfg.merge_policy not in CHOICES["merge_policy"]:
        print(
            "radarhound: config key 'merge_policy' must be one of %s, "
            "got %r"
            % (", ".join("'%s'" % c for c in CHOICES["merge_policy"]),
               cfg.merge_policy),
            file=sys.stderr,
        )
        raise SystemExit(2)
    if cfg.hunt_mode not in CHOICES["hunt_mode"]:
        _warn_once(
            "radarhound: warning: unknown hunt_mode %r, using 'sweep'"
            % (cfg.hunt_mode,))
        cfg.hunt_mode = "sweep"
    # Also true when none of the folders can be used.
    cfg.read_dirs_set = bool(cfg.read_dirs)
    cfg.read_dirs = _usable_read_dirs(root, cfg.read_dirs)
    if cfg.pre_existing not in CHOICES["pre_existing"]:
        print(
            "radarhound: config key 'pre_existing' must be one of %s, "
            "got %r"
            % (", ".join("'%s'" % c for c in CHOICES["pre_existing"]),
               cfg.pre_existing),
            file=sys.stderr,
        )
        raise SystemExit(2)
    return cfg


def _toml_comment_start(text):
    """Return the index of the ``#`` starting a TOML comment, or None.

    Scans ``text`` while tracking single/double quoted strings (with
    backslash escapes); the first ``#`` outside a string starts the
    comment, so ``#`` inside a quoted value is kept as data.
    """
    in_single = False
    in_double = False
    escaped = False
    for i, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\" and (in_single or in_double):
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char == "#" and not in_single and not in_double:
            return i
    return None


def key_help():
    """Return ``{key: help}`` parsed from the ``_default_toml()`` template.

    Each ``key = value  # help`` line contributes its trailing comment
    (stripped); keys without a comment map to ``""``.
    """
    helps = {}
    for line in _default_toml().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("[") or stripped.startswith("#"):
            continue
        if "=" not in line:
            continue
        name = line.split("=", 1)[0].strip()
        if not name or name not in _KNOWN_TYPES:
            continue
        _left, right = line.split("=", 1)
        idx = _toml_comment_start(right)
        if idx is None:
            helps[name] = ""
        else:
            helps[name] = right[idx + 1:].strip()
    return helps


def describe(root=None):
    """Return one row per config key for ``root``.

    Each row is ``{"key", "type", "value" (effective, from ``load``),
    "default" (from ``default_config``), "source" (``"file"`` when the key
    is set in the file's top level else ``"default"``), "choices" (list or
    None), "help"}`` in ``Config`` field order.
    """
    root = Path(root) if root is not None else Path.cwd()
    cfg = load(root)
    defaults = default_config()
    helps = key_help()
    file_keys = set()
    path = root / ".radarhound" / "config.toml"
    if path.exists():
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except Exception:
            data = {}
        if isinstance(data, dict):
            file_keys = {key for key in data if key in _KNOWN_TYPES}
    rows = []
    for name in Config.__dataclass_fields__:
        if name not in _KNOWN_TYPES:
            continue
        rows.append({
            "key": name,
            "type": _KNOWN_TYPES[name],
            "value": getattr(cfg, name),
            "default": getattr(defaults, name),
            "source": "file" if name in file_keys else "default",
            "choices": list(CHOICES[name]) if name in CHOICES else None,
            "help": helps.get(name, ""),
        })
    return rows


_BOOL_TRUE_WORDS = {"true", "on", "yes"}
_BOOL_FALSE_WORDS = {"false", "off", "no"}


def _unknown_key_error(key):
    matches = difflib.get_close_matches(
        key, list(_KNOWN_TYPES.keys()), n=3, cutoff=0.6)
    if matches:
        return ValueError(
            "unknown config key '%s'; did you mean %s?" % (
                key, ", ".join("'%s'" % match for match in matches)))
    return ValueError("unknown config key '%s'" % key)


def parse_value(key, raw):
    """Parse the string ``raw`` for config ``key``; raise ValueError on error.

    Types are validated with the same rules as ``_check_type`` but raise
    ``ValueError`` (never ``SystemExit``); the ``CHOICES`` check runs last.
    """
    if key not in _KNOWN_TYPES:
        raise _unknown_key_error(key)
    kind = _KNOWN_TYPES[key]
    text = raw if isinstance(raw, str) else str(raw)
    stripped = text.strip()
    if kind == "bool":
        low = stripped.lower()
        if low in _BOOL_TRUE_WORDS:
            value = True
        elif low in _BOOL_FALSE_WORDS:
            value = False
        else:
            raise ValueError(
                "config key '%s' must be a boolean, got %r" % (key, raw))
    elif kind == "int":
        try:
            value = int(stripped, 10)
        except (TypeError, ValueError):
            raise ValueError(
                "config key '%s' must be an integer, got %r" % (key, raw))
    elif kind == "float":
        try:
            value = float(stripped)
        except (TypeError, ValueError):
            raise ValueError(
                "config key '%s' must be a number, got %r" % (key, raw))
    elif kind == "strlist":
        if stripped.startswith("["):
            try:
                parsed = tomllib.loads("v = " + stripped)
            except Exception:
                raise ValueError(
                    "config key '%s' must be a list of strings, got %r"
                    % (key, raw))
            candidate = parsed.get("v") if isinstance(parsed, dict) else None
            if (not isinstance(candidate, list)
                    or not all(isinstance(item, str) for item in candidate)):
                raise ValueError(
                    "config key '%s' must be a list of strings, got %r"
                    % (key, raw))
            value = candidate
        else:
            if stripped == "":
                value = []
            else:
                value = [part.strip() for part in stripped.split(",")]
                value = [part for part in value if part != ""]
    else:  # str: taken verbatim, stripping one pair of surrounding quotes
        value = stripped
        if (len(value) >= 2 and value[0] == value[-1]
                and value[0] in ("'", '"')):
            value = value[1:-1]
    if kind == "str":
        ok, want = isinstance(value, str), "a string"
    elif kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
        want = "an integer"
    elif kind == "float":
        ok = (isinstance(value, (int, float))
              and not isinstance(value, bool))
        want = "a number"
    elif kind == "bool":
        ok, want = isinstance(value, bool), "a boolean"
    elif kind == "strlist":
        ok = (isinstance(value, list)
              and all(isinstance(item, str) for item in value))
        want = "a list of strings"
    else:  # pragma: no cover - defensive
        ok, want = False, "a known type"
    if not ok:
        raise ValueError(
            "config key '%s' must be %s, got %r" % (key, want, raw))
    if key in CHOICES and value not in CHOICES[key]:
        raise ValueError(
            "config key '%s' must be one of %s, got %r" % (
                key, ", ".join("'%s'" % choice for choice in CHOICES[key]),
                value))
    return value


_replace_retry = fsutil.replace_retry


def _write_atomic(path, data):
    """Write the bytes ``data`` to ``path`` through a temp file in the same
    directory and :func:`_replace_retry`. When that fails, ``path`` keeps
    what it held, the temp file is removed and the error propagates."""
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="wb", dir=str(path.parent), delete=False) as handle:
            tmp_name = handle.name
            handle.write(data)
        _replace_retry(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def set_value(root, key, value):
    """Edit ``<root>/.radarhound/config.toml`` in place; return its Path.

    Finds the first top-level line (before the first ``[table]`` header)
    naming ``key`` and replaces only its value, keeping the trailing
    ``# comment``; when no such line exists, inserts
    ``key = <value>  # <help>`` just before the first ``[table]`` header
    or at the end. The write is atomic (temp file in the same dir plus
    ``os.replace``, retried briefly on a Windows file lock); when the
    post-write ``load`` fails, the old bytes are
    restored, with an atomic write too (or in place when the file stays
    locked), and a ``ValueError`` is raised.
    Two writers running at once
    can still lose one update: each reads the file, then replaces it,
    and the later replace wins.
    """
    root = Path(root) if root is not None else Path.cwd()
    path = root / ".radarhound" / "config.toml"
    if not path.exists():
        raise ValueError("no .radarhound/config.toml here; run rh init")
    if key not in _KNOWN_TYPES:
        raise _unknown_key_error(key)
    old_bytes = path.read_bytes()
    old_text = old_bytes.decode("utf-8")
    newline = "\r\n" if "\r\n" in old_text else "\n"
    lines = old_text.splitlines()
    table_idx = None
    for i, line in enumerate(lines):
        if line.strip().startswith("["):
            table_idx = i
            break
    search_end = table_idx if table_idx is not None else len(lines)
    found = None
    for i in range(search_end):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in line:
            continue
        if line.split("=", 1)[0].strip() == key:
            found = i
            break
    if found is not None:
        _left, right = lines[found].split("=", 1)
        idx = _toml_comment_start(right)
        if idx is None:
            lines[found] = "%s = %s" % (key, _fmt_value(value))
        else:
            before = right[:idx]
            after = right[idx:]
            spaces = before[len(before.rstrip()):]
            if not spaces:
                spaces = "  "
            lines[found] = "%s = %s%s%s" % (
                key, _fmt_value(value), spaces, after)
    else:
        help_text = key_help().get(key, "")
        if help_text:
            new_line = "%s = %s  # %s" % (key, _fmt_value(value), help_text)
        else:
            new_line = "%s = %s" % (key, _fmt_value(value))
        if table_idx is not None:
            lines.insert(table_idx, new_line)
        else:
            lines.append(new_line)
    new_text = newline.join(lines) + newline
    _write_atomic(path, new_text.encode("utf-8"))
    try:
        load(root)
    except (SystemExit, Exception) as load_exc:
        try:
            try:
                _write_atomic(path, old_bytes)
            except PermissionError:
                # On Windows a program that holds the file open blocks the
                # replace, but often not a write into the file.
                path.write_bytes(old_bytes)
        except OSError as exc:
            # ``load`` prints its own message before a SystemExit. The bad
            # line need not be the one just set.
            cause = ("the error above names the cause"
                     if isinstance(load_exc, SystemExit)
                     else "the cause: %s" % load_exc)
            raise ValueError(
                "config would not load after setting %s, and the old file "
                "could not be put back (%s); fix .radarhound/config.toml by "
                "hand, %s" % (key, exc, cause))
        raise ValueError(
            "config would not load after setting %s; restored" % key)
    return path


def effective_pre_existing_on(flag, config_value, incremental):
    """Return True when pre-existing defects are reported for a run.

    ``flag`` is the ``--pre-existing`` override (``"on"``, ``"off"`` or
    None); ``config_value`` is the ``pre_existing`` config value;
    ``incremental`` is ``Scope.incremental`` for the run. The flag wins
    when given; otherwise ``"always"`` is on, ``"never"`` is off, and
    ``"mr"`` is on only when the run is NOT incremental (a first review,
    ``--full``, or ``--scope mr``).
    """
    if flag == "on":
        return True
    if flag == "off":
        return False
    if config_value == "always":
        return True
    if config_value == "never":
        return False
    return not bool(incremental)


def match_glob(path, pattern):
    """Match a repo-relative path against one glob pattern.

    Uses ``fnmatch`` on POSIX-style paths (case-sensitive), with ``**/``
    also matching zero directories, so ``**/*.md`` matches ``README.md``.
    """
    text = str(path).replace("\\", "/")
    pat = str(pattern).replace("\\", "/")
    if fnmatch.fnmatchcase(text, pat):
        return True
    if "**/" in pat:
        alt = pat.replace("**/", "")
        if fnmatch.fnmatchcase(text, alt):
            return True
    return False


def matches_any(path, patterns):
    """Return True when ``path`` matches at least one glob in ``patterns``."""
    for pattern in patterns or []:
        if match_glob(path, pattern):
            return True
    return False
