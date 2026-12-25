"""`rh review --engine PASS=ENGINE` (#90): another engine for one review.

Fake engines and temp repos only.
"""

import io
import json
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import cli
from radarhound import config as config_mod
from radarhound import enginechoice
from radarhound import eval as eval_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine

FINDING = json.dumps({
    "file": "code.py", "line_start": 1, "line_end": 1, "severity": "Major",
    "title": "Wrong sum", "body": "The sum is wrong.",
    "trigger": "Call add with 1 and 2.", "evidence": ["code.py:1"]})
DONE = json.dumps({"done": True, "files_read": 1})


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout.strip()


class ParseTest(unittest.TestCase):
    def test_each_pass_gets_its_engine(self):
        self.assertEqual(
            enginechoice.parse(["verify=codex", "hunt = claude"]),
            {"verify": "codex", "hunt": "claude"})
        self.assertEqual(enginechoice.parse(None), {})

    def test_other_texts_end_the_run(self):
        for items, said in (
                (["codex"], "'codex' is not PASS=ENGINE"),
                (["verify="], "'verify=' is not PASS=ENGINE"),
                (["distill=codex"], "a pass of hunt, verify, ask, triage"),
                (["verify=a", "verify=b"], "the pass verify is given twice")):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as end:
                enginechoice.parse(items)
            self.assertEqual(end.exception.code, 2)
            self.assertIn(said, err.getvalue())


class ProfileTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="rh-test-profile-")
        self.addCleanup(shutil.rmtree, root, True)
        self.root = Path(root).resolve()
        (self.root / ".radarhound").mkdir()
        (self.root / ".radarhound" / "config.toml").write_text(
            '[engine_profiles]\nline = "codex"\n'
            '[engine_profiles.cross]\nverify = "codex"\nhunt = "claude"\n'
            '[engine_profiles.typo]\nverfy = "codex"\n'
            "[engine_profiles.number]\nverify = 3\n"
            "[engine_profiles.empty]\n"
            '[engine_profiles.blank]\nverify = ""\n', encoding="utf-8")
        self.cfg = config_mod.load(self.root)

    def test_a_profile_names_several_passes_and_engine_wins(self):
        both = {"verify": "codex", "hunt": "claude"}
        self.assertEqual(
            enginechoice.with_profile(self.cfg, "cross", {}), both)
        self.assertEqual(
            enginechoice.with_profile(self.cfg, "cross", {"hunt": "agy"}),
            {"verify": "codex", "hunt": "agy"})
        self.assertEqual(
            enginechoice.with_profile(self.cfg, None, {"hunt": "agy"}),
            {"hunt": "agy"})
        # The profile in the config is not changed by a run.
        self.assertEqual(self.cfg.engine_profiles["cross"], both)

    def test_a_profile_that_says_nothing_usable_ends_the_run(self):
        shape = ("must name an engine for one or more of the passes "
                 "hunt, verify")
        for name, said in (
                ("other", "no profile 'other' in the config, which has: "
                          "line, cross, typo, number, empty, blank"),
                ("", "no profile '' in the config"),
                ("typo", "[engine_profiles.typo] " + shape),
                ("number", "[engine_profiles.number] " + shape),
                ("empty", "[engine_profiles.empty] " + shape),
                ("line", "[engine_profiles.line] " + shape),
                ("blank", "[engine_profiles.blank] " + shape)):
            err = io.StringIO()
            with self.subTest(name=name), redirect_stderr(err), \
                    self.assertRaises(SystemExit) as end:
                enginechoice.with_profile(self.cfg, name, {})
            self.assertEqual(end.exception.code, 2)
            self.assertIn("radarhound: --profile: " + said, err.getvalue())
        for value in ({}, "cross"):
            self.cfg.engine_profiles = value
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                enginechoice.with_profile(self.cfg, "cross", {})
            self.assertIn("no profile 'cross' in the config, which has: none",
                          err.getvalue())

    def test_review_and_eval_take_a_profile(self):
        for args, module, name in (
                (["review"], review_mod, "run_review"),
                (["eval", "key.json"], eval_mod, "run_eval")):
            seen = {}

            def run(*_args, **kwargs):
                seen.update(kwargs)
                raise SystemExit(3)

            with self.subTest(command=args[0]), \
                    mock.patch.object(module, name, run), \
                    mock.patch.object(cli, "_repo_root", lambda: self.root), \
                    redirect_stderr(io.StringIO()):
                try:
                    cli.main(args + ["--profile", "cross",
                                     "--engine", "hunt=agy"])
                except SystemExit:
                    pass
                self.assertEqual(seen["engine_choice"],
                                 {"verify": "codex", "hunt": "agy"})

    def test_a_wrong_profile_ends_the_command_before_the_run(self):
        for args, module, name in (
                (["review"], review_mod, "run_review"),
                (["eval", "key.json"], eval_mod, "run_eval")):
            with self.subTest(command=args[0]), \
                    mock.patch.object(module, name) as run, \
                    mock.patch.object(cli, "_repo_root", lambda: self.root), \
                    redirect_stderr(io.StringIO()):
                try:
                    code = cli.main(args + ["--profile", "typo"])
                except SystemExit as exc:
                    code = exc.code
                self.assertEqual((code, run.called), (2, False))

    def test_the_new_config_file_shows_a_profile(self):
        text = config_mod.DEFAULT_TOML
        shown = text[text.index("# [engine_profiles.cross]"):]
        self.cfg.engine_profiles = tomllib.loads(
            shown.split("\n\n")[0].replace("# ", ""))["engine_profiles"]
        self.assertEqual(
            enginechoice.with_profile(self.cfg, "cross", {}),
            {"hunt": "claude", "verify": "codex"})

    def test_a_resumed_review_takes_no_profile(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as end:
            cli.main(["review", "--resume", "--profile", "cross"])
        self.assertEqual(end.exception.code, 2)
        self.assertIn("--resume cannot be used with --profile",
                      err.getvalue())


class EngineChoiceTest(unittest.TestCase):
    def setUp(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-choice-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.repo = repo
        self.engines = {name: FakeEngine(responses=self._answer)
                        for name in ("one", "two")}
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        self.base = repo / ".radarhound"
        self.base.mkdir()
        (self.base / "config.toml").write_text(
            'hunt_engines = ["one"]\nverify_engine = "one"\n'
            'classifier_engine = "one"\nask_engine = "one"\n'
            'triage_engine = ""\nhunt_mode = "sweep"\n', encoding="utf-8")
        self._canary("one", "two")
        (repo / ".gitignore").write_text(".radarhound/\n", encoding="utf-8")
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-m", "base")
        _git(repo, "checkout", "-b", "feat")
        (repo / "code.py").write_text("print(1 - 2)\n", encoding="utf-8")
        _git(repo, "add", "code.py")
        _git(repo, "commit", "-m", "change")

    def _canary(self, *names):
        entry = {"find": True, "write_blocked": True, "shell_blocked": True,
                 "effort_names": [],
                 "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}
        (self.base / "canary.json").write_text(
            json.dumps({name: dict(entry, engine=name) for name in names}),
            encoding="utf-8")

    @staticmethod
    def _answer(task, workdir, tools, model, effort):
        return FINDING + "\n" + DONE

    def _review(self, choice, **kwargs):
        """The info of a review, what it said on stderr, and its exit code."""
        err = io.StringIO()
        info, code = None, 0
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            try:
                info = review_mod.run_review(
                    repo=self.repo, engines=self.engines,
                    engine_choice=choice, **kwargs)
            except SystemExit as exc:
                code = exc.code
        return info, err.getvalue(), code

    def _calls(self):
        return {name: len(engine.calls)
                for name, engine in self.engines.items()}

    def test_the_chosen_engine_runs_its_pass_and_the_report_says_so(self):
        info, _err, code = self._review({"hunt": "two"})
        self.assertEqual(code, 0)
        self.assertGreater(self._calls()["two"], 0)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["engines"]["hunt"], "two")
        self.assertEqual(payload["engines"]["verify"], "one")
        self.assertEqual(payload["engine_choice"], {"hunt": "two"})
        self.assertIn(
            "Engine note: chosen on the command line for this review: "
            "hunt=two",
            Path(info["md"]).read_text(encoding="utf-8"))
        self.assertIn('hunt_engines = ["one"]',
                      (self.base / "config.toml").read_text(encoding="utf-8"))

    def test_an_engine_that_cannot_run_ends_the_review_unpaid(self):
        self._canary("one")
        for step in ("hunt", "verify", "classifier"):
            _info, err, code = self._review({step: "two"})
            self.assertEqual(code, 3)
            self.assertIn("engine 'two' has no canary entry", err)
        _info, err, code = self._review({"verify": "nobody"})
        self.assertEqual(code, 2)
        self.assertIn("verify=nobody: unknown engine", err)
        self.assertEqual(self._calls(), {"one": 0, "two": 0})

    def test_every_pass_sets_its_own_key(self):
        cfg = config_mod.load(self.repo)
        enginechoice.use(self.repo, cfg, dict.fromkeys(
            enginechoice.KEYS, "two"), "questions", self.engines)
        self.assertEqual(cfg.hunt_engines, ["two"])
        self.assertEqual(
            [cfg.verify_engine, cfg.ask_engine, cfg.triage_engine,
             cfg.classifier_engine], ["two"] * 4)

    def test_ask_and_triage_need_the_questions_mode(self):
        for step in ("ask", "triage"):
            _info, err, code = self._review({step: "two"})
            self.assertEqual(code, 2)
            self.assertIn("the pass %s runs only with --hunt-mode questions"
                          % step, err)
        self.assertEqual(self._calls(), {"one": 0, "two": 0})

    def test_a_failed_call_of_the_chosen_ask_engine_is_not_swapped(self):
        self.engines["two"].responses = lambda *args: ""
        info, _err, _code = self._review({"ask": "two"},
                                         hunt_mode="questions")
        self.assertEqual(self._calls()["one"], 0)
        self.assertGreater(self._calls()["two"], 0)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["status"], "incomplete")
        # The ask engine of the config is replaced, as before.
        config = self.base / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            'ask_engine = "one"', 'ask_engine = "two"'), encoding="utf-8")
        self._review(None, hunt_mode="questions", again=True)
        self.assertGreater(self._calls()["one"], 0)

    def test_a_failed_call_of_the_chosen_classifier_is_not_swapped(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "plan.md").write_text(
            "# Plan: the sum must be right.", encoding="utf-8")
        _git(self.repo, "add", "docs")
        _git(self.repo, "commit", "-m", "plan")
        down = mock.Mock(side_effect=RuntimeError("no quota"))
        self.engines["two"].responses = down
        info, _err, _code = self._review({"classifier": "two"})
        down.assert_called_once()
        text = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Classifier: fake failed", text)
        self.assertNotIn("classified on one instead", text)

    def test_a_choice_read_from_a_file_is_checked(self):
        cfg = config_mod.load(self.repo)
        for choice in (["hunt=two"], "hunt=two", {"distill": "two"},
                       {"hunt": ["two"]}, {"hunt": None}):
            with self.subTest(choice=choice):
                err = io.StringIO()
                with redirect_stderr(err), \
                        self.assertRaises(SystemExit) as raised:
                    enginechoice.use(self.repo, cfg, choice, "questions",
                                     self.engines)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("is no choice of engines", err.getvalue())

    def test_a_resumed_review_keeps_the_engines_of_its_first_part(self):
        head = _git(self.repo, "rev-parse", "HEAD")
        base = _git(self.repo, "rev-parse", "main")
        source = {
            "id": "20260102-000000-%s" % head[:7], "status": "incomplete",
            "hunt_mode": "questions", "head_sha": head, "base_sha": base,
            "range": "%s..%s" % (base, head), "range_from": base,
            "scope_choice": "auto", "incremental": False, "files": [],
            "decision": {"depth": "deep", "reason": "test"},
            "chunks": [{"files": ["code.py"], "diff_lines": 1}],
            "engines": {"hunt": "two", "verify": "one", "ask": "two"},
            "engine_choice": {"hunt": "two", "ask": "two"},
            "questions": [{
                "q": "claim", "file": "code.py", "line": 1, "risk": 3,
                "lens": "", "look_at": [], "rule": "", "chunk": 1,
                "order": 0, "kept": True, "rank": 1, "dropped_reason": None,
                "probe_status": "failed", "probe_findings": 0,
                "no_defect_why": None, "source": "ask", "guard": None}],
            "findings": []}
        (self.base / "reviews").mkdir()
        (self.base / "reviews" / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        _info, err, code = self._review({"hunt": "one"}, resume=True)
        self.assertEqual(code, 2)
        self.assertIn("--resume cannot be used with --engine", err)
        info, _err, code = self._review(None, resume=True)
        self.assertEqual(code, 0)
        self.assertGreater(self._calls()["two"], 0)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["engine_choice"],
                         {"hunt": "two", "ask": "two"})

    def test_the_command_line_hands_the_choice_on(self):
        seen = {}

        def run_review(**kwargs):
            seen.update(kwargs)
            raise SystemExit(3)

        with mock.patch.object(review_mod, "run_review", run_review), \
                redirect_stderr(io.StringIO()), \
                redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.main(["review", "--engine", "verify=codex",
                      "--engine", "hunt=claude"])
        self.assertEqual(seen["engine_choice"],
                         {"verify": "codex", "hunt": "claude"})


if __name__ == "__main__":
    unittest.main()
