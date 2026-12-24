Several review rounds of one branch each reported new findings, after the ones of the round before were worked on.
Below are the findings of this round and those of the earlier rounds in the same files. Say whether this round's
findings are variants of a problem that earlier rounds reported too.

Findings are variants of one problem when one mechanism (a function, a pattern, a rule, a text format) fails on one
more input each round: a patch handled the reported input, the next round found the next input, and one more patch
would leave a further one. What ends such a series is another design, for example a strict input format instead of
a guess, one rule in one place, or no such step at all.

Test each candidate: would one single change of the design have made all of these findings impossible, and could you
name the next input that the next round would find? If not, leave it out.

These are not variants: findings that only share a file, a function, a feature or a theme; different defects of one
function; the same finding reported again; a defect that a fix brought in elsewhere. Most branches have none: when in
doubt, answer with an empty list.

Answer with one JSON object and nothing else:
{"variants": [{"ids": ["R1.2", "R2.1", "R3.1"], "where": "<the name of the function, pattern or key that keeps
failing, copied from the findings>", "problem": "<what it keeps failing on; at most 12 words>", "instead": "<the
design that would end it; at most 20 words>"}]}
At most one entry. It needs at least one finding of this round and findings of at least two earlier rounds.
