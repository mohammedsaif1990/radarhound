# Contributing

Thanks for looking. The project is early, so the most useful contributions
are the open [issues](https://github.com/mohammedsaif1990/radarhound/issues);
[ROADMAP.md](ROADMAP.md) groups them into releases. Real reviews on Linux and
macOS, more verified engines, and new cases for the
[evaluation set](evals/README.md) help the most.

## Set up

```text
git clone https://github.com/mohammedsaif1990/radarhound
cd radarhound
python -m venv .venv
.venv/bin/pip install -e .        # Windows: .venv\Scripts\pip install -e .
python -m unittest discover -s tests
```

You need Python 3.12 or newer and git. The tests use a fake engine, so they
need no model and no account.

`python scripts/run_tests.py` runs the same tests in several processes, which
takes less time where several processors are free.

## Ground rules

- **Standard library only.** The package has no dependencies. Keep it so.
- **A test with every change.** Tests build temporary git repositories and
  use `radarhound/engines/fake.py`. A test must never call a real model.
- **Engines stay read-only.** Nothing may let an engine write to the user's
  working tree or run a shell command. If you touch an engine template, run
  `rh canary <engine>` and say what it printed.
- **Measure prompt changes.** A change to a file in `radarhound/resources/`
  changes what the reviewer finds. Say how you checked it (`rh eval` on the
  [evaluation set](evals/README.md), or the reviews before and after on a
  named public commit).
- **No private code.** Do not paste code, names or review text from a private
  repository into an issue, a test fixture or a prompt.

## Where things are

| Path | What |
|---|---|
| `radarhound/cli.py` | Argument parser and command dispatch |
| `radarhound/review.py` | The review pipeline |
| `radarhound/scope.py`, `router.py`, `chunking.py` | What to review and how deep |
| `radarhound/passes/` | Hunt, questions, verify, group |
| `radarhound/engines/` | Engine command templates and the fake engine |
| `radarhound/resources/` | Prompt text |
| `radarhound/lessons.py`, `feedback.py`, `distill.py` | Project memory |
| `radarhound/structure.py` | Source-text test prediction (no model) |
| `radarhound/gitlab.py` | GitLab client (`glab`) |
| `radarhound/github.py` | GitHub pull requests (`gh`) |
| `evals/` | Seeded changes with known defects, for `rh eval` |

Tags such as `B24` in docstrings are the order the features were built in.
They carry no other meaning.

## Pull requests

- One change per pull request, with the reason in the description.
- Run the full test suite first.
- Add a line to `CHANGELOG.md` under `Unreleased` for anything a user would
  notice.
- New config keys need a default, a comment in the generated `config.toml`,
  and a test.

## Reporting a bad review

A false finding or a missed defect is a useful report. Include the `rh`
version, the engine and model, the report mode, and a public commit that
reproduces it if you have one.
