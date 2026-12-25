"""``rh ci``: review the pull request (#7) or the GitLab merge request
(#11) that started a CI job.

The runner starts empty, so this one command does what a person does once
and then forgets: it creates ``.radarhound/`` and checks the engines when
that was not done yet. Then it runs ``rh review --pr N --post``, or
``--mr N`` in a GitLab job.
"""

from __future__ import annotations

import json
import os
import re
import sys


class Refused(Exception):
    """This job cannot review a pull request; the text says why."""


def pull_request(env):
    """The number of the pull request that started this GitHub Actions job,
    or None for one from a fork: GitHub gives such a job no secrets, so no
    engine could sign in."""
    if env.get("GITHUB_ACTIONS") != "true":
        raise Refused("rh ci is for a job of GitHub Actions or GitLab CI; "
                      "on your own machine run: rh review --pr N --post")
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


def merge_request(env):
    """The number of the merge request that started this GitLab job, or None
    for one from another project: a member can start such a pipeline here,
    and it gets the variables of this project for a change from anybody."""
    source = env.get("CI_PIPELINE_SOURCE") or "an unknown event"
    if source != "merge_request_event":
        raise Refused("rh ci needs a job with the rule if: "
                      "$CI_PIPELINE_SOURCE == \"merge_request_event\"; this "
                      "one was started by %s" % source)
    number = env.get("CI_MERGE_REQUEST_IID") or ""
    if not re.fullmatch("[1-9][0-9]*", number):
        raise Refused("could not read the merge request of this job: "
                      "CI_MERGE_REQUEST_IID is %r" % number)
    here = env.get("CI_PROJECT_ID")
    if not here or any(env.get(name) != here for name in (
            "CI_MERGE_REQUEST_PROJECT_ID",
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID")):
        return None
    if not env.get("CI_PROJECT_PATH"):
        # The review would go to the project that the config names.
        raise Refused("could not read the project of this job: "
                      "CI_PROJECT_PATH is empty")
    return int(number)


def _check_gitlab_token():
    """Sign in once before any model call: without a token that may write,
    the job would pay for a review that it cannot post."""
    from . import gitlab as gitlab_mod

    client = gitlab_mod.GlabClient()
    needs = ("this job needs an access token with the scope api in the masked "
             "variable GITLAB_TOKEN. The job token cannot write comments, and "
             "a protected variable does not reach the merge request of an "
             "unprotected branch")
    try:
        client.api("user")
    except gitlab_mod.GlabError as exc:
        raise Refused("could not sign in to GitLab (%s); %s" % (exc, needs))
    try:
        token = client.api("personal_access_tokens/self") or {}
        scopes = token.get("scopes")
    except gitlab_mod.GlabError:
        return  # an older GitLab, or a token of another kind
    # The scopes of a fine-grained token do not say what it may do.
    if (isinstance(scopes, list) and "api" not in scopes
            and not token.get("granular")):
        raise Refused("the GitLab token has only the scopes: %s; %s"
                      % (", ".join(scopes) or "none", needs))


def _name_project(root, path):
    """The number belongs to the project of the job, whatever the config
    says; ``rh init`` finds the project only on some hosts."""
    from . import config as config_mod

    if config_mod.load(root).gitlab_project != path:
        config_mod.set_value(root, "gitlab_project", path)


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
              "secrets of the repository (GitLab: from the CI/CD variables)",
              file=sys.stderr)


def run(review_args, env=None):
    """``rh ci``. ``review_args`` go to ``rh review``. The exit code is the
    one of the review, but "nothing new to review" is a success here."""
    from . import cli, gitutil
    from . import project as project_mod
    from .review import EXIT_NOTHING_NEW

    env = os.environ if env is None else env
    on_gitlab = env.get("GITLAB_CI") == "true"
    # argparse takes a shortened option too, but not "--d", which fits two.
    dry_run = any(len(arg) > 3 and "--dry-run".startswith(arg)
                  for arg in review_args)
    try:
        number = merge_request(env) if on_gitlab else pull_request(env)
        if number is None:
            print("radarhound: this %s; nothing was reviewed" % (
                "merge request comes from another project, and its change "
                "must not run with the variables of this one" if on_gitlab
                else "pull request comes from a fork, and GitHub gives its "
                "jobs no secrets"))
            return 0
        root = project_mod.find_root()
        if gitutil.run(["rev-parse", "--is-shallow-repository"],
                       cwd=str(root)).strip() == "true":
            raise Refused("this checkout has no history to compare with; " + (
                "give this job the variable GIT_DEPTH: \"0\"" if on_gitlab
                else "give actions/checkout the option fetch-depth: 0"))
        if on_gitlab and not dry_run:
            _check_gitlab_token()
    except (Refused, gitutil.GitError) as exc:
        print("radarhound: %s" % exc, file=sys.stderr)
        return 2
    if not (project_mod.rh_dir(root) / "config.toml").is_file():
        code = project_mod.init(no_engine=True)
        if code:
            return code
    if on_gitlab:
        _name_project(root, env.get("CI_PROJECT_PATH"))
    if not dry_run:
        _check_engines(root)
    try:
        code = cli.main(["review", "--mr" if on_gitlab else "--pr",
                         str(number), "--post"] + list(review_args))
    except SystemExit as stop:
        code = stop.code
    return 0 if code == EXIT_NOTHING_NEW else code
