"""Round 1: merge_policy config, payload carry, and next-step header line."""

import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from tests.test_backlog_tracked import _payload


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


def _scope():
    return SimpleNamespace(
        files=[SimpleNamespace(
            path="a.py", added=1, deleted=0, status="modified",
            old_path="")],
        head_sha="h" * 40, base_sha="b" * 40, range_from="b" * 40,
        incremental=False)


def _finding(severity="Minor", verdict="CONFIRMED", **extra):
    finding = {
        "severity": severity,
        "category": "c",
        "file": "a.py",
        "line_start": 1,
        "line_end": 2,
        "title": "t",
        "body": "b",
        "trigger": "t",
        "evidence": [],
        "verdict": verdict,
    }
    finding.update(extra)
    return finding


def _render(payload):
    return output_mod.render_markdown(payload, [], _scope())


def _next_lines(text):
    return [line for line in text.splitlines() if line.startswith("Next:")]


class MergePolicyConfigTest(unittest.TestCase):
    def test_default_is_ask(self):
        self.assertEqual(config_mod.default_config().merge_policy, "ask")

    def test_clean_is_accepted(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-mn-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, 'merge_policy = "clean"\n')
        self.assertEqual(config_mod.load(repo).merge_policy, "clean")

    def test_bad_value_exits_2(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-mn-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, 'merge_policy = "always"\n')
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                config_mod.load(repo)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("merge_policy", err.getvalue())


class MergePolicyPayloadTest(unittest.TestCase):
    def test_payload_carries_merge_policy(self):
        scope = SimpleNamespace(
            files=[SimpleNamespace(
                path="a.py", added=1, deleted=0, status="modified",
                old_path="")],
            head_sha="h" * 40, base_sha="b" * 40,
            range_from="b" * 40, incremental=False)
        decision = SimpleNamespace(review=True, depth="deep", reason="r")
        payload = output_mod.build_payload(
            "rid1", scope, decision, [], [], [], [], [], [], None,
            {"hunt": "?", "verify": "?"}, 1.0, merge_policy="clean")
        self.assertEqual(payload["merge_policy"], "clean")
        plain = output_mod.build_payload(
            "rid1", scope, decision, [], [], [], [], [], [], None,
            {"hunt": "?", "verify": "?"}, 1.0)
        self.assertEqual(plain["merge_policy"], "ask")

    def test_cfg_merge_policy_reaches_payload_kwargs(self):
        cfg = config_mod.default_config()
        cfg.merge_policy = "clean"
        self.assertEqual(
            review_mod._budget_payload_kwargs(cfg)["merge_policy"], "clean")


class NextStepLineTest(unittest.TestCase):
    def test_no_next_line_under_ask(self):
        payload, _ = _payload([_finding()])
        text = _render(payload)
        self.assertEqual(_next_lines(text), [])
        self.assertNotIn("owner step", text)

    def test_clean_review_says_no_owner_step(self):
        payload, _ = _payload([_finding(severity="Minor")])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Next: clean review"))
        self.assertIn("needs no owner step", lines[0])
        self.assertIn("a deploy", lines[0])

    def test_major_finding_needs_owner_step(self):
        payload, _ = _payload([_finding(severity="Major")])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_unsure_finding_needs_owner_step(self):
        payload, _ = _payload(
            [_finding(severity="Minor", verdict="UNSURE", unsure=True)])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(lines, ["Next: owner step needed: 1 unsure finding."])

    def test_incomplete_review_needs_owner_step(self):
        payload, _ = _payload([_finding(severity="Minor")])
        payload["merge_policy"] = "clean"
        payload["status"] = "incomplete"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(lines, ["Next: owner step needed: the review is incomplete."])

    def test_no_findings_is_clean(self):
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Next: clean review"))
        self.assertIn("needs no owner step", lines[0])

    def test_changelog_mentions_264(self):
        root = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
        text = root.read_text(encoding="utf-8")
        self.assertIn("merge_policy", text)
        self.assertIn("#264", text)

    def test_pre_existing_major_does_not_block(self):
        payload, _ = _payload(
            [_finding(severity="Major", origin="pre-existing")])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Next: clean review"))

    def test_hidden_unsure_blocks(self):
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        payload["mode_hidden"] = [_finding(severity="Minor", unsure=True)]
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 unsure finding."])

    def test_carried_major_blocks(self):
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        payload["carried"] = [_finding(severity="Major")]
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_same_finding_in_two_lists_counts_once(self):
        finding = _finding(severity="Major")
        payload, _ = _payload([finding])
        payload["merge_policy"] = "clean"
        payload["still_open"] = [finding]
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_incremental_review_is_not_clean(self):
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        payload["incremental"] = True
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(lines, ["Next: owner step needed: only the range "
                                "since the last review was checked."])

    def test_changelog_mentions_hidden_unsure(self):
        root = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
        text = root.read_text(encoding="utf-8")
        self.assertIn("hidden unsure finding", text)

    def test_minor_does_not_hide_same_key_carried_major(self):
        payload, _ = _payload([_finding(severity="Minor")])
        payload["merge_policy"] = "clean"
        payload["carried"] = [_finding(severity="Major")]
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_odd_title_keeps_the_line(self):
        payload, _ = _payload(
            [_finding(severity="Major"),
             _finding(severity="Minor", title=["a"], unsure=True)])
        payload["merge_policy"] = "clean"
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Next: owner step needed:"))

    def test_grouped_still_open_counts_once(self):
        heads = [
            _finding(severity="Major", title="t1", group=1,
                     group_head=True),
            _finding(severity="Major", title="t2", group=1),
            _finding(severity="Major", title="t3", group=1),
        ]
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        payload["still_open"] = heads
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_still_open_alone_blocks(self):
        payload, _ = _payload([])
        payload["merge_policy"] = "clean"
        payload["still_open"] = [_finding(severity="Major")]
        text = _render(payload)
        lines = _next_lines(text)
        self.assertEqual(
            lines, ["Next: owner step needed: 1 Critical or Major finding."])

    def test_one_unsure_finding_in_two_lists_counts_once(self):
        payload, _ = _payload(
            [_finding(severity="Minor", verdict="UNSURE", unsure=True)])
        payload["merge_policy"] = "clean"
        payload["still_open"] = [
            _finding(severity="Minor", verdict="UNSURE", unsure=True)]
        self.assertEqual(
            output_mod.next_step_line(payload),
            "Next: owner step needed: 1 unsure finding.")

    def test_unsure_minor_does_not_hide_same_key_carried_major(self):
        payload, _ = _payload(
            [_finding(severity="Minor", verdict="UNSURE", unsure=True)])
        payload["merge_policy"] = "clean"
        payload["carried"] = [_finding(severity="Major")]
        self.assertEqual(
            _next_lines(_render(payload)),
            ["Next: owner step needed: 1 Critical or Major finding."])

    def test_unsure_minor_does_not_hide_same_key_still_open_major(self):
        payload, _ = _payload(
            [_finding(severity="Minor", verdict="UNSURE", unsure=True)])
        payload["merge_policy"] = "clean"
        payload["still_open"] = [_finding(severity="Major")]
        self.assertEqual(
            _next_lines(_render(payload)),
            ["Next: owner step needed: 1 Critical or Major finding."])

    def test_changelog_mentions_same_key_unsure_minor(self):
        root = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
        text = root.read_text(encoding="utf-8")
        self.assertIn(
            "an unsure Minor no longer hides a carried or still-open Major",
            " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()

