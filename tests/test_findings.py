"""Findings store: fingerprints, suppress, fixed, regression."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import findings as findings_mod
from radarhound import output as output_mod


def _finding(title="Null value written to store", line=2):
    return {
        "severity": "Critical",
        "category": "state bookkeeping",
        "file": "a.py",
        "line_start": line,
        "line_end": line + 1,
        "title": title,
        "body": "It writes None.",
        "trigger": "Save None.",
        "evidence": ["a.py:2"],
        "verdict": "CONFIRMED",
    }


class FindingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-findings-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.store = self.tmp / "findings.jsonl"
        (self.tmp / "a.py").write_text(
            "one\ntwo target\nthree\n", encoding="utf-8")

    def test_fingerprint_stable_and_hex(self):
        fp1 = findings_mod.fingerprint(
            "a.py", "Null Value Written!", "two target")
        fp2 = findings_mod.fingerprint(
            "a.py", "null value written", "two target")
        self.assertEqual(fp1, fp2)
        self.assertEqual(len(fp1), 16)
        int(fp1, 16)
        other = findings_mod.fingerprint(
            "a.py", "Null Value Written!", "other line")
        self.assertNotEqual(fp1, other)

    def test_new_finding_opened(self):
        out = findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        self.assertEqual(len(out["findings"]), 1)
        self.assertEqual(out["suppressed"], [])
        self.assertEqual(out["still_open"], [])
        store = findings_mod.load_store(self.store)
        self.assertEqual(len(store), 1)
        record = next(iter(store.values()))
        self.assertEqual(record["status"], "open")
        self.assertEqual(record["first_review"], "r1")
        self.assertEqual(record["history"], [{"review": "r1",
                                              "event": "raised"}])

    def test_declined_suppressed(self):
        first = findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        fp = first["findings"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[fp]["status"] = "declined"
        findings_mod.save_store(self.store, store)
        out = findings_mod.apply_review(
            self.store, "r2", [_finding(line=2)], ["a.py"], self.tmp)
        self.assertEqual(out["findings"], [])
        self.assertEqual(len(out["suppressed"]), 1)
        self.assertEqual(out["still_open"], [])
        store = findings_mod.load_store(self.store)
        self.assertEqual(store[fp]["status"], "declined")
        self.assertEqual(store[fp]["history"][-1]["event"], "suppressed")

    def test_open_shown_as_still_open(self):
        findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        out = findings_mod.apply_review(
            self.store, "r2", [_finding(line=2)], ["a.py"], self.tmp)
        self.assertEqual(len(out["findings"]), 1)
        self.assertEqual(len(out["still_open"]), 1)
        self.assertNotIn("regression", out["findings"][0])

    def test_accepted_reraised_as_regression(self):
        first = findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        fp = first["findings"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[fp]["status"] = "accepted"
        findings_mod.save_store(self.store, store)
        out = findings_mod.apply_review(
            self.store, "r3", [_finding(line=2)], ["a.py"], self.tmp)
        self.assertEqual(len(out["findings"]), 1)
        self.assertTrue(out["findings"][0]["regression"])

    def test_anchor_removed_marks_fixed(self):
        findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        (self.tmp / "a.py").write_text("one\nthree\n", encoding="utf-8")
        out = findings_mod.apply_review(
            self.store, "r2", [], ["a.py"], self.tmp)
        self.assertEqual(out["findings"], [])
        store = findings_mod.load_store(self.store)
        record = next(iter(store.values()))
        self.assertEqual(record["status"], "fixed")
        self.assertEqual(record["history"][-1]["event"], "fixed")

    def test_an_accepted_finding_is_marked_fixed_too(self):
        first = findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        fp = first["findings"][0]["fp"]
        store = findings_mod.load_store(self.store)
        store[fp]["status"] = "accepted"
        findings_mod.save_store(self.store, store)
        for text, status in (("one\nchanged\ntwo target\n", "accepted"),
                             ("one\nthree\n", "fixed")):
            with self.subTest(status):
                (self.tmp / "a.py").write_text(text, encoding="utf-8")
                findings_mod.apply_review(
                    self.store, "r2", [], ["a.py"], self.tmp)
                self.assertEqual(
                    findings_mod.load_store(self.store)[fp]["status"], status)

    def test_an_accepted_finding_is_carried_until_it_is_fixed(self):
        first = findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        fp = first["findings"][0]["fp"]
        for status, count in (("open", 1), ("accepted", 1), ("fixed", 0),
                              ("declined", 0)):
            with self.subTest(status):
                store = findings_mod.load_store(self.store)
                store[fp]["status"] = status
                findings_mod.save_store(self.store, store)
                carried = findings_mod.apply_review(
                    self.store, "r2", [], ["b.py"], self.tmp,
                    carry_from={"r1"})["carried"]
                self.assertEqual(len(carried), count)
                self.assertEqual(
                    ["accepted, not fixed yet" in output_mod.carried_note(
                        item) for item in carried],
                    [status == "accepted"] * count)

    def test_anchor_kept_stays_open(self):
        findings_mod.apply_review(
            self.store, "r1", [_finding(line=2)], ["a.py"], self.tmp)
        (self.tmp / "a.py").write_text(
            "one\nchanged\ntwo target\n", encoding="utf-8")
        findings_mod.apply_review(self.store, "r2", [], ["a.py"], self.tmp)
        store = findings_mod.load_store(self.store)
        record = next(iter(store.values()))
        self.assertEqual(record["status"], "open")


if __name__ == "__main__":
    unittest.main()
