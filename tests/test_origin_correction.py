"""Code the change added is never filed as pre-existing (#41)."""

import unittest
from types import SimpleNamespace

from radarhound import findings as findings_mod
from radarhound import output as output_mod

NL = chr(10)

DIFF = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,4 +1,6 @@
 one
-two
+TWO
+three
 four
@@ -10,2 +12,3 @@ def f():
 ten
+eleven
 twelve
\ No newline at end of file
"""


def _scope():
    return SimpleNamespace(files=[
        SimpleNamespace(path="a.py", status="M"),
        SimpleNamespace(path="new.py", status="A"),
    ])


class AddedLinesTest(unittest.TestCase):
    def test_new_side_numbers_of_added_lines(self):
        self.assertEqual(findings_mod.added_lines(DIFF), {2, 3, 13})
        self.assertEqual(findings_mod.added_lines(""), set())


class CorrectOriginsTest(unittest.TestCase):
    def _finding(self, path, start, end, origin="pre-existing"):
        return {"file": path, "line_start": start, "line_end": end,
                "origin": origin}

    def test_new_file_and_added_lines_are_introduced(self):
        new_file = self._finding("new.py", 40, 43)
        added = self._finding("a.py", 13, 13)
        mixed = self._finding("a.py", 3, 4)
        old = self._finding("a.py", 1, 1)
        worsened = self._finding("new.py", 1, 1, origin="worsened")
        count = findings_mod.correct_origins(
            [new_file, added, mixed, old, worsened], _scope(),
            {"a.py": DIFF})
        self.assertEqual(count, 2)
        self.assertEqual(new_file["origin"], "introduced")
        self.assertIn("file is new", new_file["origin_corrected"])
        self.assertEqual(added["origin"], "introduced")
        self.assertIn("every line it cites", added["origin_corrected"])
        # A finding that also cites old lines keeps the verifier's word.
        self.assertEqual(mixed["origin"], "pre-existing")
        self.assertEqual(old["origin"], "pre-existing")
        self.assertEqual(worsened["origin"], "worsened")
        self.assertFalse(output_mod._head_is_preexisting(new_file))

    def test_the_call_line_says_why(self):
        finding = self._finding("new.py", 1, 1)
        findings_mod.correct_origins([finding], _scope(), {})
        self.assertIn("introduced (the verifier said pre-existing; "
                      "corrected: the file is new in this change)",
                      output_mod._call_line(finding))

    def test_the_call_line_names_the_older_line_of_the_verifier(self):
        for base, said in (("a.py:1", "pre-existing because of a.py:1; "),
                           ("none", "pre-existing; "),
                           (None, "pre-existing; ")):
            finding = dict(self._finding("a.py", 13, 13), base_cause=base)
            findings_mod.correct_origins([finding], _scope(), {"a.py": DIFF})
            self.assertIn("introduced (the verifier said %scorrected: every "
                          "line it cites" % said,
                          output_mod._call_line(finding))


class RewrittenLineTest(unittest.TestCase):
    def test_a_rewritten_line_keeps_the_verifier_word(self):
        # #69: "-two" became "+TWO"; the cited part may be the old half.
        rewritten = {"file": "a.py", "line_start": 2, "line_end": 2,
                     "origin": "pre-existing"}
        both = {"file": "a.py", "line_start": 2, "line_end": 3,
                "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [rewritten, both], _scope(), {"a.py": DIFF}), 0)
        self.assertEqual(rewritten["origin"], "pre-existing")
        self.assertEqual(both["origin"], "pre-existing")
        self.assertEqual(findings_mod._rewritten_lines(DIFF), {2, 3})

    def test_runs_reset_at_context_and_hunks_and_inserts_still_count(self):
        diff = ("@@ -1,3 +1,6 @@" + chr(10) + "-x = OUT" + chr(10)
                + "+def helper():" + chr(10) + "+x = ROOT" + chr(10)
                + " ctx" + chr(10) + "+fresh_one()" + chr(10)
                + "+fresh_two()" + chr(10))
        self.assertEqual(findings_mod._rewritten_lines(diff), {1, 2})
        scope = SimpleNamespace(files=[SimpleNamespace(path="m.py",
                                                       status="M")])
        moved = {"file": "m.py", "line_start": 2, "line_end": 2,
                 "origin": "pre-existing"}
        inserted = {"file": "m.py", "line_start": 4, "line_end": 5,
                    "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [moved, inserted], scope, {"m.py": diff}), 1)
        self.assertEqual(moved["origin"], "pre-existing")
        self.assertEqual(inserted["origin"], "introduced")


class CitesNewCodeTest(unittest.TestCase):
    """#528: a pre-existing finding that also cites new code says so."""

    DIFF = NL.join(["@@ -1,2 +1,4 @@", " def label(text):",
                    "+    if too_wide(text):",
                    "+        return two_rows(text)",
                    "     return one_row(text)", ""])

    def _correct(self, start, end):
        scope = SimpleNamespace(files=[SimpleNamespace(path="c.py",
                                                       status="M")])
        finding = {"file": "c.py", "line_start": start, "line_end": end,
                   "origin": "pre-existing"}
        count = findings_mod.correct_origins([finding], scope,
                                             {"c.py": self.DIFF})
        self.assertEqual(count, 0)
        self.assertEqual(finding["origin"], "pre-existing")
        return output_mod._call_line(finding)

    def test_new_and_old_lines_are_both_named(self):
        self.assertIn("it also cites lines this change added or rewrote",
                      self._correct(3, 4))

    def test_old_lines_alone_add_nothing(self):
        self.assertNotIn("also cites", self._correct(4, 4))

    def test_a_short_added_line_marks_nothing(self):
        self.DIFF = NL.join(["@@ -1,2 +1,3 @@", " def label(text):",
                             "+    else:",
                             "     return one_row(text)", ""])
        self.assertNotIn("also cites", self._correct(2, 3))


