"""#359: the report header names the ref given as the head and its commit."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from radarhound import canary as canary_mod
from radarhound import engines as engines_mod
from radarhound import output as output_mod
from radarhound.cli import main as cli_main
from radarhound.chunking import Chunk
from radarhound.engines.fake import FakeEngine
from radarhound.router import Decision
from radarhound.scope import ChangedFile, Scope


def _render(head_ref):
    scope = Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path="f0.py", added=5, deleted=0, status="M")],
    )
    decision = Decision(review=True, depth="deep", reason="review: x")
    chunks = [Chunk(files=["f0.py"], diff_lines=5)]
    payload = output_mod.build_payload(
        "r1", scope, decision, chunks, [], [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 2.5, head_ref=head_ref,
    )
    return payload, output_mod.render_markdown(payload, chunks, scope)


class HeadRefHeaderTest(unittest.TestCase):
    def test_a_branch_name_gets_a_head_line(self):
        payload, text = _render("main")
        self.assertEqual(payload["head_ref"], "main")
        self.assertIn("Head: main (hhhhhhh)", text.splitlines())

    def test_a_bare_sha_or_no_ref_gets_no_head_line(self):
        for ref in ("a" * 40, "abc1234", "HEAD", None, ""):
            payload, text = _render(ref)
            self.assertFalse(
                any(line.startswith("Head:") for line in text.splitlines()),
                ref,
            )


class HeadRefWiringTest(unittest.TestCase):
    def _repo(self, name="app.py"):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-359-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        for args in (("init", "-b", "main"),
                     ("config", "user.name", "RH Test"),
                     ("config", "user.email", "rh-test@example.com")):
            subprocess.run(["git", *args], cwd=str(repo), check=True,
                           capture_output=True)
        (repo / name).write_text("print(1)\n", encoding="utf-8")
        for args in (("add", name), ("commit", "-m", "base"),
                     ("checkout", "-b", "feat")):
            subprocess.run(["git", *args], cwd=str(repo), check=True,
                           capture_output=True)
        (repo / name).write_text("print(2)\n", encoding="utf-8")
        for args in (("add", name), ("commit", "-m", "head change")):
            subprocess.run(["git", *args], cwd=str(repo), check=True,
                           capture_output=True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\ngroup_findings = false\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": {
                "engine": "fake", "find": True, "write_blocked": True,
                "shell_blocked": True, "effort_names": [],
                "seconds": 0.1, "help_excerpt": "",
                "ts": "2026-01-01T00:00:00+00:00",
                "cmd_hash": canary_mod.engine_cmd_hash(FakeEngine())}}),
            encoding="utf-8")
        engines_mod.register(
            "fake", FakeEngine(responses={"*": "plain prose, no json"}))
        self.addCleanup(engines_mod.unregister, "fake")
        return repo

    def _run(self, head, name="app.py"):
        from radarhound.review import run_review

        self._repo(name)
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                info = run_review(head=head)
        saved = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        text = Path(info["md"]).read_text(encoding="utf-8")
        return saved, text

    def test_a_review_run_with_head_saves_the_ref_and_prints_the_line(self):
        saved, text = self._run("feat")
        self.assertEqual(saved["head_ref"], "feat")
        self.assertIn("Head: feat (", text)

    def test_a_skipped_review_with_head_saves_the_ref_too(self):
        saved, text = self._run("feat", name="notes.md")
        self.assertEqual(saved["status"], "skipped")
        self.assertEqual(saved["head_ref"], "feat")
        self.assertIn("Head: feat (", text)

    def test_a_review_run_without_head_prints_no_head_line(self):
        saved, text = self._run(None)
        self.assertEqual(saved["head_ref"], "HEAD")
        self.assertNotIn("\nHead:", text)


if __name__ == "__main__":
    unittest.main()
