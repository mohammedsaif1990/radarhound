"""B31: tracked backlog findings, reverses-an-earlier-pass, verdict prompts."""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from radarhound import backlog as backlog_mod
from radarhound import cli as cli_mod
from radarhound import findings as findings_mod
from radarhound import output as output_mod


FIXTURE = """\
| # | Item | State |
|---|---|---|
| X50 | Cart merge keeps a floating residue line: the catalog merge stores `existingLine.quantity + qty` unrounded and deletes only on an exact `mergedQty == 0.0` (`CartViewModel.kt:~5629`) | App only |
| **31** | Know the project backlog | Open |
"""


def _finding(title="Null value written to store", line=2, name="a.py"):
    return {
        "severity": "Major",
        "category": "state bookkeeping",
        "file": name,
        "line_start": line,
        "line_end": line + 1,
        "title": title,
        "body": "It writes None.",
        "trigger": "Save None.",
        "evidence": ["%s:%d" % (name, line)],
        "verdict": "CONFIRMED",
    }


def _payload(findings, tracked=None):
    scope = SimpleNamespace(
        files=[SimpleNamespace(
            path="a.py", added=1, deleted=0, status="modified",
            old_path="")],
        head_sha="h" * 40, base_sha="b" * 40, range_from="b" * 40,
        incremental=False)
    decision = SimpleNamespace(review=True, depth="deep", reason="r")
    chunks = []
    payload = output_mod.build_payload(
        "rid1", scope, decision, chunks, findings, [], [], [], [],
        None, {"hunt": "?", "verify": "?"}, 1.0, tracked=tracked)
    return payload, output_mod.render_markdown(payload, chunks, scope)


@contextlib.contextmanager
def _chdir(path):
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_mod.main(argv)
    return code, out.getvalue(), err.getvalue()


class LoadRowsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b31-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_reads_ids_and_skips_header_and_separator(self):
        (self.tmp / "backlog.md").write_text(FIXTURE, encoding="utf-8")
        rows = backlog_mod.load_rows(self.tmp, ["backlog.md"])
        self.assertEqual([row["id"] for row in rows], ["X50", "31"])

    def test_missing_file_skipped_silently(self):
        self.assertEqual(backlog_mod.load_rows(self.tmp, ["nope.md"]), [])


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b31-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        (self.tmp / "backlog.md").write_text(FIXTURE, encoding="utf-8")
        self.rows = backlog_mod.load_rows(self.tmp, ["backlog.md"])

    def test_shared_identifiers_match_x50(self):
        finding = {
            "file": "app/.../CartLineItemContent.kt",
            "title": "Return highlight has no noise bound",
            "body": ("the catalog merge computes "
                     "`existingLine.quantity + qty` and only an exact "
                     "`mergedQty == 0.0` deletes the line"),
            "trigger": "",
        }
        self.assertEqual(backlog_mod.match(finding, self.rows, 2), "X50")

    def test_file_stem_only_is_none(self):
        rows = [{"id": "S1", "file": "b.md", "text": "`FooBar` widget"}]
        finding = {
            "file": "app/FooBar.kt",
            "title": "plain words here",
            "body": "nothing code like at all",
            "trigger": "",
        }
        self.assertIsNone(backlog_mod.match(finding, rows, 2))
        self.assertIsNone(backlog_mod.match(finding, rows, 1))

    def test_empty_rows_is_none(self):
        finding = {
            "file": "app/.../CartLineItemContent.kt",
            "title": "Return highlight has no noise bound",
            "body": "the catalog merge computes `existingLine.quantity`",
            "trigger": "",
        }
        self.assertIsNone(backlog_mod.match(finding, [], 2))


class ReversesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b31-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.store = self.tmp / "findings.jsonl"
        lines = ["line %d" % number for number in range(1, 101)]
        (self.tmp / "F").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _fix_first(self):
        out = findings_mod.apply_review(
            self.store, "r1", [_finding(title="Old ask", line=56, name="F")],
            ["F"], self.tmp)
        fp = out["findings"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[fp]["status"] = "fixed"
        findings_mod.save_store(self.store, store)
        return fp

    def _second(self, line=59, relation=None, earlier_reviews=("r1",)):
        new = _finding(title="New different ask", line=line, name="F")
        if relation is not None:
            new["earlier_relation"] = relation
        return findings_mod.apply_review(
            self.store, "r2", [new], ["F"], self.tmp, carry_from=None,
            earlier_reviews=(set(earlier_reviews)
                             if earlier_reviews is not None else None))

    def test_verifier_says_reverses(self):
        old_fp = self._fix_first()
        out = self._second(relation={old_fp: "reverses"})
        reverses = out["findings"][0].get("reverses")
        self.assertEqual(
            reverses, [{"fp": old_fp, "title": "Old ask", "review": "r1"}])
        store = findings_mod.load_store(self.store)
        record = store[out["findings"][0]["fp"]]
        self.assertEqual(record["reverses"], [old_fp])
        self.assertNotIn("earlier_relation", record)
        self.assertNotIn("earlier_relation", out["findings"][0])

    def test_nearness_alone_links_nothing(self):
        # #43: a nearby fixed finding with no word from the verifier
        # (an unrelated ask, or a failed verify) is not a reversal.
        self._fix_first()
        self.assertIsNone(self._second()["findings"][0].get("reverses"))

    def test_unrelated_links_nothing(self):
        old_fp = self._fix_first()
        out = self._second(relation={old_fp: "unrelated"})
        self.assertIsNone(out["findings"][0].get("reverses"))
        self.assertIsNone(out["findings"][0].get("repeats"))

    def test_same_ask_repeats(self):
        old_fp = self._fix_first()
        out = self._second(relation={old_fp: "repeats"})
        self.assertIsNone(out["findings"][0].get("reverses"))
        self.assertEqual(out["findings"][0]["repeats"], [
            {"fp": old_fp, "title": "Old ask", "review": "r1",
             "status": "fixed"}])

    def _decline_first(self):
        old_fp = self._fix_first()
        store = findings_mod.load_store(self.store)
        store[old_fp]["status"] = "declined"
        findings_mod.save_store(self.store, store)
        return old_fp

    def test_repeat_of_declined_is_suppressed(self):
        # #57: the same ask as a declined finding, reworded, stays declined.
        old_fp = self._decline_first()
        out = self._second(relation={old_fp: "repeats"})
        self.assertEqual(out["findings"], [])
        self.assertEqual(len(out["suppressed"]), 1)
        item = out["suppressed"][0]
        self.assertEqual(item["repeat_of_declined"]["fp"], old_fp)
        record = findings_mod.load_store(self.store)[item["fp"]]
        self.assertEqual(record["status"], "declined")
        self.assertEqual(record["history"][-1],
                         {"review": "r2", "event": "suppressed",
                          "repeat_of": old_fp})
        # Raised again with the same wording, it is suppressed by its own
        # fingerprint.
        again = findings_mod.apply_review(
            self.store, "r3",
            [_finding(title="New different ask", line=59, name="F")],
            ["F"], self.tmp, carry_from=None, earlier_reviews={"r1", "r2"})
        self.assertEqual(again["findings"], [])
        self.assertEqual(len(again["suppressed"]), 1)
        # It still names the finding it repeats, so its reason shows.
        self.assertEqual(
            again["suppressed"][0]["repeat_of_declined"]["fp"], old_fp)

    def test_repeat_reopens_when_the_decline_is_taken_back(self):
        old_fp = self._decline_first()
        out = self._second(relation={old_fp: "repeats"})
        new_fp = out["suppressed"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[old_fp]["status"] = "accepted"
        findings_mod.save_store(self.store, store)
        again = findings_mod.apply_review(
            self.store, "r3",
            [_finding(title="New different ask", line=59, name="F")],
            ["F"], self.tmp, carry_from=None, earlier_reviews={"r1", "r2"})
        self.assertEqual(again["suppressed"], [])
        self.assertEqual([item["fp"] for item in again["findings"]],
                         [new_fp])
        record = findings_mod.load_store(self.store)[new_fp]
        self.assertEqual(record["status"], "open")
        self.assertNotIn("repeat_of_declined", record)
        self.assertIn({"review": "r3", "event": "reopened",
                       "repeat_of": old_fp}, record["history"])

    def test_annotate_declined_uses_own_then_repeated_reason(self):
        from radarhound import feedback as feedback_mod
        own = {"fp": "a"}
        repeat = {"fp": "b", "repeat_of_declined": {"fp": "c"}}
        neither = {"fp": "d", "repeat_of_declined": {"fp": "e"}}
        feedback_mod.annotate_declined(
            [own, repeat, neither], {"a": "own reason", "c": "earlier"})
        self.assertEqual(own["declined_reason"], "own reason")
        self.assertEqual(repeat["declined_reason"], "earlier")
        self.assertNotIn("declined_reason", neither)

    def test_decline_reasons_keep_the_standing_decline(self):
        import json
        from radarhound import feedback as feedback_mod
        path = self.tmp / "feedback.jsonl"
        items = [
            {"fp": "a", "kind": "declined", "reason": "first"},
            {"fp": "a", "kind": "declined", "reason": "second"},
            {"fp": "b", "kind": "declined", "reason": "old",
             "superseded": True},
            {"fp": "c", "kind": "declined", "reason": "was"},
            {"fp": "c", "kind": "accepted", "reason": "changed mind"},
        ]
        path.write_text("".join(json.dumps(item) + "\n" for item in items),
                        encoding="utf-8")
        self.assertEqual(feedback_mod.decline_reasons(path),
                         {"a": "second"})

    def test_unrelated_to_declined_is_shown(self):
        old_fp = self._decline_first()
        out = self._second(relation={old_fp: "unrelated"})
        self.assertEqual(len(out["findings"]), 1)
        self.assertEqual(out["suppressed"], [])

    def test_reverses_a_declined_one_is_shown(self):
        old_fp = self._decline_first()
        out = self._second(relation={old_fp: "reverses"})
        self.assertEqual(len(out["findings"]), 1)
        self.assertEqual(out["suppressed"], [])

    def _call_after(self, status, call="fix now"):
        old_fp = self._fix_first()
        store = findings_mod.load_store(self.store)
        store[old_fp]["status"] = status
        findings_mod.save_store(self.store, store)
        new = _finding(title="New different ask", line=59, name="F")
        new["call"] = call
        new["earlier_relation"] = {old_fp: "reverses"}
        out = findings_mod.apply_review(
            self.store, "r2", [new], ["F"], self.tmp, earlier_reviews={"r1"})
        finding = out["findings"][0]
        self.assertEqual(
            [entry["fp"] for entry in finding.get("reverses") or []],
            [old_fp], status)
        record = findings_mod.load_store(self.store)[finding["fp"]]
        self.assertEqual(record["call"], finding["call"], status)
        self.store.unlink()
        return finding["call"]

    def test_a_reversal_is_the_owners_choice(self):
        # #285: the earlier review asked for what this one would undo.
        for status in ("open", "accepted", "fixed"):
            with self.subTest(status):
                self.assertEqual(self._call_after(status), "your choice")

    def test_a_reversal_keeps_the_other_calls(self):
        # Against a declined ask nothing conflicts: the owner refused it.
        self.assertEqual(self._call_after("declined"), "fix now")
        self.assertEqual(self._call_after("fixed", "lean"), "lean")

    def test_the_next_review_links_a_finding_that_is_still_open(self):
        # #285: the fix is under review now, so nothing marked it yet.
        old_fp = findings_mod.apply_review(
            self.store, "r1", [_finding(title="Old ask", line=56, name="F")],
            ["F"], self.tmp)["findings"][0]["fp"]
        text = (self.tmp / "F").read_text(encoding="utf-8")
        (self.tmp / "F").write_text(
            text.replace("line 56\n", "fixed\n"), encoding="utf-8")
        near = _finding(title="New different ask", line=59, name="F")
        findings_mod.attach_earlier(self.store, [near], self.tmp, {"r1"})
        self.assertEqual(
            [(entry["fp"], entry["status"])
             for entry in near.get("earlier") or []], [(old_fp, "open")])
        out = self._second(relation={old_fp: "reverses"})
        self.assertEqual(out["findings"][0]["reverses"][0]["fp"], old_fp)
        self.assertEqual(
            findings_mod.load_store(self.store)[old_fp]["status"], "fixed")

    def test_a_reversal_raised_again_still_says_so(self):
        old_fp = self._fix_first()
        self._second(relation={old_fp: "reverses"})
        again = _finding(title="New different ask", line=59, name="F")
        again["call"] = "fix now"
        again["earlier_relation"] = {old_fp: "reverses"}
        out = findings_mod.apply_review(
            self.store, "r3", [again], ["F"], self.tmp,
            earlier_reviews={"r1", "r2"})
        finding = out["still_open"][0]
        self.assertEqual(finding["call"], "your choice")
        self.assertEqual(finding["reverses"][0]["fp"], old_fp)

    def test_a_reversal_taken_back_leaves_the_record(self):
        old_fp = self._fix_first()
        self._second(relation={old_fp: "reverses"})
        again = _finding(title="New different ask", line=59, name="F")
        again["earlier_relation"] = {old_fp: "unrelated"}
        out = findings_mod.apply_review(
            self.store, "r3", [again], ["F"], self.tmp,
            earlier_reviews={"r1", "r2"})
        record = findings_mod.load_store(self.store)[
            out["findings"][0]["fp"]]
        self.assertNotIn("reverses", record)

    def test_the_link_does_not_depend_on_the_order_of_the_findings(self):
        # The old finding is raised again first, 50 lines further down.
        old = _finding(title="Old ask", line=56, name="F")
        old_fp = findings_mod.apply_review(
            self.store, "r1", [dict(old)], ["F"],
            self.tmp)["findings"][0]["fp"]
        text = (self.tmp / "F").read_text(encoding="utf-8")
        (self.tmp / "F").write_text("new\n" * 50 + text, encoding="utf-8")
        old["line_start"] = 106
        new = _finding(title="New different ask", line=59, name="F")
        new["earlier_relation"] = {old_fp: "reverses"}
        out = findings_mod.apply_review(
            self.store, "r2", [old, new], ["F"], self.tmp,
            earlier_reviews={"r1"})
        self.assertEqual(out["findings"][0]["fp"], old_fp)
        self.assertEqual(
            [entry["fp"] for entry in out["findings"][1].get("reverses")
             or []], [old_fp])

    def test_open_findings_do_not_push_out_a_fixed_one(self):
        old_fp = self._fix_first()
        findings_mod.apply_review(
            self.store, "r2",
            [_finding(title="Open ask %d" % line, line=line, name="F")
             for line in range(64, 71)], ["F"], self.tmp)
        near = _finding(title="New different ask", line=67, name="F")
        findings_mod.attach_earlier(
            self.store, [near], self.tmp, {"r1", "r2"})
        self.assertEqual(near["earlier"][0]["fp"], old_fp)
        self.assertEqual(
            sorted(entry["line_start"] for entry in near["earlier"]),
            [56, 65, 66, 67, 68, 69])
        near["earlier_relation"] = {old_fp: "reverses"}
        out = findings_mod.apply_review(
            self.store, "r3", [near], ["F"], self.tmp,
            earlier_reviews={"r1", "r2"})
        self.assertEqual(
            [entry["fp"] for entry in out["findings"][0]["reverses"]],
            [old_fp])

    def test_far_line_is_none(self):
        old_fp = self._fix_first()
        out = self._second(line=90, relation={old_fp: "reverses"})
        self.assertIsNone(out["findings"][0].get("reverses"))

    def _declined_and_moved(self, indent="", end="\n"):
        """Line 56 of F has a declined finding and moves to line 106."""
        lines = [indent + "line %d" % number for number in range(1, 101)]
        (self.tmp / "F").write_bytes((end.join(lines) + end).encode("ascii"))
        old_fp = findings_mod.apply_review(
            self.store, "r1",
            [_finding(title="Old ask", line=56, name="F")], ["F"],
            self.tmp)["findings"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[old_fp]["status"] = "declined"
        findings_mod.save_store(self.store, store)
        moved = b"new\n" * 50 + (self.tmp / "F").read_bytes()
        (self.tmp / "F").write_bytes(moved)
        return old_fp

    def test_an_indented_line_is_known_where_it_moved(self):
        for indent, end in (("    ", "\n"), ("\t", "\r\n")):
            with self.subTest(indent=indent, end=end):
                self.store.unlink(missing_ok=True)
                old_fp = self._declined_and_moved(indent, end)
                again = _finding(title="Same ask", line=107, name="F")
                findings_mod.attach_earlier(
                    self.store, [again], self.tmp, {"r1"})
                self.assertEqual(
                    [(entry["fp"], entry["line_start"])
                     for entry in again["earlier"]], [(old_fp, 106)])

    def test_a_declined_finding_is_known_where_its_line_moved(self):
        old_fp = self._declined_and_moved()
        again = _finding(title="Same ask, other words", line=107, name="F")
        findings_mod.attach_earlier(self.store, [again], self.tmp, {"r1"})
        self.assertEqual(
            [(entry["fp"], entry["line_start"])
             for entry in again["earlier"]], [(old_fp, 106)])
        again["earlier_relation"] = {old_fp: "repeats"}
        out = findings_mod.apply_review(
            self.store, "r2", [again], ["F"], self.tmp,
            earlier_reviews={"r1"})
        self.assertEqual(out["findings"], [])
        self.assertEqual(out["suppressed"][0]["repeat_of_declined"]["fp"],
                         old_fp)

    def test_a_line_that_stands_twice_says_nothing_about_a_move(self):
        self._declined_and_moved()
        lines = (self.tmp / "F").read_text(encoding="utf-8").splitlines()
        lines.append(lines[105])
        (self.tmp / "F").write_text("\n".join(lines), encoding="utf-8")
        again = _finding(title="Same ask, other words", line=107, name="F")
        findings_mod.attach_earlier(self.store, [again], self.tmp, {"r1"})
        self.assertNotIn("earlier", again)

    def test_no_earlier_reviews_is_none(self):
        old_fp = self._fix_first()
        out = self._second(relation={old_fp: "reverses"},
                           earlier_reviews=None)
        self.assertIsNone(out["findings"][0].get("reverses"))

    def test_attach_earlier_lists_nearby_fixed(self):
        old_fp = self._fix_first()
        near = _finding(title="New different ask", line=59, name="F")
        far = _finding(title="Far ask", line=90, name="F")
        findings_mod.attach_earlier(
            self.store, [near, far], self.tmp, {"r1"})
        self.assertEqual([entry["fp"] for entry in near["earlier"]],
                         [old_fp])
        self.assertEqual(near["earlier"][0]["status"], "fixed")
        self.assertNotIn("earlier", far)

    def test_attach_earlier_skips_own_record(self):
        # The same finding fixed before is a regression, not a reversal.
        old_fp = self._fix_first()
        again = _finding(title="Old ask", line=56, name="F")
        findings_mod.attach_earlier(self.store, [again], self.tmp, {"r1"})
        self.assertNotIn("earlier", again)
        self.assertTrue(old_fp)


    def test_link_cites_the_matched_earlier_review(self):
        # last_review can be another branch's review; the link names the
        # review of this branch that raised the earlier finding.
        old_fp = self._fix_first()
        store = findings_mod.load_store(self.store)
        store[old_fp]["last_review"] = "other-branch"
        store[old_fp]["history"].append(
            {"review": "other-branch", "event": "raised"})
        findings_mod.save_store(self.store, store)
        out = self._second(relation={old_fp: "repeats"})
        self.assertEqual(out["findings"][0]["repeats"][0]["review"], "r1")

    def test_link_cites_the_latest_matching_review(self):
        old_fp = self._fix_first()
        store = findings_mod.load_store(self.store)
        store[old_fp]["history"].append(
            {"review": "r1b", "event": "raised"})
        store[old_fp]["history"].append(
            {"review": "other-branch", "event": "raised"})
        findings_mod.save_store(self.store, store)
        out = self._second(relation={old_fp: "reverses"},
                           earlier_reviews=("r1", "r1b"))
        self.assertEqual(out["findings"][0]["reverses"][0]["review"], "r1b")

    def test_verify_flow_links_end_to_end(self):
        from radarhound import budget as budget_mod
        from radarhound import config as config_mod
        from radarhound.engines.fake import FakeEngine
        from radarhound.passes import verify as verify_mod
        old_fp = self._fix_first()
        new = _finding(title="New different ask", line=59, name="F")
        findings_mod.attach_earlier(self.store, [new], self.tmp, {"r1"})
        seen = []

        def respond(task, workdir, tools, model, effort):
            seen.append(task)
            return ('{"index":0,"verdict":"CONFIRMED","why":"w",'
                    '"relation":{"E1":"reverses"}}')

        kept, _refuted, _records = verify_mod.run_verify(
            [new], "light", FakeEngine(responses=respond), "fake",
            config_mod.default_config(), self.tmp,
            budget_mod.Budget(40, 30), self.tmp / "calls.jsonl", "r2")
        self.assertIn('"id": "E1"', seen[0])
        out = findings_mod.apply_review(
            self.store, "r2", kept, ["F"], self.tmp, carry_from=None,
            earlier_reviews={"r1"})
        self.assertEqual([entry["fp"] for entry in
                          out["findings"][0]["reverses"]], [old_fp])
        self.assertNotIn("earlier", out["findings"][0])


class RelationVerifyTest(unittest.TestCase):
    def _finding(self):
        finding = _finding(title="New ask", line=59, name="F")
        finding["earlier"] = [
            {"fp": "fpA", "title": "Old A", "body": "a", "status": "fixed",
             "line_start": 56},
            {"fp": "fpB", "title": "Old B", "body": "b",
             "status": "declined", "line_start": 60},
        ]
        return finding

    def test_task_lists_earlier_and_asks(self):
        from radarhound.passes import verify as verify_mod
        task = verify_mod.build_task([self._finding()])
        self.assertIn('"id": "E1"', task)
        self.assertIn('"id": "E2"', task)
        self.assertNotIn("fpA", task)
        self.assertIn("reverses|repeats|unrelated", task)

    def test_task_says_when_an_earlier_fix_can_stay(self):
        # #285: a defect that the earlier fix brought in is a plain defect.
        from radarhound.passes import verify as verify_mod
        task = verify_mod.build_task([self._finding()])
        self.assertIn("would undo what the earlier one asked for", task)
        self.assertIn("brought this defect in and can stay", task)
        self.assertIn("may be fixed in the code by now", task)

    def test_task_without_earlier_does_not_ask(self):
        from radarhound.passes import verify as verify_mod
        task = verify_mod.build_task([_finding()])
        self.assertNotIn("reverses|repeats|unrelated", task)

    def test_relation_maps_ids_to_fingerprints(self):
        from radarhound.passes import verify as verify_mod
        answer = ('{"index":0,"verdict":"CONFIRMED","why":"w",'
                  '"relation":{"E1":"Reverses","e2":"unrelated",'
                  '"E3":"reverses","E4":"maybe"}}')
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        kind, clean = verify_mod._split_verdict(self._finding(), verdict)
        self.assertEqual(kind, "kept")
        self.assertEqual(clean["earlier_relation"],
                         {"fpA": "reverses", "fpB": "unrelated"})
        self.assertNotIn("earlier", clean)

    def test_no_relation_no_key(self):
        from radarhound.passes import verify as verify_mod
        answer = '{"index":0,"verdict":"CONFIRMED","why":"w"}'
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        _kind, clean = verify_mod._split_verdict(self._finding(), verdict)
        self.assertNotIn("earlier_relation", clean)


class OutputTest(unittest.TestCase):
    def test_tracked_section_line(self):
        finding = _finding(title="Residue line")
        finding["fp"] = "abc123"
        finding["tracked_row"] = "X50"
        _payload_text, md = _payload([], tracked=[finding])
        self.assertIn("## Tracked in the backlog", md)
        self.assertIn("- Residue line (a.py:2) -> backlog X50", md)

    def test_reverses_with_tracked_root(self):
        finding = _finding(title="No bound now")
        finding["fp"] = "def456"
        finding["tracked_row"] = "X50"
        finding["reverses"] = [
            {"fp": "abc123", "title": "Add a bound", "review": "r1"}]
        _payload_text, md = _payload([finding])
        self.assertIn(
            "Reverses: the earlier pass's finding abc123 "
            "\"Add a bound\" (review r1); the asks conflict. "
            "Root: backlog X50.", md)

    def test_your_choice_is_counted_and_explained(self):
        finding = _finding(title="No bound now")
        finding["fp"] = "def456"
        finding["call"] = "your choice"
        finding["reverses"] = [
            {"fp": "abc123", "title": "Add a bound", "review": "r1"}]
        _payload_text, md = _payload([finding])
        self.assertIn("Proposed: 0 fix now, 0 lean, 0 separate task, "
                      "1 your choice\n", md)
        self.assertIn("Call: your choice", md)
        self.assertIn("keep one and decline the other", md)
        finding["call"] = "fix now"
        _payload_text, md = _payload([finding])
        self.assertIn("Proposed: 1 fix now, 0 lean, 0 separate task\n", md)
        self.assertNotIn("keep one and decline the other", md)

    def test_tracked_reverses_suffix(self):
        finding = _finding(title="Residue line")
        finding["fp"] = "def456"
        finding["tracked_row"] = "X50"
        finding["reverses"] = [
            {"fp": "abc123", "title": "Add a bound", "review": "r1"}]
        _payload_text, md = _payload([], tracked=[finding])
        self.assertIn(
            "- Residue line (a.py:2) -> backlog X50; "
            "reverses abc123, root backlog X50", md)

    def test_repeats_line(self):
        finding = _finding(title="Residue line")
        finding["fp"] = "def456"
        finding["repeats"] = [{"fp": "abc123", "title": "Add\na bound",
                               "review": "r1", "status": "declined"}]
        _payload_text, md = _payload([finding])
        self.assertIn(
            "Repeats: the earlier pass's finding abc123 \"Add a bound\" "
            "(review r1, declined); the same ask came back.", md)
        self.assertNotIn("Reverses:", md)

    def test_tracked_repeats_suffix(self):
        finding = _finding(title="Residue line")
        finding["fp"] = "def456"
        finding["tracked_row"] = "X50"
        finding["repeats"] = [
            {"fp": "abc123", "title": "Add a bound", "review": "r1",
             "status": "declined"}]
        _payload_text, md = _payload([], tracked=[finding])
        self.assertIn(
            "- Residue line (a.py:2) -> backlog X50; repeats abc123", md)

    def test_suppressed_line_names_the_declined_one_and_why(self):
        item = _finding(title="Reworded ask", line=59)
        item["fp"] = "new1"
        item["repeat_of_declined"] = {"fp": "old1", "title": "Old" + chr(10) + "ask",
                                      "review": "r1", "status": "declined"}
        item["declined_reason"] = "by design:" + chr(10) + "the cap is intended"
        scope = SimpleNamespace(
            files=[SimpleNamespace(path="a.py", added=1, deleted=0,
                                   status="modified", old_path="")],
            head_sha="h" * 40, base_sha="b" * 40, range_from="b" * 40,
            incremental=False)
        decision = SimpleNamespace(review=True, depth="deep", reason="r")
        payload = output_mod.build_payload(
            "rid1", scope, decision, [], [], [], [item], [], [],
            None, {"hunt": "?", "verify": "?"}, 1.0)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn(
            "- Reworded ask (a.py:59); repeats old1 \"Old ask\" (review r1); "
            "declined: by design: the cap is intended", md)

    def test_record_your_verdicts_line(self):
        finding = _finding(title="Residue line")
        finding["fp"] = "abc123"
        _payload_text, md = _payload([finding])
        self.assertIn("## Record your verdicts", md)
        self.assertIn(
            "rh feedback abc123 accept|decline|fixed "
            "--reason \"...\"   # Major: Residue line", md)


class FrontmatterQuoteGuardTest(unittest.TestCase):
    """Pin: every installed frontmatter value starting with ``[`` or ``{``.

    Green at the base by design: ``slash._render`` already quotes every
    value, so this guards the shape instead of pinning the change.
    """

    def setUp(self):
        self.shadow = Path(
            tempfile.mkdtemp(prefix="rh-test-b31-slash-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.shadow), True)
        self.cmds = Path(
            tempfile.mkdtemp(prefix="rh-test-b31-cmds-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.cmds), True)

    def test_bracket_values_are_quoted(self):
        conf_dir = self.shadow / ".radarhound"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "config.toml").write_text(
            'report_mode = "hound"  # mode help\n', encoding="utf-8")
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
        self.assertEqual(code, 0)
        checked = 0
        for path in sorted(self.cmds.glob("rh-*.md")):
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0].strip(), "---")
            end = next(
                index for index, line in enumerate(lines[1:], 1)
                if line.strip() == "---")
            for line in lines[1:end]:
                self.assertIn(":", line)
                _key, value = line.split(":", 1)
                value = value.strip()
                if value.startswith("[") or value.startswith("{"):
                    self.fail(
                        "%s frontmatter value not quoted: %s" % (path, line))
                checked += 1
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
