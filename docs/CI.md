# Review every pull request

The GitHub Action in this repository runs Radarhound on your own runner, with
your own model account, each time a pull request is opened or pushed to. It
posts the review as a comment on the pull request. On GitLab a CI job does the
same for [merge requests](#gitlab).

## Set it up

1. Add the key of your model account to the repository: Settings, Secrets and
   variables, Actions, New repository secret, with the name
   `ANTHROPIC_API_KEY`.
2. Add this file as `.github/workflows/radarhound.yml`:

```yaml
name: radarhound

on: pull_request

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: radarhound-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    if: >-
      github.event.pull_request.head.repo.full_name == github.repository
      && github.actor != 'dependabot[bot]'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: mohammedsaif1990/radarhound@v0.2.0
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

The first run reviews the whole pull request. Every later push gets a review of
the new commits only.

## Options

| Input | Default | Meaning |
|---|---|---|
| `args` | `--scope latest` | Options for `rh review`, separated by spaces. An empty value reviews the whole pull request again after each push and edits the one comment |
| `engine-package` | `@anthropic-ai/claude-code` | The npm package of the engine's command line. Leave it empty when the runner has the engine already |
| `github-token` | the token of the job | Reads the pull request and writes the comment |

Commit a `.radarhound/config.toml` to change the engines, the time budget or
the report; `rh init` writes one. Without it, the job uses the defaults. The
`cmd_tools`, `cmd_notools`, `env`, `tools` and `stdin` of an engine are not used from a committed
file.

## What to know

- **Pull requests from a fork are not reviewed.** GitHub gives their jobs no
  secrets, so no engine could sign in. The same holds for Dependabot, unless you
  add the key to its own secrets and take it out of the `if` above.
- **Do not use the event `pull_request_target`.** It gives the secrets of your
  repository to a job about a change that anybody can write. `rh ci` refuses it.
- **Who can push a branch can read the key.** That is true of every secret in a
  workflow for pull requests. Use a key with a spending limit.
- **Each review costs model calls.** `max_minutes` and `max_calls_per_review`
  in the config limit them. A few more go to a check before each review, that
  the newly installed engine cannot write files or run commands.
- **State.** Between two pushes the job keeps the reviews of the pull request in
  the cache of the repository, so the next run knows what was reviewed. See
  [Privacy](PRIVACY.md).
- **Runner.** Linux and macOS. The runner needs `git`, `gh` and `npm`, which the
  runners of GitHub have.
- **A red job** means that the review did not finish or could not be posted,
  not that it found something. Its log says why.

## GitLab

The same command reviews every merge request of a GitLab project.

1. Create an access token with the scope `api` for the comments: a project
   access token with the role Reporter, or a personal one of an account made for
   this. The job token of GitLab cannot write comments.
2. Add two CI/CD variables to the project, **masked and not protected** (a
   protected one does not reach the merge request of an unprotected branch):
   the token as `GITLAB_TOKEN`, and the key of your model account as
   `ANTHROPIC_API_KEY`.
3. Add this job to `.gitlab-ci.yml`:

```yaml
radarhound:
  image: node:24-trixie
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  interruptible: true
  variables:
    GIT_DEPTH: "0"
    GITLAB_HOST: $CI_SERVER_FQDN
  cache:
    key: radarhound-$CI_MERGE_REQUEST_IID
    when: always
    paths:
      - .radarhound/state.json
      - .radarhound/post-pending.json
      - .radarhound/findings.jsonl
      - .radarhound/reviews
  before_script:
    - apt-get update -qq
    - apt-get install -qq --yes git glab python3-venv
    - npm install --global @anthropic-ai/claude-code
    - python3 -m venv /opt/radarhound
    - /opt/radarhound/bin/pip install --quiet radarhound
  script:
    - /opt/radarhound/bin/rh ci --scope latest
```

What the list above says about keys, costs and a red job holds here too. Three
things differ:

- **Merge requests from another project are not reviewed.** A member can start a
  pipeline for one in your project, and it would run with your variables on a
  change that anybody can write. `rh ci` leaves it out.
- **Who can push a branch can also read the token.** Give it no more than the
  role Reporter in this one project.
- **State.** It is in the cache of the job. When your runners share no cache, a
  later push that lands on another runner gets a review of the whole merge
  request again.

## The command behind it

The action and the GitLab job install Radarhound and run `rh ci`, which reads
the pull or merge request from the job, creates `.radarhound/` and checks the
engines if needed, and runs `rh review --pr N --post` (on GitLab `--mr N`) with
the options you give it. You can run it in a job of your own the same way:
`rh ci --scope latest`.
