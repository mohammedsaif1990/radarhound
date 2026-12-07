"""An engine without a passing canary entry does not end a review (#24),
and a step that ran on another engine is said again at the end (#33)."""

import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import engines as engines_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine

from tests.test_init_discovery import _commit, _git, _make_repo, _pass_entry


def _cfg(classifier="claude", hunt=("fake",)):
    return SimpleNamespace(classifier_engine=classifier,
                           hunt_engines=list(hunt))


class ResolveClassifierTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeEngine(responses={"*": ""})
        self.entries = {"fake": _pass_entry("fake", self.fake)}
        self.injected = {"fake": self.fake}

    def test_configured_engine_with_a_passing_canary_is_used(self):
        notes = []
        name = review_mod._resolve_classifier_engine(
            _cfg(classifier="fake"), self.entries, self.injected, notes)
        self.assertEqual(name, "fake")
        self.assertEqual(notes, [])

    def test_missing_entry_falls_back_to_a_hunt_engine(self):
        notes = []
        with redirect_stderr(io.StringIO()):
            name = review_mod._resolve_classifier_engine(
                _cfg(), self.entries, self.injected, notes)
        self.assertEqual(name, "fake")
        self.assertEqual(len(notes), 1)
        self.assertIn("classifier_engine 'claude' not usable", notes[0])
        self.assertIn("rh canary claude", notes[0])
        self.assertIn("classifying on fake", notes[0])

    def test_no_usable_engine_fails_open(self):
        notes = []
        with redirect_stderr(io.StringIO()):
            name = review_mod._resolve_classifier_engine(
                _cfg(), {}, self.injected, notes)
        self.assertIsNone(name)
        self.assertIn("so docs were sorted by their signals alone",
                      notes[0])

    def test_docs_classifier_without_engine_fails_open(self):
        verdicts = {}

        def _decide(pairs, cfg, getter, **kwargs):
            with self.assertRaises(RuntimeError):
                getter()
            verdicts["called"] = True
            return {}

        scope = SimpleNamespace(
            files=[SimpleNamespace(path="plan.md")], head_sha="0" * 40)
        with mock.patch("radarhound.doctype.decide", _decide), \
                mock.patch("radarhound.gitutil.run", return_value="# Plan\n"):
            review_mod._classify_changed_docs(
                Path("."), scope, SimpleNamespace(
                    review_agent_docs=False, review_docs="auto",
                    docs_globs=["*.md"], history_globs=[]),
                {}, "calls.jsonl", "t1", classifier=lambda: None)
        self.assertTrue(verdicts.get("called"))


class ConfigSetWarnsTest(unittest.TestCase):
    def test_engine_without_canary_is_named(self):
        from radarhound.cli import _warn_engine_without_canary

        err = io.StringIO()
        with mock.patch.object(canary_mod, "read_canary", return_value={}), \
                mock.patch("radarhound.config.load",
                           return_value=SimpleNamespace(engines={})), \
                redirect_stderr(err):
            _warn_engine_without_canary(Path("."), "ask_engine", "claude-opus")
            _warn_engine_without_canary(Path("."), "max_minutes", 5)
        self.assertEqual(err.getvalue().count("rh canary claude-opus"), 1)
        self.assertNotIn("max_minutes", err.getvalue())

    def test_configured_engines_lists_each_once(self):
        cfg = SimpleNamespace(
            hunt_engines=["claude", "codex"], verify_engine="claude",
            ask_engine="claude-opus", triage_engine="claude-opus",
            classifier_engine="")
        self.assertEqual(canary_mod.configured_engines(cfg),
                         ["claude", "codex", "claude-opus"])


class ReviewWithoutClassifierCanaryTest(unittest.TestCase):
    def test_review_runs_and_repeats_the_note_at_the_end(self):
        from radarhound.cli import main

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n",
                       "plan.md": "# Plan\n\nThe API must return 404.\n"})
        fake = FakeEngine(responses={"*": ""})
        engines_mod.register("fake", fake)
        self.addCleanup(engines_mod.unregister, "fake")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\nclassifier_engine = "claude"\n',
            encoding="utf-8")
        # No canary entry for "claude": before, the review ended here
        # with exit 3.
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake)}), encoding="utf-8")
        err = io.StringIO()
        with mock.patch("radarhound.doctype.signals",
                        return_value=(3, ["normative"])), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            info = review_mod.run_review(repo=repo, engines={"fake": fake})
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        notes = payload.get("engine_notes") or []
        self.assertTrue(any("classifying on fake" in note for note in notes),
                        notes)
        tail = err.getvalue().strip().splitlines()[-3:]
        self.assertTrue(any(line.startswith("radarhound: engine note: "
                                            "classifier_engine 'claude'")
                            for line in tail), tail)
        report = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Engine note: classifier_engine 'claude'", report)


class CanaryKeepsGoingTest(unittest.TestCase):
    def test_an_engine_that_cannot_start_fails_and_the_rest_are_saved(self):
        import tempfile

        root = Path(tempfile.mkdtemp(prefix="rh-test-canary-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        good = {"engine": "good", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": []}

        def _check(engine, **kwargs):
            if engine == "bad-engine":
                raise RuntimeError("codex: not found on PATH")
            return dict(good)

        with mock.patch.object(canary_mod, "check_engine", _check),                 redirect_stdout(io.StringIO()) as out:
            results = canary_mod.run_canary(
                root, ["bad", "good"],
                engines={"bad": "bad-engine", "good": "good-engine"},
                cfg=SimpleNamespace(canary_timeout_s=5))
        self.assertFalse(results["bad"]["find"])
        self.assertIn("not found", results["bad"]["error"])
        self.assertIn("bad: FAIL (codex: not found on PATH)", out.getvalue())
        saved = canary_mod.read_canary(root)
        self.assertTrue(saved["good"]["find"])
        self.assertIn("bad", saved)

    def test_a_blank_classifier_engine_means_claude(self):
        cfg = SimpleNamespace(hunt_engines=["codex"], verify_engine="codex",
                              ask_engine="", triage_engine="",
                              classifier_engine="")
        self.assertEqual(canary_mod.configured_engines(cfg),
                         ["codex", "claude"])
        from radarhound.cli import _warn_engine_without_canary

        err = io.StringIO()
        with mock.patch.object(canary_mod, "read_canary", return_value={}),                 mock.patch("radarhound.config.load",
                           return_value=SimpleNamespace(engines={})),                 redirect_stderr(err):
            _warn_engine_without_canary(Path("."), "classifier_engine", "")
            _warn_engine_without_canary(Path("."), "triage_engine", "")
        self.assertEqual(err.getvalue().count("rh canary"), 1)
        self.assertIn("rh canary claude", err.getvalue())


class PostedCommentNotesTest(unittest.TestCase):
    def test_engine_notes_are_in_the_posted_comment(self):
        from radarhound import github as github_mod

        note = ("classifier_engine 'claude' not usable (missing entry); "
                "classifying on fake")
        for status in ("reviewed", "skipped"):
            body = github_mod.comment_body(
                {"id": "r1", "range": "a..b", "status": status,
                 "findings": [], "engine_notes": [note],
                 "decision": {"reason": "skipped: docs only"}})
            self.assertIn("- Engine note: " + note, body)
        body = github_mod.comment_body(
            {"id": "r1", "range": "a..b", "findings": []})
        self.assertNotIn("Engine note", body)


if __name__ == "__main__":
    unittest.main()
