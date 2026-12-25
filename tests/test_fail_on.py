"""#8: ``rh review --fail-on`` turns a finding into exit code 6."""

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import cli


def _finding(fp, severity="Major", **more):
    item = {"fp": fp, "severity": severity, "file": "a.py", "line_start": 3,
            "title": "Title of " + fp, "kind": "code", "origin": "new"}
    item.update(more)
    return item


class FailOnTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-fail-on-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.reviews = self.root / ".radarhound" / "reviews"
        self.reviews.mkdir(parents=True)

    def _save(self, review_id="r2", findings=(), **more):
        payload = {"id": review_id, "branch": "feat", "incremental": False,
                   "findings": list(findings)}
        payload.update(more)
        path = self.reviews / (review_id + ".json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def _store(self, **statuses):
        (self.root / ".radarhound" / "findings.jsonl").write_text(
            "".join(json.dumps({"fp": fp, "status": status}) + "\n"
                    for fp, status in statuses.items()), encoding="utf-8")

    def _run(self, path, *args, **info):
        result = {"status": "reviewed", "failed_calls": 0,
                  "json": str(path) if path else None}
        result.update(info)
        err = io.StringIO()
        with mock.patch("radarhound.review.run_review",
                        return_value=result), \
                mock.patch("radarhound.cli._maybe_refresh_page"), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cli.main(["review", *args])
        return code, err.getvalue()

    def test_a_finding_at_or_above_the_level_exits_6(self):
        for severity, codes in (("Critical", (6, 6, 6)), ("Major", (0, 6, 6)),
                                ("Minor", (0, 0, 6))):
            path = self._save(findings=[_finding("f1", severity)])
            for level, code in zip(("critical", "major", "minor"), codes):
                with self.subTest(severity=severity, level=level):
                    self.assertEqual(
                        self._run(path, "--fail-on", level)[0], code)

    def test_without_the_option_nothing_changes(self):
        path = self._save(findings=[_finding("f1", "Critical")])
        self.assertEqual(self._run(path), (0, ""))

    def test_the_blocking_findings_are_named(self):
        path = self._save(findings=[_finding("f1"),
                                    _finding("f2", "Critical")])
        self.assertEqual(
            self._run(path, "--fail-on", "major")[1],
            "radarhound: --fail-on major: 2 findings block:\n"
            "  Critical a.py:3 Title of f2 [f2]\n"
            "  Major a.py:3 Title of f1 [f1]\n")

    def test_which_findings_count(self):
        pre = {"origin": "pre-existing"}
        for name, more, code in (
                ("hidden by scout mode", {"mode_hidden": [_finding("f1")]}, 6),
                ("raised before, still there",
                 {"still_open": [_finding("f1")]}, 6),
                ("in the backlog", {"tracked": [_finding("f1")]}, 0),
                ("suppressed", {"suppressed": [_finding("f1")]}, 0),
                ("pre-existing", {"findings": [_finding("f1", **pre)]}, 0),
                ("a test finding", {"findings": [_finding(
                    "f1", "Minor", kind="test", severity_raw="Major")]}, 6)):
            with self.subTest(name):
                path = self._save(**more)
                self.assertEqual(
                    self._run(path, "--fail-on", "major")[0], code)

    def test_a_group_counts_once(self):
        path = self._save(findings=[
            _finding("f1", group=1, group_head=True, group_severity="Major",
                     also=[{"origin": "new"}]),
            _finding("f2", group=1, group_head=False)])
        self.assertIn("1 finding blocks:",
                      self._run(path, "--fail-on", "major")[1])
        self._store(f1="declined", f2="open")
        code, err = self._run(path, "--fail-on", "major")
        self.assertEqual(code, 6)
        self.assertIn("[f2]", err)
        self.assertNotIn("[f1]", err)

    def test_a_declined_finding_does_not_count(self):
        path = self._save(findings=[_finding("f1")])
        for status, code in (("open", 6), ("accepted", 6), ("declined", 0)):
            with self.subTest(status):
                self._store(f1=status)
                self.assertEqual(
                    self._run(path, "--fail-on", "major")[0], code)

    def test_a_review_of_the_newest_commits_keeps_what_is_open(self):
        self._save("r1", [_finding("f1"), _finding("f2"), _finding("f3")])
        self._save("r0", [_finding("f4")], branch="other")
        self._store(f1="open", f2="fixed", f3="declined", f4="open")
        path = self._save("r2", incremental=True)
        code, err = self._run(path, "--fail-on", "major")
        self.assertEqual(code, 6)
        self.assertEqual(
            err, "radarhound: --fail-on major: 1 finding blocks:\n"
                 "  Major a.py:3 Title of f1 [f1] (open since review r1)\n")
        path = self._save("r2", incremental=False)
        self.assertEqual(self._run(path, "--fail-on", "major")[0], 0)

    def test_an_accepted_finding_blocks_until_it_is_fixed(self):
        self._save("r1", [_finding("f1")])
        path = self._save("r2", incremental=True)
        for status, code in (("open", 6), ("accepted", 6), ("fixed", 0),
                             ("declined", 0)):
            with self.subTest(status):
                self._store(f1=status)
                self.assertEqual(
                    self._run(path, "--fail-on", "major")[0], code)

    def test_a_blocking_finding_wins_over_exit_1(self):
        blocked = self._save("r1", [_finding("f1")])
        clean = self._save("r2")
        failed = {"failed_calls": 1,
                  "calls": [{"stage": "triage", "failed": True}]}
        for info in (failed, {"status": "incomplete"},
                     {"post_error": "HTTP 403"}):
            with self.subTest(info=info):
                self.assertEqual(self._run(
                    blocked, "--fail-on", "major", **info)[0], 6)
                self.assertEqual(self._run(
                    clean, "--fail-on", "major", **info)[0], 1)
        self.assertNotIn("the exit code is 1", self._run(
            blocked, "--fail-on", "major", **failed)[1])

    def test_an_unreadable_report_is_no_pass(self):
        path = self._save()
        path.write_text("{", encoding="utf-8")
        code, err = self._run(path, "--fail-on", "major")
        self.assertEqual(code, 1)
        self.assertIn("--fail-on major: the report could not be read", err)

    def test_json_of_another_shape_is_no_pass(self):
        for name, findings in (
                ("no list", 5),
                ("a list as fp", [dict(_finding("f1"), fp=["f1"])]),
                ("a list as group", [
                    _finding("f1", group=[1], group_head=True)])):
            with self.subTest(name):
                path = self._save()
                path.write_text(json.dumps(
                    {"id": "r2", "findings": findings}), encoding="utf-8")
                code, err = self._run(path, "--fail-on", "major")
                self.assertEqual(code, 1)
                self.assertIn("the report could not be read", err)

    def test_a_broken_earlier_report_is_no_pass(self):
        path = self._save("r2", incremental=True)
        for text in ("{", "[]", json.dumps({"branch": "feat", "findings": [
                dict(_finding("f0"), fp=["f0"])]})):
            with self.subTest(text):
                broken = self.reviews / "r0.json"
                broken.write_text(text, encoding="utf-8")
                code, err = self._run(path, "--fail-on", "major")
                self.assertEqual(code, 1)
                self.assertIn("the earlier report %s could not be read"
                              % broken, err)
        self._save("r1", [_finding("f1")])
        self.assertEqual(self._run(path, "--fail-on", "major")[0], 6)
        full = self._save("r2")
        self.assertEqual(self._run(full, "--fail-on", "major"), (0, ""))

    def test_a_broken_store_hides_nothing_and_is_named(self):
        self._save("r1", [_finding("f1")])
        # A damaged line is only skipped (#415); a folder cannot be read.
        (self.root / ".radarhound" / "findings.jsonl").mkdir()
        path = self._save("r2", [_finding("f2")], incremental=True)
        code, err = self._run(path, "--fail-on", "major")
        self.assertEqual(code, 6)
        self.assertIn("2 findings block:", err)
        self.assertIn("findings.jsonl could not be read, so declined and "
                      "fixed findings count too", err)
        # A full review counts a fixed finding that it raised again anyway.
        full = self._save("r3", [_finding("f3")])
        self.assertIn("could not be read, so declined findings count too",
                      self._run(full, "--fail-on", "major")[1])

    def test_a_dry_run_has_nothing_to_block(self):
        self.assertEqual(
            self._run(None, "--dry-run", "--fail-on", "minor"), (0, ""))


if __name__ == "__main__":
    unittest.main()
