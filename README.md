# Radarhound

A code reviewer that runs on your machine, investigates the repository
instead of reading only the diff, and learns from your replies.

It drives a coding-agent CLI you already have (Claude Code by default) in
read-only mode against a throw-away snapshot of your commit. It has no server
and no third-party Python dependencies.

**Status: early.** It is used daily on its author's GitLab projects on Windows.
The tests pass on Windows, Linux and macOS, but real reviews have only been
run on Windows. GitHub pull requests are new in 0.1.2. See
[ROADMAP.md](https://github.com/mohammedsaif1990/radarhound/blob/main/ROADMAP.md); help is welcome.
What changed in each release: [CHANGELOG.md](https://github.com/mohammedsaif1990/radarhound/blob/main/CHANGELOG.md).

## How it works

1. **Scope.** `rh review` resolves what changed (the whole merge request, or
   only what is new since the last review) and a router decides how deep to
   go. Docs-only changes can be skipped; high-risk files always get a deep
   review.
2. **Hunt.** The model lists risky changed lines as checkable claims, then
   probes each claim with read, grep and glob tools on a snapshot of the head
   commit. Every finding must cite `file:line` evidence.
3. **Verify.** A separate pass tries to refute each finding and drops the ones
   it cannot prove. Duplicates are grouped into one finding per root cause.
4. **Report.** `reviews/<id>.md` and `.json`, with a severity, a proposed call
   (`fix now`, `lean`, `backlog`) and a fix cost on every finding. Under
   `## Tests and docs`, `(changed line)` marks a cited line this change added
   and `(unchanged line)` one it did not touch; a posted comment marks its
   test and doc findings the same way.
5. **Learn.** `rh feedback <fingerprint> accept|decline` records your call.
   Feedback is distilled into short project lessons that later hunts read, and
   a declined finding is not raised again. That takes an engine call after
   every `distill_every` verdicts (default 5); the command says when it made one.

Some checks need no model at all, for example predicting which source-text
tests a change will break.

## Does it find things?

These are the author's own records on private projects, side by side with a
paid AI code review service that ran on the same commit ranges. The full
tables are in [docs/TRIAL.md](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/TRIAL.md).

| | Radarhound | Paid reviewer |
|---|---|---|
| Confirmed defects found, 8 scored rounds (69 in total) | **53 (77%)** | 33 (48%) |
| Rounds with the larger share, of those 8 | **8** | 0 |
| Critical or Major defects that only the other one found | **4 missed** | 13 missed (1 Critical, 12 Major) |
| A later scored round (12 in-scope defects) | **11** | 0 |

It is not a clean sweep. On five later merge requests the paid reviewer caught
a real defect that Radarhound missed, one of them a Major on a money path.
Scored against an answer key made only of the paid reviewer's past findings,
Radarhound raises 43% of them; the paid reviewer itself, run 4 times on one
diff with 6 known defects, found 5, 2, 1.5 and 2.

Volume so far: 182 reviews on four private repositories. On one day of human
triage, 35 of 48 findings were real (73%).

## Requirements

- Python 3.12 or newer
- git
- One engine CLI, signed in. The default is `claude` (Claude Code), which
  `rh` runs with `Read`, `Grep` and `Glob` only.
- Optional: `gh`, for GitHub pull requests; `glab`, for GitLab merge requests

## Install

```text
uv tool install radarhound
```

or `pipx install radarhound`, or `pip install radarhound` inside a virtual
environment. This gives you the `rh` command (`radarhound` is the same
command). To try it without installing, run `uvx radarhound --help`.

For the newest unreleased code, install from GitHub instead:
`uv tool install git+https://github.com/mohammedsaif1990/radarhound`.

To upgrade, run `uv tool upgrade radarhound` (add `--refresh` right after
a release). Let running reviews finish first: an upgrade replaces the
files a running review uses, and that review then stops and asks you to
rerun it. On Windows it can also leave the tool half removed ("No
pyvenv.cfg file"; then run `uv tool uninstall radarhound` and install it
again). `rh running` lists the reviews and distillations running on this
machine and exits 1 when there is one; in an upgrade script, run

```text
rh running --wait && uv tool upgrade radarhound
```

`--wait` waits until none is left (at most `--timeout` minutes, 60 by
default).

## Quick start

In your project:

```text
rh setup
```

It asks which coding agent you work in (Claude Code, Codex or OpenCode; choose
with the arrow keys or type a number), then
in one go: creates `.radarhound/`, finds your target branch, keeps the state
folder out of git, checks that the review engines can read but cannot write or
run a shell, profiles the project, and installs a skill and the `rh-*`
commands. Re-running it is safe.

Then commit your work on a branch and run `rh review`, or in your agent say
"review my branch". The review is written to `.radarhound/reviews/`.

The single steps are still there for scripts: `rh init`, `rh canary`,
`rh init --refresh`, `rh slash install` (into `.claude/commands`; `--agent
codex` or `--agent opencode` for another agent), and
`rh setup --yes --agent claude-code` asks nothing.

[docs/WALKTHROUGH.md](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/WALKTHROUGH.md) follows one change through a full
cycle: review, verdicts, fix, re-review and the lesson learned from it.

Useful variations:

```text
rh review --dry-run            # print the decision and the chunks, write nothing
rh review --scope latest       # only what changed since the last review (all of it on the first, or after a rebase)
rh review --scope commit       # only the head commit, against its first parent
rh review --mode scout         # material findings only (default: hound, everything real)
rh review --again --engine verify=codex   # another engine for one pass, this review only
rh review --again --profile cross         # the engines of [engine_profiles.cross] in the config, this review only
rh review --pr 42              # review GitHub pull request 42 (fetches it if needed)
rh review --pr 42 --post       # ...and post the review as one comment on the PR
rh review --pr 42 --post --scope latest   # after a push: a new comment, only if it found something
rh review --mr 123             # review GitLab merge request 123
rh review --mr 123 --post      # ...and post the review as one note on it (the same rules as --pr)
rh review --fail-on major      # exit 6 when it has a Major or Critical finding, for a check that blocks a merge
rh review --again --decided facts.txt   # facts the code does not show, one per line
rh review '!123'               # the same; '#42' or PR#42 means --pr 42 (quote them in a shell)
rh follow --source origin --branch my-branch   # review every new push
rh feedback <fingerprint> decline --reason "by design"
rh learn --from-github 42      # learn from the review bots on PR 42 and the answers to them and to the posted review
rh page                        # an HTML page of every option and the recent runs
rh stats                       # reviews, findings, time and money
```

`rh <command> --help` lists every flag.

While a review runs, it prints a line on stderr every three minutes: how
long it has been running, the step it is in, and how many engine calls of
that step are done.

A review reads a branch from the clone's remotes, so a branch that exists
only on your machine is not seen by a review clone: push it to `origin`,
then run `rh review --head my-branch`. When the clone has no local
`my-branch` but a remote has it, rh fetches it, says "no local branch
my-branch; reviewing origin/my-branch" and reviews that. `--branch` only
names the state key; it never chooses what is reviewed.

## Use from your coding agent

`rh setup` installs a `radarhound` skill for the agent you choose: in
`.claude/skills` for Claude Code, `.agents/skills` for Codex and
`.opencode/skills` for OpenCode. Say "review my branch" and the agent runs the
whole cycle: review, present the findings, record your verdicts, fix, review
again.

For Claude Code it also installs slash commands into the project's
`.claude/commands`. Each of these files names this repository. To have the
commands in every project, run `rh slash install --user` once: those run in the
repository they are typed in.

Codex and OpenCode get the same commands. In OpenCode type `/rh-review`
(`.opencode/commands`). In Codex they are skills, so type `$rh-review`
(`.agents/skills`); Codex does not start them by itself.

In a Claude Code session:

1. `/rh-review` runs the review in the background, reads the report and lists
   every finding with its proposed call.
2. Tell Claude which findings to fix and which to decline, in plain words. It
   records each verdict with `rh feedback <fingerprint> accept|decline|fixed`;
   the report ends with a ready-made command for every finding.
3. `/rh-review --scope latest` reviews only the fix.

The other commands are `/rh-status`, `/rh-config`, `/rh-mode`, `/rh-hunt`,
`/rh-pre`, `/rh-depth`, `/rh-scope` and `/rh-page`. Setup itself asks
questions, so run `rh setup` in a terminal.

## Run on every pull request

The GitHub Action in this repository reviews each pull request on your own
runner, with your own model account, and posts the review as a comment. A GitLab
CI job does the same for merge requests:
[docs/CI.md](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/CI.md) has the file to copy for each and
what to know before you do.

## Commands

| Command | What it does |
|---|---|
| `rh setup` | Set up a repo in one go: banner, agent chooser, init, canary, profile, skill (start here) |
| `rh init` | Create `.radarhound/` (config, memory, findings, state, reviews) |
| `rh canary [engine...]` | Check that an engine can read and cannot write or run a shell |
| `rh review` | Review the current change scope |
| `rh follow` | Follow a branch and review every new push |
| `rh ci` | In a job of GitHub Actions or GitLab CI: review the pull or merge request that started it and post the review |
| `rh feedback` | Accept or decline a finding, or record a miss |
| `rh learn` | Distill feedback into lessons; import past review history; learn from a merge or pull request (`--from-gitlab N`, `--from-github N`) |
| `rh lessons` | List, show, add, replace or retire lessons |
| `rh eval <key.json>` | Score reviews against an answer key; `--engine verify=codex` scores another engine for one pass, `--profile <name>` the engines of a profile |
| `rh compare --verify claude,codex` | Check the findings of a stored review again with other verify engines, side by side |
| `rh threads --pr N` | Check which open review threads of a GitHub pull request (or `--mr N`, a GitLab merge request) still hold in its code; `--answer` replies in those that do not |
| `rh stats` | Report reviews, findings, time and money |
| `rh config` | Show, get or set a config value |
| `rh slash install` | Install `/rh-*` slash commands for Claude Code in this repo's `.claude/commands` (`--dir <dir>` for another folder) |
| `rh slash install --agent codex` | The same commands for Codex, in `.agents/skills`; `--agent opencode` writes them to `.opencode/commands` |
| `rh slash install --user` | Install them once for every project: each runs in the repo it is typed in |
| `rh --version` | Print the version and the folder it runs from |
| `rh page` | Write a page showing every option and the recent runs; prints the changed options, the last few runs and, last, the path |

Exit codes: 0 reviewed, 1 incomplete or failed calls, 2 refused (a scope of more than `max_scope_files` files, unless `--force`) or git error, 3 an engine has no passing canary or another review is already running (`--wait` waits for it instead), 4 nothing new to review (no commits since the last review of the branch), 5 radarhound was upgraded or reinstalled while it ran (run it again), 6 `--fail-on` found a finding that blocks.

A failed call does not count when another engine or a retry answered in its
place. When a complete review still exits 1, the last lines it prints name the
steps whose calls failed.

When the range was already reviewed with the same scope, `rh review` runs
nothing, says when that review ran, and exits 0; the last line it prints is
the saved report's path. `--again` runs a new review.

`rh review --fail-on critical|major|minor` exits 6 when the review has a
finding of that severity or higher, and names each one, so a pull request
check can block a merge. It counts every finding the report has, also the ones
scout mode hides, but no pre-existing ones and none you declined. After a
review of only the newest commits it also counts the findings that earlier
reviews of the branch raised and that are neither fixed nor declined, also the
ones you accepted. A finding is fixed when its line is gone from the file, or
when you say so with `rh feedback <fp> fixed`. It works on a range that was
already reviewed too, so after a verdict, run it again. A report that cannot be
read, also an earlier one, gives 1. 6 wins over 1; the other exit codes stay as
they are, so a check passes only on 0.

Some findings are wrong only because of something the repository does not show:
the change deletes a script, and the job that ran it is already gone from the
server. Write such facts in a text file, one per line, and give it to the review
with `--decided <file>`. Only the verify step reads them. A finding that one of
them settles is listed under "Settled by a statement you gave", with the
statement, in the report and in a posted comment, so a wrong statement cannot
hide a defect unseen. The file must not be in git, or a change could excuse
itself. A finding that an earlier review raised stays open until you decline it
with `rh feedback`. `rh review --resume` keeps the facts of the review that it
finishes.

## Configuration

Everything is in `.radarhound/config.toml`, written by `rh init` with a
comment on every key. The ones you will touch first:

| Key | Meaning |
|---|---|
| `target_branch` | Base branch for the merge-base |
| `hunt_engines`, `verify_engine` | Which engine runs each pass (`--engine` changes it for one review) |
| `[engine_profiles.<name>]` | Engines for several passes under one name, for example `verify = "codex"`; `rh review --profile <name>` and `rh eval --profile <name>` use them for one run |
| `high_risk` | Globs that always get a deep review |
| `max_calls_per_review`, `max_minutes` | Budgets for one review |
| `max_scope_files` | A review of more files with changed lines than this is refused unless `--force`; binary files and pure renames do not count (default 500, 0 = off) |
| `backlog_files` | Markdown backlogs; a finding that matches a row is listed as tracked |
| `github_repo` | GitHub `owner/name` for `--pr`; empty: read from the `origin` remote |
| `post_quiet_reviews` | With `--post --scope latest`, comment "no new findings" when the new commits are clean (default on) |
| `gitlab_project` | GitLab project path for `--mr` |
| `review_bot_users` | Usernames of review bots; `rh learn --from-gitlab N` and `--from-github N` learn from their findings and your replies. With GitLab a bot has to be a member of the project (Reporter or higher) |
| `rules_yaml_file` | A YAML file of per-path review instructions to load into every review |
| `read_dirs` | Folders outside the repository that the verify step may read: the other half of a feature in a second repository, a shared plan, the source of a dependency (`~/go/pkg/mod`). Name none that holds secrets. It counts only in a config file that is not committed |

## Engines

An engine is a command template in config (`[engines.<name>]`), so a new CLI
can be added without code. `cmd_tools`, `cmd_notools`, `env`, `tools` and
`stdin` count only in a config file that is not committed, so a change cannot make your computer run
its own program. Shipped templates:

| Engine | State |
|---|---|
| `claude`, `claude-opus` | Default. Read-only tools |
| `opencode`, `muse` | Experimental. Read-only tools |
| `agy`, `codex` | Experimental. Tools off |
| `gemini` | Experimental. Read-only tools by a policy file; needs a Gemini CLI with `--policy` (tried with 0.55.1) |
| `qwen`, `kilo` | Templates only, never run |

Only the `claude` engines can use `read_dirs`.

Every engine call is logged to `.radarhound/calls.jsonl` with its duration
and, when the engine reports it, token usage and cost. The review report
totals these on a `Tokens:` line.

## Safety

- Engines run in a detached git worktree of the head commit, removed after the
  review. They never run in your working tree.
- The canary checks that an engine cannot write files or run shell commands
  before `rh` will use it. A review in a new worktree takes over a passing
  result from another worktree of the same repository, for the same engine
  command and for 30 days, unless git tracks the result file there.
- Nothing is posted anywhere without `--post`. With it, `rh` writes one comment
  on the pull or merge request as the user `gh` or `glab` is signed in as, and
  edits only a comment that user posted with `rh` before.
- On GitLab, a line of the posted text that starts like a quick action
  (`/merge`, `/close`) is escaped, so a finding cannot trigger one.

## Tests

```text
python -m unittest discover -s tests
```

The tests use a fake engine and temporary git repositories. They need git and
no model, and take a few minutes.

## Contributing

See [CONTRIBUTING.md](https://github.com/mohammedsaif1990/radarhound/blob/main/CONTRIBUTING.md) and [ROADMAP.md](https://github.com/mohammedsaif1990/radarhound/blob/main/ROADMAP.md).

## Policies

- [Privacy](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/PRIVACY.md): what leaves your machine, and what is stored
- [Security](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/SECURITY.md): how to report a vulnerability
- [Code of conduct](https://github.com/mohammedsaif1990/radarhound/blob/main/docs/CODE_OF_CONDUCT.md)

## License

[MIT](https://github.com/mohammedsaif1990/radarhound/blob/main/LICENSE)
