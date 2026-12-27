# Results: Radarhound vs a paid reviewer

Every number here comes from the author's own records up to 2026-11-30. The
code is private, so projects are called A to D and merge requests MR 1 to
MR 11. Nobody outside has checked these numbers; `rh eval` and `rh stats`
exist so that you can produce your own, and the
[evaluation set](../evals/README.md) gives everyone the same changes to
score.

RH is Radarhound. "The paid reviewer" is a commercial AI code review
service that ran on the same merge requests. It is not named here.

## 1. Scored rounds

Both reviewers ran on the same commit range. The score is counted against the
**union**: every real defect that either reviewer raised and a human then
confirmed in the code. Project A is a Kotlin Android app.

| Review round | Union | RH found | Paid found | RH time (min) | Paid time (min) |
|---|---|---|---|---|---|
| MR 1 | 4 | 3 | 1 | not recorded | not recorded |
| MR 2, round 1 | 13 | 10 | 9 | 19.3 (wrong scope) | 22.8 (2 batches) |
| MR 3, round 1 | 14 | 9 | 8 | 10.2 | 19.9 (2 batches) |
| MR 3, fix 1 | 9 | 8 | 4 | 11.9 | ~7 (incremental) |
| MR 3, fix 2 | 4 | 3 | 1 | 5.6 | ~3 (incremental) |
| MR 4, round 1 | 11 | 8 | 5 | 10.5 | ~7 (full) |
| MR 4, fix 1 | 8 | 6 | 3 | 7.6 | ~7 (incremental) |
| MR 4, fix 2 | 6 | 6 | 2 (+1 false Major) | 7.6 | ~8 (incremental) |
| **Total** | **69** | **53 (77%)** | **33 (48%)** | | |

RH found the larger share in all 8 rounds.

Serious misses in those rounds (a confirmed Critical or Major that only the
other reviewer found):

| | Missed by the paid reviewer | Missed by RH |
|---|---|---|
| Critical | 1 | 0 |
| Major | 12 | 4 |

The four Majors RH missed: two in one entry point (it takes no lock while its
siblings do, and its status check ignores the deleted flag), one
re-projection of a derived record, and one read in a split operation.

## 2. Later rounds

These were recorded as they happened. Only MR 7 was scored against a full
union.

| Round | RH | Paid reviewer |
|---|---|---|
| MR 2, fix 3 (not verified line by line) | 9 Major + 7 Minor in 9.7 min | 4 Minor in ~16 min; 2 shared with RH |
| MR 5 | Noisy: on one run 3 of 5 findings were about document wording | Round 1: 2 Minors, both real. Round 2: a failure branch that skips a check, which RH missed |
| MR 6 | Found its set before the paid reviewer ran | 1 real Minor that RH missed; 1 Minor declined as rare |
| MR 7 | **11 of 12** in-scope defects | **0 of 12**; 1 Major outside the change (declined), 1 noise Minor |
| MR 8 | Missed it | Caught an exception path on 4 callers and a weak test |
| MR 9 | Missed it | Caught a wrong fallback |
| MR 10 | Missed it | Caught a Major: a money split that no longer adds up (round, then multiply) |
| MR 11 | 0 findings | 0 actionable findings |

On MR 7 the twelfth defect was missed by both. On MR 8 to MR 10 only what the
paid reviewer caught was recorded; what RH found on those was not scored.

## 3. Run-to-run variance

The paid reviewer's CLI was run 4 times on one diff that held 6 known defects. It
found 5, 2, 1.5 and 2 of them. So a single run of either reviewer missing one
finding of the other says little; the totals above say more.

## 4. Volume and precision

By 2026-11-30 RH had run 182 reviews on four private repositories:

| Project | Reviews | Findings raised | Mean minutes per review |
|---|---|---|---|
| A (Kotlin, Android) | 96 | 930 | 8.8 |
| B | 51 | 586 | 6.8 |
| C (PHP backend) | 28 | 142 | 4.0 |
| D | 7 | 65 | 4.6 |

Most of the 1,723 findings never got a verdict, so there is no lifetime
precision number. Two smaller ones exist:

- One day of human triage on project A: 48 findings checked, **35 real (73%)**,
  13 declined.
- Across all four: 41 accepted and 38 declined by hand, and 317 marked fixed
  (by hand, or automatically when a later review no longer raises them).

## 5. Against the paid reviewer's own history

`rh eval` was scored against an answer key built from the paid reviewer's past
findings on project A. The newest mean recall is **0.425**: RH raises 43% of
what the paid reviewer raised on those merge requests. The project's own target is
0.80, and it is not met.

Two things to know about this number. The key holds only the paid reviewer's
findings, so a defect that only RH finds scores nothing. And by the variance
in section 3, the paid reviewer re-run on one diff found between a quarter and five
sixths of the known defects.

## What this adds up to

- Where both were scored on the same range, RH found more (77% vs 48%) and
  had fewer serious misses (4 vs 13).
- The paid reviewer still catches real defects RH misses. That happened on MR 5, 6, 8, 9
  and 10, and one of them was a Major on a money path.
- Speed is close. RH was faster on full reviews (10.2 vs 19.9 minutes on
  MR 3) and slower on some incremental ones (11.9 vs ~7 on MR 3, fix 1).
- It is one author's projects, with project memory in place (123 lessons on
  project A). A fresh install starts without it.
