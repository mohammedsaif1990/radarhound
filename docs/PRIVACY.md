# Privacy

Radarhound has no server, no account and no telemetry. The package makes no
network connection of its own. It runs three kinds of program on your machine:

| Program | Why | What it sends, and to whom |
|---|---|---|
| `git` | To read your commits and build the snapshot | Nothing. It fetches the base branch from your own remote before a review (`--no-fetch` turns that off), and the followed branch in `rh follow` |
| The engine CLI you configured (Claude Code by default) | To review the code | The prompt and the files the engine reads, to that CLI's provider, under your own account and that provider's terms |
| `gh` (optional) | For `--pr`, `rh threads` and `rh learn --from-github` | Read requests to GitHub, with your own login; with `--post`, the review as a comment; with `rh threads --answer`, a reply in each thread that does not hold |
| `glab` (optional) | For `--mr`, also of `rh threads`, and `rh learn --from-gitlab` | Read requests to your own GitLab, with your own login; with `--post`, the review as a note; with `rh threads --answer`, a reply in each thread that does not hold |

## What an engine can see

An engine runs in a throw-away snapshot of the commit under review, with read,
grep and glob tools only. It can read any file in that commit. It cannot write
files or run shell commands; `rh canary` checks this before an engine is used.

The verify step can also read the text that the changed files had before the
change (`.rh-base/` in the snapshot), files that the change deletes included.
A secret that a commit removes can therefore still reach the provider.

The agent config in that commit (`CLAUDE.md`, `AGENTS.md`, `.claude/`,
`.codex/`, `.gemini/`, `.opencode/`, `opencode.json`, `.mcp.json`, `.env` and
the like) is moved to `.rh-agent-files/<path>.txt` in the snapshot first, so a
change cannot configure the engine that reviews it. The engine can still read
these files as text, and the report says how many were moved.
`keep_agent_files = true` leaves them in place, for code you trust.

If a file must never be sent to a model provider, do not commit it, or do not
review that repository with a hosted engine.

The config key `read_dirs` (empty by default) names folders outside the
repository that the verify step may read as well. What it reads there goes to
the same provider, and a finding may quote it in the report and in a posted
comment. Do not name a folder that holds secrets, and think twice about private
code when the reviews are posted in public. The key counts only in a config
file that git does not have, so a repository cannot name folders of your
computer.

The facts in the file you give with `--decided` go to the provider of the
verify engine with the findings. They are kept in the local report, and a
posted comment quotes each one that settled a finding.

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
N, and `rh review --mr N --post` as a note on GitLab merge request N, where
everyone who can see the pull or merge request can read it.
`rh threads --answer` posts the engine's reason in each review thread that does
not hold. In what is posted, your home folder is written as `~`, and a key or
token that a finding or a reason quotes as `***`, when it has a common shape
(`sk-...`, `ghp_...`, `API_KEY=...`).
Without `--post` or `--answer`, nothing is posted.
The GitHub Action and the GitLab CI job run `rh ci`, which always posts, unless
its options hold `--dry-run`. They keep the state and the reviews of the pull or
merge request, with the raw engine output, in the CI cache of your repository,
for its later runs.
