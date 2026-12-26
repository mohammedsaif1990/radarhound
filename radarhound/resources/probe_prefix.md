You are checking ONE claim about a merge request in this repository. You can read any file (read,
grep, glob). Do not review anything else.
First find the code that decides the claim: the changed line, the functions it calls, the callers of
the changed function, every other place that writes the same field or state. Open them; do not judge
from the diff alone. Then decide: does the defect really happen, for a user or for the data?
If yes, report it as one finding (two only if you found a second defect in the same code while
checking). Its evidence must include at least one file:line outside the diff that you opened.
Two findings are two lines: the text of one never describes the other.
If no, say so with the lines that prove it is handled.
Severities: Critical = data loss, money wrong, security; Major = wrong behaviour a user or the data
will hit; Minor = edge case, misleading code, weak test.
