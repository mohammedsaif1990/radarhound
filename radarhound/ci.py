"""``rh ci``: review the pull request that started a CI job (#7).

The runner starts empty, so this one command does what a person does once
and then forgets: it creates ``.radarhound/`` and checks the engines when
that was not done yet. Then it runs ``rh review --pr N --post``.
"""

from __future__ import annotations

import json
import os
import sys


class Refused(Exception):
    """This job cannot review a pull request; the text says why."""


def pull_request(env):
    """The number of the pull request that started this GitHub Actions job,
    or None for one from a fork: GitHub gives such a job no secrets, so no
    engine could sign in."""
    if env.get("GITHUB_ACTIONS") != "true":
        raise Refused("rh ci is for a GitHub Actions job; on your own "
                      "machine run: rh review --pr N --post")
    event = env.get("GITHUB_EVENT_NAME") or ""
    if event == "pull_request_target":
        # It runs with the secrets of the repository, also for a change
        # that a stranger wrote and an engine is about to read.
        raise Refused("rh ci does not run on pull_request_target, which "
                      "gives the secrets of this repository to a change "
                      "from anybody; use the event pull_request")
    if event != "pull_request":
        raise Refused("rh ci needs a job started by the event pull_request, "
                      "not by %s" % (event or "an unknown one"))
    try:
        with open(env.get("GITHUB_EVENT_PATH") or "", encoding="utf-8") as handle:
            pull = json.load(handle)["pull_request"]
        number = pull["number"]
        if type(number) is not int:
            raise TypeError("its number is %r" % (number,))
        # The repository of a deleted fork is null.
        source = (pull["head"].get("repo") or {}).get("full_name") or ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused("could not read the pull request from the event file "
                      "of this job: %s" % exc)
    if source.lower() != (env.get("GITHUB_REPOSITORY") or "").lower():
        return None
    return number


def _check_engines(root):
    """Run the canary for every configured engine that has not passed it.
    The review itself refuses to start when one it needs still fails."""
    from . import canary as canary_mod
    from . import config as config_mod
    from .review import _needs_canary

    cfg = config_mod.load(root)
    entries = canary_mod.read_canary(root)
    names = [name for name in canary_mod.configured_engines(cfg)
             if not canary_mod.engine_ok(entries, name, "review",
                                         _needs_canary(cfg, name), cfg=cfg)[0]]
    if not names:
        return
    results = canary_mod.run_canary(root, names, cfg=cfg)
    if not all(entry.get("find") for entry in results.values()):
        print("radarhound: an engine that fails here is often not signed in; "
              "give this step its key, such as ANTHROPIC_API_KEY, from the "
              "secrets of the repository", file=sys.stderr)


def run(review_args, env=None):
    """``rh ci``. ``review_args`` go to ``rh review``. The exit code is the
    one of the review, but "nothing new to review" is a success here."""
    from . import cli, gitutil
    from . import project as project_mod
    from .review import EXIT_NOTHING_NEW

    try:
        number = pull_request(os.environ if env is None else env)
        if number is None:
            print("radarhound: this pull request comes from a fork, and "
                  "GitHub gives its jobs no secrets; nothing was reviewed")
            return 0
        root = project_mod.find_root()
        if gitutil.run(["rev-parse", "--is-shallow-repository"],
                       cwd=str(root)).strip() == "true":
            raise Refused("this checkout has no history to compare with; "
                          "give actions/checkout the option fetch-depth: 0")
    except (Refused, gitutil.GitError) as exc:
        print("radarhound: %s" % exc, file=sys.stderr)
        return 2
    if not (project_mod.rh_dir(root) / "config.toml").is_file():
        code = project_mod.init(no_engine=True)
        if code:
            return code
    # argparse takes a shortened option too, but not "--d", which fits two.
    if not any(len(arg) > 3 and "--dry-run".startswith(arg)
               for arg in review_args):
        _check_engines(root)
    try:
        code = cli.main(["review", "--pr", str(number), "--post"]
                        + list(review_args))
    except SystemExit as stop:
        code = stop.code
    return 0 if code == EXIT_NOTHING_NEW else code
