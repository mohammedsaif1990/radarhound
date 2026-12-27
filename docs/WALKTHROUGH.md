# Walkthrough: from install to a learned lesson

This follows one change through a full cycle. You need a git project,
Python 3.12 or newer, and Claude Code signed in. You do not need to have used
a code reviewer before.

The numbers in the tables come from one real review of a 14-file change. The
finding shown is an invented example.

## 1. Install and set up

```text
uv tool install radarhound
```

Then, in your own project:

```text
rh setup
```

It shows the banner, asks which coding agent you work in, and runs these steps
in order, one line each:

| Step | Script | What it does |
|---|---|---|
| Keep out of git | `setup.py` | Adds `.radarhound/` to `.git/info/exclude`, which stays on your machine. No tracked file changes |
| Init | `project.py`, `discover.py` | Creates `.radarhound/` with a commented `config.toml`. Scans the repo for rules files such as `CLAUDE.md`, specs, CI files and a backlog file. No model call |
| Target branch | `setup.py` | Reads the default branch from git and writes it to `target_branch` |
| Canary | `canary.py` | Builds a throw-away repo and checks that each default engine can find a function, cannot write a file and cannot run a shell command. Writes `canary.json` |
| Profile | `project.py`, `profile_prefix.md` | One model call that writes a short profile of the project |
| Agent | `setup.py`, `slash.py`, `slashagents.py` | Installs the `radarhound` skill and the `rh-*` commands for your agent |

Each step also exists on its own: `rh init`, `rh canary`, `rh init --refresh`
and `rh slash install`.

Then open `.radarhound/config.toml` and check two keys:

- `target_branch`: the branch your work is merged into (setup fills it in).
- `high_risk`: globs for the files that must always get a deep review, for
  example payments, sync or sign-in code.

## 2. Review a change

Commit your work on a branch, then:

```text
rh review --dry-run    # shows the decision and the chunks, writes nothing
rh review
```

| Step | Script | Model | Tools | In the example |
|---|---|---|---|---|
| Scope: the merge-base with the target branch | `scope.py`, `gitutil.py` | none | none | 14 files |
| Route: skip docs-only changes, pick light or deep | `router.py`, `chunking.py` | none | none | deep |
| Snapshot: a detached worktree of the head commit | `snapshot.py` | none | none | |
| Context: rules, lessons, and tests the change will break | `rules.py`, `lessons.py`, `structure.py` | none | none | |
| Ask: list risky changed lines as checkable claims | `passes/questions.py`, `ask_prefix.md` | `claude-opus-5-5` | off | 2 calls |
| Sibling: find same-kind sites the change skipped | `passes/questions.py`, `sibling_prefix.md` | `claude-opus-5-5` | read-only | 4 calls |
| Probe: check each claim in the code | `passes/questions.py`, `probe_prefix.md` | `claude-sonnet-5-5` | read-only | 20 calls, 3 at a time |
| Verify: confirm or refute each finding | `passes/verify.py` | `claude-sonnet-5-5` | read-only | 2 calls |
| Group: one finding per root cause | `passes/group.py`, `group_prefix.md` | `claude-sonnet-5-5` | off | 1 call |
| Variants: say when the findings of three or more rounds are one problem | `passes/variants.py`, `variants_prefix.md` | `claude-sonnet-5-5` | off | none, a first round |
| Store and report | `findings.py`, `output.py`, `calllog.py` | none | none | 29 calls, 7.0 minutes |

Before the verify step, `passes/same_line.py` looks with `git grep` for other
places where a line that a finding cites stands word for word. The verifier says
which of them have the same defect, and the report lists those under "Same
defect at".

The group step parts a new defect from an older copy of it, because each needs
its own verdict. Both name the other one: "Older copies of this defect at" and
"An older copy of the new defect at".

Read-only means the `Read`, `Grep` and `Glob` tools. Every model call is built
by `engines/template.py` from the engine's command template in config, with
MCP servers, user settings and slash commands switched off. The prompt is
written to `.rh/task.md` inside the snapshot, and the snapshot is removed when
the review ends.

Which model runs which pass is config: `ask_engine`, `hunt_engines`,
`verify_engine` and `distill_engine`. To try another engine without editing
the config, run `rh review --engine verify=codex` (once per pass: `hunt`,
`verify`, `ask`, `triage`, `classifier`); the report's header names it. To
change several passes at once, give them a name in the config and run
`rh review --profile cross`:

