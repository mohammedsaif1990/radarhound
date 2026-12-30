"""Command line interface: ``rh init``, ``rh review``, ``rh canary`` (B1),
plus ``rh lessons``, ``rh feedback`` and ``rh learn`` (B2),
plus ``rh eval`` and ``rh stats`` and ``--mr``/``--post`` (B3)."""

from __future__ import annotations

import argparse
import sys


def version_line():
    """``rh <version> (<package folder>)``: the folder shows which of
    several installs (a uv tool, pip, a source checkout) is running (#86)."""
    from pathlib import Path

    from . import __version__

    return "rh %s (%s)" % (__version__, Path(__file__).resolve().parent)


class _VersionAction(argparse.Action):
    """Print :func:`version_line` as is. argparse's own ``version``
    action re-wraps the text to the terminal width, which splits the
    folder, the part meant to be copied or compared."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS,
                 default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings, dest=dest, default=default,
                         nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        print(version_line())
        parser.exit(0)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="rh", description="Radarhound code reviewer"
    )
    parser.add_argument(
        "--version", action=_VersionAction,
        help="print the version and where it is installed, then exit")
    parser.add_argument(
        "--memory-dir", default=".radarhound/memory",
        dest="memory_dir",
        help="memory directory (default .radarhound/memory)",
    )
    sub = parser.add_subparsers(dest="cmd")
    setup_parser = sub.add_parser(
        "setup", help="set up Radarhound in this repo, step by step (start here)")
    setup_parser.add_argument(
        "--agent", choices=["claude-code", "codex", "opencode", "none"],
        default=None, help="the coding agent you work in (default: ask)")
    setup_parser.add_argument(
        "--yes", action="store_true",
        help="accept every default without asking")
    setup_parser.add_argument(
        "--no-canary", action="store_true",
        help="skip the engine check and the project profile (no model calls)")
    init_parser = sub.add_parser("init", help="create .radarhound/ in this git repo")
    init_parser.add_argument(
        "--no-engine", action="store_true",
        help="skip the engine profile call",
    )
    init_parser.add_argument(
        "--refresh", action="store_true",
        help="re-run discovery and rewrite project.json/project.md",
    )
    review = sub.add_parser("review", help="review the current change scope")
    review.add_argument("--base", default=None, help="base ref (default: config)")
    review.add_argument(
        "--head", default=None,
        help="head ref (default: HEAD); a branch name this clone lacks is fetched from the remote that has it (origin when it is the only remote) and reviewed as <remote>/<name>",
    )
    review.add_argument(
        "--no-fetch", action="store_true",
        help="review against the local copy of the base without fetching it first",
    )
    review.add_argument(
        "--branch", default=None,
        help="state key for this run (read and write), overriding the head branch name; it does not choose what is reviewed (use --head); must match the checked-out branch unless --head is given; ignored with --mr (the MR source branch is already the key)",
    )
    review.add_argument(
        "--scope", default=None, choices=("mr", "latest", "commit"),
        help="mr: review the whole MR range; latest: review only what changed since the last review under this key (the whole range when there is none, or its commit is no longer in the branch); commit: review only the head commit, against its first parent",
    )
    review.add_argument(
        "--pre-existing", default=None, choices=("on", "off"),
        help="report pre-existing defects for one run (default: config)",
    )
    review.add_argument(
        "--full", action="store_true", help="ignore incremental state"
    )
    review.add_argument(
        "--dry-run",
        action="store_true",
        help="print the decision and chunks, write nothing",
    )
    review.add_argument("--pr", default=None, metavar="N",
                        help="review GitHub pull request N (needs gh)")
    review.add_argument("--mr", default=None, metavar="N",
                        help="review GitLab MR N (needs glab)")
    review.add_argument("--post", action="store_true",
                        help="with --pr or --mr: post the review as one comment on the pull "
                             "or merge request (a later --post edits it; with --scope latest it "
                             "adds a comment for the new commits instead)")
    review.add_argument("--title", default=None,
                        help="MR title for local reviews (before an MR exists)")
    review.add_argument("--description-file", default=None,
                        dest="description_file", metavar="PATH",
                        help="file with MR description for local reviews")
    review.add_argument("--decided", default=None, metavar="FILE",
                        help="text file with facts the repository does not "
                             "show, one per line (a job that was removed "
                             "from the server, what is out of scope); the "
                             "report lists each finding that one settles")
    review.add_argument("--hunt-mode", default=None, dest="hunt_mode",
                        choices=("sweep", "questions"),
                        help="hunt mode for this run (default: config)")
    review.add_argument("--mode", default=None, dest="report_mode",
                        choices=("hound", "scout"),
                        help="report mode for this run (default: config)")
    review.add_argument("--engine", action="append", default=None,
                        dest="engine_choice", metavar="PASS=ENGINE",
                        help="run one pass (hunt, verify, ask, triage or "
                             "classifier) on another engine, for this review "
                             "only; may be given once per pass")
    review.add_argument("--profile", default=None, metavar="NAME",
                        help="take the engines of several passes from "
                             "[engine_profiles.NAME] in the config, for this "
                             "review only; --engine wins over it")
    review.add_argument("--again", action="store_true",
                        help="review the range even if it was already reviewed")
    review.add_argument("--resume", action="store_true",
                        help="finish the newest incomplete questions-mode review of the same range and head")
    review.add_argument("--wait", action="store_true", help="when another review is running in this repo, wait for it to end instead of exiting 3")
    review.add_argument("--force", action="store_true",
                        help="review a scope of more files than max_scope_files")
    review.add_argument("--fail-on", default=None, dest="fail_on",
                        choices=("critical", "major", "minor"),
                        help="exit 6 when the review has a finding of this severity or "
                             "higher, so a pull request check can block a merge (not for "
                             "pre-existing or declined ones)")
    sub.add_parser(
        "ci", usage="rh ci [options of rh review]",
        help="in a job of GitHub Actions or GitLab CI: review the pull or "
             "merge request that started it and post the review")
    running = sub.add_parser(
        "running",
        help="list radarhound reviews and distillations running on this "
             "machine (exit 1 when there is one); run it before upgrading "
             "radarhound")
    running.add_argument("--wait", action="store_true",
                         help="wait until no review is running")
    running.add_argument("--timeout", type=_minutes_arg, default=60.0,
                         help="minutes --wait waits at most (default 60)")
    canary = sub.add_parser("canary", help="canary-check engines")
    canary.add_argument(
        "engines", nargs="*", help="engines to check (default: all)"
    )
    follow = sub.add_parser(
        "follow", help="follow a branch and review every new push")
    follow.add_argument("--source", default=None, required=True,
                        help="path or remote to fetch the branch from")
    follow.add_argument("--branch", default=None, required=True,
                        help="branch to follow (state key for each review)")
    follow.add_argument("--base", default=None,
                        help="base ref (stop when the head is merged into it)")
    follow.add_argument("--interval", default=120, type=float,
                        help="seconds between fetches (default 120)")
    follow.add_argument("--hours", default=8.0, type=float,
                        help="how long to follow, in hours, checked "
                        "between reviews (default 8.0)")
    follow.add_argument("--once", action="store_true",
                        help="fetch and review once, then stop")
    follow.add_argument("--mode", default=None, dest="report_mode",
                        choices=("hound", "scout"),
                        help="report mode for this run (default: config)")

    lessons = sub.add_parser("lessons", help="manage project lessons")
    lessons_sub = lessons.add_subparsers(dest="lessons_cmd", required=True)
    lessons_list = lessons_sub.add_parser("list", help="list lessons")
    lessons_list.add_argument(
        "--all", action="store_true",
        help="include retired lessons",
    )
    lessons_list.add_argument(
        "--cites-from", default=None, metavar="N", type=int,
        help="only lessons citing MR >= N",
    )
    lessons_show = lessons_sub.add_parser("show", help="show one lesson")
    lessons_show.add_argument("id", help="lesson id, e.g. L7")
    lessons_retire = lessons_sub.add_parser(
        "retire", help="retire one lesson")
    lessons_retire.add_argument("id", help="lesson id, e.g. L7")
    lessons_retire.add_argument(
        "--reason", default=None, required=True,
        help="why this lesson is retired",
    )
    lessons_replace = lessons_sub.add_parser(
        "replace", help="retire one lesson and add its new text")
    lessons_replace.add_argument("id", help="lesson id, e.g. L7")
    lessons_replace.add_argument(
        "--text", default=None, required=True,
        help="what holds now (1-300 chars); kind and scope stay",
    )
    lessons_add = lessons_sub.add_parser("add", help="add one lesson")
    lessons_add.add_argument(
        "--kind", default=None, required=True,
        choices=("check", "suppress", "fact"),
        help="lesson kind",
    )
    lessons_add.add_argument(
        "--scope", default=[], action="append",
        help="scope glob (repeatable; omit for the whole repo)",
    )
    lessons_add.add_argument(
        "--text", default=None, required=True, help="lesson text (1-300 chars)"
    )

    feedback = sub.add_parser("feedback", help="record human feedback")
    feedback.add_argument("fp", nargs="?", default=None,
                          help="finding fingerprint")
    feedback.add_argument("verb", nargs="?", default=None,
                          help="accept|decline|fixed")
    feedback.add_argument("--reason", default="",
                          help="why (stored on the item)")
    feedback.add_argument("--own", action="store_true",
                          help="this finding only: not its group's other "
                               "findings, and not as part of its group's "
                               "verdict")
    feedback.add_argument("--miss", action="store_true",
                          help="a defect Radarhound did not raise")
    feedback.add_argument("--file", default=None,
                          help="miss file path (with --miss)")
    feedback.add_argument("--title", default=None,
                          help="miss title (with --miss)")
    feedback.add_argument("--body", default="",
                          help="miss body (with --miss)")
    feedback.add_argument("--severity", default="Major",
                          help="miss severity (with --miss)")

    learn = sub.add_parser("learn", help="learn from feedback and history")
    learn.add_argument("--distill", action="store_true",
                       help="distill undistilled feedback into lessons")
    learn.add_argument("--import-history", default=None, metavar="FILE",
                       dest="import_history",
                       help="import review-bot history jsonl")
    learn.add_argument("--repo", default=None,
                       help="repo label filter (default: repo_label)")
    learn.add_argument("--since", default=None, type=int,
                       help="only MRs >= N")
    learn.add_argument("--before", default=None, type=int,
                       help="only MRs < N")
    learn.add_argument("--from-gitlab", default=None, metavar="MR",
                       dest="from_gitlab", type=int,
                       help="learn from one GitLab MR")
    learn.add_argument("--from-github", default=None, metavar="PR",
                       dest="from_github", type=int,
                       help="learn from one GitHub pull request: the findings "
                       "of review_bot_users and the replies")

    evaluation = sub.add_parser("eval", help="evaluate on an answer key")
    evaluation.add_argument("key", help="path to key json")
    evaluation.add_argument("--mr", default=None, metavar="N,...",
                            help="subset of MRs (default: all entries)")
    evaluation.add_argument("--no-memory", action="store_true",
                            dest="no_memory",
                            help="run with an empty lesson set")
    evaluation.add_argument("--repeat", default=2, type=int,
                            help="repeats per MR (default 2)")
    evaluation.add_argument("--seed", default=1, type=int,
                            help="seed for extras sampling")
    evaluation.add_argument("--allow-unverifiable", action="store_true",
                            dest="allow_unverifiable",
                            help="allow lessons with no MR source")
    evaluation.add_argument("--context", default=None, metavar="FILE",
                            help="JSON file with per-MR title/description")
    evaluation.add_argument("--parallel-mrs", default=1, type=int,
                            dest="parallel_mrs", metavar="N",
                            help="parallel MRs (default 1); engine calls in "
                            "flight can reach parallel_mrs x parallel, "
                            "so quota use multiplies with it")
    evaluation.add_argument("--hunt-mode", default=None, dest="hunt_mode",
                            choices=("sweep", "questions"),
                            help="hunt mode for this run (default: config)")
    evaluation.add_argument("--engine", action="append", default=None,
                            dest="engine_choice", metavar="PASS=ENGINE",
                            help="run one pass on another engine, for this "
                                 "run only, as in rh review; the matcher "
                                 "keeps the verify engine of the config")
    evaluation.add_argument("--profile", default=None, metavar="NAME",
                            help="take the engines of several passes from "
                                 "[engine_profiles.NAME] in the config, for "
                                 "this run only; --engine wins over it")

    compare = sub.add_parser(
        "compare", help="check the findings of a stored review again with "
                        "other verify engines, side by side")
    compare.add_argument("review", nargs="?", default=None,
                         help="review id (default: the newest review with "
                              "findings)")
    compare.add_argument("--verify", required=True, metavar="ENGINE,...",
                         help="the engines, for example claude,codex")

    threads = sub.add_parser(
        "threads", help="check the open review threads of a pull or merge "
                        "request against its code of today")
    where = threads.add_mutually_exclusive_group(required=True)
    where.add_argument("--pr", type=int, metavar="N",
                       help="GitHub pull request N (needs gh)")
    where.add_argument("--mr", type=int, metavar="N",
                       help="GitLab merge request N (needs glab)")
    threads.add_argument("--all", action="store_true", dest="everyone",
                         help="also check threads and read replies of people "
                              "who do not belong to the repository")
    threads.add_argument("--answer", action="store_true",
                         help="reply with the reason in each thread that does "
                              "not hold, and resolve those that a bot began")

    stats = sub.add_parser("stats", help="report reviews/findings/time/money")
    stats.add_argument("--trend", action="store_true",
                       help="print per-eval-run trend and deltas")
    stats.add_argument("--usage", action="store_true",
                       help="print muse/opencode usage output")
    stats.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                       help="only items since this date")

    config_cmd = sub.add_parser("config", help="show, get, or set config")
    config_sub = config_cmd.add_subparsers(dest="config_cmd", required=True)
    config_show = config_sub.add_parser("show", help="show config values")
    config_show.add_argument("--json", action="store_true",
                             help="print describe() as JSON")
    config_get = config_sub.add_parser("get", help="print one config value")
    config_get.add_argument("key", help="config key")
    config_set = config_sub.add_parser("set", help="set one config value")
    config_set.add_argument("key", help="config key")
    config_set.add_argument("value", help="new value")

    slash = sub.add_parser(
        "slash", help="manage the commands for Claude Code, Codex and OpenCode")
    slash_sub = slash.add_subparsers(dest="slash_cmd", required=True)
    slash_install = slash_sub.add_parser(
        "install", help="install slash command files")
    slash_install.add_argument(
        "--agent", choices=["claude-code", "codex", "opencode"],
        default="claude-code",
        help="the coding agent to write them for (default claude-code)")
    slash_place = slash_install.add_mutually_exclusive_group()
    slash_place.add_argument("--dir", default=None,
                             help="directory for command files (default: "
                                  "this repository's .claude/commands, "
                                  ".agents/skills for codex, "
                                  ".opencode/commands for opencode)")
    slash_place.add_argument("--user", action="store_true",
                             help="install in ~/.claude/commands for every "
                                  "project: each command runs in the repo "
                                  "it is typed in (claude-code only)")
    slash_install.add_argument("--prefix", default="rh",
                               help="filename prefix (default rh)")

    page = sub.add_parser("page", help="write a page showing every option and the recent runs")
    page.add_argument("--limit", default=30, type=int,
                      help="how many recent runs to show (default 30)")
    page.add_argument("--print", action="store_true",
                      help="write the HTML to stdout instead of the file")
    return parser


def _value_options(parser):
    """Option strings of ``parser`` that take a value."""
    out = set()
    for action in parser._actions:
        if action.option_strings and action.nargs != 0:
            out.update(action.option_strings)
    return out


def _takes_value(token, options):
    """True when ``token`` is one of ``options`` or, as argparse allows,
    a unique prefix of one (``--tit`` for ``--title``)."""
    if token in options:
        return True
    if not token.startswith("--") or "=" in token:
        return False
    return len([name for name in options if name.startswith(token)]) == 1


def _shorthand_refs(argv):
    """``rh review !12`` means ``--mr 12`` and ``rh review PR#7`` or
    ``#7`` means ``--pr 7`` (#115): the forms GitLab and GitHub print.
    A value of an option, anything after ``--``, and ``!0`` stay as
    typed."""
    import re

    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        review = parser._subparsers._group_actions[0].choices["review"]
    except (AttributeError, IndexError, KeyError):
        return argv
    top_values = _value_options(parser)
    start = 0
    while start < len(argv) and argv[start] != "review":
        token = argv[start]
        if not token.startswith("-"):
            return argv     # another command
        start += 2 if _takes_value(token, top_values) else 1
    if start >= len(argv):
        return argv
    takes_value = _value_options(review)
    out = argv[:start + 1]
    rest = argv[start + 1:]
    for index, token in enumerate(rest):
        if token == "--":
            out += rest[index:]
            break
        if out[-1] != "review" and _takes_value(out[-1], takes_value):
            out.append(token)
            continue
        mr = re.fullmatch(r"!([1-9]\d*)", token)
        pr = re.fullmatch(r"(?:PR)?#([1-9]\d*)", token, re.IGNORECASE)
        if mr:
            out += ["--mr", mr.group(1)]
        elif pr:
            out += ["--pr", pr.group(1)]
        else:
            out.append(token)
    return out


def _command_of(argv):
    """The subcommand in ``argv``, skipping top-level options and their
    values (``--memory-dir m review`` is ``review``)."""
    top_values = _value_options(build_parser())
    index = 0
    while index < len(argv):
        token = argv[index]
        if not token.startswith("-"):
            return token
        index += 2 if _takes_value(token, top_values) else 1
    return ""


#: Commands that run long enough for an upgrade to land under them.
LONG_COMMANDS = ("review", "follow", "learn", "eval")


#: The exit code when radarhound's own files went missing while it ran
#: (an upgrade or reinstall), so the run can be retried (#173).
EXIT_CHANGED_UNDER_IT = 5


def _minutes_arg(text):
    """A finite number of minutes, 0 or more."""
    import argparse
    import math

    try:
        value = float(text)
    except ValueError:
        value = float("nan")
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(
            "%r is not a number of minutes (0 or more)" % (text,))
    return value


def main(argv=None):
    """Entry point (``rh`` console script). Returns an exit code.

    A long command loads all of radarhound first; if radarhound's own
    files still go missing under it (an upgrade or reinstall while it
    ran), it says to run it again instead of a traceback (#125)."""
    from pathlib import Path as _Path

    for stream in (sys.stdout, sys.stderr):
        # A Windows console may not know every character of a finding.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    argv = _shorthand_refs(argv)
    command = _command_of(argv)
    try:
        if command in LONG_COMMANDS:
            from . import review as _review_mod
            _review_mod._preload_modules()
        return _main(argv)
    except TimeoutError as exc:
        from . import fsutil
        if not isinstance(exc, fsutil.LockTimeout):
            raise
        print(exc, file=sys.stderr)
        return 1
    except PermissionError as exc:
        names = [str(name) for name in (exc.filename, exc.filename2) if name]
        shown = " and ".join(names) or "a file"
        from . import fsutil
        if fsutil.is_lock_error(exc):
            print("radarhound: permission denied for %s; another program "
                  "may hold %s open. Close that program and run the "
                  "command again"
                  % (shown, "one of them" if len(names) > 1 else "it"),
                  file=sys.stderr)
        else:
            print("radarhound: permission denied for %s; check that you "
                  "may read, write or run it%s"
                  % (shown, fsutil.held_hint()), file=sys.stderr)
        return 1
    except (ImportError, FileNotFoundError) as exc:
        package = str(_Path(__file__).resolve().parent)
        if isinstance(exc, FileNotFoundError) and not str(
                getattr(exc, "filename", "") or "").startswith(package):
            raise
        print("radarhound: part of radarhound could not be loaded (%s); "
              "it was probably upgraded or reinstalled while `rh %s` ran. "
              "Run it again; if it fails the same way, reinstall radarhound."
              % (exc, command or "..."), file=sys.stderr)
        # Its own exit code (#173): not a refusal or a git error, so a
        # job runner can tell it apart and run it again.
        return EXIT_CHANGED_UNDER_IT


def _main(argv):
    parser = build_parser()
    args, rest = parser.parse_known_args(argv)
    if args.cmd == "ci":
        from .ci import run as run_ci

        return run_ci(rest)
    if rest:
        parser.error("unrecognized arguments: %s" % " ".join(rest))
    memory_dir = getattr(args, "memory_dir", None)
    if memory_dir == ".radarhound/memory":
        pass
    if args.cmd is None:
        from .setup import welcome

        return welcome()
    if args.cmd == "setup":
        from .setup import run as run_setup

        return run_setup(agent=args.agent, yes=args.yes,
                         canary=not args.no_canary)
    if args.cmd == "init":
        from .project import init

        return init(
            no_engine=getattr(args, "no_engine", False),
            refresh=getattr(args, "refresh", False),
        )
    if args.cmd == "review":
        from . import gitutil
        from .review import run_review

        try:
            from .resume import validate_resume_args as _validate_resume

            _validate_resume(args)
            _base = args.base
            _full = args.full
            _scope = getattr(args, "scope", None)
            if _scope == "commit":
                _commit_scope_args(args)
            info = run_review(
                base=_base,
                head=args.head,
                full=_full,
                dry_run=args.dry_run,
                memory_dir=memory_dir,
                mr=args.mr,
                pr=getattr(args, "pr", None),
                post=args.post,
                title=getattr(args, "title", None),
                description_file=getattr(args, "description_file", None),
                decided=getattr(args, "decided", None),
                hunt_mode=getattr(args, "hunt_mode", None),
                no_fetch=getattr(args, "no_fetch", False),
                branch=getattr(args, "branch", None),
                scope_choice=_scope,
                pre_existing=getattr(args, "pre_existing", None),
                report_mode=getattr(args, "report_mode", None),
                again=args.again,
                force=getattr(args, "force", False),
                resume=getattr(args, "resume", False),
                wait_lock=getattr(args, "wait", False),
                engine_choice=_engine_choice(args),
                fail_on=args.fail_on,
            )
        except gitutil.GitError as exc:
            print("radarhound: git error: %s" % exc, file=sys.stderr)
            print("radarhound: no report was written by this run",
                  file=sys.stderr)
            return 2
        except SystemExit as exc:
            if exc.code not in (0, None):
                print("radarhound: no report was written by this run",
                      file=sys.stderr)
            raise
        if isinstance(info, dict) and info.get("json"):
            from pathlib import Path as _Path

            try:
                _json_exists = _Path(str(info.get("json"))).is_file()
            except Exception:
                _json_exists = False
            if _json_exists:
                _maybe_refresh_page(_review_root_from_info(info))
        _gate = 0
        if (args.fail_on and isinstance(info, dict)
                and info.get("json")):
            from . import gate as gate_mod

            _gate = gate_mod.exit_code(info["json"], args.fail_on)
        if isinstance(info, dict) and (
                str(info.get("status", "")) == "incomplete"
                or int(info.get("failed_calls", 0) or 0) > 0):
            if str(info.get("status", "")) == "incomplete":
                try:
                    from . import output as output_mod

                    _warning = output_mod.incomplete_warning(info)
                    _rerun = output_mod.rerun_line(info)
                except Exception:
                    _warning = _rerun = None
                if _warning:
                    print(_warning, file=sys.stderr)
                if _rerun:
                    print(_rerun, file=sys.stderr)
            elif not _gate:
                _steps = sorted({
                    str(call.get("stage") or call.get("pass") or "other")
                    for call in info.get("calls") or []
                    if isinstance(call, dict) and call.get("failed")})
                print("radarhound: the review is complete, but the exit code "
                      "is 1 because of failed calls (%s)"
                      % (", ".join(_steps) or "other"), file=sys.stderr)
            return _gate or 1
        if isinstance(info, dict) and info.get("post_error"):
            return _gate or 1
        return _gate
    if args.cmd == "follow":
        from .follow import run_follow

        return run_follow(
            repo=_repo_root(),
            source=args.source,
            branch=args.branch,
            base=args.base,
            interval_s=args.interval,
            hours=args.hours,
            once=args.once,
            report_mode=getattr(args, "report_mode", None),
        )
    if args.cmd == "running":
        from . import running as running_mod

        return running_mod.main(wait=args.wait, timeout_min=args.timeout)
    if args.cmd == "canary":
        from . import gitutil
        from . import project as project_mod

        from .canary import main_canary

        try:
            root = project_mod.find_root(None)
        except gitutil.GitError as exc:
            print("radarhound: not a git repository: %s" % exc,
                  file=sys.stderr)
            return 2
        return main_canary(root, args.engines)
    if args.cmd == "lessons":
        return _main_lessons(args, memory_dir)
    if args.cmd == "feedback":
        return _main_feedback(args, memory_dir)
    if args.cmd == "learn":
        return _main_learn(args, memory_dir)
    if args.cmd == "eval":
        return _main_eval(args, memory_dir)
    if args.cmd == "compare":
        return _main_compare(args)
    if args.cmd == "threads":
        return _main_threads(args)
    if args.cmd == "stats":
        return _main_stats(args, memory_dir)
    if args.cmd == "config":
        return _main_config(args)
    if args.cmd == "slash":
        return _main_slash(args)
    if args.cmd == "page":
        return _main_page(args)
    return 2


def _commit_scope_args(args):
    """``--scope commit`` (#286): refuse --base, --mr and --pr (they
    choose another range) and a blank --head, with exit 2. run_review
    finds the head commit and its first parent after its head fetch.
    """
    for flag, value in (("--base", args.base), ("--mr", args.mr),
                        ("--pr", getattr(args, "pr", None))):
        if value is not None:
            print("radarhound: --scope commit cannot be used with %s"
                  % flag, file=sys.stderr)
            raise SystemExit(2)
    if args.head is not None and not args.head.strip():
        print("radarhound: --scope commit needs a head; --head is blank",
              file=sys.stderr)
        raise SystemExit(2)


def _repo_root():
    from . import gitutil
    from . import project as project_mod

    try:
        return project_mod.find_root(None)
    except gitutil.GitError as exc:
        print("radarhound: not a git repository: %s" % exc,
              file=sys.stderr)
        raise SystemExit(2)


def _active_lesson(lessons, lesson_id):
    """The lesson to retire or to replace. None, with a message, when there
    is none or when it is retired already: its reason must stay."""
    from . import lessons as lessons_mod

    lesson = lessons_mod.get_lesson(lessons, lesson_id)
    if lesson is None or lesson.get("retired"):
        print("radarhound: %s lesson: %s" % (
            "retired" if lesson else "unknown", lesson_id), file=sys.stderr)
        return None
    return lesson


def _main_lessons(args, memory_dir=None):
    from . import lessons as lessons_mod

    root = _repo_root()
    lessons = lessons_mod.load_lessons(root, memory_dir)
    if args.lessons_cmd == "list":
        if args.cites_from is not None:
            try:
                floor = int(args.cites_from)
            except (TypeError, ValueError):
                print("radarhound: bad --cites-from: %r"
                      % (args.cites_from,), file=sys.stderr)
                return 2
            shown = [
                lesson for lesson in lessons
                if not lesson.get("retired") and any(
                    number >= floor
                    for number in lessons_mod.sources_mrs(lesson))
            ]
        elif args.all:
            shown = list(lessons)
        else:
            shown = [item for item in lessons if not item.get("retired")]
        if not shown:
            print("(no lessons)")
            return 0
        for lesson in sorted(shown, key=lambda item: item.get("id", "")):
            scope = lesson.get("scope") or []
            label = ", ".join(scope) if scope else "all"
            line = "%s [%s] %s: %s" % (
                lesson.get("id", "?"), lesson.get("kind", "?"),
                label, lesson.get("text", ""))
            if lesson.get("retired"):
                line += " (retired: %s)" % lesson.get("retired")
            print(line)
        return 0
    if args.lessons_cmd == "show":
        lesson = lessons_mod.get_lesson(lessons, args.id)
        if lesson is None:
            print("radarhound: unknown lesson: %s" % args.id,
                  file=sys.stderr)
            return 2
        import json

        print(json.dumps(lesson, indent=2))
        return 0
    if args.lessons_cmd == "retire":
        from . import feedback as feedback_mod

        with feedback_mod.store_lock(root, memory_dir):
            lessons = lessons_mod.load_lessons(root, memory_dir)
            lesson = _active_lesson(lessons, args.id)
            if lesson is None:
                return 2
            if not args.reason.strip():
                print("radarhound: --reason is empty; say why the lesson is "
                      "retired", file=sys.stderr)
                return 2
            lesson["retired"] = args.reason
            lessons_mod.save_and_regenerate(root, lessons, memory_dir)
        print("retired %s" % args.id)
        return 0
    if args.lessons_cmd == "replace":
        # The lesson is checked and replaced under one lock: one retired
        # meanwhile keeps its reason.
        from . import feedback as feedback_mod

        with feedback_mod.store_lock(root, memory_dir):
            lesson = _active_lesson(
                lessons_mod.load_lessons(root, memory_dir), args.id)
            if lesson is None:
                return 2
            try:
                record = lessons_mod.add_lesson(
                    root, lesson.get("kind"), lesson.get("scope"), args.text,
                    memory_dir=memory_dir, replaces=args.id)
            except ValueError as exc:
                print("radarhound: %s" % exc, file=sys.stderr)
                return 2
        print("replaced %s by %s" % (args.id, record["id"]))
        return 0
    if args.lessons_cmd == "add":
        try:
            record = lessons_mod.add_lesson(
                root, args.kind, args.scope or [], args.text,
                source="manual", memory_dir=memory_dir,
            )
        except ValueError as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            return 2
        print("added %s" % record["id"])
        return 0
    return 2


def _main_feedback(args, memory_dir=None):
    from . import feedback as feedback_mod

    root = _repo_root()
    if args.miss:
        if args.fp is not None or args.verb is not None:
            print(
                "radarhound: fp and verb are forbidden with --miss",
                file=sys.stderr,
            )
            return 2
        if getattr(args, "own", False):
            print("radarhound: --own is for a verdict on a finding, not "
                  "with --miss", file=sys.stderr)
            return 2
        if not args.file or not args.title:
            print(
                "radarhound: --miss needs --file and --title",
                file=sys.stderr,
            )
            return 2
        import contextlib
        import io

        later = io.StringIO()
        try:
            with contextlib.redirect_stdout(later):
                feedback_mod.record_miss(
                    root, args.file, args.title, args.body or "",
                    args.severity or "Major", memory_dir=memory_dir,
                )
        except SystemExit as exc:
            sys.stdout.write(later.getvalue())
            return exc.code if isinstance(exc.code, int) else 2
        print("recorded miss for %s" % args.file)
        sys.stdout.write(later.getvalue()
                         or _no_call_note(root, {}, memory_dir))
        return 0
    if args.fp is None or args.verb is None:
        print(
            "radarhound: need FP and accept|decline|fixed "
            "(or --miss --file ... --title ...)",
            file=sys.stderr,
        )
        return 2
    if args.verb not in ("accept", "decline", "fixed"):
        print(
            "radarhound: verb must be accept|decline|fixed, got %r"
            % (args.verb,),
            file=sys.stderr,
        )
        return 2
    # A distillation the verdict sets off prints its own line; it goes
    # after the line saying what was recorded (#185).
    import contextlib
    import io

    later = io.StringIO()
    try:
        with contextlib.redirect_stdout(later):
            item = feedback_mod.record_feedback(
                root, args.fp, args.verb, args.reason or "",
                memory_dir=memory_dir,
                own=bool(getattr(args, "own", False)))
    except SystemExit as exc:
        sys.stdout.write(later.getvalue())
        return exc.code if isinstance(exc.code, int) else 2
    try:
        return _print_feedback(args, item or {})
    finally:
        sys.stdout.write(later.getvalue()
                         or _no_call_note(root, item or {}, memory_dir))


def _no_call_note(root, item, memory_dir=None):
    """The line after a verdict that set off no distillation (#360): it
    made no engine call, and when the verdicts become lessons. "" when the
    verdict was not counted."""
    from . import config as config_mod
    from . import feedback as feedback_mod

    if item.get("already"):
        return ""
    waiting = feedback_mod.undistilled_count(root, memory_dir)
    every = config_mod.load(root).distill_every
    if every > 0:
        return ("  no engine call made; %d of %d verdicts collected, then "
                "an engine call turns them into lessons\n"
                % (waiting, every))
    return ("  no engine call made; `rh learn --distill` turns the %d "
            "collected verdicts into lessons\n" % waiting)


def _print_feedback(args, item):
    already = item.get("already")
    if already == "group":
        head_where = item.get("group_head_where")
        print("%s is already %s through its group head %s%s; nothing new "
              "recorded. If it is a different defect, record its own "
              "verdict: rh feedback %s %s --own"
              % (args.fp, item.get("status"), item.get("group_head"),
                 " (%s)" % head_where if head_where else "",
                 args.fp, args.verb))
        return 0
    moved = len(item.get("group_members") or [])
    moved_text = (" (and the %d similar finding%s in its group)"
                  % (moved, "" if moved == 1 else "s")) if moved else ""
    if already == "same":
        _print_covered(item, args.verb, "%s is already %s; nothing new "
                       "recorded%s" % (
                           args.fp, item.get("status"),
                           "; it now also covers %d similar finding%s" % (
                               moved, "" if moved == 1 else "s")
                           if moved else ""))
        return 0
    if already == "updated":
        _print_covered(item, args.verb, "updated %s to %s%s (the same kind "
                       "of verdict; not counted again)"
                       % (args.fp, item.get("status"), moved_text))
        return 0
    if item.get("replaces"):
        print("radarhound: this replaces the earlier %s verdict on %s; its "
              "lesson counts were taken back%s" % (
                  item.get("replaces"), args.fp,
                  "; lessons already distilled from it are not removed: "
                  "check lessons.md in the memory folder" if
                  item.get("replaced_distilled") else ""),
              file=sys.stderr)
    covered = len(item.get("group_members") or [])
    if covered:
        _print_covered(item, args.verb, "recorded %s for %s and the %d "
                       "similar finding%s in its group"
                       % (args.verb, args.fp, covered,
                          "" if covered == 1 else "s"))
    else:
        _print_covered(item, args.verb,
                       "recorded %s for %s" % (args.verb, args.fp))
    return 0


def _main_learn(args, memory_dir=None):
    from . import config as config_mod

    root = _repo_root()
    cfg = config_mod.load(root)
    actions = []
    if args.distill:
        actions.append("distill")
    if args.import_history is not None:
        actions.append("import")
    if args.from_gitlab is not None:
        actions.append("gitlab")
    if args.from_github is not None:
        actions.append("github")
    if not actions:
        print(
            "radarhound: learn needs --distill, --import-history FILE, "
            "--from-gitlab MR or --from-github PR",
            file=sys.stderr,
        )
        return 2
    failed = False
    if args.import_history is not None:
        from . import botimport as botimport_mod

        try:
            summary = botimport_mod.import_file(
                root, args.import_history, cfg, repo=args.repo,
                since=args.since, before=args.before,
                memory_dir=memory_dir,
            )
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
            return code
        if isinstance(summary, dict):
            if int(summary.get("distill_failed", 0) or 0) > 0:
                failed = True
    from . import github as github_mod
    from . import gitlab as gitlab_mod

    for number, learn_from in (
            (args.from_gitlab, gitlab_mod.learn_from_gitlab),
            (args.from_github, github_mod.learn_from_github)):
        if number is None:
            continue
        try:
            summary = learn_from(root, number, cfg, memory_dir=memory_dir)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
            return code
        except (gitlab_mod.GlabError, github_mod.GhError) as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            return 2
        if isinstance(summary, dict):
            if int(summary.get("distill_failed", 0) or 0) > 0:
                failed = True
            if int(summary.get("matcher_failed", 0) or 0) > 0:
                failed = True
    if args.distill:
        from . import distill as distill_mod

        try:
            summary = distill_mod.run_distillation(
                root, cfg, memory_dir=memory_dir)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
            return code
        if isinstance(summary, dict):
            if int(summary.get("failed", 0) or 0) > 0:
                failed = True
    if failed:
        return 4
    return 0


def _engine_choice(args):
    """``{pass: engine}`` of ``--profile`` and ``--engine``."""
    from . import config as config_mod
    from . import enginechoice

    choice = enginechoice.parse(args.engine_choice)
    if args.profile is None:
        return choice
    return enginechoice.with_profile(
        config_mod.load(_repo_root()), args.profile, choice)


def _main_eval(args, memory_dir=None):
    from . import config as config_mod
    from . import eval as eval_mod

    root = _repo_root()
    cfg = config_mod.load(root)
    try:
        eval_mod.run_eval(
            root, args.key, cfg, mrs=args.mr,
            no_memory=args.no_memory, repeat=args.repeat,
            seed=args.seed,
            allow_unverifiable=args.allow_unverifiable,
            memory_dir=memory_dir,
            context_file=getattr(args, "context", None),
            parallel_mrs=getattr(args, "parallel_mrs", 1),
            hunt_mode=getattr(args, "hunt_mode", None),
            engine_choice=_engine_choice(args),
        )
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code
    return 0


def _main_compare(args):
    from . import compare as compare_mod
    from . import config as config_mod

    root = _repo_root()
    names = [name.strip() for name in args.verify.split(",") if name.strip()]
    try:
        return compare_mod.run(root, config_mod.load(root), names,
                               review_id=args.review)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2


def _main_threads(args):
    from . import config as config_mod
    from . import threads as threads_mod

    root = _repo_root()
    try:
        return threads_mod.run(
            root, config_mod.load(root),
            args.pr if args.mr is None else args.mr,
            gitlab=args.mr is not None, everyone=args.everyone,
            answer=args.answer)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2


def _main_stats(args, memory_dir=None):
    from . import config as config_mod
    from . import stats as stats_mod

    root = _repo_root()
    cfg = config_mod.load(root)
    try:
        stats_mod.run_stats(
            root, cfg, trend=args.trend, usage=args.usage,
            since=args.since, memory_dir=memory_dir,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    return 0


def _config_root():
    """Return the shadow repo root, falling back to the cwd.

    ``project.find_root`` needs a git checkout; the config/slash tests
    (and plain checkouts) run in tmp dirs, so fall back to ``Path.cwd()``
    instead of exiting there.
    """
    from pathlib import Path

    from . import project as project_mod

    try:
        return project_mod.find_root(None)
    except Exception:
        return Path.cwd()


def _main_config(args):
    import json as _json

    from . import config as config_mod

    root = _config_root()
    cmd = getattr(args, "config_cmd", None)
    if cmd == "show":
        try:
            rows = config_mod.describe(root)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2
        config_mod.check_target_branch(root)
        if getattr(args, "json", False):
            print(_json.dumps(rows, indent=2))
            return 0
        print("key | value | source | help")
        for row in rows:
            text = config_mod._fmt_value(row["value"])
            if len(text) > 60:
                text = text[:60]
            print("%s | %s | %s | %s"
                  % (row["key"], text, row["source"], row["help"]))
        return 0
    if cmd == "get":
        key = args.key
        if key not in config_mod._KNOWN_TYPES:
            import difflib as _difflib

            matches = _difflib.get_close_matches(
                key, list(config_mod._KNOWN_TYPES.keys()), n=3, cutoff=0.6)
            if matches:
                print(
                    "radarhound: unknown config key '%s'; did you mean "
                    "%s?" % (key, ", ".join(
                        "'%s'" % match for match in matches)),
                    file=sys.stderr)
            else:
                print("radarhound: unknown config key '%s'" % key,
                      file=sys.stderr)
            return 2
        try:
            cfg = config_mod.load(root)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2
        print(config_mod._fmt_value(getattr(cfg, key)))
        return 0
    if cmd == "set":
        key, raw = args.key, args.value
        try:
            new_value = config_mod.parse_value(key, raw)
        except ValueError as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            return 2
        try:
            old_cfg = config_mod.load(root)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2
        old_value = getattr(old_cfg, key)
        try:
            config_mod.set_value(root, key, new_value)
        except ValueError as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            return 2
        except PermissionError as exc:
            from . import fsutil
            if fsutil.is_lock_error(exc):
                why = ("another program holds it open; close it and run the "
                       "command again")
            else:
                why = ("permission denied; check that you may write the "
                       "file and its folder")
            print("radarhound: cannot write .radarhound/config.toml: %s"
                  % why, file=sys.stderr)
            return 1
        print("%s: %s -> %s (file)"
              % (key, config_mod._fmt_value(old_value),
                 config_mod._fmt_value(new_value)))
        _warn_engine_without_canary(root, key, new_value)
        if key == "target_branch":
            config_mod.check_target_branch(root, new_value)
        try:
            from . import slash as slash_mod

            slash_mod.refresh(root)
        except Exception as exc:
            print("radarhound: warning: slash refresh failed: %s" % exc,
                  file=sys.stderr)
        _maybe_refresh_page(root)
        return 0
    return 2


def _warn_engine_without_canary(root, key, value):
    """After ``rh config set`` of an engine key, say when an engine it
    names has not passed ``rh canary``: a review would not use it."""
    from . import canary as canary_mod

    if key != "hunt_engines" and key not in canary_mod.ENGINE_KEYS:
        return
    names = (value if isinstance(value, list)
             else [canary_mod.engine_for_key(key, value)])
    try:
        from . import config as config_mod

        cfg = config_mod.load(root)
        # As a review does: another worktree may have the result (#329).
        canary_mod.adopt_from_worktrees(root, cfg, names)
        entries = canary_mod.read_canary(root)
    except (Exception, SystemExit):
        return
    for name in names:
        if not name:
            continue
        need_find = key in ("hunt_engines", "verify_engine")
        try:
            ok, _message = canary_mod.engine_ok(
                entries, name, key, need_find, cfg=cfg)
        except Exception:
            ok = False
        if not ok:
            print("radarhound: %s has not passed its engine check, so "
                  "reviews cannot use it yet. Run: rh canary %s"
                  % (name, name), file=sys.stderr)


def _maybe_refresh_page(root):
    """Rewrite ``.radarhound/page.html`` when it already exists (B34).

    A user who never ran ``rh page`` gets no file. A refresh failure
    prints one stderr line and never fails the command.
    """
    from pathlib import Path

    try:
        from . import page as page_mod

        target = Path(root) / ".radarhound" / "page.html"
        if target.exists():
            page_mod.write_page(root)
    except Exception as exc:
        print("radarhound: warning: page refresh failed: %s" % exc,
              file=sys.stderr)


def _review_root_from_info(info):
    """Return the shadow repo root for a ``run_review`` info dict (B34)."""
    from pathlib import Path

    try:
        return Path(str(info.get("json"))).parent.parent.parent
    except Exception:
        return _config_root()


def _main_page(args):
    from . import page as page_mod

    root = _config_root()
    try:
        limit = int(getattr(args, "limit", 30))
    except (TypeError, ValueError):
        limit = 30
    try:
        if getattr(args, "print", False):
            print(page_mod.build_page(root, limit=limit))
        else:
            path = page_mod.write_page(root, limit=limit)
            print(page_mod.summary(root, limit=limit))
            print(str(path))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    return 0


def _print_covered(item, verb, summary):
    """Print ``summary`` (what was recorded) once, first (#162, #185),
    then, indented under it, the group members a verdict covered and how
    to undo one (#135): a group can join findings the reader sees as
    different."""
    print(summary)
    where = item.get("group_members_where") or []
    for member_fp, member_where in where:
        print("  also %s: %s %s" % (verb, member_fp, member_where or ""))
    if where:
        print("  a different defect among them? give it its own verdict: "
              "rh feedback <fingerprint> accept|decline|fixed --own")
    released = item.get("released") or []
    if released:
        print("  %d finding%s its group verdict covered %s open again and "
              "need%s a verdict: %s" % (
                  len(released), "" if len(released) == 1 else "s",
                  "is" if len(released) == 1 else "are",
                  "s" if len(released) == 1 else "",
                  ", ".join(released)))


def _main_slash(args):
    import re
    from pathlib import Path

    from . import slash as slash_mod
    from . import slashagents

    root = _config_root()
    if getattr(args, "slash_cmd", None) == "install":
        try:
            user = bool(getattr(args, "user", False))
            given = getattr(args, "dir", None)
            prefix = getattr(args, "prefix", "rh") or "rh"
            if not re.fullmatch(r"\w[\w.-]*", prefix):
                print("radarhound: --prefix takes letters, digits, '.', '_' "
                      "and '-'", file=sys.stderr)
                return 2
            agent = getattr(args, "agent", "claude-code")
            folder = Path(root) / slashagents.DIRS.get(agent,
                                                       ".claude/commands")
            if given is not None and not str(given).strip():
                print("radarhound: --dir needs a folder; leave it out to "
                      "install into %s" % folder, file=sys.stderr)
                return 2
            if agent in slashagents.DIRS:
                if user:
                    print("radarhound: --user is for Claude Code; for "
                          "another agent name its folder with --dir",
                          file=sys.stderr)
                    return 2
                slashagents.install(
                    root, folder if given is None else Path(given), agent,
                    prefix=prefix)
                return 0
            if user:
                out_dir = slash_mod.user_commands_dir()
            elif given is not None:
                out_dir = Path(given)
            else:
                # #136: no flag means this repository's own commands
                # folder, where setup and a refresh write them too.
                out_dir = folder
            slash_mod.install(
                root, out_dir,
                prefix=prefix,
                user=True if user else None,
            )
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2
        except Exception as exc:
            print("radarhound: %s" % exc, file=sys.stderr)
            return 2
        return 0
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
