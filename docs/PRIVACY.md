# Privacy

Radarhound has no server, no account and no telemetry. The package makes no
network connection of its own. It runs three kinds of program on your machine:

| Program | Why | What it sends, and to whom |
|---|---|---|
| `git` | To read your commits and build the snapshot | Nothing. It fetches the base branch from your own remote before a review (`--no-fetch` turns that off), and the followed branch in `rh follow` |
| The engine CLI you configured (Claude Code by default) | To review the code | The prompt and the files the engine reads, to that CLI's provider, under your own account and that provider's terms |
| `glab` (optional) | For `--mr` and `rh learn --from-gitlab` | Read requests to your own GitLab, with your own login |

## What an engine can see

An engine runs in a throw-away snapshot of the commit under review, with read,
grep and glob tools only. It can read any file in that commit. It cannot write
files or run shell commands; `rh canary` checks this before an engine is used.

If a file must never be sent to a model provider, do not commit it, or do not
review that repository with a hosted engine.

The config key `read_dirs` (empty by default) names folders outside the
repository that the verify step may read as well. What it reads there goes to
the same provider, and a finding may quote it in the report and in a posted
comment. Do not name a folder that holds secrets, and think twice about private
code when the reviews are posted in public. The key counts only in a config
file that git does not have, so a repository cannot name folders of your
computer.

## What is stored

Everything Radarhound writes about a review stays in the `.radarhound/` folder
of your repository: the config, the reviews, the raw engine output, your
feedback, the lessons and the call log. Nothing is uploaded. While a review or
a distillation runs, one small file in `~/.radarhound/running/` (or
`$RADARHOUND_RUNNING_DIR`) holds its process id, start time, repository path
and target, so `rh running` can list it; the file is removed when the run ends,
or when it is read after the run died or outlived its limit. An empty file there,
`rh-sweep-stamp`, records when a review last removed old `rh-*` folders from the
temporary folder. Add `.radarhound/` to your
`.gitignore` unless you want to share reviews and lessons with your team.

`rh review --pr N --post` posts the review as a comment on GitHub pull request
N, where everyone who can see the pull request can read it. Without `--post`,
nothing is posted. For GitLab, `--mr N --post` prints the API calls it would
make and posts nothing.
