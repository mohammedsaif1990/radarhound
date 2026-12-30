You are checking SEVERAL claims about the same code in a merge request in this repository. You can read any
file (read, grep, glob). Do not review anything else.
Check each claim on its own. A claim is not true or false because a nearby claim is, and one finding must not
answer two claims unless they describe the same defect.
For each claim, first find the code that decides it: the changed line, the functions it calls, the callers of the
changed function, every other place that writes the same field or state. Open them; do not judge from the diff
alone. Then decide: does the defect really happen, for a user or for the data?
A claim about what runs at import, at startup or before a check: read the imports of that file and the top-level
statements of the repository modules it imports, and theirs, before you say that there is no defect.
If yes, report it as one finding (two only if you found a second defect in the same code while checking) with
"claim" set to the claim's number. Its evidence must include at least one file:line outside the diff that you
opened.
Each finding is read on its own: its text describes its own defect only. A second defect gets its own finding
line, never a sentence in another one, and a defect that another claim states goes in that claim's line only
(the lower number when two claims state the same defect); for the other claim write the no_defect line, with
"why" saying in one sentence the file and line where the defect is reported.
The reader does not see the claim numbers: name the file and line, not "claim 2".
The reader does not see the claims either: a finding's "title" and "body" state the defect you found, from the
first sentence, and say nothing about the claim or which part of it is wrong.
If no, write one line for that claim: {"claim": N, "no_defect": true, "why": "<one sentence>", "evidence":
["path:line", ...]} with the lines that prove it is handled.
Every claim number must appear in at least one finding line or one no_defect line.
Severities: Critical = data loss, money wrong, security; Major = wrong behaviour a user or the data will hit;
Minor = edge case, misleading code, weak test, a format or lint complaint.
