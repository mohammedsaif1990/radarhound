"""B13: introduced-only on a push, pre-existing once per MR.

Part A (item 13): ``pre_existing`` config (``always``|``mr``|``never``),
``--pre-existing`` flag, the effective-value rule, the introduced-only
rule line in ask/probe/sweep tasks, the ``.radarhound/pre-existing.md``
file, and the report headers. Part B (item 12): ``state_key`` finding the
branch for a bare sha, and the wide-range guard refusing a range much
wider than the last review.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import config as config_mod
from radarhound import scope as scope_mod
from radarhound.engines.fake import FakeEngine
from radarhound.scope import ChangedFile


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True,
        text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError(
            "git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b13-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit(repo, name, content):
    (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD").strip()


def _chdir_init(repo):
    from radarhound.cli import main as _main
    old = Path.cwd()
    os.chdir(repo)
    try:
        _main(["init"])
    finally:
        os.chdir(old)


def _write_config_canary(repo, extra=""):
    (repo / ".radarhound" / "config.toml").write_text(
        'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
        'hunt_mode = "sweep"\n' + extra, encoding="utf-8")
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    entry = {"engine": "fake", "find": True, "write_blocked": True,
             "shell_blocked": True, "effort_names": [],
             "seconds": 0.1, "help_excerpt": "",
             "ts": "2026-01-01T00:00:00+00:00",
             "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"fake": entry}), encoding="utf-8")


def _empty_engines():
    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            return ""
        return '{"done": true, "files_read": 0}\n'
    return {"fake": FakeEngine(responses=respond)}


def _origin_engines(titles_origins):
    """Hunt emits one finding per title; verify marks origins per title."""
    hunt_lines = []
    for title, _origin, line in titles_origins:
        hunt_lines.append(json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": "a.py", "line_start": line, "line_end": line,
            "title": title, "body": "Body of %s." % title,
            "trigger": "Run it.", "evidence": ["a.py:%d" % line]}))
    hunt_lines.append('{"done": true, "files_read": 1}')
    hunt_text = "\n".join(hunt_lines)

    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            out = []
            for raw in task.splitlines():
                line = raw.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if "verdict" in obj or "done" in obj or "index" not in obj:
                    continue
                title = str(obj.get("title", ""))
                origin = "introduced"
                for want_title, want_origin, _l in titles_origins:
                    if want_title == title:
                        origin = want_origin
                out.append(json.dumps({
                    "index": obj.get("index"), "verdict": "CONFIRMED",
                    "why": "real", "evidence": ["a.py:1"],
                    "origin": origin}))
            return "\n".join(out)
        return hunt_text
    return {"fake": FakeEngine(responses=respond)}


def _read_state(repo):
    path = repo / ".radarhound" / "state.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _payload_of(info):
    return json.loads(Path(info["json"]).read_text(encoding="utf-8"))


def _store_titles(repo):
    path = repo / ".radarhound" / "findings.jsonl"
    if not path.exists():
        return []
    titles = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        titles.append(json.loads(line).get("title"))
    return titles


class ConfigB13Test(unittest.TestCase):
    def _repo_with(self, text):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b13-cfg-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        conf_dir = repo / ".radarhound"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "config.toml").write_text(text, encoding="utf-8")
        return repo

    def test_pre_existing_config(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.pre_existing, "mr")
        self.assertIn("pre_existing", config_mod._KNOWN_TYPES)
        import tomllib
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data.get("pre_existing"), "mr")
        for value in ("always", "mr", "never"):
            repo = self._repo_with('pre_existing = "%s"\n' % value)
            self.assertEqual(config_mod.load(repo).pre_existing, value)
        for bad in ('pre_existing = "sometimes"\n',
                    "pre_existing = true\n"):
            repo = self._repo_with(bad)
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as raised:
                    config_mod.load(repo)
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("pre_existing", err.getvalue())


class EffectiveB13Test(unittest.TestCase):
    def test_effective_value_table(self):
        cases = []
        for flag in (None, "on", "off"):
            for value in ("always", "mr", "never"):
                for incremental in (False, True):
                    if flag == "on":
                        want = True
                    elif flag == "off":
                        want = False
                    elif value == "always":
                        want = True
                    elif value == "never":
                        want = False
                    else:
                        want = not incremental
                    cases.append((flag, value, incremental, want))
        self.assertEqual(len(cases), 18)
        for flag, value, incremental, want in cases:
            with self.subTest(flag=flag, value=value,
                              incremental=incremental):
                self.assertEqual(
                    config_mod.effective_pre_existing_on(
                        flag, value, incremental),
                    want)


class TaskTextB13Test(unittest.TestCase):
    def _files(self):
        return [ChangedFile(path="a.py", added=2, deleted=0, status="M")]

    def test_rule_line_off_and_on(self):
        from radarhound.passes import hunt as hunt_mod
        from radarhound.passes import questions as qmod
        rule = qmod.INTRODUCED_ONLY_RULE
        self.assertIn("changed lines introduce", rule)
        rules_text = "## Project review rules\n\nbody\n"
        ask_off = qmod.build_ask_task(["a.py"], "diff", self._files(),
                                      rules_text=rules_text,
                                      pre_existing_on=False)
        self.assertIn(rule, ask_off)
        self.assertLess(ask_off.index("## Project review rules"),
                        ask_off.index(rule))
        self.assertLess(ask_off.index(rule),
                        ask_off.index("## Project lessons"))
        ask_on = qmod.build_ask_task(["a.py"], "diff", self._files(),
                                     rules_text=rules_text,
                                     pre_existing_on=True)
        self.assertNotIn(rule, ask_on)
        ask_default = qmod.build_ask_task(["a.py"], "diff", self._files(),
                                          rules_text=rules_text)
        self.assertNotIn(rule, ask_default)
        question = {"q": "c", "file": "a.py", "line": 1, "lens": "",
                    "look_at": []}
        probe_off = qmod.build_probe_task(question, ["a.py"], "diff",
                                          self._files(),
                                          rules_text=rules_text,
                                          pre_existing_on=False)
        self.assertIn(rule, probe_off)
        probe_on = qmod.build_probe_task(question, ["a.py"], "diff",
                                         self._files(),
                                         rules_text=rules_text,
                                         pre_existing_on=True)
        self.assertNotIn(rule, probe_on)
        group_off = qmod.build_group_probe_task(
            [question, dict(question)], ["a.py"], "diff", self._files(),
            rules_text=rules_text, pre_existing_on=False)
        self.assertIn(rule, group_off)
        group_on = qmod.build_group_probe_task(
            [question, dict(question)], ["a.py"], "diff", self._files(),
            rules_text=rules_text, pre_existing_on=True)
        self.assertNotIn(rule, group_on)
        sweep_off = hunt_mod.build_task(["a.py"], "diff", self._files(),
                                        rules_text=rules_text,
                                        pre_existing_on=False)
        self.assertIn(rule, sweep_off)
        self.assertLess(sweep_off.index("## Project review rules"),
                        sweep_off.index(rule))
        self.assertLess(sweep_off.index(rule),
                        sweep_off.index("## Project lessons"))
        sweep_on = hunt_mod.build_task(["a.py"], "diff", self._files(),
                                       rules_text=rules_text,
                                       pre_existing_on=True)
        self.assertNotIn(rule, sweep_on)


class OffModeB13Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def test_off_filters_store_and_report_but_keeps_file(self):
        from radarhound.review import run_review
        # a.py exists before the change, which edits only line 1, so line
        # 5 is old code (in a new file every line would be new).
        _commit(self.repo, "a.py", "l0\nl2\nl3\nl4\nl5\nl6\n")
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "a.py", "l1\nl2\nl3\nl4\nl5\nl6\n")
        engines = _origin_engines([
            ("New bug in new code", "introduced", 1),
            ("Old bug in old code", "pre-existing", 5),
        ])
        info = run_review(repo=self.repo, base="main", head="feat",
                          pre_existing="off", engines=engines)
        payload = _payload_of(info)
        self.assertEqual([item["title"] for item in payload["findings"]],
                         ["New bug in new code"])
        titles = _store_titles(self.repo)
        self.assertIn("New bug in new code", titles)
        self.assertNotIn("Old bug in old code", titles)
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Pre-existing: off (mr)", md)
        self.assertIn("Scope: auto (merge-base, key feat)", md)
        self.assertIn("New bug in new code", md)
        self.assertNotIn("Old bug in old code", md)
        pre_path = self.repo / ".radarhound" / "pre-existing.md"
        self.assertTrue(pre_path.is_file())
        before = pre_path.read_text(encoding="utf-8")
        self.assertIn("## %s (" % info["id"], before)
        self.assertIn("Old bug in old code", before)
        self.assertIn("Trigger: Run it.", before)
        self.assertIn("Verdict: CONFIRMED", before)
        self.assertIn("fp: ", before)
        # A new commit, so the second run is a review (#203: no new
        # commits exits 4).
        _commit(self.repo, "c.py", "c = 1\n")
        again = run_review(repo=self.repo, base="main", head="feat",
                           pre_existing="off", engines=engines)
        md2 = Path(again["md"]).read_text(encoding="utf-8")
        self.assertIn("Scope: auto (incremental from", md2)
        self.assertIn("key feat", md2)
        after = pre_path.read_text(encoding="utf-8")
        self.assertEqual(before, after)
        sections = [line for line in after.splitlines()
                    if line.startswith("## ")]
        self.assertEqual(len(sections), 1)


class OnModeB13Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def test_on_reports_one_line_and_writes_file(self):
        from radarhound.review import run_review
        # As above: line 5 of a.py is old code, line 1 is the change.
        _commit(self.repo, "a.py", "l0\nl2\nl3\nl4\nl5\nl6\n")
        _git(self.repo, "checkout", "-b", "feat")
        _commit(self.repo, "a.py", "l1\nl2\nl3\nl4\nl5\nl6\n")
        engines = _origin_engines([("Old bug in old code",
                                    "pre-existing", 5)])
        info = run_review(repo=self.repo, base="main", head="feat",
                          engines=engines)
        payload = _payload_of(info)
        self.assertEqual([item["title"] for item in payload["findings"]],
                         ["Old bug in old code"])
        self.assertIn("Old bug in old code", _store_titles(self.repo))
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Pre-existing: on (mr)", md)
        major_section = md.split("## Major", 1)[1].split("## Minor", 1)[0]
        self.assertNotIn("Old bug in old code", major_section)
        pre_section = md.split(
            "## Pre-existing (not from this change)", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertIn("- Major: Old bug in old code (a.py:5)", pre_section)
        self.assertIn("Full text: .radarhound/pre-existing.md",
                      pre_section)
        pre_path = self.repo / ".radarhound" / "pre-existing.md"
        self.assertTrue(pre_path.is_file())
        text = pre_path.read_text(encoding="utf-8")
        self.assertIn("## %s (" % info["id"], text)
        self.assertIn("Old bug in old code", text)


class PreExistingFileB13Test(unittest.TestCase):
    def test_group_rule_and_dedupe(self):
        from radarhound import review as review_mod
        root = Path(tempfile.mkdtemp(prefix="rh-test-b13-pre-")).resolve()
        self.addCleanup(shutil.rmtree, str(root), True)
        (root / ".radarhound").mkdir(parents=True, exist_ok=True)
        snap = root / "snap"
        snap.mkdir()
        (snap / "a.py").write_text("one\ntwo\n", encoding="utf-8")
        mixed = [{
            "group": 1, "group_head": True, "severity": "Major",
            "title": "New head", "file": "a.py", "line_start": 1,
            "trigger": "t", "verdict": "CONFIRMED",
            "origin": "introduced", "fp": "a" * 16,
            "also": [{"file": "a.py", "line_start": 2,
                      "title": "Old tail", "severity": "Minor",
                      "origin": "pre-existing"}],
        }, {
            "group": 1, "group_head": False, "severity": "Minor",
            "title": "Old tail", "file": "a.py", "line_start": 2,
            "origin": "pre-existing", "fp": "b" * 16,
        }]
        self.assertEqual(
            review_mod.append_pre_existing_md(
                root, "r1", "x..y", mixed, snap), 0)
        self.assertFalse(
            (root / ".radarhound" / "pre-existing.md").exists())
        whole = [{
            "group": 2, "group_head": True, "severity": "Major",
            "title": "Old head", "file": "a.py", "line_start": 1,
            "trigger": "t", "verdict": "CONFIRMED",
            "origin": "pre-existing", "fp": "c" * 16,
            "also": [{"file": "a.py", "line_start": 2,
                      "title": "Old tail", "severity": "Minor",
                      "origin": "pre-existing"}],
        }]
        self.assertEqual(
            review_mod.append_pre_existing_md(
                root, "r1", "x..y", whole, snap), 1)
        text = (root / ".radarhound" / "pre-existing.md").read_text(
            encoding="utf-8")
        self.assertIn("## r1 (x..y)", text)
        self.assertIn("Old head", text)
        self.assertIn("Also: Minor a.py:2 Old tail (pre-existing)", text)
        self.assertEqual(
            review_mod.append_pre_existing_md(
                root, "r2", "x..z", whole, snap), 0)
        single = [{"severity": "Minor", "title": "Old single",
                   "file": "a.py", "line_start": 2, "trigger": "t",
                   "verdict": "CONFIRMED", "origin": "pre-existing"}]
        self.assertEqual(
            review_mod.append_pre_existing_md(
                root, "r3", "x..w", single, snap), 1)
        self.assertEqual(
            review_mod.append_pre_existing_md(
                root, "r4", "x..v", single, snap), 0)


class StateKeyB13Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_bare_sha_branches(self):
        _git(self.repo, "checkout", "-b", "feat")
        sha = _commit(self.repo, "a.py", "print('a')\n")
        self.assertEqual(scope_mod.state_key(self.repo, sha, sha), "feat")
        _commit(self.repo, "b.py", "print('b')\n")
        dangling = _commit(self.repo, "c.py", "print('c')\n")
        _git(self.repo, "reset", "--hard", "HEAD~1")
        self.assertEqual(scope_mod.state_key(self.repo, dangling, dangling),
                         dangling)
        _git(self.repo, "branch", "second", sha)
        self.assertEqual(scope_mod.state_key(self.repo, sha, sha), "second")
        _git(self.repo, "branch", "third", sha)
        self.assertEqual(scope_mod.state_key(self.repo, sha, sha), sha)

    def test_a_tag_of_the_same_name_does_not_change_the_key(self):
        _git(self.repo, "checkout", "-b", "feat")
        sha = _commit(self.repo, "a.py", "print('a')\n")
        _git(self.repo, "update-ref", "refs/remotes/origin/feat", sha)
        _git(self.repo, "tag", "v1")
        names = {"HEAD": "feat", "refs/heads/feat": "feat",
                 "refs/remotes/origin/feat": "origin/feat", "v1": "tags/v1"}
        for tagged in (False, True):
            if tagged:
                _git(self.repo, "tag", "feat")
                _git(self.repo, "tag", "origin/feat")
                # A review of the tag must not move the branch's entry.
                names["refs/tags/feat"] = "tags/feat"
            for head, key in names.items():
                with self.subTest(head=head, tagged=tagged):
                    self.assertEqual(
                        scope_mod.state_key(self.repo, head, sha), key)

    def test_branch_wins_and_names_key(self):
        from radarhound.review import run_review
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        _git(self.repo, "checkout", "-b", "feat")
        sha = _commit(self.repo, "a.py", "print('a')\n")
        info = run_review(repo=self.repo, base="main", head=sha,
                          branch="custom", engines=_empty_engines())
        self.assertEqual(_read_state(self.repo).get("custom"), sha)
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Scope: auto (merge-base, key custom)", md)


class WideRangeB13Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def test_guard_and_escapes(self):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", "feat")
        for number in range(10):
            _commit(self.repo, "f%02d.py" % number,
                    "print(%d)\n" % number)
        head_one = _git(self.repo, "rev-parse", "HEAD").strip()
        first = run_review(repo=self.repo, base="main", head="feat",
                           engines=_empty_engines())
        for number in range(2):
            _commit(self.repo, "g%d.py" % number, "print('g%d')\n" % number)
        (self.repo / ".radarhound" / "state.json").unlink()
        engines = _empty_engines()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, base="main", head="feat",
                           engines=engines)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "radarhound: the range from the merge-base has 12 files, "
            "but 2 changed since the review of %s (%s); pass --base %s "
            "to review only those, or --scope mr for the whole MR" % (
                head_one[:7], first["id"], head_one[:7]),
            err.getvalue())
        self.assertEqual(engines["fake"].calls, [])
        based = run_review(repo=self.repo, base=head_one, head="feat",
                           engines=_empty_engines())
        self.assertIsNotNone(based["scope"])
        (self.repo / ".radarhound" / "state.json").unlink()
        scoped = run_review(repo=self.repo, base="main", head="feat",
                            scope_choice="mr", engines=_empty_engines())
        self.assertFalse(scoped["scope"].incremental)
        fresh = _make_repo()
        self.addCleanup(shutil.rmtree, str(fresh), True)
        _chdir_init(fresh)
        _write_config_canary(fresh)
        _git(fresh, "checkout", "-b", "feat")
        _commit(fresh, "a.py", "print('a')\n")
        no_payload = run_review(repo=fresh, base="main", head="feat",
                                engines=_empty_engines())
        self.assertIsNotNone(no_payload["scope"])


class WideRangeOtherBranchTest(unittest.TestCase):
    """#60: the refusal exits 2 from the command line, and never names
    another branch's review as the base."""

    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)

    def _ten_then_two(self, first_branch):
        from radarhound.review import run_review
        _git(self.repo, "checkout", "-b", first_branch)
        for number in range(10):
            _commit(self.repo, "f%02d.py" % number, "print(%d)\n" % number)
        first = run_review(repo=self.repo, base="main", head=first_branch,
                           engines=_empty_engines())
        return first

    def test_another_branchs_review_is_not_suggested(self):
        from radarhound.review import run_review
        self._ten_then_two("other")
        # feat starts from other (other's work merged in), then adds two.
        _git(self.repo, "checkout", "-b", "feat")
        for number in range(2):
            _commit(self.repo, "g%d.py" % number, "print('g%d')\n" % number)
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines())
        self.assertNotIn("changed since the review of", err.getvalue())
        self.assertIsNotNone(info["scope"])

    def test_own_review_still_counts_after_main_is_merged_in(self):
        from radarhound.review import run_review
        self._ten_then_two("feat")
        _git(self.repo, "checkout", "main")
        _commit(self.repo, "m.py", "print('m')\n")
        _git(self.repo, "checkout", "feat")
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        for number in range(2):
            _commit(self.repo, "g%d.py" % number, "print('g%d')\n" % number)
        (self.repo / ".radarhound" / "state.json").unlink()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                run_review(repo=self.repo, base="main", head="feat",
                           engines=_empty_engines())
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("changed since the review of", err.getvalue())

    def test_the_refusal_exits_2_from_the_command_line(self):
        self._ten_then_two("feat")
        for number in range(2):
            _commit(self.repo, "g%d.py" % number, "print('g%d')\n" % number)
        (self.repo / ".radarhound" / "state.json").unlink()
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-m", "radarhound.cli", "review", "--base",
             "main", "--head", "feat", "--no-fetch"],
            cwd=str(self.repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("changed since the review of", proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")


class CliB13Test(unittest.TestCase):
    def test_pre_existing_flag(self):
        from radarhound.cli import build_parser
        args = build_parser().parse_args(["review"])
        self.assertIsNone(getattr(args, "pre_existing", None))
        args = build_parser().parse_args(["review", "--pre-existing",
                                          "off"])
        self.assertEqual(args.pre_existing, "off")
        args = build_parser().parse_args(["review", "--pre-existing", "on"])
        self.assertEqual(args.pre_existing, "on")


if __name__ == "__main__":
    unittest.main()
