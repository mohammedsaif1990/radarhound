"""One call count in the whole report (#375).

The header, the Tokens line and the "Time by pass" table of a report
count the same engine calls: the ones of ``calls.jsonl``, the classifier
call on the changed docs included. Fake engines and temp repos only.
"""

import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import canary as canary_mod
from radarhound import config as config_mod
from radarhound import output as output_mod
from radarhound import resume as resume_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine

USAGE = {"input": 100, "output": 10, "cost_usd": 0.5}

ADR = ("# ADR 7\n## Decision\nWe must use sync.\nWe shall retry.\n"
       "We must not lose data.\n")

CONFIG = ('hunt_engines = ["fake"]\nverify_engine = "fake"\n'
          'classifier_engine = "fake"\n')


def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout.strip()


def _respond(kind):
    """Answer the classifier with ``kind`` and every other call with nothing."""
    def respond(task, workdir, tools, model, effort):
        for line in task.splitlines():
            if line.startswith("{") and '"excerpt"' in line:
                return json.dumps({"path": json.loads(line)["path"],
                                   "kind": kind, "why": "test"})
        return '{"done": true, "files_read": 1}'
    return respond


class CallTotalsTest(unittest.TestCase):
    ROWS = [{"pass": "hunt", "calls": 2, "seconds": 5.0},
            {"pass": "doctype", "calls": 1, "seconds": 0.5}]

    def test_the_log_counts_when_it_has_more_calls(self):
        self.assertEqual(output_mod.call_totals(2, 5.0, self.ROWS), (3, 5.5))

    def test_the_list_counts_when_the_log_is_short_or_unreadable(self):
        self.assertEqual(output_mod.call_totals(4, 9.0, self.ROWS), (4, 9.0))
        self.assertEqual(output_mod.call_totals(4, 9.0, None), (4, 9.0))
        self.assertEqual(
            output_mod.call_totals(1, 2.0, [None, {"calls": "x"}]), (1, 2.0))


class ReportCallCountTest(unittest.TestCase):
    def _repo(self, files, hunt_mode="sweep"):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-count-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        base = repo / ".radarhound"
        base.mkdir()
        (base / "config.toml").write_text(
            CONFIG + 'hunt_mode = "%s"\n' % hunt_mode, encoding="utf-8")
        (base / "canary.json").write_text(json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [], "seconds": 0.1,
            "help_excerpt": "", "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        (repo / ".gitignore").write_text(".radarhound/\n", encoding="utf-8")
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-m", "base")
        _git(repo, "checkout", "-b", "feat")
        for name, text in files.items():
            (repo / name).write_text(text, encoding="utf-8")
            _git(repo, "add", name)
        _git(repo, "commit", "-m", "change")
        return repo

    def _review(self, repo, kind="decision", **kwargs):
        engine = FakeEngine(responses=_respond(kind), usage=USAGE)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=repo, engines={"fake": engine}, **kwargs)
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        text = Path(info["md"]).read_text(encoding="utf-8")
        return payload, text, len(engine.calls)

    def _assert_one_number(self, payload, text, calls):
        header = re.search(r"^Files: .* Calls: (\d+)", text, re.M)
        tokens = re.search(r"\(usage on (\d+) of (\d+) calls\)", text)
        self.assertEqual(
            {"header": int(header.group(1)),
             "tokens": tokens and [int(n) for n in tokens.groups()],
             "table": sum(row["calls"] for row in payload["time_by_pass"])},
            {"header": calls, "tokens": [calls, calls], "table": calls})

    def test_the_header_counts_the_classifier_call(self):
        repo = self._repo({"code.py": "print('hi')\n", "adr.md": ADR})
        payload, text, calls = self._review(repo)
        self.assertIn("| doctype | 1 |", text)
        self._assert_one_number(payload, text, calls)

    def test_a_skipped_review_shows_the_classifier_call(self):
        repo = self._repo({"adr.md": ADR})
        payload, text, calls = self._review(repo, kind="prose")
        self.assertEqual((payload["status"], calls), ("skipped", 1))
        self._assert_one_number(payload, text, calls)

    def test_an_eval_review_counts_the_classifier_call(self):
        repo = self._repo({"code.py": "print('hi')\n", "adr.md": ADR})
        engine = FakeEngine(responses=_respond("decision"), usage=USAGE)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = review_mod.run_eval_review(
                repo, _git(repo, "rev-parse", "main"),
                _git(repo, "rev-parse", "HEAD"),
                config_mod.load(repo),
                engines={"fake": engine}, review_id="ev1")
        text = output_mod.render_markdown(
            result["payload"], result["chunks"], result["scope"])
        self._assert_one_number(result["payload"], text, len(engine.calls))

    def test_a_resumed_review_counts_the_calls_of_both_runs(self):
        repo = self._repo({"code.py": "print('hi')\n"}, hunt_mode="questions")
        head = _git(repo, "rev-parse", "HEAD")
        base = _git(repo, "rev-parse", "main")
        reviews = repo / ".radarhound" / "reviews"
        reviews.mkdir()
        # A report saved before the fix: its count leaves one call out.
        source = {
            "id": "20260102-000000-%s" % head[:7], "status": "incomplete",
            "hunt_mode": "questions", "head_sha": head, "base_sha": base,
            "range": "%s..%s" % (base, head), "range_from": base,
            "scope_choice": "auto", "incremental": False, "files": [],
            "decision": {"depth": "deep", "reason": "test"},
            "chunks": [{"files": ["code.py"], "diff_lines": 1}],
            "calls": {"count": 2, "seconds": 5.0},
            "time_by_pass": [{"pass": "ask", "calls": 3, "seconds": 5.5,
                              "minutes": 0.1}],
            "tokens": {"in": 300, "out": 30, "cache_read": 0,
                       "cache_write": 0, "cost_usd": 1.5,
                       "calls_with_usage": 3, "calls": 3},
            "questions": [{
                "q": "claim", "file": "code.py", "line": 1, "risk": 3,
                "lens": "", "look_at": [], "rule": "", "chunk": 1,
                "order": 0, "kept": True, "rank": 1, "dropped_reason": None,
                "probe_status": "failed", "probe_findings": 0,
                "no_defect_why": None, "source": "ask", "guard": None}],
            "findings": []}
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        payload, text, calls = self._review(repo, resume=True)
        self.assertGreater(calls, 0)
        self._assert_one_number(payload, text, 3 + calls)
        self.assertEqual(payload["tokens"]["in"], 300 + 100 * calls)
        self.assertEqual(payload["tokens"]["cost_usd"], 1.5 + 0.5 * calls)


class MergeTokensTest(unittest.TestCase):
    def test_a_run_without_usage_still_counts_its_calls(self):
        one = {"in": 5, "out": 1, "cache_read": 2, "cache_write": 0,
               "cost_usd": None, "calls_with_usage": 1, "calls": 1}
        self.assertEqual(resume_mod.merge_tokens(None, one, 4),
                         dict(one, calls=4))
        self.assertIsNone(resume_mod.merge_tokens(None, None, 4))


if __name__ == "__main__":
    unittest.main()
