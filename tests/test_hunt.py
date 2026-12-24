"""Hunt pass: task text, parser (fences/prose/drops/clamp), one call/chunk."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import hunt as hunt_mod
from radarhound.scope import ChangedFile


def _finding(severity="Major", file="a.py", evidence=None, **extra):
    finding = {
        "severity": severity,
        "category": "state bookkeeping",
        "file": file,
        "line_start": 3,
        "line_end": 5,
        "title": "Stale cache key reused",
        "body": "The cache key is not invalidated.",
        "trigger": "Save twice with different data.",
        "evidence": ["a.py:3"] if evidence is None else evidence,
    }
    finding.update(extra)
    return finding


class HuntTaskTest(unittest.TestCase):
    def test_task_carries_prefix_lessons_files_chunk_contract(self):
        scope_files = [ChangedFile(path="a.py", added=10, deleted=2,
                                   status="M")]
        task = hunt_mod.build_task(["a.py"], "diff text here", scope_files)
        for lens in ("public surface and screens", "concurrency",
                     "silent success", "input and wire shape",
                     "state bookkeeping", "tests tell the truth",
                     "recurring classes"):
            self.assertIn(lens, task)
        self.assertIn("## Project lessons", task)
        self.assertIn("none yet", task)
        self.assertIn("a.py", task)
        self.assertIn("diff text here", task)
        self.assertIn('"done"', task)
        self.assertIn("files_read", task)


class HuntParserTest(unittest.TestCase):
    def test_fenced_json_prose_and_done(self):
        import json

        text = "\n".join([
            "Here is what I found:",
            "```json",
            json.dumps(_finding()),
            "```",
            "Some stray prose that is not JSON.",
            '{"done": true, "files_read": 2}',
        ])
        findings = hunt_mod.parse_findings(text, {"a.py"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["file"], "a.py")
        self.assertEqual(findings[0]["severity"], "Major")

    def test_missing_evidence_dropped(self):
        import json

        text = json.dumps(_finding(evidence=[]))
        self.assertEqual(hunt_mod.parse_findings(text, {"a.py"}), [])

    def test_unknown_file_dropped(self):
        import json

        text = json.dumps(_finding(file="nope.py"))
        self.assertEqual(hunt_mod.parse_findings(text, {"a.py"}), [])

    def test_severity_clamped(self):
        import json

        trivial = json.dumps(_finding(severity="Trivial"))
        out = hunt_mod.parse_findings(trivial, {"a.py"})
        self.assertEqual(out[0]["severity"], "Minor")

        critical = json.dumps(_finding(severity="critical"))
        out = hunt_mod.parse_findings(critical, {"a.py"})
        self.assertEqual(out[0]["severity"], "Critical")

        bogus = json.dumps(_finding(severity="Catastrophic"))
        out = hunt_mod.parse_findings(bogus, {"a.py"})
        self.assertEqual(out[0]["severity"], "Minor")

    def test_bad_line_numbers_dropped(self):
        import json

        bad = _finding()
        bad["line_start"] = "first"
        text = json.dumps(bad)
        self.assertEqual(hunt_mod.parse_findings(text, {"a.py"}), [])

    def test_files_read_from_done_line(self):
        self.assertEqual(
            hunt_mod.files_read_from_output('x\n{"done": true, "files_read": 4}\n'),
            4,
        )
        self.assertEqual(hunt_mod.files_read_from_output("no json\n"), 0)


class HuntRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-hunt-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_one_call_per_chunk_with_chunk_numbers(self):
        import json

        from radarhound.chunking import Chunk
        from radarhound.config import default_config
        from radarhound.scope import Scope

        answer = "\n".join([
            json.dumps(_finding(file="a.py")),
            json.dumps(_finding(file="b.py", title="Other defect")),
            '{"done": true, "files_read": 2}',
        ])
        engine = FakeEngine(responses={"*": answer})
        scope = Scope(
            base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
            files=[
                ChangedFile(path="a.py", added=5, deleted=0, status="M"),
                ChangedFile(path="b.py", added=5, deleted=0, status="M"),
            ],
        )
        cfg = default_config()
        chunks = [Chunk(files=["a.py"], diff_lines=5),
                  Chunk(files=["b.py"], diff_lines=5)]
        diffs = {"a.py": "diff a", "b.py": "diff b"}
        calls_file = self.tmp / "calls.jsonl"
        budget = budget_mod.Budget(40, 30)
        findings, records = hunt_mod.run_hunt(
            chunks, diffs, scope, engine, "fake", cfg, self.tmp,
            budget, calls_file, "r1",
        )
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(len(records), 2)
        self.assertEqual(sorted(f["chunk"] for f in findings), [1, 1, 2, 2])
        self.assertTrue(calls_file.is_file())
        passes = [
            json.loads(line)["pass"]
            for line in calls_file.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(passes, ["hunt", "hunt"])
        # Where the diff starts in the task the engine read (#397).
        for finding in findings:
            path = chunks[finding["chunk"] - 1].files[0]
            # The calls run in parallel, so they are in any order.
            task = [lines for lines in (call["task"].split("\n")
                                        for call in engine.calls)
                    if diffs[path] in lines][0]
            self.assertEqual(task[finding["diff_offset"]], diffs[path])

    def test_the_diff_offset_counts_the_lines_before_the_diff(self):
        task = "a\nno diff\ndiff\n+x\nc"
        for diff, want in (("diff\n+x\n", 2), ("a\nno", 0), ("x", None),
                           ("", None), (None, None)):
            self.assertEqual(hunt_mod.diff_offset(task, diff), want)


if __name__ == "__main__":
    unittest.main()
