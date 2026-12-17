"""B18: history docs are never a finding source; doc findings fold.

``history_globs`` marks docs that record past rounds (audit briefs,
judges, reports, sparks). They are never reviewed and never a finding
source; doc findings fold into one line in "## Tests and docs".
"""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import router as router_mod
from radarhound.doctype import Verdict
from radarhound.router import Decision
from radarhound.scope import ChangedFile, Scope


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(
            "git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b18-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feat")
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "head change")
    return repo


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


def _history_cfg(**overrides):
    cfg = config_mod.default_config()
    cfg.docs_globs = ["**/*.md", "**/*.txt", "docs/**",
                      "**/CHANGELOG*"]
    cfg.history_globs = ["audit/**"]
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _finding(path, kind, severity="Minor", title="t", **extra):
    finding = {
        "file": path,
        "kind": kind,
        "severity": severity,
        "severity_raw": severity,
        "line_start": 1,
        "line_end": 1,
        "title": title,
        "body": "b",
        "trigger": "x",
        "evidence": [],
        "verdict": "",
        "origin": "mr",
        "also": [],
    }
    finding.update(extra)
    return finding


def _payload(findings, **overrides):
    scope = Scope(
        base_sha="base",
        head_sha="head",
        range_from="base",
        files=[ChangedFile(path="app.py", added=2, deleted=0,
                           status="M")],
        incremental=False,
    )
    decision = Decision(review=True, depth="light", reason="r")
    payload = output_mod.build_payload(
        "r1", scope, decision, [], findings, [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 0.0)
    payload.update(overrides)
    return payload, scope


class HistoryGlobsConfigTest(unittest.TestCase):
    def test_defaults_to_empty(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.history_globs, [])

    def test_parses_from_toml_as_list(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b18-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _write_config(repo, 'history_globs = ["audit/**"]\n')
        cfg = config_mod.load(repo)
        self.assertEqual(cfg.history_globs, ["audit/**"])

    def test_type_map_and_template(self):
        import tomllib

        self.assertEqual(config_mod._KNOWN_TYPES["history_globs"],
                         "strlist")
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["history_globs"], [])


class IsHistoryDocTest(unittest.TestCase):
    def test_matching_path_true(self):
        cfg = _history_cfg()
        self.assertTrue(
            router_mod.is_history_doc("audit/brief_app_r1.md", cfg))

    def test_non_matching_path_false(self):
        cfg = _history_cfg()
        self.assertFalse(router_mod.is_history_doc("src/app.py", cfg))

    def test_empty_globs_false(self):
        cfg = _history_cfg(history_globs=[])
        self.assertFalse(
            router_mod.is_history_doc("audit/brief_app_r1.md", cfg))

    def test_missing_attr_false(self):
        class _Cfg:
            pass

        self.assertFalse(
            router_mod.is_history_doc("audit/brief_app_r1.md", _Cfg()))

    def test_is_reviewed_doc_false_with_all(self):
        cfg = _history_cfg(review_docs="all")
        self.assertFalse(
            router_mod.is_reviewed_doc("audit/brief_app_r1.md", cfg))

    def test_is_reviewed_doc_false_with_decision_verdict(self):
        cfg = _history_cfg(review_docs="auto")
        verdicts = {"audit/brief_app_r1.md": Verdict(
            kind="decision", score=3, signals=["normative"],
            by="signals", why="classifier")}
        self.assertFalse(router_mod.is_reviewed_doc(
            "audit/brief_app_r1.md", cfg, verdicts))

    def test_non_history_doc_still_reviewed_with_all(self):
        cfg = _history_cfg(review_docs="all")
        self.assertTrue(router_mod.is_reviewed_doc("plan.md", cfg))


class ClassifyHistoryDocsTest(unittest.TestCase):
    def test_history_prose_never_sent_to_classifier(self):
        from radarhound import review as review_mod

        root = Path(
            tempfile.mkdtemp(prefix="rh-test-b18-cls-")).resolve()
        self.addCleanup(shutil.rmtree, str(root), True)
        cfg = _history_cfg()
        cfg.classifier_engine = "claude"
        cfg.classifier_breaker = False
        scope = Scope(
            base_sha="base",
            head_sha="head",
            range_from="base",
            files=[ChangedFile(path="audit/report_x.md", added=5,
                               deleted=0, status="M"),
                   ChangedFile(path="plan.md", added=5, deleted=0,
                               status="M")],
            incremental=False,
        )

        seen_tasks = []

        class _RaisingEngine:
            def run(self, task, work_base, tools, model, effort,
                    task_name):
                seen_tasks.append(task)
                raise RuntimeError("classifier boom")

        engines = {"claude": _RaisingEngine()}
        calls_file = root / "calls.jsonl"
        with mock.patch(
                "radarhound.canary.engine_ok",
                lambda *args, **kwargs: (True, "")):
            with mock.patch(
                    "radarhound.doctype.signals",
                    return_value=(3, ["normative"])):
                verdicts = review_mod._classify_changed_docs(
                    root, scope, cfg, engines, str(calls_file), "t1")

        history = verdicts["audit/report_x.md"]
        self.assertEqual(history.kind, "prose")
        self.assertEqual(history.by, "history")
        self.assertIn("history_globs", history.why)
        other = verdicts["plan.md"]
        self.assertEqual(other.kind, "decision")
        self.assertEqual(other.by, "fail-open")
        joined = "\n".join(seen_tasks)
        self.assertIn("plan.md", joined)
        self.assertNotIn("audit/report_x.md", joined)


class DropHistoryFindingsTest(unittest.TestCase):
    def test_drops_only_history_doc_findings(self):
        from radarhound import review as review_mod

        cfg = _history_cfg()
        history = _finding("audit/report_x.md", "doc")
        code = _finding("app.py", "code")
        kept, dropped = review_mod._drop_history_findings(
            [history, code], cfg)
        self.assertEqual(kept, [code])
        self.assertEqual(dropped, 1)

    def test_empty_globs_drop_nothing(self):
        from radarhound import review as review_mod

        cfg = _history_cfg(history_globs=[])
        findings = [_finding("audit/report_x.md", "doc"),
                    _finding("app.py", "code")]
        kept, dropped = review_mod._drop_history_findings(
            findings, cfg)
        self.assertEqual(kept, findings)
        self.assertEqual(dropped, 0)

    def test_non_docs_path_matching_glob_is_kept(self):
        from radarhound import review as review_mod

        cfg = _history_cfg()
        code = _finding("audit/app.py", "code")
        kept, dropped = review_mod._drop_history_findings([code], cfg)
        self.assertEqual(kept, [code])
        self.assertEqual(dropped, 0)


class FilterOrderTest(unittest.TestCase):
    def _fake_repo(self):
        from radarhound.cli import main as cli_main
        from radarhound import canary as canary_mod
        from radarhound.engines.fake import FakeEngine

        repo = _make_repo()
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.assertEqual(cli_main(["init"]), 0)
        _write_config(
            repo,
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n'
            'history_globs = ["audit/**"]\n',
        )
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        from radarhound import engines as engines_mod

        engines_mod.register(
            "fake", FakeEngine(responses={"*": "plain prose, no json"}))
        self.addCleanup(engines_mod.unregister, "fake")
        return repo

    def test_filter_runs_before_pre_existing_append(self):
        from radarhound import review as review_mod
        from radarhound.passes import verify as verify_mod

        self._fake_repo()
        order = []
        orig_drop = review_mod._drop_history_findings
        orig_append = review_mod.append_pre_existing_md

        def rec_drop(findings, cfg):
            order.append("filter")
            return orig_drop(findings, cfg)

        def rec_append(root, review_id, range_str, findings, snapshot):
            order.append("append")
            return orig_append(root, review_id, range_str, findings,
                               snapshot)

        history = _finding("audit/report_x.md", "doc",
                           title="history wording")
        with mock.patch.object(
                verify_mod, "run_verify",
                return_value=([history], [], [])):
            with mock.patch.object(
                    review_mod, "_drop_history_findings",
                    side_effect=rec_drop):
                with mock.patch.object(
                        review_mod, "append_pre_existing_md",
                        side_effect=rec_append):
                    with redirect_stdout(io.StringIO()):
                        with redirect_stderr(io.StringIO()):
                            info = review_mod.run_review()
        self.assertEqual(order, ["filter", "append"])
        self.assertEqual(info["history_dropped"], 1)
        self.assertEqual(info["findings"], [])


class HistoryHeaderTest(unittest.TestCase):
    def test_header_present_when_dropped(self):
        payload, scope = _payload([], history_dropped=2)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn(
            "History docs: 2 finding(s) dropped (history_globs)", md)

    def test_header_absent_when_zero(self):
        payload, scope = _payload([], history_dropped=0)
        md = output_mod.render_markdown(payload, [], scope)
        self.assertNotIn("History docs:", md)


class DocFoldTest(unittest.TestCase):
    def test_major_doc_counts_under_major(self):
        # #42: a serious doc finding (a claim the code contradicts) is in
        # the severity headings, not folded away as lowest priority.
        payload, scope = _payload(
            [_finding("notes/plan.md", "doc", severity="Major",
                      title="DocClaimContradictsCode")])
        md = output_mod.render_markdown(payload, [], scope)
        major_section = md.split("## Major\n", 1)[1].split(
            "## Minor", 1)[0]
        self.assertIn("DocClaimContradictsCode", major_section)
        tests_docs = md.split("## Tests and docs\n", 1)[1].split(
            "## Still open", 1)[0]
        self.assertEqual(tests_docs.strip(), "(none)")
        self.assertNotIn("lowest priority", md)

    def test_pre_existing_major_doc_goes_to_pre_existing(self):
        payload, scope = _payload(
            [_finding("notes/plan.md", "doc", severity="Major",
                      title="OldDocClaim", origin="pre-existing")])
        md = output_mod.render_markdown(payload, [], scope)
        major_section = md.split("## Major\n", 1)[1].split(
            "## Minor", 1)[0]
        self.assertNotIn("OldDocClaim", major_section)
        pre = md.split("## Pre-existing (not from this change)", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertIn("OldDocClaim", pre)
        # Listed once: not under Tests and docs, and not in the count of
        # pre-existing findings left there.
        tests_docs = md.split("## Tests and docs\n", 1)[1].split(
            "## Still open", 1)[0]
        self.assertEqual(tests_docs.strip(), "(none)")
        self.assertNotIn("under Tests and docs", pre)

    def test_critical_doc_counts_under_critical(self):
        payload, scope = _payload(
            [_finding("notes/plan.md", "doc", severity="Critical",
                      title="DocSaysNoAuthNeeded")])
        md = output_mod.render_markdown(payload, [], scope)
        critical = md.split("## Critical\n", 1)[1].split("## Major", 1)[0]
        self.assertIn("DocSaysNoAuthNeeded", critical)

    def test_two_docs_and_one_test_fold(self):
        test = _finding("t_test.py", "test", title="TestHead")
        doc1 = _finding("d1.md", "doc", title="DocOne",
                        also=[{"severity": "Minor"}, {"severity": "Minor"}])
        doc2 = _finding("d2.md", "doc", title="DocTwo",
                        origin="pre-existing")
        payload, scope = _payload([test, doc1, doc2])
        md = output_mod.render_markdown(payload, [], scope)
        section = md.split("## Tests and docs\n", 1)[1]
        lines = [line for line in section.splitlines() if line.strip()]
        self.assertEqual(lines[0], "- Minor t_test.py:1 TestHead")
        self.assertEqual(
            lines[1],
            "- doc: 2 Minor doc mismatch(es)")
        self.assertEqual(lines[2],
                         "  - Minor d1.md:1 DocOne (+2 similar)")
        self.assertEqual(
            lines[3],
            "  - Minor d2.md:1 DocTwo (pre-existing)")

    def test_one_doc_still_uses_fold_line(self):
        payload, scope = _payload(
            [_finding("d1.md", "doc", title="SoloDoc")])
        md = output_mod.render_markdown(payload, [], scope)
        section = md.split("## Tests and docs\n", 1)[1]
        lines = [line for line in section.splitlines() if line.strip()]
        self.assertEqual(
            lines[0],
            "- doc: 1 Minor doc mismatch(es)")
        self.assertEqual(lines[1], "  - Minor d1.md:1 SoloDoc")


class FollowerCountsTest(unittest.TestCase):
    def test_findings_and_docs_counts(self):
        from radarhound import follow as follow_mod

        repo = Path(
            tempfile.mkdtemp(prefix="rh-test-b18-fol-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = [
            _finding("app.py", "code", title="c"),
            _finding("t_test.py", "test", title="t"),
            _finding("d1.md", "doc", title="d1"),
            _finding("d2.md", "doc", title="d2"),
        ]

        def stub_review(**kwargs):
            return {"status": "ok", "findings": findings, "md": "m"}

        def fake_run(argv, cwd=None, env=None, timeout=None):
            from radarhound.gitutil import GitError

            if argv[0] == "config":
                raise GitError("unset")
            if argv[0] == "symbolic-ref":
                return "main\n"
            if argv[0] == "rev-parse":
                if argv[-1].startswith("refs/tags/"):
                    raise GitError("no such tag")
                return "abc1234\n"
            if argv[0] == "fetch":
                return ""
            if argv[0] == "merge-base":
                return ""
            raise AssertionError("unexpected git call %r" % (argv,))

        out = io.StringIO()
        with mock.patch("radarhound.gitutil.run",
                        side_effect=fake_run):
            code = follow_mod.run_follow(
                repo=str(repo), source="origin", branch="feat",
                once=True, review_fn=stub_review,
                sleep_fn=lambda seconds: None,
                now_fn=lambda: 0.0, out=out)
        self.assertEqual(code, 0)
        self.assertIn("findings=2 docs=2", out.getvalue())


if __name__ == "__main__":
    unittest.main()
