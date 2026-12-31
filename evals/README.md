# Evaluation set

Small changes with a known answer, to measure what a change to the prompts,
the passes or the engine does to a review. All code in them was invented for
this set.

## Run it

~~~text
python evals/build.py ../radarhound-evals
cd ../radarhound-evals/repo
rh init --no-engine
rh canary
rh eval ../key.json --context ../context.json --no-memory --repeat 1
~~~

`build.py` makes a git repository with one branch for each case, the answer
key, and the title and description that a merge request would have. The key
lies outside the repository, so the reviewer cannot read it. The commits are
the same for everyone.

A run makes real engine calls. One run of all 18 cases took
145 calls, 13 minutes and 5.65 dollars with 0.1.25 and `--parallel-mrs 3`.
`--mr list-root,fail-open` runs only some cases. Reviews differ from run to
run, so compare two versions with `--repeat 3` or more.

## Read the result

- **recall** is the share of the seeded defects that were found. A finding
  about the same place with another cause counts half.
- **extras** are findings that are not in the key. They can be real remarks:
  look at `extras.md` in the run's folder under `.radarhound/eval/`. The two
  `clean-` cases are correct, so a Major there is a false alarm.

## Cases

| Case | What it holds | Language |
|---|---|---|
| [clean-guards](cases/clean-guards.md) | none; the change looks like known defects but handles them | TypeScript |
| [clean-move](cases/clean-move.md) | none; the change is correct | Python |
| [deleted-rows](cases/deleted-rows.md) | a status check that forgets the deleted flag | Python |
| [early-number](cases/early-number.md) | a number is taken before a check that can still refuse | Python |
| [empty-test](cases/empty-test.md) | a test that passes whatever the code does | Python |
| [fail-open](cases/fail-open.md) | a failure goes on like a success | JavaScript |
| [header-source](cases/header-source.md) | a header is read from another moment than the rows under it | Python |
| [list-root](cases/list-root.md) | a payload whose root can be a list is read as an object | Python |
| [logged-write](cases/logged-write.md) | success is reported after a part failed and was only logged | Python |
| [lost-message](cases/lost-message.md) | a message is sent just before the screen closes | Kotlin |
| [missing-symbol](cases/missing-symbol.md) | a new test uses a name that does not exist | Python |
| [null-identity](cases/null-identity.md) | two missing identities compare as equal | Kotlin |
| [one-branch](cases/one-branch.md) | a value is resolved on only one branch | Java |
| [partial-list](cases/partial-list.md) | a completeness flag that was already computed is ignored | TypeScript |
| [rounded-rate](cases/rounded-rate.md) | a rate is rounded before it is multiplied | Python |
| [skipped-lock](cases/skipped-lock.md) | a new entry point skips the lock that its siblings take | Java |
| [stale-selection](cases/stale-selection.md) | replaced data does not reset the selection that points into it | TypeScript |
| [two-reads](cases/two-reads.md) | two values that belong together are read at two moments | TypeScript |

## Results

| Date | Version | Engines | Recall | In the two correct cases |
|---|---|---|---|---|
| 2026-12-24 | 0.1.20 | `claude` (claude-sonnet-5-5), asks with claude-opus-5-5 | 16 of 16, one repeat | no Major, one Minor about a missing test |
| 2026-12-31 | 0.1.25 | the same | 16 of 16 in each of 3 repeats | `clean-guards`: one or two Major in each repeat, and they were right: the case held a real defect. It is corrected since: no Major in five more reviews, one Minor about a missing test. `clean-move`: no Major |

There were 17 findings outside the key with 0.1.20, and 59, 67 and 70 in the
three repeats with 0.1.25, which drops a question about a line nearby only when
it claims the same. Some name the seeded defect again, others are remarks of
their own. One run finds everything here, so the
set shows what a change breaks. It cannot show yet what a change improves:
for that it needs cases that a review misses.

## Add a case

One file in `cases/`: a title, a `Shape:` line, the description of the change,
the key, and the files before and after it. A file that the change does not
touch stands only under `Before`. `quote` is the line of code that the defect
is on; `build.py` finds its number. Then add a row to the table above and run
`python -m unittest tests.test_evals`.

- One defect in a case, on a line that the change writes, and provable from
  the files in the case.
- Nothing in the title, the description or a comment hints at it.
- Invent the code. Never copy it from a private repository.