```toml
[engine_profiles.cross]
hunt = "claude"
verify = "codex"
```

The engine must have passed `rh canary` first, and the review stops if it has
not.
No other engine takes over when a call of the chosen one fails.

## 3. Read the report

`rh review` prints the path of the report, `.radarhound/reviews/<id>.md`. It
opens with a header:

```text
Files: 14 Depth: deep Engines: hunt=claude verify=claude Minutes: 7.0 Calls: 29
Tokens: in 326 (cache read 4,406,868, write 1,102,393) out 127,523, $7.19
Proposed: 3 fix now, 0 lean, 1 separate task
```

The cost is what the engine CLI reports at API prices. Each finding gives a
file and line, a trigger, evidence, a verdict and a proposed call:

```text
### Minor: Retry button stays enabled while the request is still running
src/checkout/RetryButton.kt:41-48
Trigger: tap Retry twice within one second
Evidence: src/checkout/RetryButton.kt:44 sets enabled = true before the call returns
Verdict: CONFIRMED
Call: fix now · quick · introduced · stakes none · rare · silent
```

Later sections list pre-existing defects, notes on tests and docs, findings
that are still open from an earlier review, findings you declined before, and
findings the verifier refuted. The raw output of every call is kept in
`reviews/<id>.raw/`.

## 4. Record your verdicts

The report ends with a ready-made command for every finding:

```text
rh feedback 620f6ad12b2c1834 accept --reason "real, fixing"
rh feedback 0cb3bcedc8d38bf2 decline --reason "stays enabled by design"
```

`feedback.py` stores each verdict with the finding. A declined finding is not
raised again.

## 5. Fix and review again

```text
rh review --scope latest
```

Only what changed since the last review is hunted. Findings you fixed are
marked fixed, unfixed ones are listed under "Still open", and declined ones
under "Suppressed (declined before)". An earlier finding in a file you changed
is checked again, and "Still open" says what came out.

## 6. It learns

When 5 feedback items are waiting, `distill.py` makes one `claude-sonnet-5-5`
call with tools off. Accepted findings become "check" lessons and declined ones
become "suppress" lessons in `.radarhound/memory/lessons.jsonl`. Each later
hunt loads up to 30 relevant lessons per chunk.

`rh lessons list` shows them; `rh lessons add`, `rh lessons replace` and
`rh lessons retire` change one by hand. A finding that cites a fact shows the
day the fact was recorded; when it no longer holds, replace it:
`rh lessons replace L29 --text "..."`.

## 7. Keep an eye on it

- `rh stats` prints reviews, findings, time and money.
- `rh compare --verify claude,codex` runs only the verify step again, on the
  findings of the newest review that has some (or of the review id you name),
  once with each engine. It prints how many findings each one confirmed,
  refuted or left unsure, how often they agree, the time and the cost, and the
  findings where they differ. The stored review stays as it is. The engines
  get the title of the merge request but not its description, because the
  review does not store that.
- `rh threads --pr N` takes the review threads of a GitHub pull request that
  nobody has resolved, whoever wrote them (a colleague or another review bot),
  and checks each one against the code of the request as it is now. It prints
  for each thread whether it holds, does not hold or is not settled, with the
  reason and the link. Threads and replies of people who do not belong to the
  repository are left out; `--all` takes them too. `rh threads --mr N` does the
  same for a GitLab merge request.
- `rh threads --pr N --answer` also replies, as you, in each thread that does
  not hold, with the reason and the commit it was checked against. A thread
  that a bot began is then resolved; a thread of a person stays open for them.
  A thread in which somebody wrote during the check gets no answer. Fix what
  holds, push, and run it again: a thread that your fix settled gets its answer
  then.
- `rh page` writes an HTML page of every option and the recent runs.

## The same cycle from Claude Code

`rh setup` installed the skill and the slash commands when you chose Claude Code. Then:

1. `/rh-review` runs the review in the background, reads the report and lists
   every finding with its proposed call.
2. Tell Claude which findings to fix and which to decline. It records each
   verdict with `rh feedback`.
3. `/rh-review --scope latest` reviews only the fix.

The same commands work in OpenCode (`/rh-review`) and in Codex (`$rh-review`).
