# Changelog

What changed in each release. The newest release is first. Versions follow
[semantic versioning](https://semver.org); before 1.0, a minor version may
change behaviour.

## [Unreleased]

### Fixed
- `rh eval` did not say in its result that another engine had replaced one of the config, so a run looked comparable with a run on the normal engines. The summary now says it once, with the number of reviews, and `.radarhound/eval.jsonl` keeps the notes of each review.

## [0.1.25] - 2026-12-31

### Fixed
- On a Windows console whose code page lacks a character (a minus sign U+2212 in cp1252, for example), a command that
  printed it ended in a traceback and exit code 1, also when its work was done. The character is now printed as an escape.
- A review clone that borrows its objects from another repository could keep a remote-tracking ref whose commit was gone. git then refused every fetch and the review never started. The message now names the ref and gives the command that deletes it.
- A claim that a formatter, linter or style check fails is no longer confirmed without the output of that tool, and a format or lint complaint is Minor. When the report corrects "pre-existing" to "introduced", it names the reason the verifier gave.
- A review on a branch that starts from another reviewed branch did not know that branch's findings, and could ask for the opposite of one of them. Reviews of any branch whose reviewed commit is in the history of the head now count as earlier ones.
- A claim that another writer's change is lost was confirmed although the save, which the finding did not cite, reads the row again and writes only the changed fields. The verifier now has to follow the value to the statement that stores it, and refutes the claim only when the save checks a version, locks the row or writes only fields that the other writer does not change; it answers UNSURE when it did not see that statement.
- The report's note about source that the verifier could not read now names the setting `read_dirs`, which opens such a folder to it.
- A question within three lines of another one was dropped as its near-duplicate, whatever it asked, so a second defect of the same lines could be missed. It is now dropped only when its claim says the same. Where no cap binds, a review makes about 8% more model calls.
- A finding that names a file by its base name only (`utils.ts:971`) kept a position in the diff as the line number. It is now turned into the line of the file, as for a full path; a name that two files share is left alone.
- A review with `--pr` or `--mr`, or `rh follow`, in a clone that lost the commit of a remote-tracking ref gave git's message only. It now names the ref and the command that deletes it, as a review of a branch does; the name is quoted for a shell.
- `python scripts/run_tests.py` runs the test suite in several processes.
- An engine that ended well but answered nothing passed `rh canary`, and an empty answer of the document classifier counted as a good call. The canary now fails an engine that says nothing in every step, and the classifier reports such a call as failed.
- A test that loops over two lists of files, one that must hold a text and one that must not, got a false "Source-text
  test will fail" finding. The check now follows the loop variable to the list its files come from.
- A Critical or Major finding that was there before the change was one line in the report. The report now prints it in full, with reason, trigger and evidence.
- `rh eval` scored a matcher call that failed or answered nothing as if the review had missed every finding. It now asks again, up to three times, and stops the run when no answer comes.
- `rh learn --from-gitlab N` and `rh learn --from-github N` saved every review bot comment as a miss when the call that matches them failed or gave no answer, and never asked again. A comment without an answer now stays unread for the next run, and the message says so. An incomplete or skipped review no longer counts as having missed a comment.
- The check for source-text tests took the file of an assertion from a value of the same name in another test function. It now uses only the names that the assertion can see.

## [0.1.24] - 2026-12-30

### Added

- The report says when `questions_per_mr` or `questions_per_file` is set above its
  default, since each kept question can cost an engine call (#501).

### Fixed
- A changed file that does not parse was not reported by the review that read it. Python files, and JavaScript files when `node` is installed, are now parsed without a model call: a file that parsed before the change and does not now is a Critical finding when no newer version of the language would accept the error (an unclosed string or bracket, a wrong indent; in JavaScript, with Node 18 or newer). Any other parse error, a file that did not parse before either and a file that could not be checked are named in a note (#494).
- A finding's text could give a position in the diff as a line of the file, "(line
  356)" in a file of 325 lines, when the text also named a longer file (#527).
- A pre-existing finding that also cites lines the change added or rewrote now says
  so (#528).
- A `git` or `glab` that could not be started (access denied, for example) gave a
  traceback; it is now said in one line.
- The report's `Dropped:` line under "Questions checked" now says that it counts questions.
- A `--base`, `--head` or `target_branch` that starts with `-` reached git as an option, and the review could then cover nothing without saying why. Such a name is now refused before git gets it, also when a stored review is resumed.
- The verifier had the pre-change copy of only the files a finding names, so a finding that turned on
  another changed file stayed unsure. It now has the copy of every changed text file (up to 200).
- When the model corrected itself and gave its answer twice, the finding groups (and the look for variants of one problem) were skipped as "unparsed", and a complete review ended with exit code 1. The last answer is now used.

## [0.1.23] - 2026-12-27

After upgrading, run `rh canary` again: an earlier run may have counted a step that
timed out as a blocked write or shell.

### Security

- A path that names another machine (two slashes or backslashes in front) is no longer looked up. A backticked token in a changed document, a line that a model cited, or a rules file named in the config could make Windows connect to that host.
- A link committed in the reviewed tree could lead an engine or a lookup to another machine or to a file outside the snapshot. The snapshot now holds each link as a small file with its target, a path a model cites that leaves the snapshot is not read, and no link in your checkout is followed for a backticked token.
- `rh learn --from-gitlab N` counts a comment only when a member of the project (Reporter or higher) wrote it (a bot in `review_bot_users` too), so nobody else can decline or accept a finding, or name one with a copied marker. The same holds on GitHub already. `rh threads` no longer counts a Guest as a member either.
- The `cmd_tools`, `cmd_notools`, `env`, `tools` and `stdin` of `[engines.<name>]` count only in a config file that git does not have, so a branch you review cannot make your computer run its own program. A committed config that changed an engine's command prints a warning and the shipped command runs; a new engine defined only there is unknown. Take the file out of git (`git rm --cached .radarhound/config.toml`) to keep your own commands.
- The review rules (`.review-rules.yaml`, the `rules_files` such as `CLAUDE.md`, and a committed `.radarhound/project.md`) are read from the commit the change starts from, not from the change itself, so a change cannot set the rules it is reviewed by. The report and the posted comment name the rules files that differ from the base commit; new rules take effect once they are merged. A rules file that is a symbolic link is followed inside the repository only. When git has `.radarhound/config.toml`, the settings that choose the rules (`project_rules`, `project_profile`, `rules_files`, `rules_yaml`, `rules_yaml_file`) are read from that commit too.
- On Windows, a program committed at the root of a reviewed checkout, such as `git.exe` or `claude.cmd`, was run in place of the real one when `rh` was started from that folder. `rh` and the programs it starts no longer look for a program in the current folder. Programs built on Node ignore that setting, so the snapshot an engine works in holds each `.exe` and `.com` file of the reviewed commit under a name that does not run (`.rh-program`).
- The npm launcher ran `uvx`, `pipx` or `python` of the current folder on Windows, and its Python fallback imported a `radarhound` folder of the current folder on every system. It now looks on `PATH` only and starts Python with `-P`.

### Fixed

- The title and description of a pull request stand as a quote in every engine task, line by line, so a heading or an instruction in them no longer reads as a part of the task. The commit messages that the change classifier gets are quoted too.
- A question answered "no defect" on a line past the end of its file is now listed as not settled instead of "no defect" (#495).
- A resumed review printed only the new version, also for the answers it kept from the older one. The report now names those versions too (#497).
- The note that names what the verifier could not read printed a long path of a missing file as `***`. It now keeps the leading folders of a relative path that are in the checkout, masks the rest, and says the file is not in the checkout (#482).
- A `--base` that is a remote-tracking ref of the repository the clone was made from, which a clone does not copy, now says so, with the commit id to pass and the `git fetch` that brings it in (#484).
- A failed search for the other places of a cited line printed a cut `git grep` command and dropped the search for every finding. It now names the findings left out and the reason, and still runs the other searches (#491).
- A compile error that the verifier cannot settle without a build is left unsure with a reason that says to settle it by compiling, and what to build (#485).
- A finding whose trigger passes an argument that the command does not take is now checked for it: the verifier reads where the command declares its arguments, and a case that only a direct call of a function can reach is rated as rare when no caller does that (#487).
- A claim about what runs at import, or before a check, is no longer answered without the imports: the two probe prompts and the verifier's rules ask to read the top-level statements of the imported modules of the repository, and the verifier leaves the finding unsure when it did not (#490).
- The note on mapped citations showed a position in the diff in the form of a line of the file (`file:1055 -> 46`). It now gives the line of the file and says which number is the diff position (#498).
- When the local base is behind origin and the reviewed head is already in origin's branch (for example merged meanwhile), the refusal says so instead of only asking to move the base (#354).
- An engine whose error output ends in a stack trace was reported with a stack frame as the reason. The reason is now the line above the frames (#499).
- `rh canary` showed nothing until it ended when its output was piped. It now names each engine before it checks it, with the time limit of a call, and writes every line out at once (#500).
- `rh canary` counted a step that got no answer in time as a blocked write or shell, and did not say that anything timed out. Such a step now fails the check, and the line names it (#502).
- A failed engine call that said why only in its answer was reported as `exit 1` and nothing else; a one-line answer now follows the reason.

## [0.1.22] - 2026-12-26

### Security

- The `gemini` engine now runs with a policy file that allows reading only, and no tool at all in the calls that need none. With the earlier command (`gemini -p`), in a folder that Gemini CLI trusted, a headless run could give itself more tools and run shell commands. The engine now also reads the files of the snapshot, takes long tasks on stdin and runs in a folder that was not trusted yet. An engine call whose packaged file is missing fails instead of running without it (#16).
- The agent config of the reviewed commit (`CLAUDE.md`, `AGENTS.md`, `.claude/`, `.codex/`, `.gemini/`, `.opencode/`, `opencode.json`, `.mcp.json`, `.env` and the like) is moved out of the way before an engine runs in the snapshot, so a change cannot configure its own reviewer. The classifier call of `router = "b"` runs in an empty folder and no longer in your checkout. The engines can still read these files as text, the report says how many were moved, and `keep_agent_files = true` leaves them in place (#92).

### Added

- A review reports a Cloudflare Worker whose entry file newly exports a string, number or boolean, or whose config newly names a file that does, which stops the server from starting. It is read from the `wrangler` config and the file, with no model call (#450).
- `rh review --fail-on critical|major|minor` exits 6 when the review has a finding of that severity or higher, and names each one, so a pull request check can block a merge. Pre-existing and declined findings do not count; after a review of only the newest commits, findings of earlier reviews of the branch that are neither fixed nor declined do. For this, an accepted finding whose line is gone is now marked fixed, as an open one already was, and one that is not fixed yet is listed under Still open with `--scope latest` (#8).
- `rh ci` also runs in a GitLab CI job: it reviews the merge request that started the pipeline and posts the review as a note. [docs/CI.md](docs/CI.md) has the job to copy. It leaves out a merge request from another project, and it signs in to GitLab before the first model call, so a missing token costs nothing (#11).
- The `rh-*` commands for Codex and OpenCode: `rh setup --agent codex` and `rh slash install --agent codex` write them as skills to `.agents/skills` (type `$rh-review`), and `--agent opencode` writes command files to `.opencode/commands` (type `/rh-review`) (#13).
- `rh setup` lets you choose the coding agent with the arrow keys and Enter; where the terminal cannot do that, it asks for a number as before (#15).
- The check that predicts which source-text tests a change breaks reads JavaScript and TypeScript tests: `assert.ok(src.includes("..."))`, `expect(src).toContain("...")` and their opposites, when `src` is the text of a changed file (`readFileSync`). It needs no model call (#71).
- Below the INCOMPLETE banner, the report and stderr give the command that
  runs the same review again, with the flags it was started with, or with
  `--resume` when only questions are left to answer (#327).
- `rh learn --from-github N` learns from a GitHub pull request, as
  `--from-gitlab` does from a merge request: the findings of the bots in
  `review_bot_users`, the replies to them, and the answers to Radarhound's own
  comment. To answer one of its findings, quote the finding's title and write
  below the quote. Only replies by an owner, member or collaborator of the
  repository count (#9).
- A GitHub Action reviews every pull request on your own runner, with your
  own model account, and posts the review as a comment. It runs the new
  command `rh ci`, which finds the pull request of the job, creates
  `.radarhound/` and checks the engines when needed, and leaves out pull
  requests from a fork; docs/CI.md has the workflow to copy (#7).
- A confirmed finding lists the other places in the repository where the line it cites stands word for word and has the same defect, as "Same defect at" in the report and the pull request comment (#56).
- `read_dirs` in the config names folders outside the repository that the verify step may read: a second repository, a shared plan, the source of a dependency. A finding that depends on such code can be settled there instead of ending as `UNSURE` or resting on memory. It works with the `claude` engines, and only in a config file that is not committed (#204, #384).
- A finding can have the stakes `users`: the failure reaches customers or end users at scale, such as a message to the wrong people, a broken update or an outage. It counts like `money`, `stock` and `data`: the call is `fix now`, the severity is not lowered for being rare, and scout mode shows it. Before, the verifier could only answer `none` (#99).
- When findings of three or more review rounds of a branch are variants of one problem, the report says so under `## Variants of one problem`, names them and proposes another design instead of the next patch. That takes one small engine call, only from the third round with findings in the same file on (#63).
- `rh lessons replace <id> --text "..."` retires a lesson and adds its new text with the same kind and scope. A finding that cites a project fact shows the fact with the day it was recorded, so a fact older than the change is easy to see (#363).
- `rh review --engine PASS=ENGINE` runs one pass (`hunt`, `verify`, `ask`, `triage` or `classifier`) on another engine for this review only, without a config edit; the report names the choice, and an engine that has not passed `rh canary` ends the review before the first engine call instead of being replaced by another one, and no other engine takes over its failed calls (#90).
- `rh eval --engine PASS=ENGINE` scores another engine on the answer key for this run only. The findings are matched with the key by the verify engine of the config in every run, and `rh stats` leaves such a run out (#90).
- `rh review --profile NAME` and `rh eval --profile NAME` take the engines of several passes from the config table `[engine_profiles.NAME]`, for this run only; `--engine` wins over the profile (#90).
- `rh compare --verify claude,codex` checks the findings of a stored review again with each of these verify engines and prints their verdicts, time and cost side by side (#90).
- `rh threads --pr N` (GitHub) and `rh threads --mr N` (GitLab) check the review threads that nobody has resolved, from colleagues and other review bots, against the code of today, and print which ones hold, with the reason and the link. Without `--answer` they write nothing to the request. Threads and replies of people who do not belong to the repository are left out unless you add `--all` (#93).
- `rh threads --answer` replies in each thread that does not hold, with the reason and the commit it was checked against, and resolves the threads that a bot began (part of #93).
- A new defect and an older copy of it stay separate findings with their own verdicts, and each names the other: the report and the posted comment say "Older copies of this defect at" with the places (#56).
- A public evaluation set in `evals/`: 16 small invented changes, one for each defect shape that Radarhound is known to miss, and two correct ones. `python evals/build.py <folder>` turns it into a git repository and an answer key for `rh eval`, so anyone can measure a change to the prompts (#18).
- `rh review --decided <file>` takes facts that the repository does not show, one per line, such as a job that is already gone from the server. The verifier can settle a finding with one of them, and the report and the posted comment list each such finding with the statement (#25).

### Changed

- A running review prints a line on stderr every three minutes with the time, the step and how many of its engine calls are done, so a long one no longer looks hung (#437).
- `rh review` in a new worktree no longer asks for `rh canary` again: it takes over a passing result from another worktree of the same repository, when the engine command is the same and the result is at most 30 days old (#329).
- A review stops at the first engine call whose process cannot start for
  lack of memory, and says so: "engine cannot start: out of memory". Before,
  it went on until `engine_fail_streak` calls in a row had failed (#21).
- In the list of cited paths that do not exist, a path that its sentence
  gives as an example ("for example", "such as", "e.g.") stands last and is
  marked "(as an example)", and a path with a placeholder name such as
  `foo` or `path/to` is not listed (#368).
- `rh review --mr N --post` now posts the review on the GitLab merge request.
  Until now it printed the `glab` calls and posted nothing. The rules are
  those of `--pr N --post`: one note, edited by the next `--post`; the whole
  merge request unless `--scope latest` is given, which adds a note of its
  own; exit 1 when the post fails (#10).
- The verifier gets rules on what to read before it answers: look up what the repository can answer (#257), read the old code before it confirms that a test always passes (#70), follow what the mocks of a test return before it confirms that something is not mocked (#422), confirm a compile error only with a build log, a CI result or the compiler's rule (#339), read the manifest before it confirms a loss on rotation (#365), read the part that shows the result before it calls a failure silent (#362), judge how often something happens from the repository's own defaults (#318), count callers only with a search (#309), refute a finding that only says another place lacks the new behaviour of the change, unless that place is another output of the same data (#256), and answer "unsure" when the finding rests on a file it could not read (#46).
- The verifier checks that a fix which a finding names settles the defect by itself, and says so when more has to change (#317).
- `--scope latest` checks an earlier finding again when the new commits changed its file. "Still open" says how many are no longer in the code, still there or not settled, and why; the ones no longer in the code are marked fixed. Before, each was listed as "may be fixed" (#268).
- The verifier can remove a finding only when it names a line of code that shows the finding is wrong. A refutation without one, or with a line that does not exist, is kept as `UNSURE` with the verifier's reason. The review JSON keeps the lines of each refutation (#91).
- The verify step sees what earlier reviews of the branch refuted in the same file, with the reason, and checks a new finding against it, so a settled point does not come back as a new Major (#355).

### Fixed

- A finding in a deleted file stays as filed when the search for its live copy fails or is cut short, is found in a backup's own file when a neighbouring line changed there, and a drop for a deleted file is listed apart from the verifier's (#477).
- A finding's text no longer opens with which part of the checked claim is wrong: the probe is asked to state the defect it found (#478).
- A review no longer files old code against a file the reviewed change deletes: such a finding moves to a file at the head that holds the lines it cites, and with none it is listed as refuted (#474).
- Two `rh learn` runs of one merge or pull request no longer record a note twice: the second waits for the first, and a record is marked as learned under the lock it was written under (#459).
- `rh learn` no longer turns a decline into an accept when GitLab notes that the line has changed since, and a bot's accept holds both stores from its check to its write, so a review cannot mark the finding fixed in between (#456).
- Three writes the store locks did not cover are safe now: a distillation
  no longer drops or reverts lesson changes made while it runs, and two
  distillations take turns (an automatic one is left for later); `rh eval` no
  longer puts the memory and findings stores back to how it found them, which
  reverted verdicts given during an eval; and two history imports at once add
  an item once (#452).
- A local review no longer ends with git's error alone when git finds no merge base of the base and the head: it names both, and says how to deepen a shallow clone or that the two may share no history (#473).
- `rh review --pr` no longer ends with git's error alone when git finds no merge base of the pull request: it names the two commits, and says how to deepen a shallow clone or that the two may share no history (#470).
- A review whose `--head` is a commit that no branch points at now sees the earlier reviews of the commits in its range, as a branch review does: the verifier is shown what they declined, so a repeat of it is suppressed, and what they refuted, and their open findings are carried over. Before, each such commit counted as a branch of its own (#465).
- A report's notes and failure reasons keep a long path when the file is there, so a finding's location is no longer printed as `***`; any other run of 32 or more characters is still masked (#453). The home folder of another user is also shortened when its name has a space.
- A finding on code the change added is no longer listed as pre-existing because the verifier named a line of other code that the change rewrote elsewhere: the removed line has to read like one of the finding's lines (#454).
- Two commands at once, such as two `rh feedback` calls, no longer crash or lose a verdict: the memory and findings stores are locked from the read to the write. A command waits up to 30 seconds for another, then says which lock is held; the save of a review or of distilled lessons waits up to 10 minutes. On a file system that keeps no locks, such as some network shares, it writes as before and says so (#448).
- A finding no longer cites another claim of its probe by a number that the
  report does not show: it names that claim's file and line. The verifier is
  also told to keep one defect to one finding (#449).
- Claim numbers listed with "or", a dash or a bare comma are all named by
  their places, and two claims about one defect no longer both defer (#457).
- An engine whose last line is `[object Object]`, as the gemini CLI prints for a used-up quota, is now reported with the error line above it (#451).
- On Windows, a file that cannot be opened may be held by a program or
  denied to you, and the message now names both. `rh canary` no longer
  blames a program on Linux and macOS (#316).
- An infinite number in an engine's answer, such as a line `1e999`, no longer
  ends the run with a traceback. The entry that holds it is left out.
- `rh feedback` counts a verdict once when it could not be saved and the
  command is run again. Before, the lessons behind the finding could count it
  twice. When the lessons cannot be saved, `rh learn` counts an agreement
  later, and a distillation reads its feedback again; both were lost before.
- An incomplete review whose engine calls failed says how they failed, for
  example "engine failures; failed calls: 3 x timed out, 1 x exit 2", and
  where each failed call is listed. It also counts the answers that could
  not be read.
- In a posted comment, the link to a file with a space or another special sign in its name works, and a line break in the name no longer ends the code text around it (part of #56).
- A codex call that fails because the network is down is named a network error, so an offline `rh review` with codex stops after two slow calls too (#328).
- `rh review` no longer exits 1 for a complete review when a call failed on one engine and the fallback engine answered in its place. When a complete review still exits 1, because a call of an optional step failed, it now says so and names the step (#383).
- An `@word` in a finding, such as a decorator or a package scope, is no
  longer posted as a mention that notifies the user or group of that name
  (#388).
- In the list of checked questions, a "no defect" whose reason cites a line past the end of a file says so, as a finding does (#434).
- A finding that names a line of a file the engine knows only from the diff, such as a new test file, shows the line of that file. Before, it could show the line of the engine's task text, which is past the end of the file (#397).
- `rh setup` no longer changes `.gitignore`: it keeps `.radarhound/` out of git in `.git/info/exclude`, as it says. `rh init` still adds its two lines in a repository that `rh setup` did not prepare (#423).
- `rh init` no longer ends with an error on a `.gitignore` that is not UTF-8; it adds its lines and keeps the rest byte for byte.
- When `rh setup` cannot write `.git/info/exclude`, the file keeps its lines, and the message names the files that may show up in `git status` (follow-up of #423).
- `rh lessons retire` refuses a lesson that is retired already, so its reason and the name of the lesson that replaced it stay. It refuses an empty reason too: that made the lesson active again while the command said "retired" (follow-up of #363).
- `rh slash install` refuses a `--prefix` that is no plain name, such as `../x`, and it and `rh setup` leave a command or skill file alone that is not UTF-8 instead of ending with an error (#13).
- `rh canary` shows the exit code and the engine's own error line when a call fails, for example for a model without a subscription, and no longer counts a step that never ran as "write blocked" or "shell blocked" (#427).
- The report says why findings were not put into groups, for example `Finding groups skipped: budget`; before, only the terminal said so, and for some reasons nothing did.
- `rh eval` stops with one line, and keeps the repeats that are finished, when git cannot check out a commit, instead of a traceback.
- The check that predicts which source-text tests a change breaks reads what the assertion wants: `assertFalse(text.contains("x"))`, `.that(text.contains("x")).isFalse()` and `!text.contains("x")` want the text absent. A `contains` whose assertion it cannot read, such as one in an `if` or in a lambda, gives no finding (#367).
- `rh review --mr N` prints one line and exits 2 when `glab` cannot read the
  merge request, instead of a traceback (#10).
- `rh review --pr N --post --resume` says that nothing was posted when the
  resumed review is still incomplete, instead of asking for
  `gitlab_project` (#10).
- `rh learn --from-gitlab` leaves out replies to the note that `--post`
  writes: such a reply names no finding (#10).
- `rh learn --from-gitlab N` prints one line and exits 2 when `glab` fails,
  instead of a traceback, and says how many review bot comments it could not
  read (#9).
- The verifier checks that the command or input a finding names as its trigger is accepted by the code that reads it. When it is not, the report shows the one that is. Before, a finding could be confirmed with a command that the command line refuses (#392).
- A finding that asks for the opposite of what an earlier review of the branch asked for now says so in the very next review. Before, the earlier finding was only compared once it was marked fixed or declined. Its call is `your choice` instead of `fix now` (#285).
- A declined finding whose code moved down or up by more than 20 lines stays declined when the next review raises it in other words. Earlier findings are now looked for where their line stands today, not only at the old line number (#47).
- `rh learn --from-gitlab` keeps a finding that you declined as declined when a review bot made the same point. Before, it became accepted and came back in the next review (#403).
- The comment of `rh review --pr N --post` says which findings the verifier could not confirm: "(unsure)" in the heading and in the count line, and the reason under "Not confirmed". They looked like confirmed ones (#408).
- The same comment writes the reviewer's home folder as `~` in the text of a finding (#408), and a key or token of a common shape as `***`.
- A review after the base was merged into the branch no longer reports the base's own changes as new. In a file that both changed, it now reads only the lines of the branch, which `git merge-tree` tells apart (git 2.38 or newer). In a file where that merge has a conflict, it reads all lines that differ from the base, and the report names the file. With an older git it still reads the base's lines in such files, and the report says so (#201).
- The comment of `rh review --post` names the lessons that a finding cites, with the day of a fact, because a change can be newer than the fact. The words of a lesson are not posted.
- A damaged line in `.radarhound/findings.jsonl`, such as a merge marker or a line that was cut short, no longer ends `rh review` with a traceback after every engine call, nor `rh feedback` and `rh stats`. The line is skipped and named on stderr, and a later save keeps it, in `lessons.jsonl` and `feedback.jsonl` too. When a merge left two lines of one finding, an open one no longer replaces one with a verdict (#415).
- The same holds for the other stored files. A damaged line in `.radarhound/calls.jsonl` no longer empties the engine, time and token lines of the report or ends the review, a review file that vanishes during a review no longer hides the other earlier reviews, and a damaged entry in a stored review no longer ends `rh review --resume`. `rh learn --import-history` leaves out a line that it cannot read and says so, and names a file that it cannot read (follow-up of #415).

## [0.1.21] - 2026-12-23

### Added

- A probe that answers "no defect" names the files it needed but could not read, such as a file outside the repository, and the report's Questions checked line shows them (#270).
- `rh review --wait` waits for a review already running in the same repo to end, then starts, instead of exiting 3; when the lock outlasts the stale-lock age it exits 3 after one full wait; the refusal names the flag (#280).
- `rh review --resume` finishes the newest incomplete questions-mode review
  of the same range and head. It runs only the probe questions that were
  skipped, failed or unparsed, keeps everything the first run settled, and
  merges the counts, budget header and lists into one review. It refuses
  when a newer review of the range finished, when the hunt was skipped or
  failed, or when the chunks changed.
- `rh review` raises the time budget by `minutes_per_question`
  (default 2.0) for every probe question kept, up to
  `max_minutes_ceiling`, and the header says when verify was skipped
  because the budget ran out (#260).
- `rh review` caps a running engine call at the time left in the
  budget plus `overrun_grace_minutes` (default 5.0; 0 = off), and the
  header says how far over the budget a run went (#261).
- The review header says whether the owner needs to approve the merge
  after a clean review, when the new config key merge_policy is "clean",
  and it does not call a review clean when an earlier open Major, a
  hidden unsure finding or an incremental range is involved (#264).

### Fixed

- A review no longer leaves its temporary folders behind: the empty folder made for an engine call is removed when the call ends, and a review removes the `rh-*` folders earlier runs left in the temporary folder when they are over a day old, at most once an hour and never in a dry run, saying how many; on Windows the read-only files git writes no longer keep such a folder from being removed (#366)..
- The report header gains a `Head:` line with the ref you passed to `--head` and
  the commit it resolved to, so a branch name that is behind your fix is visible;
  the report name's hash suffix is that commit (#359).
- `rh feedback` says whether a verdict made an engine call: how many verdicts
  are collected for the next lessons, or how many calls turned them into
  lessons and where `lessons.md` is. The findings under `## Tests and docs`
  say whether the cited line is a changed or an unchanged one (#360).
- The message for a locked state file names both the file and its new
  copy and blames another program only when a replace was refused after
  its retries or Windows reports a sharing violation; any other
  permission error says to check its permissions (#349).
- `max_scope_files` counts only files with changed lines, so a branch that
  deletes hundreds of binary files is no longer refused; the refusal says how
  many of the counted files are deleted and how many files it left out (#364).
- The README and `rh review --help` say how to get a branch into the review
  clone: push it to the remote and pass `--head <name>`, which is fetched
  from the remote that has it; `--branch` stays the state key (#344).
- A verify call that returns nothing, or no verdict for some findings, is
  asked once more for those findings, when the budget and the engine allow
  it. A finding still without a verdict says "verify failed" with the
  reason and "after a retry", and the header counts them (#343).
- `rh page` (and `/rh-page`) prints the options that differ from their
  default and the last few runs before the path of the page, not only the
  path (#369).
- A JSON, YAML or TOML file under a docs folder (for example
  `docs/fingerprint.json`) is reviewed as code, not skipped as prose,
  unless a docs glob ending in its extension matches it; when the whole
  review is skipped the header says "nothing reviewed" next to the zero (#336).
- Every file `rh` rewrites in place (feedback, findings, lessons, canary,
  the page, review state and learned merge requests) now retries the final
  rename briefly when Windows holds the file, as `rh config set` did, and a
  `PermissionError` that still escapes ends the command with a plain message
  instead of a traceback (#333).
- `rh running` leaves out runs on a repository in the system temp folder
  unless `RADARHOUND_RUNNING_DIR` is set, so a test suite no longer holds
  back a real review (#341).
- Calls that one network drop cuts off side by side count once, also the
  quick ones, so a short drop no longer stops the review (#316).
- The sibling step skips its queued searches once the engine keeps
  failing, and says how many guards were not searched (#316).
- rh eval stops with exit 1 when the engine keeps failing, instead of
  scoring the failed calls as missed findings; the repeats that finished
  are kept (#316).
- A sibling call or matcher call that fails after a wait is timed from
  its own start, so a second drop is no longer taken for the first
  (#316).
- Each line under "Questions checked" states that question's own outcome
  (found, not proven either way, refuted, no defect, not answered). A
  finding a grouped probe gave without a claim number no longer shows as
  the result of the group's first question (#326).
- The `Calls:` number in a report header counts the classifier's call on
  changed docs too, so it matches the Tokens line and the "Time by pass"
  table. A skipped review shows that call and its tokens, and the Tokens
  line of a resumed review covers both runs (#375).
- A line cite in words ("lines 574-576", "line 87 of lib.py") is checked
  against the length of the file like `path:line`. One that is a position
  in the diff is mapped back to the line of the file, and one past the
  end gets the "Check the citation" mark, in the body, the reason and the
  evidence (#325).
- A run stops after two engine calls in a row each spend 30 seconds or
  more and fail on a DNS or connection error, and the INCOMPLETE banner
  says "last: network error", instead of spending the full timeout on
  every probe (#320). Calls running side by side that one short drop
  cuts off count once, so the fallback engine still gets its try, and a
  one-line answer about the code that only quotes a connection error is
  no longer taken for one (#316).
- A failing engine stops more of the work it would waste: the verify
  step no longer starts the batches still waiting, `rh learn` leaves the
  batches after `engine_fail_streak` failed calls in a row for the next
  run and says how many, and `rh eval` follows `engine_fail_streak` too
  (#316).
- The refusal for a missing canary names the directory it looked in,
  says canary results are kept per directory, and names another
  worktree of the repository that has a passing one, so a review in a
  new worktree says what to do (#302).
- An incomplete review no longer counts as the branch's last review, so
  running `rh review` again after the "run the review again" banner
  reviews the head instead of exiting 4 "no new commits" (#321).
- A review of a checkout that is behind its upstream branch fetches
  the upstream and says how many commits behind the checkout is, on
  stderr and in the report, instead of quietly reviewing the stale
  commits.
- rh review --scope commit reviews only the head commit, against its
  first parent, so a small follow-up on a new branch name no longer
  reviews the whole parent range again; it does not move the branch's
  last-reviewed head, also when it finds a saved review of the same commit;
  a shallow clone gets a git fetch --deepen=1 hint (#286).
- That hint shows only when the head commit has a parent the shallow
  clone does not hold: a mistyped --head, a root commit and a full clone
  with a missing parent are now named for what they are (#316).
- A short commit id that fits several commits, or a commit and a tag, is
  called ambiguous by `review --head`, instead of "not in this clone"
  (#316).
- A review lock whose start time is missing, unusable or in the future is
  judged and shown by the lock file's own time, so an old one is replaced
  and `--wait` no longer waits its full limit behind it (#316).
- A lock start up to a minute ahead is believed, so a holder on another
  machine whose clock runs a little fast keeps its lock (#316).
- `rh follow` waits for a review that is already running in the same repo,
  instead of reporting its own review as failed (#316).
- `rh config set` and the message for a refused file blame another program
  only on Windows, where an open file causes that; elsewhere they say to
  check the permissions (#316).
- A tag with the same name as the checked-out branch no longer makes
  `review --branch` refuse that branch or hides the note for a checkout
  behind its upstream (#316).
- `rh config set` says so when it could not put the old config back after
  a value that does not load, instead of "restored"; a failed restore no
  longer leaves an empty config (#316).
- A tag with the name of the reviewed branch no longer changes the key that
  the last reviewed head is stored under, a review of a tag has a key of
  its own (tags/<name>), and `rh setup` finds the default branch beside
  such a tag (#316).
- A review that ends on a git error also says that no report was written
  (#316).
- A --base or --head that is the name of both a tag and a branch is
  refused with both full names, because git takes the tag while the fetch
  moves the branch; rh follow stops at the start for such a name (#316).
- rh review --mr N --resume works without a local copy of the merge
  request's branch, and a tag with the branch's name no longer changes
  the resumed range (#316).
- A --base ref under refs/remotes whose remote is not configured, so no
  fetch can refresh it, is now named on stderr and in the report as
  possibly behind its source, instead of being reviewed silently (#292).
- That note no longer shows when a tag has the same name as the --base
  ref, because git reads the tag (#316).
- `rh setup` names a config.toml it cannot write, because another program
  holds it open or its permissions forbid it, and goes on with the other
  steps, instead of stopping with a traceback (#316).
- `review --head <commit>` with a commit the clone does not have says
  the commit is not in this clone and to fetch or push it, instead of
  git's raw "ambiguous argument" error (#283).
- review --pr N that finds no new commits names the head GitHub
  reported and says a push made just now may not show yet, instead of
  only asking to commit first (#294).
- In a detached checkout, review --branch X without --head is refused
  when X is at another commit, instead of reviewing the checkout and
  reporting an empty clean range; a CI merge checkout of X, or a
  checkout at X's remote copy, or a shallow checkout whose parents git
  cannot show, still keeps the key (#298).
- Time budget edge cases (#288): a NaN minutes_per_question or ceiling
  no longer makes the budget NaN, a bad overrun_grace_minutes warns
  once before falling back to 5.0, a resumed review keeps the larger
  time budget and no longer charges sleep to it, and in scout mode the
  verify-skipped count includes hidden findings.
- When the first classifier call raised and another engine classified
  instead, the report note says the call raised and points to
  .radarhound/calls.jsonl instead of a bare "error" (#297).
- Under merge_policy = clean, an unsure Minor no longer hides a carried
  or still-open Major with the same file, line and title from the
  next-step line (#293).
- A refused review, for example one whose local base is behind, now
  says that no report was written, so an older report is not read as
  its result (#296).
- rh config set says another program holds the config file open, and
  exits 1, instead of printing a traceback when the file stays locked
  after the retries.
- The skill file rh setup writes calls rh on PATH instead of the Python
  interpreter of the install that wrote it, says how to install rh when it
  is missing, and gives a typical review duration beside the ceiling.
- A resumed review and a normal run of an empty range no longer store
  the head as the branch's last review.
- The failed-call report no longer prints "nan min" for a bad duration,
  and its fix-that-first hint matches only at the start of a word, so an
  error such as "author mismatch" no longer gets it while "OAuth token
  has expired" still does.
- A finding on code the change added is no longer filed under
  Pre-existing just because the verifier pointed at the same mistake in an
  untouched line elsewhere in the old code. That old line now keeps a
  finding pre-existing only when the change removed or rewrote it; new
  code that repeats a mistake found nearby is introduced (#238).
- A finding whose own line is past the end of its file is anchored at the
  line the verifier gave as its cause, when that is a line the change
  added in the same file, and the report says it was moved. It was marked unsure, with
  a warning about the citation, even when the verifier had found the right
  line (#248).
- An engine call that failed (timed out, exited or answered nothing)
  while the computer slept is now run once more, so its question is asked
  instead of dropped. `rh review --resume` asks only the questions a
  review skipped, without a full re-run (#244).
- `rh feedback` now says which lesson a warning is about and which
  findings it was learned from, e.g. lesson L1 ("Hold the lock.", learned
  from finding 1a2b...) was saved without the file pattern. It named
  neither, so a dropped or unscoped lesson could not be traced (#253).
- The note that the verifier could not read source it wanted now names
  the files it could not read, and the run note names the findings
  affected (title and location, up to three). When the doc classifier
  fails on one engine and runs on another, the note says why the first
  one failed (#249, #251).
- Generated slash commands installed into a project now run in the
  repository they are typed in, not in the clone the install ran in, so
  a copied command can no longer review another project's clone (#265).
- Generated slash commands call the `rh` entry point on PATH instead of
  a baked interpreter and PYTHONPATH, so they keep working when the
  install changes; when `rh` is missing they say how to install it
  instead of a Python import error (#267).
- The generated review command now says a review usually takes 5 to
  20 minutes for a small branch and stops at the time budget, instead
  of "can take up to" the budget, which read as the expected time
  (#258).
- The "ask calls failed on <engine>" and "hunt calls failed on
  <engine>" notes now say how many calls failed, how long they took,
  the last error the engine gave and whether a retry may help (#263).
- A review of an empty range (no changed files) is no longer stored
  as the branch's last review, so the retry of the same branch after
  fetching it is not refused as "no new commits" (#262).
- The snapshot cleanup test no longer fails when another process creates or
  removes temp dirs while it runs.
- rh config set retries the final file replace briefly when Windows reports
  the config file as locked, instead of failing with a permission error.

## [0.1.20] - 2026-12-11

### Added

- A review of far more files than expected is refused before the first
  engine call, not priced after the run. An automatic scope that reached
  back to an old merge base once took in about 3,000 files and ran deep for
  an hour. Above `max_scope_files` (default 500, `0` turns it off) the run
  exits 2 and says the size and the ways out: narrow the scope, raise the
  setting, or pass `--force` (#220).

### Fixed

- GitLab learning credited a finding's lessons again when a review bot's
  comment paired with a finding already accepted or fixed (with
  `rh feedback`, or an earlier pairing). It now only records the pairing.
  A distillation that ran while `rh feedback` recorded verdicts wrote back
  the list it had read at the start and dropped them; it now re-reads the
  file and sets only its own `distilled` flags. Lesson counts recorded
  meanwhile (an accept, a decline, a review's use) are added to its own
  before it saves the lessons (#74).
- A review of the latest push whose `--post` failed (a network error, a
  GitHub outage) was never posted: the next run found no new commits and
  stopped. It is now kept in `.radarhound/post-pending.json`, and the next
  `--post` run on that pull request posts it first, oldest first. While
  an older one still fails, a newer latest-push review waits behind it,
  so the comments keep their order (#27).
- An incremental review whose stored commit was already part of the base
  (a reused branch name, or the base moved past it) reviewed from that
  commit, taking in base work. The review now falls back to the
  merge-base range and says why in the Scope line (#66).
- In a clone used only for reviews, the base set in config (no `--base`)
  went stale on every push and each run stopped with "local main is N
  commits behind origin/main". When the local base has no commits of its
  own, the review now uses the upstream branch and says so (#235). An
  explicit `--base`, or a base with commits of its own, is still refused,
  and the refusal now gives the command that moves the base and names
  `--no-fetch` (#231).
- `--head <name>` in a clone with only `origin/<name>` failed with git's
  "unknown revision". It now reviews `<remote>/<name>`, fetched first,
  and says so (#231).
- The "Pre-existing" section listed findings Minor first: a Major or
  Critical defect came after the minor ones. It now ranks them Critical,
  Major, Minor, as the main sections do (#230).
- Time the computer slept is no longer charged to `max_minutes`, and a
  call that failed while it slept no longer counts toward the engine
  fail streak. A review that ran across a long sleep used to skip most of
  its questions and stop the verifier on timeouts that were the sleep's,
  not the engine's (#222). Retrying the timed-out calls on wake, and
  asking only the skipped questions again, are not done yet.
- `review --branch <name>` read as "review that branch", but `--branch`
  only sets the state key: the run reviewed the checkout. For a branch the
  clone had not fetched, that was an empty range and a clean-looking
  report. When `--branch` names a branch other than the checked-out one
  and no `--head` is given, the run now exits 2 before any engine call and
  says how to review the named branch (`--head <remote>/<name>`, fetched
  first) or keep the checkout under that key (`--head HEAD`). A detached
  checkout, as in CI, keeps the key as given (#227).
- The refusal for a base behind the checkout's upstream named the same
  ref on both sides ("origin/main is 1 commits behind origin/main"). It
  now says the base is the clone's copy of the checkout's branch, that the
  branch is behind its own upstream, and gives the command to run there:
  `git pull --ff-only` where the branch is checked out (in that checkout
  or another worktree of it), else a fetch into the branch (#225).

- "Paths cited in changed docs that do not exist" listed a runtime or
  example path a doc describes (a file the app writes under a folder named
  only in the prose) as a missing repository path. A cited path is now
  listed only when its first folder, from the repository root or from the
  doc's own folder, is a repository folder: one at head, one the change
  renamed or removed, or a near miss of one (a typo) (#224).
- "Paths cited in changed docs that do not exist" listed an absolute path
  cited with systemd's optional-file prefix, as in
  `EnvironmentFile=-/etc/app/alert.env`, as the path `-/etc/app/alert.env`.
  Such a path is no longer cited (#242).

- Findings and question verdicts cite learned-lesson ids ("the L29
  class") that the report never explained. A report that cites lesson ids
  now ends with a "Lessons cited" section listing each id with its text
  (#226).

- The verifier's "unread" field read "N.A", "NA" and "N/A (note)" as file
  paths, and an entry of 400 or more characters, dropped as prose, still
  counted as an answer, so the verifier's own words were not read for an
  unread file. Those spellings are now placeholders, and a field holding
  only over-long text reads as missing (#216).

## [0.1.19] - 2026-12-09

### Fixed

- A cite that was a position in the hunter's diff, not a file line, was
  only caught when it fell past the end of the file. A smaller offset
  landed on an unrelated line inside the file. Such a cite is now mapped
  through the diff too when the code the finding quotes is not on the
  cited line but is on the mapped one; the report lists the cites it
  mapped (#211).
- A finding on code the branch wrote into a changed line (a new call or
  argument where the old line had none) was filed as pre-existing, since
  a rewritten line may keep old code. When the code the finding quotes
  is on the cited new line and on no line the change removed, it is now
  filed as introduced (#215).

## [0.1.18] - 2026-12-09

### Fixed

- The report header had no `Findings:` line when a review had no
  findings, or only plain ones, so a reader or script looking for the
  count found nothing. It now always says `Findings: N`, with the
  breakdown when there is one (#209).
- When the verifier could not read source it wanted (a dependency
  cache, a path outside the reviewed tree), its verdict came from memory
  and the report did not say so. Such a finding now carries a line
  saying so, in the report and in posted comments, and the run notes how
  many findings it affects (#207).

## [0.1.17] - 2026-12-09

### Fixed

- A group of pre-existing findings showed only its head in the report's
  Pre-existing section: the other members (five Majors in one field
  report) were in the review JSON but nowhere in the .md. Each member is
  now listed under its head as an "Also:" line with its severity and
  place (#206).
- A review run again with no new commits since the last review of the
  branch printed "skipped: 0 code lines" and "Proposed: 0 fix now" and
  exited 0, which read as a clean pass. It now says "no new commits since
  the last review" and exits 4, a new exit code for "nothing new to
  review". New commits that only merged the base count as nothing new
  too. A pull request run with `--post` keeps its quiet skip, so a CI
  rerun on the same head stays green; `--dry-run` and `--again` keep
  their old path (#203).
- A finding on code the change moved unchanged from another file was
  reported as introduced. When the lines it cites are one run of lines
  the change removed, unchanged (indentation included), and the verifier
  names no cause in a line the change wrote, it is now filed as
  pre-existing, with the reason. A finding that says a name or import is
  missing after the move stays introduced (#175, #176).
- Two findings of the same defect at the same line, worded differently,
  could stay in separate groups and need two verdicts. The grouping step
  now sees each finding's trigger and is told that two findings at the
  same lines whose triggers describe the same input and outcome are one
  defect (#137).

## [0.1.16] - 2026-12-08

### Fixed

- A finding could cite lines far past the end of its file (`:328` in a
  67-line file): the hunter had counted lines in its chunk's diff, not in
  the file. Such a cite is now mapped back through that diff to the file
  line it shows, before findings are merged and verified, so a real
  finding no longer turns UNSURE because of its own line. The report says
  which cites were mapped; a cite that does not map cleanly keeps the
  #105 handling (#114).
- An incremental review after the base branch was merged into the
  branch reviewed the files that merge brought in, as if the branch had
  changed them. Files changed only by merging the base are now left out;
  the review says how many and which (#187).

## [0.1.15] - 2026-12-08

### Fixed

- A malformed entry in `.radarhound/canary.json` (not an object) stopped
  the review with a traceback, and an unreadable file raised. The entry
  is now left out, so that engine counts as not checked, an unreadable
  file reads as empty, and stderr and the engine note say so (#190). A
  canary flag stored as a string ("false") no longer passes, and `rh
  canary` no longer replaces a file it could not read with its own
  results alone.
- `rh follow` fetched with no prompt guard and no time limit, so a remote
  that asked for a password, a passphrase or a credential dialog, or that
  hung, stopped the follower for good. The fetch now cannot prompt, gives
  up after 10 minutes (a first fetch that does says so), and is retried at
  the next tick (#183).
- A pull request's commit ids from the GitHub API reached `git fetch`
  unchecked. They are now checked as commit ids first, as merge request
  ids already were, and the GitHub and GitLab fetches cannot prompt and
  give up after 10 minutes (#195).

## [0.1.14] - 2026-12-08

### Added

- `rh running` lists the reviews running on this machine and exits 1
  when there is one; `rh running --wait` waits until none is left, so an
  upgrade script does not pull radarhound's files out from under a
  review. The README shows the upgrade line (#173).

### Fixed

- `rh feedback` on a group head printed the "recorded" line twice, and a
  distillation the verdict set off printed its line before it. The
  recorded line now comes once, first, with the covered findings
  indented under it and the distillation line last (#185).
- A classifier engine whose canary passed but whose calls then failed
  (an account or quota error, for example) left the docs sorted by their
  signals alone, although another engine passed its canary. The review
  now classifies on the next engine that passes and says so in the
  engine note (#184).
- `--scope latest` on a branch with no earlier review, or one whose last
  reviewed commit was rebased away, exited 2, so a pipeline that always
  passes it failed on the first push. It now reviews the whole range and
  says why on stderr and in the report's `Scope:` line (#179).
- A review clone whose `origin` is another local checkout took in work
  already merged upstream when that checkout's base branch was behind its
  own upstream, and nothing warned. The review now fetches the
  checkout's upstream into the review clone (the checkout is not
  changed) and exits 2 when the range would take in commits already
  merged there, saying which branch to update; when the upstream cannot
  be reached it says the check did not run. This check and the #40
  check no longer refuse a branch cut from the older base, whose range
  holds only its own commits, and their fetches cannot stop for a
  password, passphrase or credential dialog (#180).

## [0.1.13] - 2026-12-07

### Fixed

- An upgrade or reinstall of radarhound while a review ran removed the
  prompt files it read at each pass, so the review stopped part way with
  exit 2, the code for a refusal. A review now reads every prompt when it
  starts, and this case exits 5 (run it again) (#173).
- `rh feedback` on a finding that covers others ended with the hint
  about `--own`, so a reader of the last line could not tell the verdict
  was recorded. The "recorded ..." line now comes first and again last (#162).
- A finding the verifier left UNSURE still said "fix now" and
  "introduced" in its `Call:` line and counted as a fix now, though the
  doubt was often the very premise of "introduced". It now says
  "check first" and "introduced?", and is not counted as a fix now
  (#163).
- A serious doc or test finding was headed "Major" in the report but
  "Major (docs)" in Record your verdicts. Both now carry the same notes.
  A finding with no file location or evidence now says so instead of
  printing an empty line (#164).
- When the doc classifier failed or was skipped, every changed document
  with any signal was reviewed as a decision document, so notes and
  prompts produced test and doc findings. Without the classifier only
  documents with strong signals (score 3 or more) are reviewed, and the
  engine note says how many were left out (#165).
- A changed document whose changes were all made in another changed
  document too (a prompt copied from a brief) was classified and reviewed
  twice. It is now reviewed once, through the other document; only the
  lines the change added and removed are compared, so templated documents
  with lines of their own, and a copy that also drops a line the other
  keeps, are still reviewed each (#165).

## [0.1.12] - 2026-12-07

### Fixed

- `rh review --head <remote>/<branch>` read the local copy of that branch
  without fetching it, so a review run right after a push could check an
  old head, or none, and report a clean, empty review. The head is now
  fetched like the base, and a fetched head with no commits beyond the
  base stops with exit 2 and says so (#161).
- A `--base`, `--head` or `target_branch` whose branch part began with
  `-` reached `git fetch` as an option, and `--upload-pack=...` could run
  a command. Every fetch now passes the branch as a full refspec after
  `--` and refuses a name git does not accept as a branch. The fetched
  branch's remote-tracking ref is now updated even when the clone's fetch
  refspec leaves that branch out (#161).

## [0.1.11] - 2026-12-07

### Fixed

- A changed document read as prose was left out of the review without a
  word, even one listing hundreds of repository paths. The `Reason:` line
  now names the prose documents it did not review, and a new report
  section lists paths cited on a changed document's added lines that do
  not exist at head, for every document, without a model call (#148).
- `rh init`'s profile failure could show the home folder in an
  error's path; it is now written `~`, however the path is spelled. A
  slash refresh whose `slash.json` names no folder no longer installs into
  the current directory; it says to run `rh slash install` (#146).
- A `file:line` written with a bare file name (`other.py:442`) was not
  checked unless it was the finding's own file, so a line past the end
  of another file went unflagged. A bare name is now the one file of
  that name in the tree; a name two files share is still left alone
  (#150).
- `rh init`'s "cannot snapshot" and "cannot write project.md" messages
  write the home folder as `~` too (#154).
- A finding whose only bad citation was in Evidence, already removed,
  still said "Check the citation: ... Removed from Evidence", which made
  a correct finding look doubtful. The note now appears only for a
  citation the reader can still see: in the body, the reason, or the
  finding's own location (#155).
- A finding on code the change added was filed as pre-existing when the
  diff rewrote or moved that code, so its own defect sat in the
  pre-existing section. A finding whose cited code is not in the file
  before the change is now marked as introduced (#116).

## [0.1.10] - 2026-12-06

### Fixed

- A lesson proposed with several file patterns was dropped when one of
  them matched none of the files it was learned from, and the message
  printed the whole list, the matching file included, as "matches none".
  The lesson is now kept on the patterns that match, and the message names
  the pattern left out (#139).
- When `rh init`'s profile call failed it said only "engine failed (rc N)",
  and calls.jsonl recorded no reason. It now says "timed out", "exit N:
  <line>" or "could not run: ..." like the review calls, names the
  `rh canary` command to run, and records the reason (#138).
- `rh slash install` with no flag was refused with "one of the arguments
  --dir --user is required". It now installs into the repository's own
  `.claude/commands`, where setup writes them (#136).
- "Range already reviewed in <id>" did not say when that review ran, so
  a script that had not started it read the reply as no report. It now
  gives the time, the rh version and the finding count of the saved
  review and says no new review was run; the README says scripts get
  exit 0 and the saved report's path on the last line (#134).
- Findings in two unrelated files were grouped because they shared a
  theme ("fails open"), so a verdict on one was recorded for the other.
  Grouping across files now needs shared code or entry points of the
  same feature. A verdict on a group head lists each finding it covered
  with its file and line, and `rh feedback <fp> <verdict> --own` records
  a verdict for one finding alone, also when its group's verdict already
  covered it (#135).

## [0.1.9] - 2026-12-05

### Added

- `rh review !123` means `--mr 123`, and `#42` or `PR#42` means `--pr 42`:
  the forms GitLab and GitHub print. Before, `!123` was refused as an
  unknown argument with no hint (#115).

### Fixed

- A finding carried into an incremental review's Still open said only
  "not re-checked". It now names the review it came from, says when it is
  pre-existing (outside this change), and, when its file changed in the
  range but it was not raised again, says it may be fixed and that a full
  review re-checks it (#119).
- The first review in a new clone stopped with "run `rh canary <engine>`
  for one of them", so people checked the hunt engine only and the next
  review quietly ran ask and triage on a fallback. The message now gives
  one command for every engine the config uses that has not passed yet,
  for example `rh canary claude claude-opus` (#122).
- The `Proposed:` line counts code findings only, so a report with
  grouped, pre-existing or test findings seemed to have fewer than its
  JSON held. A `Findings:` line under it now adds up to every finding:
  code (and how many of them are pre-existing), tests and docs, and
  those grouped with another finding (#123).
- `rh follow --base` with a name that is not in the clone failed every
  tick until the follower timed out, and `--once` exited 0. It now stops
  at once with exit 2 and the branches that exist, and a failed `--once`
  review exits 1. The same holds for the config's `target_branch` when no
  `--base` is given, and a first fetch that fails (a wrong `--source` or
  `--branch`) stops with exit 2 instead of retrying for hours (#118).
- A killed `rh follow` left its lock, and every later follower for that
  branch said "already running" until the file was deleted. The lock now
  records the process and machine, like the review lock, and a lock whose
  follower is gone is replaced (#121).
- A review no longer prints "sibling guard N: no sites found": finding no
  other place that needs the same check is the normal outcome. A failed
  search says in plain words what was not looked for (#120).
- `rh learn` failures now say why the review failures do: a failed
  distill batch and a failed GitLab matcher call give the engine's last
  error line with keys and the home folder masked, `exit N` or `timed out`,
  and an error in `calls.jsonl`; the matcher also points at `rh canary`
  (#117).
- An upgrade or reinstall during a review crashed it half way with an
  `ImportError` and no report. `rh review`, `rh follow`, `rh learn` and
  `rh eval` now load all of radarhound before they start; a late import
  failure, or a missing file of radarhound's own, says to run the command
  again; and the README says to let running reviews finish before
  upgrading (#125).

## [0.1.8] - 2026-12-05

### Added

- `rh --version` prints the version and the folder it runs from, so a
  stale copy earlier on PATH is easy to spot (#86).
- `rh slash install --user` installs the `/rh-*` commands once in
  `~/.claude/commands` for every project (#87).
- `rh config show` and `rh config set target_branch` warn when
  `target_branch` names no branch, tag or commit in the clone, and list
  the branches that exist (#88; first contribution by @PandaHUN777).

### Fixed

- A review that was killed (for example by a low-memory reaper) left its
  lock, and every later review refused until the lock aged out. The lock
  now records the machine, and a lock whose process is no longer running
  on this machine is replaced at once. A refusal still exits 3 (#106).
- A review whose `target_branch` or `--base` is not in the clone failed
  with git's raw "merge-base ... exit 128". It now names the setting, lists
  the branches and says how to fix it (#88).
- User-level slash commands ran in the project they were installed from,
  whatever project they were typed in, and with the package tree that ran
  the install. They now run in the repository they are typed in, their
  descriptions name the choices instead of one project's values, and no
  project's `rh config set` rewrites them (#87).
- Slash commands from an installed release run its Python without
  PYTHONPATH; only a source checkout adds it, and installing from one
  warns. A refresh uses the package that runs now, not a stored path (#87).
- A finding the verifier called pre-existing was relabelled "introduced"
  whenever its cited lines were added, even when the change only rewrote
  code that already had the defect, and the report then contradicted its
  own Why. The verifier now names the pre-change line that had the defect;
  when that line exists at the base, the finding stays pre-existing and its
  Call line says where. When Radarhound does override the verifier, the
  Call line says so: "introduced (the verifier said pre-existing;
  corrected: ...)" (#96).
- A defect this change introduced could be grouped under an older one,
  shown as pre-existing and covered by one verdict. Groups are now split by
  origin, the grouping model sees each finding's origin, and two different
  defects in one function are no longer one group (#94).
- `rh review --pr N --post` said "nothing new in the latest
  commits" when there were new commits and simply no findings, and posted
  nothing, so the PR showed no sign the push was checked. A clean push now
  gets a short "No findings" comment of its own; `post_quiet_reviews =
  false` turns that off, and the message says what happened (#101).
- The learning step after `rh feedback` printed lines such as "distill:
  dropping add whose scope matches no item file". They now say in plain
  words what was not saved and why, e.g. "a proposed lesson was not saved:
  its file pattern [...] matches none of the files it was learned from
  (...)". The verdict itself is always recorded (#100).
- A classifier that exited non-zero said only "failed (exit 1)". The doc
  classifier's note now shows the engine's last error line (keys, tokens
  and the home folder masked) and says to run `rh canary <engine>`; the
  router b classifier says the same, and its calls.jsonl entry now records
  the error (#95).
- A citation past the end of its file was flagged but stayed in Evidence as
  if it were proof. Such an Evidence entry is now removed (the warning says
  so), and a finding whose own location is past the end of its file is
  marked unsure, with the reason (#105).

### Changed

- The workflows use the current major versions of GitHub's actions
  (checkout, setup-python, setup-node, upload- and download-artifact),
  which run on Node 24; GitHub had warned that Node 20 is deprecated.

## [0.1.7] - 2026-12-05

### Fixed

- `Reverses:` links only findings whose asks really conflict. Before, a new
  finding was linked to every fixed or declined finding of an earlier
  review within 20 lines of it, whatever it asked. Now the verifier sees
  those earlier findings and says, for each, whether the new ask undoes
  that fix (`Reverses:`), makes the same ask again (a new `Repeats:` line,
  with the earlier finding's status), or is unrelated (no line) (#43).
- A finding that cites a line past the end of its file says so. Every
  `path:line` in its location, evidence, body and reason is checked
  against the reviewed tree (a path outside it, or a symlink, is not read), and one past the end gets a "Check
  the citation:" line in the report and in the posted comment. Before, a
  cross-file citation could point at line 769 of a 460-line file with no
  warning (#59).
- The "Pre-existing" section counts the Minor test and doc findings that
  were there before the change and stay under "Tests and docs" ("2 more
  under Tests and docs, marked (pre-existing)"), instead of reading
  "(none)" next to them. A group whose head was there before but that
  has a new member stays with the change's findings, and its `Call:` line
  now says why ("pre-existing (1 similar is from this change)"); such a
  group is no longer marked "(pre-existing)" under "Tests and docs" (#61).
- A Critical or Major doc finding (a doc claim the code contradicts, say)
  is listed under its severity heading, or under "Pre-existing", as a
  serious test finding already was. Only Minor doc findings stay under
  "Tests and docs", which no longer calls them "lowest priority". Before,
  a docs-only change could report `## Major (none)` above a list of doc
  findings labelled Major (#42).
- A declined finding that comes back reworded, or at another severity,
  stays declined. When the verifier says a new finding makes the same ask
  as one declined earlier on the branch, it is listed under "Suppressed
  (declined before)" with the earlier finding and the reason it was
  declined, and its own record is declined too. Each suppressed line now
  shows that reason. Before, only an identical fingerprint was suppressed
  (#57).
- A rare finding with nothing at stake whose fix is heavy is proposed as
  `lean`, even when it fails silently. Before, any silent finding was
  `fix now`, so a rare, self-healing problem that needs a redesign was
  counted as "1 fix now" while its own Why argued against it (#44).
- "Another review is running" gives the local time the review started, how
  long ago that was, and what it reviews ("started 16:08, 5 minutes ago;
  review --pr 76"). The lock file records that target, since its `argv`
  is empty when a review runs from Python or a slash command. Before, the
  time was UTC with no age, and the arguments were often blank. `rh
  follow` now stamps its lines in local time too (#51).
- When the doc classifier fails, is skipped or cannot start, an `Engine
  note:` line (in the report and the posted comment) says why and what it
  cost: "the doc classifier (opencode) failed (exit 1; the call is in
  .radarhound/calls.jsonl); 3 docs were reviewed as decisions without
  it". Its failed calls in `calls.jsonl` carry an `error`, as other
  engine calls do. Before, the header said only `Classifier: opencode
  failed` (#45).
- Each config warning is printed once per run. A warning that a shipped
  engine's `cmd_tools`, `cmd_notools` or `env` is overridden is given when
  that engine is built for a step (review, eval, distill, a fallback
  included), not for engines the run never calls. Before, the config was read several times per
  review and each warning repeated, for engines the run never used too
  (#49).

### Changed

- `ROADMAP.md` starts at 0.2.0, the next release: reviews on every pull
  request.

## [0.1.6] - 2026-12-04

### Fixed

- `rh review --mr N` fetches the merge request's commits when they are not
  in the clone yet (after a push, say), from the remote that names
  `gitlab_project`, as `--pr N` already did. Before, it stopped with "fetch
  the MR branch first" (#39).
- A review refuses a base branch that is behind the same branch on another
  remote the clone tracks, and names the fresh one to pass with `--base`.
  Before, a clone whose `origin` was a stale local checkout reviewed a range
  several times too wide, already-merged changes included (#40).
- A finding on code the change added is never filed as pre-existing. When
  the verifier says pre-existing but the finding's file is new in the
  change, or every line it cites was added by it, the finding counts as
  introduced, and its `Call:` line says why (#41). A line the change
  rewrote does not count as added: the part it cites may be the old half
  (#69).
- Old code is not filed as introduced. The verifier now names the changed
  line that causes an introduced or worsened finding (`cause`: exactly
  `path:line`, or `none`; any other answer is ignored), shown on the
  `Call:` line. When the change does not touch the finding's file, and the
  cause is "none" or in another untouched file, the finding counts as
  pre-existing and the `Call:` line says so. A
  worsened finding's reason names what already failed before the change
  (#41).
- A byte that is not UTF-8 in the output of git, `gh`, `glab` or a canary
  (a Latin-1 file in a diff, say) is replaced instead of raising in a
  reader thread. Before, stderr showed a traceback and that call's output
  was lost (#53).
- The wide-range refusal only compares with earlier reviews of the same
  branch. Before, it could name the head of another branch's review (one
  merged into this branch) as the base to pass. A test now pins that the
  refusal exits 2 from the command line (#60).
- An incomplete review says why its engine calls failed. When failures in
  a row stop the engine, the warning names the kind of the last failure
  ("timed out", "exit 2" or "empty answer") and says to run the review
  again. Every failed call in `.radarhound/calls.jsonl` has an `error`
  with the engine's last stderr line (keys, tokens and home paths masked).
  That text stays local: it never reaches the report or a posted comment
  (#54).
- "Record your verdicts" lists findings in the same order as the report
  body, and each line starts with the severity (`Major`, `Minor (tests)`,
  `Major (pre-existing)`). A group's line is followed by one
  `#   covers <fingerprint>` per similar finding, so one of them can
  still get its own verdict. Before, the list could come in another order
  with titles only, and a verdict landed on the wrong finding (#62).
- A verdict is recorded once. `rh feedback` on a finding its group's
  verdict already covered, or the same verdict twice, says so and records
  nothing new. A different verdict on the same finding replaces the first:
  the earlier item is marked superseded and its lesson counts are taken
  back. Before, each one appended a feedback item, so a corrected mistake
  stayed in the lessons (#55).

### Changed

- `ROADMAP.md` lists 0.1.7, the third round: report sections and lines that
  disagree with each other, and the remaining field reports.

## [0.1.5] - 2026-12-03

### Fixed

- A `classifier_engine` without a passing `rh canary` entry no longer ends
  the review at once. The classifier runs on the first hunt engine that
  passed its canary, and an `Engine note:` line says why; when none passed,
  nothing is skipped on the classifier's advice (#24).
- When a step runs on another engine than the config names (for example an
  `ask_engine` that never passed `rh canary`), the note is said again as the
  review ends, next to the result, not only in the report header and many
  lines above (#33).
- `rh setup` checks every engine the project's config names, not only
  `claude` and `claude-opus`, and `rh config set` of an engine key says when
  that engine has not passed `rh canary` yet (#33). Setup is not ready when
  the verify engine or every hunt engine failed; an ask, triage or
  classifier engine that failed only gets a warning, since those fall back.
- One problem found several times is one group, and it now takes one
  verdict: the "Record your verdicts" list shows the group once ("covers N
  similar"), and `rh feedback` on it records the verdict for the members
  that report grouped with it, except those with a verdict of their own.
  The lessons and the statistics count it once (#34).
- The report header's `ask=` names only engines whose answers could be
  read. `calls.jsonl` records `"parsed": false` for an ask answer that
  exited 0 with text but held no questions; before, that engine was listed
  as one that answered (#28).
- The comment posted by `--post` carries the report's `Engine note:` lines.
- `rh canary` (and `rh setup`) no longer stop with a traceback when one
  engine cannot start, for example one that is not installed. That engine
  fails its check, and the results of the others are saved.

### Changed

- `ROADMAP.md` lists 0.1.5, the fixes for problems found while reviewing
  real projects. Issues carry a priority label.

## [0.1.4] - 2026-12-03

### Changed

- The project moved to https://github.com/mohammedsaif1990/radarhound.
  Links to the old address redirect. The policy pages moved to
  https://mohammedsaif1990.github.io/radarhound/; the old address no longer
  works.

### Added

- Each review records the Radarhound version that wrote it: a `Version:` line
  under the report title, and `rh_version` in the JSON.
- Every release gets a page under GitHub Releases, with this changelog's
  section for that version as its notes. The release workflow creates it
  after PyPI and npm, and stops before publishing anything if the changelog
  has no section for the version. Releases 0.1.0 to 0.1.3 got their pages
  afterwards.

### Fixed

- `start_gap_seconds` is now always respected. On Windows a sleep can end a
  clock tick early, so two engine calls could start about 15 ms closer than
  the configured gap.
- Reviews that run at the same time could still fail with `failed to read
  .git/worktrees/<name>/commondir`. 0.1.3 removed one cause (a shared
  worktree name) but not the other: git reads every worktree's files while it
  adds one, and can find a file that another worktree command is still
  writing. Worktree commands now run one at a time per repository, and that
  error is tried again.

## [0.1.3] - 2026-12-02

### Added

- A review notices when the computer slept while it ran. The report gets a
  `Slept:` line, and an incomplete review says "The computer slept for about
  N minutes during this review; run the review again." Before, the report
  blamed engine failures or the time budget.

### Fixed

- Reviews that run at the same time no longer share one git worktree name.
  Before, one of them could fail with `failed to read
  .git/worktrees/wt/commondir`.
- The report header names the engines that really answered, taken from the
  call log: `hunt=` for the hunt step and, in questions mode, `ask=` for the
  ask step (`ask=none` when no ask call succeeded). When `ask_engine` or
  `triage_engine` could not be used, or calls
  moved to the next engine after failures, an `Engine note:` line says why
  and names the `rh canary` call that fixes it. Before, only the terminal
  said so.
- A Critical or Major test finding that was there before the change is now
  listed under `## Pre-existing`, not under `## Major`. The severity headings
  count only what the change introduced.
- The comment posted by `--post` lists one block per group of findings, most
  severe first, and counts pre-existing findings in one line instead of
  listing them.
- An incomplete review whose ask step failed no longer says "2 of 0
  questions not answered". It says the ask step failed and on how many
  chunks. An ask step that never ran (budget) now gets a warning line too.
- `rh review --pr N --post` on a pull request with nothing to review (docs
  only, for example) now posts a short comment that says so. Before, it
  posted nothing and did not say why.
- `rh review --pr N --post --scope latest` no longer edits the comment of the
  whole pull request, whose findings may still apply. A review of the latest
  push adds a comment of its own when it found something, and posts nothing
  otherwise. Before, "No findings" for the newest commits could replace
  findings from earlier ones.
- An incomplete review's posted comment says what was not checked and why.
- The posted comment shows short commit ids, and a comment without findings
  no longer renders its summary line as a heading.

### Changed

- `ROADMAP.md` now gives the four planned releases and links to their
  milestones; the items themselves are GitHub issues.

## [0.1.2] - 2026-12-03

### Added

- `rh review --pr N` reviews GitHub pull request N. It reads the pull request
  with `gh`, fetches its commits when they are not in the local clone (pull
  requests from forks too), and reviews the same range GitHub shows under
  "Files changed".
- `rh review --pr N --post` posts the review as one comment on the pull
  request. A later `--post` edits that comment instead of adding another, and
  covers the whole pull request unless `--scope latest` is given. If posting
  fails, the review is still saved.
- Config key `github_repo` (`owner/name`). When it is empty, the repository is
  read from the `origin` remote.
- This changelog.

### Fixed

- After stopping an engine call at its timeout, Radarhound waits at most 15
  seconds for the call's remaining output. Before, the wait had no limit, so a
  leftover child process could hold the review open.

## [0.1.1] - 2026-12-02

### Added

- `rh setup`: one command from install to the first review. It shows a welcome
  banner and asks which coding agent you use (Claude Code, Codex or OpenCode).
  It then creates `.radarhound/`, finds the target branch, keeps local files
  out of git, checks the review engine, writes the project profile, and
  installs the slash commands and a skill for that agent.
- `rh` with no command shows the banner and points to `rh setup`.
- An npm launcher: `npx radarhound` runs the Python package through `uvx`,
  `pipx` or `python`.

### Changed

- `/rh-review` runs in the background and lists each finding when it ends.

### Fixed

- `rh setup` says "Not ready yet" when Claude Code is not installed, instead
  of reporting success.

## [0.1.0] - 2026-12-02

- First public release, on PyPI.

[0.1.25]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.24...v0.1.25
[0.1.24]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.23...v0.1.24
[0.1.23]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.22...v0.1.23
[0.1.22]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.21...v0.1.22
[0.1.21]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.20...v0.1.21
[0.1.20]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.19...v0.1.20
[0.1.19]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.18...v0.1.19
[0.1.18]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.17...v0.1.18
[0.1.17]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.16...v0.1.17
[0.1.16]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.15...v0.1.16
[0.1.15]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.14...v0.1.15
[0.1.14]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/mohammedsaif1990/radarhound/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/mohammedsaif1990/radarhound/releases/tag/v0.1.0

