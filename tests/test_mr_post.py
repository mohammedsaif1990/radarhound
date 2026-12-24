"""Review --mr/--post: diff_refs range, missing head, one note (B3)."""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from radarhound.cli import main
from radarhound.engines.fake import FakeEngine


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-mrpost-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-b", "feat-mr")
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "feat change")
    head = _git(repo, "rev-parse", "HEAD").strip()
    return repo, base, head


class FakeGlab:
    """Fake GlabClient: MR fetch, discussions and one posted note."""

    def __init__(self, mr_data):
        self.mr_data = mr_data
        self.paths = []
        self.posted = []

    def api(self, path, method="GET", fields=None):
        self.paths.append(path)
        if path == "user":
            return {"username": "reviewer"}
        if method == "POST":
            self.posted.append(fields["body"])
            return {"id": 1}
        if "/notes" in path:
            return []
        if "merge_requests/10" in path and "discussions" not in path:
            return dict(self.mr_data)
        if "discussions" in path:
            match = re.search(r"[?&]page=(\d+)", path)
            if match is not None and int(match.group(1)) >= 1:
                # Single short page: no pagination loop.
                if int(match.group(1)) == 1:
                    return []
                return []
            return []
        raise AssertionError("unexpected path: %s" % path)


def _canary(repo):
    from radarhound import canary as _canary_mod
    from radarhound.engines.fake import FakeEngine as _Fake
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"fake": {
            "engine": "fake", "find": True, "write_blocked": True,
            "shell_blocked": True, "effort_names": [],
            "seconds": 0.1, "help_excerpt": "",
            "ts": "2026-01-01T00:00:00+00:00",
            "cmd_hash": _canary_mod.engine_cmd_hash(_Fake())}}),
        encoding="utf-8")


def _engines():
    hunt_answer = "\n".join([
        json.dumps({
            "severity": "Major", "category": "state bookkeeping",
            "file": "app.py", "line_start": 1, "line_end": 1,
            "title": "Wrong print", "body": "Prints the wrong number.",
            "trigger": "Run it.", "evidence": ["app.py:1"],
        }),
        '{"done": true, "files_read": 1}',
    ])
    verify_answer = json.dumps({
        "index": 0, "verdict": "CONFIRMED",
        "why": "yes", "evidence": ["app.py:1"]})

    def respond(task, workdir, tools, model, effort):
        if task.startswith("## Findings under review"):
            return verify_answer
        return hunt_answer

    return {"fake": FakeEngine(responses=respond)}


class MrPostTest(unittest.TestCase):
    def setUp(self):
        self.repo, self.base, self.head = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)
        self.assertEqual(main(["init"]), 0)
        (self.repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n'
            'gitlab_project = "group/sub"\n',
            encoding="utf-8")
        _canary(self.repo)

    def _mr_data(self, head=None):
        return {
            "source_branch": "feat-mr",
            "diff_refs": {
                "base_sha": self.base,
                "start_sha": self.base,
                "head_sha": head or self.head,
            },
        }

    def test_diff_refs_drive_range(self):
        from radarhound.review import run_review

        client = FakeGlab(self._mr_data())
        info = run_review(repo=self.repo, mr=10, client=client,
                          engines=_engines())
        self.assertEqual(info["mr"], 10)
        self.assertEqual(info["scope"].head_sha, self.head)
        self.assertEqual(info["scope"].range_from, self.base)
        payload = json.loads(Path(info["json"]).read_text(
            encoding="utf-8"))
        self.assertEqual(payload["branch"], "feat-mr")
        self.assertTrue(any(
            "group%2Fsub" in path for path in client.paths))

    def test_missing_head_exits_2(self):
        from radarhound.review import run_review

        missing = "0" * 40
        client = FakeGlab(self._mr_data(head=missing))
        with self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, mr=10, client=client,
                       engines=_engines())
        self.assertEqual(raised.exception.code, 2)

    def test_mr_conflicts_with_base(self):
        from radarhound.review import run_review

        client = FakeGlab(self._mr_data())
        with self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, mr=10, base="main",
                       client=client, engines=_engines())
        self.assertEqual(raised.exception.code, 2)

    def test_post_without_mr_exits_2(self):
        from radarhound.review import run_review

        with self.assertRaises(SystemExit) as raised:
            run_review(repo=self.repo, post=True, engines=_engines())
        self.assertEqual(raised.exception.code, 2)

    def test_post_writes_one_note(self):
        from radarhound.review import run_review

        client = FakeGlab(self._mr_data())
        out = io.StringIO()
        with redirect_stdout(out):
            info = run_review(repo=self.repo, mr=10, post=True,
                              client=client, engines=_engines())
        self.assertNotIn("DRY-RUN", out.getvalue())
        self.assertEqual(len(client.posted), 1)
        self.assertIn("Wrong print", client.posted[0])
        self.assertIn("<!-- radarhound fp=", client.posted[0])
        self.assertIsNone(info["post_error"])
        self.assertIn("diff_refs", info)


if __name__ == "__main__":
    unittest.main()