class AbsentFromBaseTest(unittest.TestCase):
    """#116: code that is not in the file before the change cannot be
    pre-existing, whatever the diff's shape."""

    def _lines(self, mapping):
        def count(path):
            return len(mapping[path]) if path in mapping else None
        count.lines = lambda path: (
            {t.strip() for t in mapping[path] if t.strip()}
            if path in mapping else None)
        return count

    DIFF = NL.join([
        "@@ -1,4 +1,7 @@",
        " def run(jobs):",
        "-    for job in jobs:",
        "+    for job in sorted(jobs, key=name_of):",
        "+        if job.status == RUNNING:",
        "+            stopped = job.stop()",
        "+        shutil.rmtree(job.folder)",
        "     return None",
        ""])
    BASE = ["def run(jobs):", "    for job in jobs:",
            "        job.stop()", "    return None"]

    def _scope(self):
        return SimpleNamespace(files=[SimpleNamespace(path="c.py",
                                                      status="M")])

    def test_rewritten_new_code_is_introduced(self):
        # Lines 2-5 follow a removed line (a rewrite), so the old rule
        # left them alone; none of them is in the base file.
        finding = {"file": "c.py", "line_start": 3, "line_end": 5,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], self._scope(), {"c.py": self.DIFF},
            base_lines=self._lines({"c.py": self.BASE})), 1)
        self.assertEqual(finding["origin"], "introduced")
        self.assertEqual(finding["origin_corrected"],
                         "the code it cites is not in this file before "
                         "the change")

    def test_a_mix_with_one_context_line_still_counts(self):
        finding = {"file": "c.py", "line_start": 4, "line_end": 6,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], self._scope(), {"c.py": self.DIFF},
            base_lines=self._lines({"c.py": self.BASE})), 1)

    def test_code_that_was_there_before_keeps_the_verifier_word(self):
        base = self.BASE + ["        if job.status == RUNNING:"]
        finding = {"file": "c.py", "line_start": 3, "line_end": 3,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], self._scope(), {"c.py": self.DIFF},
            base_lines=self._lines({"c.py": base})), 0)
        self.assertEqual(finding["origin"], "pre-existing")

    def test_base_cause_and_no_base_text_keep_it(self):
        named = {"file": "c.py", "line_start": 3, "line_end": 5,
                 "origin": "pre-existing", "base_cause": "c.py:2"}
        plain = {"file": "c.py", "line_start": 3, "line_end": 5,
                 "origin": "pre-existing"}
        counter = self._lines({"c.py": self.BASE})
        self.assertEqual(findings_mod.correct_origins(
            [named], self._scope(), {"c.py": self.DIFF},
            base_lines=counter), 0)
        self.assertEqual(named["origin"], "pre-existing")
        # A counter without .lines (older callers) changes nothing.
        self.assertEqual(findings_mod.correct_origins(
            [plain], self._scope(), {"c.py": self.DIFF},
            base_lines=lambda path: 4), 0)

    def test_short_lines_alone_prove_nothing(self):
        diff = NL.join(["@@ -1,2 +1,3 @@", " a()", "-b()", "+}", "+c()", ""])
        finding = {"file": "c.py", "line_start": 2, "line_end": 3,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], self._scope(), {"c.py": diff},
            base_lines=self._lines({"c.py": ["a()", "b()"]})), 0)

    def test_a_minority_of_added_lines_proves_nothing(self):
        # Lines 5-7: one added line, two context lines.
        finding = {"file": "c.py", "line_start": 5, "line_end": 7,
                   "origin": "pre-existing"}
        diff = self.DIFF.replace("     return None",
                                 NL.join(["     return None", "     # end",
                                          "     pass"]))
        diff = diff.replace("@@ -1,4 +1,7 @@", "@@ -1,6 +1,9 @@")
        self.assertEqual(findings_mod.correct_origins(
            [finding], self._scope(), {"c.py": diff},
            base_lines=self._lines({"c.py": self.BASE})), 0)

    def test_code_moved_from_another_changed_file_stays_pre_existing(self):
        # #158 review: the helper left utils.py (modified) for c.py.
        other = NL.join(["@@ -1,4 +1,1 @@", " import os",
                         "-        if job.status == RUNNING:",
                         "-            stopped = job.stop()",
                         "-        shutil.rmtree(job.folder)", ""])
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="c.py", status="M"),
            SimpleNamespace(path="utils.py", status="M")])
        finding = {"file": "c.py", "line_start": 3, "line_end": 5,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], scope, {"c.py": self.DIFF, "utils.py": other},
            base_lines=self._lines({"c.py": self.BASE})), 0)
        self.assertEqual(finding["origin"], "pre-existing")


