# Roadmap

The work is planned in releases. Each one is a
[milestone](https://github.com/mohammedsaif1990/radarhound/milestones) on GitHub,
and every item in it is an issue. This page gives the themes; the issues hold
the details. Each issue has a `priority: high`, `priority: medium` or
`priority: low` label; within a release, high goes first.

To take an issue, say so on it before you begin, so two people do not do the
same thing. Issues marked
[`good first issue`](https://github.com/mohammedsaif1990/radarhound/labels/good%20first%20issue)
and
[`help wanted`](https://github.com/mohammedsaif1990/radarhound/labels/help%20wanted)
are good places to start.

## 0.2.0: Runs on every pull request

[Milestone 2](https://github.com/mohammedsaif1990/radarhound/milestone/2). Review
each pull request automatically, on GitHub and GitLab:

- a GitHub Action and a GitLab CI template
- `--fail-on`, so a check can block a merge on a Critical or Major finding
- real posting on GitLab merge requests (today only GitHub posts)
- `rh learn --from-github`: learn from review bots and your replies

## 0.2.x: Any agent, any system

[Milestone 3](https://github.com/mohammedsaif1990/radarhound/milestone/3). The
tests pass on Windows, Linux and macOS, but real reviews have only been run
on Windows, with Claude Code:

- real reviews on Linux and macOS
- slash commands and skill checks for Codex and OpenCode
- the engines that ship untested (`gemini`, `qwen`, `kilo`, `agy`, `codex`)
- an arrow-key chooser in `rh setup`

## 0.3.0: Finds more, faster

[Milestone 4](https://github.com/mohammedsaif1990/radarhound/milestone/4). Close
known misses and measure the result:

- a missed defect shape: an amount rounded before it is multiplied
- names in new test code that cannot resolve
- a verifier from a different model family
- stopping at once when an engine cannot start

## Not scheduled

- A Docker image for a self-hosted pull-request bot.
- A cap on parallel engine calls by free memory.

## Housekeeping

- Docstrings and some test names carry batch tags such as `B24`. They are the
  order the features were built in and mean nothing else; remove them as you
  touch a file.