class ReviewFindingsTest(unittest.TestCase):
    """What the self-review of #52 found."""

    def test_an_added_line_that_starts_with_plus_plus(self):
        diff = "--- a/x\n+++ b/x\n@@ -1,2 +1,4 @@\n a\n++++x\n+b\n c\n"
        self.assertEqual(findings_mod.added_lines(diff), {2, 3})

    def test_a_form_feed_inside_a_line_does_not_split_it(self):
        diff = "@@ -1,1 +1,3 @@\n a\n+foo\x0cbar\n+next\n"
        self.assertEqual(findings_mod.added_lines(diff), {2, 3})

    def test_renamed_and_possibly_moved_files_keep_the_verifier_word(self):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="helpers.py", status="R", old_path="utils.py"),
            SimpleNamespace(path="new.py", status="A", old_path=None),
            SimpleNamespace(path="old.py", status="D", old_path=None),
        ])
        renamed = {"file": "helpers.py", "line_start": 1, "line_end": 1,
                   "origin": "pre-existing"}
        maybe_moved = {"file": "new.py", "line_start": 1, "line_end": 1,
                       "origin": "pre-existing"}
        whole = "@@ -0,0 +1,2 @@\n+a\n+b\n"
        # new.py carries the lines deleted with old.py: a move.
        gone = "@@ -1,2 +0,0 @@\n-a\n-b\n"
        self.assertEqual(findings_mod.correct_origins(
            [renamed, maybe_moved], scope,
            {"helpers.py": whole, "new.py": whole, "old.py": gone}), 0)
        self.assertEqual(renamed["origin"], "pre-existing")
        self.assertEqual(maybe_moved["origin"], "pre-existing")

    def test_an_unrelated_deletion_does_not_stop_the_correction(self):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="new.py", status="A", old_path=None),
            SimpleNamespace(path="old_cfg.py", status="D", old_path=None),
        ])
        finding = {"file": "new.py", "line_start": 1, "line_end": 1,
                   "origin": "pre-existing"}
        diffs = {"new.py": "@@ -0,0 +1,2 @@" + chr(10) + "+fresh()" + chr(10)
                 + "+more()" + chr(10),
                 "old_cfg.py": "@@ -1,2 +0,0 @@" + chr(10) + "-KEY = 1"
                 + chr(10) + "-OTHER = 2" + chr(10)}
        self.assertEqual(findings_mod.correct_origins(
            [finding], scope, diffs), 1)
        self.assertEqual(finding["origin"], "introduced")

    def test_lines_carried_over_from_a_deleted_file_stay_old(self):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="new.py", status="A", old_path=None),
            SimpleNamespace(path="old.py", status="D", old_path=None),
        ])
        # new.py is mostly new, but line 1 is copied from old.py, and both
        # files end a function with the same short "return None".
        diffs = {"new.py": "@@ -0,0 +1,8 @@\n+total = compute_total(cart)\n"
                           "+def fresh_helper(order):\n"
                           "+    order.mark_paid(now=True)\n"
                           "+    return None\n+tail()\n+more()\n"
                           "+again()\n+last()\n",
                 "old.py": "@@ -1,2 +0,0 @@\n-total = compute_total(cart)\n"
                           "-    return None\n"}
        carried = {"file": "new.py", "line_start": 1, "line_end": 1,
                   "origin": "pre-existing"}
        fresh = {"file": "new.py", "line_start": 2, "line_end": 4,
                 "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [carried, fresh], scope, diffs), 1)
        self.assertEqual(carried["origin"], "pre-existing")
        # One shared short line does not make a new function old code.
        self.assertEqual(fresh["origin"], "introduced")

    def test_short_lines_alone_still_count_and_half_is_not_most(self):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="new.py", status="A", old_path=None),
            SimpleNamespace(path="old.py", status="D", old_path=None),
        ])
        body = ["x = a / b", "first_new_line()", "total = compute_total(cart)",
                "f1()", "f2()", "f3()", "f4()", "f5()", "f6()", "f7()"]
        diffs = {"new.py": "@@ -0,0 +1,10 @@\n"
                           + "".join("+" + line + "\n" for line in body),
                 "old.py": "@@ -1,2 +0,0 @@\n-x = a / b\n"
                           "-total = compute_total(cart)\n"}
        # Only short lines cited, and the one cited was deleted: old code.
        short = {"file": "new.py", "line_start": 1, "line_end": 1,
                 "origin": "pre-existing"}
        # Two long lines cited, one carried over: half is not most.
        half = {"file": "new.py", "line_start": 2, "line_end": 3,
                "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [short, half], scope, diffs), 1)
        self.assertEqual(short["origin"], "pre-existing")
        self.assertEqual(half["origin"], "introduced")

    def test_the_carried_over_check_does_not_break_later_findings(self):
        scope = SimpleNamespace(files=[
            SimpleNamespace(path="new.py", status="A", old_path=None),
            SimpleNamespace(path="old.py", status="D", old_path=None),
            SimpleNamespace(path="a.py", status="M", old_path=None),
        ])
        diffs = {"new.py": "@@ -0,0 +1,4 @@\n+fresh_one()\n+fresh_two()\n"
                           "+fresh_three()\n+fresh_four()\n",
                 "old.py": "@@ -1,1 +0,0 @@\n-gone_for_good()\n",
                 "a.py": DIFF}
        first = {"file": "new.py", "line_start": 1, "line_end": 1,
                 "origin": "pre-existing"}
        second = {"file": "a.py", "line_start": 13, "line_end": 13,
                  "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [first, second], scope, diffs), 2)
        self.assertEqual(second["origin"], "introduced")

    def test_a_huge_line_range_is_not_expanded(self):
        finding = {"file": "a.py", "line_start": 5, "line_end": 10 ** 9,
                   "origin": "pre-existing"}
        self.assertEqual(findings_mod.correct_origins(
            [finding], _scope(), {"a.py": DIFF}), 0)


class UncausedTest(unittest.TestCase):
    """Old code is not filed as introduced (#41, the other half)."""

    def _finding(self, origin, cause, path="status_card.py"):
        finding = {"file": path, "line_start": 1, "line_end": 1,
                   "origin": origin}
        if cause is not None:
            finding["cause"] = cause
        return finding

    def test_an_untouched_file_with_none_or_an_untouched_cause_is_old(self):
        # status_card.py is not in the change.
        none = self._finding("introduced", "none")
        elsewhere = self._finding("worsened", "runner/queue.py:40")
        nested = self._finding("introduced", "pkg/a.py:2")
        inside = self._finding("introduced", "a.py:2")
        prefixed = self._finding("introduced", "b/new.py:3")
        absolute = self._finding("introduced", "/home/me/clone/a.py:4")
        unanswered = self._finding("introduced", None)
        count = findings_mod.correct_origins(
            [none, elsewhere, nested, inside, prefixed, absolute, unanswered],
            _scope(), {"a.py": DIFF})
        self.assertEqual(count, 3)
        self.assertEqual(none["origin"], "pre-existing")
        self.assertIn("no changed line", none["origin_corrected"])
        self.assertEqual(elsewhere["origin"], "pre-existing")
        self.assertEqual(elsewhere["origin_was"], "worsened")
        self.assertEqual(nested["origin"], "pre-existing")
        self.assertIn("runner/queue.py:40", elsewhere["origin_corrected"])
        for kept in (inside, prefixed, absolute, unanswered):
            self.assertEqual(kept["origin"], "introduced", kept.get("cause"))
        self.assertIn("pre-existing (the verifier said worsened; "
                      "corrected: its cause, runner/queue.py:40,",
                      output_mod._call_line(elsewhere))
        self.assertIn("introduced (cause a.py:2)",
                      output_mod._call_line(inside))

    def test_a_finding_in_a_changed_or_new_file_keeps_its_word(self):
        # A deleted guard has no added line to name; a new file is new.
        changed = self._finding("worsened", "none", path="a.py")
        new = self._finding("introduced", "none", path="new.py")
        far = self._finding("introduced", "other.py:9", path="new.py")
        self.assertEqual(findings_mod.correct_origins(
            [changed, new, far], _scope(), {"a.py": DIFF}), 0)
        self.assertEqual(changed["origin"], "worsened")
        self.assertEqual(new["origin"], "introduced")
        self.assertEqual(far["origin"], "introduced")

    def test_an_incremental_scope_is_skipped(self):
        scope = _scope()
        scope.incremental = True
        elsewhere = self._finding("introduced", "earlier.py:5")
        none = self._finding("introduced", "none")
        self.assertEqual(findings_mod.correct_origins(
            [elsewhere, none], scope, {"a.py": DIFF}), 0)
        self.assertEqual(elsewhere["origin"], "introduced")
        self.assertEqual(none["origin"], "introduced")


class BaseCauseTest(unittest.TestCase):
    """#96: rewritten lines with the same defect stay pre-existing when
    the verifier shows the defect in the pre-change code."""

    def _finding(self, base):
        # a.py:13 is an added line, so without a base it becomes introduced.
        finding = {"file": "a.py", "line_start": 13, "line_end": 13,
                   "origin": "pre-existing"}
        if base is not None:
            finding["base_cause"] = base
        return finding

    def _lines(self, counts):
        return lambda path: counts.get(path)

    #: DIFF with a removed line that reads like the added line a.py:13.
    KEPT = DIFF.replace("-two", "-total = price * quantity").replace(
        "+eleven", "+total = round(price * quantity, 2)")

    def test_a_rewritten_line_unlike_the_new_code_keeps_it_introduced(self):
        # #454: the verifier named a line the change rewrote in another
        # file; it was other code, so the new lines are not its past.
        other = ("diff --git a/lib/old.py b/lib/old.py\n--- a/lib/old.py\n"
                 "+++ b/lib/old.py\n@@ -5,1 +5,1 @@\n"
                 "-    session = open_session(user)\n"
                 "+    session = open_session(user, timeout)\n")
        scope = _scope()
        scope.files.append(SimpleNamespace(path="lib/old.py", status="M"))
        finding = self._finding("lib/old.py:5")
        self.assertEqual(findings_mod.correct_origins(
            [finding], scope, {"a.py": self.KEPT, "lib/old.py": other},
            base_lines=self._lines({"lib/old.py": 10})), 1)
        self.assertEqual(finding["origin"], "introduced")
        self.assertNotIn("origin_base", finding)

    def test_which_removed_lines_read_like_new_ones(self):
        for old, new, alike in (
                ("    size = value", "    size = clamp(value, 0, limit)", True),
                ("result = fn(x)", "        result = fn(x)", True),
                ("send(user, order, total, money)", "send(user, order)", True),
                ("send(user, order, total, money)", "log(user, order)", False),
                ("rows = load(path)", "save(path)", False),
                ("total += x", "total = y", False),
                ("if self.value is None: return None",
                 "if self.other is None: return None", False),
                ("    return x", "    return x", False),
                ("return computeTotal(items)", "return compute_total(items)",
                 True),
                # The same line counts from twelve characters.
                ("x = fn(1, 2)", "x = fn(1, 2)", True),
                ("x = fn(1,2)", "x = fn(1,2)", False),
                # One name counts with most of the line's words and signs.
                ("count += 1", "count += step", True),
                ("return total", "return total * 2", True),
                ("return computeTotal", "return compute_total", True),
                ("count += 1", "total = count", False),
                # A type or keyword says nothing in any case.
                ("fun load(a: String, b: Int): Boolean",
                 "fun save(x: String, y: Int): Boolean", False),
                ("}", "}", False)):
            self.assertEqual(
                findings_mod._reads_alike(old, ["", new]), alike, (old, new))

    def test_a_base_line_keeps_pre_existing_and_says_where(self):
        # a.py:2 ("two") is a line the change removed.
        finding = self._finding("a.py:2")
        self.assertEqual(findings_mod.correct_origins(
            [finding], _scope(), {"a.py": self.KEPT},
            base_lines=self._lines({"a.py": 11})), 0)
        self.assertEqual(finding["origin"], "pre-existing")
        self.assertEqual(finding["origin_base"], "a.py:2")
        self.assertIn("pre-existing (lines rewritten; the defect was already "
                      "at a.py:2)", output_mod._call_line(finding))

    def test_a_base_in_another_old_file_counts(self):
        old = ("diff --git a/lib/old.py b/lib/old.py\n--- a/lib/old.py\n"
               "+++ b/lib/old.py\n@@ -5,1 +4,0 @@\n-total = price * quantity\n")
        scope = _scope()
        scope.files.append(SimpleNamespace(path="lib/old.py", status="M"))
        finding = self._finding("lib/old.py:4-6")
        findings_mod.correct_origins(
            [finding], scope, {"a.py": self.KEPT, "lib/old.py": old},
            base_lines=self._lines({"lib/old.py": 6}))
        self.assertEqual(finding["origin"], "pre-existing")

    def test_no_real_base_line_still_corrects(self):
        cases = {
            "none": self._finding("none"),
            "missing": self._finding(None),
            "new file": self._finding("new.py:1"),
            "past the end": self._finding("a.py:40"),
            "not in the base": self._finding("gone.py:2"),
            "line zero": self._finding("a.py:0"),
        }
        count = findings_mod.correct_origins(
            list(cases.values()), _scope(), {"a.py": self.KEPT},
            base_lines=self._lines({"a.py": 11, "new.py": 3}))
        self.assertEqual(count, len(cases))
        for name, finding in cases.items():
            self.assertEqual(finding["origin"], "introduced", name)
            self.assertEqual(finding["origin_was"], "pre-existing", name)
            self.assertNotIn("origin_base", finding, name)

    def test_the_base_only_matters_where_it_would_be_relabelled(self):
        # Self-review of #103: untouched lines get no "rewritten" note, and
        # a finding in a file the change added is new whatever its base.
        untouched = {"file": "a.py", "line_start": 1, "line_end": 1,
                     "origin": "pre-existing", "base_cause": "a.py:1"}
        in_new = {"file": "new.py", "line_start": 2, "line_end": 2,
                  "origin": "pre-existing", "base_cause": "lib/old.py:3"}
        findings_mod.correct_origins(
            [untouched, in_new], _scope(), {"a.py": DIFF},
            base_lines=self._lines({"a.py": 11, "lib/old.py": 10}))
        self.assertEqual(untouched["origin"], "pre-existing")
        self.assertNotIn("origin_base", untouched)
        self.assertNotIn("rewritten", output_mod._call_line(untouched))
        self.assertEqual(in_new["origin"], "introduced")

    def test_an_untouched_base_line_does_not_keep_new_code_old(self):
        # #238: new code beside an old line with the same mistake is a new
        # instance; only a line the change removed or rewrote is its past.
        untouched = self._finding("a.py:9")
        elsewhere = self._finding("lib/other.py:4")
        count = findings_mod.correct_origins(
            [untouched, elsewhere], _scope(), {"a.py": self.KEPT},
            base_lines=self._lines({"a.py": 11, "lib/other.py": 10}))
        self.assertEqual(count, 2)
        self.assertEqual(untouched["origin"], "introduced")
        self.assertEqual(elsewhere["origin"], "introduced")
        self.assertNotIn("origin_base", untouched)

    def test_a_base_line_one_off_a_removed_line_still_counts(self):
        # a.py:2 was removed: a base on line 1 or 3 is one off it.
        before = self._finding("a.py:1")
        after = self._finding("a.py:3")
        far = self._finding("a.py:4-5")
        findings_mod.correct_origins(
            [before, after, far], _scope(), {"a.py": self.KEPT},
            base_lines=self._lines({"a.py": 11}))
        self.assertEqual(before["origin"], "pre-existing")
        self.assertEqual(after["origin"], "pre-existing")
        self.assertEqual(far["origin"], "introduced")

    def test_a_base_in_a_renamed_file_keeps_the_verifiers_word(self):
        # The path-limited diff of a renamed file shows every line as
        # added, as review.py builds it: its removed lines are unknown.
        renamed = ("diff --git a/b.py b/b.py\nnew file mode 100644\n"
                   "--- /dev/null\n+++ b/b.py\n@@ -0,0 +1,2 @@\n"
                   "+kept()\n+gone()\n")
        scope = _scope()
        scope.files.append(
            SimpleNamespace(path="b.py", status="R", old_path="old.py"))
        finding = self._finding("old.py:2")
        findings_mod.correct_origins(
            [finding], scope, {"a.py": DIFF, "b.py": renamed},
            base_lines=self._lines({"old.py": 11}))
        self.assertEqual(finding["origin"], "pre-existing")
        self.assertEqual(finding["origin_base"], "old.py:2")

    def test_a_range_must_end_inside_the_base_file(self):
        inside = self._finding("a.py:1-3")
        past = self._finding("a.py:10-400")
        backwards = self._finding("a.py:9-3")
        findings_mod.correct_origins(
            [inside, past, backwards], _scope(), {"a.py": self.KEPT},
            base_lines=self._lines({"a.py": 11}))
        self.assertEqual(inside["origin"], "pre-existing")
        self.assertEqual(past["origin"], "introduced")
        self.assertEqual(backwards["origin"], "introduced")

    def test_without_a_line_counter_only_a_new_file_is_refused(self):
        old = self._finding("a.py:2")
        new = self._finding("new.py:1")
        findings_mod.correct_origins([old, new], _scope(), {"a.py": self.KEPT})
        self.assertEqual(old["origin"], "pre-existing")
        self.assertEqual(new["origin"], "introduced")

    def test_the_verifier_is_asked_and_its_answer_kept(self):
        from radarhound.passes import verify as verify_mod
        self.assertIn('"base":"path:line"', verify_mod.VERDICT_INSTRUCTION)
        text = ('{"index":0,"verdict":"CONFIRMED","why":"x","evidence":[],'
                '"origin":"pre-existing","base":".rh-base/src/a.py:7"}\n'
                '{"index":1,"verdict":"CONFIRMED","why":"y","evidence":[],'
                '"origin":"pre-existing","base":"somewhere old"}\n')
        verdicts = verify_mod.parse_verdicts(text, 2)
        self.assertEqual([v["base"] for v in verdicts], ["src/a.py:7", None])
        # Snapshot tools answer with absolute paths.
        for raw in ("/tmp/rh-snap-x/.rh-base/a.py:7",
                    "C:\\snap\\.rh-base\\a.py:7", ".rh-base/./a.py:7",
                    "./.rh-base/a.py:7"):
            self.assertEqual(verify_mod._norm_base(raw), "a.py:7", raw)
        _kind, clean = verify_mod._split_verdict({"file": "a.py"}, verdicts[0])
        self.assertEqual(clean["base_cause"], "src/a.py:7")
        _kind, clean = verify_mod._split_verdict({"file": "a.py"}, verdicts[1])
        self.assertNotIn("base_cause", clean)

    def test_the_line_counter_reads_the_base_commit(self):
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path
        repo = Path(tempfile.mkdtemp(prefix="rh-test-base-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)

        def git(*args):
            return subprocess.run(["git", *args], cwd=str(repo), check=True,
                                  capture_output=True, text=True).stdout
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (repo / "a.py").write_text("1\n2\n3\n", encoding="utf-8")
        git("add", "a.py")
        git("commit", "-q", "-m", "base")
        sha = git("rev-parse", "HEAD").strip()
        (repo / "docs.v1").mkdir()
        (repo / "docs.v1" / "x.md").write_text("x\n", encoding="utf-8")
        git("add", "docs.v1")
        git("commit", "-q", "-m", "folder")
        sha = git("rev-parse", "HEAD").strip()
        count = findings_mod.base_line_counter(repo, sha)
        self.assertEqual(count("a.py"), 3)
        self.assertIsNone(count("missing.py"))
        # A folder lists its entries under "git show"; it has no lines.
        self.assertIsNone(count("docs.v1"))
        # #116: the stripped lines of the base file, None where no count.
        self.assertEqual(count.lines("a.py"), {"1", "2", "3"})
        self.assertIsNone(count.lines("missing.py"))
        self.assertIsNone(count.lines("docs.v1"))

    def test_the_counter_skips_symlinks_and_counts_newlines_only(self):
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path
        repo = Path(tempfile.mkdtemp(prefix="rh-test-base-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)

        def git(*args, stdin=None):
            return subprocess.run(["git", *args], cwd=str(repo), check=True,
                                  capture_output=True, text=True,
                                  input=stdin).stdout
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        # Form feeds and a line separator inside lines; no final newline.
        (repo / "ff.py").write_bytes(
            "a\x0cb\nc d\ne".encode("utf-8"))
        git("add", "ff.py")
        # A symlink, made in the index so it works on any file system.
        target = git("hash-object", "-w", "--stdin", stdin="ff.py").strip()
        git("update-index", "--add", "--cacheinfo",
            "120000,%s,link.py" % target)
        git("commit", "-q", "-m", "base")
        sha = git("rev-parse", "HEAD").strip()
        count = findings_mod.base_line_counter(repo, sha)
        self.assertEqual(count("ff.py"), 3)
        self.assertIsNone(count("link.py"))
        self.assertIsNone(findings_mod.base_line_counter(repo, None)("a.py"))


class VerifyCauseTest(unittest.TestCase):
    def test_only_a_strict_path_line_or_none_is_a_cause(self):
        from radarhound.passes import verify as verify_mod
        norm = verify_mod._norm_cause
        for good, want in (("a.py:3", "a.py:3"), ("src\\a.py:3", "src/a.py:3"),
                           ("`lib/x.ts:12-15`", "lib/x.ts:12-15"),
                           ("app/(auth)/page.tsx:3", "app/(auth)/page.tsx:3"),
                           ("null-safety.ts:4", "null-safety.ts:4"),
                           ("none", "none"), ("None.", "none")):
            self.assertEqual(norm(good), want, good)
        # Anything else is no answer, which keeps the verifier's origin.
        for vague in (None, "", "N/A", "null", "-", "unknown", "TBD", "?",
                      "N.A", "N.A (not applicable)", "unknown/unclear",
                      "none (the guard was deleted)", "a.py", "a.py:12:5",
                      "a.py#L12", "the guard removed at src/a.py:3",
                      "C:/clone/a.py:3", "Makefile:3"):
            self.assertIsNone(norm(vague), vague)

    def test_cause_is_parsed_and_kept(self):
        from radarhound.passes import verify as verify_mod
        text = ('{"index":0,"verdict":"CONFIRMED","why":"x","evidence":[],'
                '"origin":"introduced","cause":"a.py:3"}\n'
                '{"index":1,"verdict":"CONFIRMED","why":"z","evidence":[],'
                '"origin":"introduced","cause":"somewhere"}\n')
        verdicts = verify_mod.parse_verdicts(text, 2)
        self.assertEqual([v["cause"] for v in verdicts], ["a.py:3", None])
        kind, clean = verify_mod._split_verdict({"file": "a.py"}, verdicts[0])
        self.assertEqual(clean["cause"], "a.py:3")
        kind, clean = verify_mod._split_verdict({"file": "a.py"}, verdicts[1])
        self.assertNotIn("cause", clean)
        self.assertIn('"cause":"path:line"', verify_mod.VERDICT_INSTRUCTION)


if __name__ == "__main__":
    unittest.main()
