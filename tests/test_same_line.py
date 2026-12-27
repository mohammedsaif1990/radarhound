"""#56: a finding names the other places with the same line and defect."""

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.engines.fake import FakeEngine
from radarhound.passes import same_line as same_line_mod
from radarhound.passes import verify as verify_mod

COPY = "copyTree(source, live, {recursive: true});"


def _finding(path="tools/deals.js", start=2, end=2, **extra):
    finding = {"severity": "Major", "category": "data", "file": path,
               "line_start": start, "line_end": end, "title": "Copies over "
               "the live folder", "body": "No guard.", "trigger": "Run it.",
               "evidence": ["%s:%s" % (path, start)], "chunk": 1}
    finding.update(extra)
    return finding


class SameLineTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-same-line-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.cfg = config_mod.default_config()

    def _files(self, texts):
        for name, text in texts.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True,
                       capture_output=True)

    def _places(self, finding):
        found = same_line_mod.with_same_lines(
            [finding], str(self.root), self.cfg)
        return found[0].get("same_line")

    def test_the_same_line_in_other_code_is_found(self):
        self._files({
            "tools/deals.js": "// copy\n%s\n" % COPY,
            "tools/promos.js": "a();\n\n    %s\n" % COPY,
            "tools/other.js": "if (safe) %s\n" % COPY,
            "docs/notes.md": "%s\n" % COPY,
            "tests/test_copy.js": "%s\n" % COPY})
        finding = _finding()
        self.assertEqual(self._places(finding), ["tools/promos.js:3"])
        self.assertNotIn("same_line", finding)

    def test_a_script_is_searched_for_a_finding_in_a_script(self):
        line = 'cp -r "$SOURCE" "$LIVE/output"\n'
        self._files({"a.sh": line, "b.sh": "set -e\n" + line})
        self.assertEqual(self._places(_finding("a.sh", 1, 1)), ["b.sh:2"])

    def test_a_copied_block_is_one_place(self):
        block = "".join("step%d(source, live, options);\n" % n
                        for n in range(3))
        self._files({"a.js": block, "b.js": "\n" + block})
        self.assertEqual(self._places(_finding("a.js", 1, 3)), ["b.js:2"])

    def test_no_place_is_cut_off(self):
        lines = ["step%d(source, live, options);\n" % n for n in range(3)]
        self._files({"a.js": "".join(lines)})
        self._files({"b%d.js" % n: lines[n % 3] for n in range(12)})
        self.assertEqual(len(self._places(_finding("a.js", 1, 3))), 12)

    def test_lines_that_say_nothing_are_not_looked_for(self):
        common = "logger.info('the job has started');"
        for line in ("// the live folder is copied here", "return null;",
                     "import {copyTree} from './files.js';", common):
            with self.subTest(line=line):
                self._files({
                    "a.js": line + "\n",
                    "b.js": (line + "\n") * (9 if line == common else 1)})
                self.assertIsNone(self._places(_finding("a.js", 1, 1)))

    def test_a_finding_without_a_readable_place_is_left_alone(self):
        self._files({"tools/deals.js": "// copy\n%s\n" % COPY,
                    "README.md": "%s\n" % COPY})
        for finding in (_finding("README.md", 1, 1), _finding("gone.js"),
                        _finding("../out.js"), _finding(start=None),
                        _finding(start=90, end=90)):
            with self.subTest(file=finding["file"]):
                self.assertIsNone(self._places(finding))

    def _verify(self, verdict, spec=(("tools", "readonly"),)):
        answer = {"index": 0, "why": "yes", "evidence": [], "unread": []}
        answer.update(verdict)
        tasks = []

        def respond(task, *_args):
            tasks.append(task)
            return json.dumps(answer)

        engine = FakeEngine(respond)
        if spec is not None:
            engine.spec = dict(spec)
        kept, refuted, _records = verify_mod.run_verify(
            [_finding()], "light", engine, "fake", self.cfg,
            str(self.root), budget_mod.Budget(9, 30),
            self.root / "calls.jsonl", "r1")
        return kept, refuted, tasks[0]

    def test_the_verifier_picks_from_the_places_that_were_found(self):
        self._files({"tools/deals.js": "// copy\n%s\n" % COPY,
                    "tools/promos.js": "%s\n" % COPY,
                    "tools/safe.js": "check();\n%s\n" % COPY})
        kept, _refuted, task = self._verify({
            "verdict": "CONFIRMED",
            "same_at": ["./tools/promos.js:1-2", "tools/made-up.js:7", 5]})
        self.assertIn('"same_line": ["tools/promos.js:1", "tools/safe.js:2"]',
                      task)
        self.assertIn(verify_mod.SAME_LINE_INSTRUCTION, task)
        self.assertEqual(kept[0]["same_at"], ["tools/promos.js:1"])
        self.assertNotIn("same_line", kept[0])

    def test_an_unsure_finding_names_no_places(self):
        self._files({"tools/deals.js": "// copy\n%s\n" % COPY,
                    "tools/promos.js": "%s\n" % COPY})
        kept, _refuted, _tasks = self._verify({
            "verdict": "UNSURE", "same_at": ["tools/promos.js:1"]})
        self.assertNotIn("same_at", kept[0])

    def test_an_engine_without_tools_is_not_asked(self):
        self._files({"tools/deals.js": "// copy\n%s\n" % COPY,
                    "tools/promos.js": "%s\n" % COPY})
        for spec, asked in (({"tools": "none"}, False), ({}, False),
                            (None, True)):
            with self.subTest(spec=spec):
                kept, _refuted, task = self._verify(
                    {"verdict": "CONFIRMED",
                     "same_at": ["tools/promos.js:1"]}, spec)
                self.assertEqual("same_line" in task, asked)
                self.assertEqual(bool(kept[0].get("same_at")), asked)

    def test_a_failed_search_leaves_the_review_as_it_is(self):
        self._files({"tools/deals.js": "// copy\n%s\n" % COPY})
        with mock.patch.object(same_line_mod, "_search",
                               side_effect=OSError("no git")), \
                mock.patch("sys.stderr") as err:
            kept, _refuted, task = self._verify({"verdict": "CONFIRMED"})
        self.assertEqual(kept[0]["verdict"], "CONFIRMED")
        self.assertNotIn("same_line", task)
        self.assertIn("were not searched (no git)", "".join(
            str(call.args[0]) for call in err.write.call_args_list))

    def test_a_failed_grep_names_the_finding_and_the_reason(self):
        from radarhound import gitutil

        error = gitutil.GitError(
            "git grep -e secret pattern failed (exit 128): fatal: bad tree",
            stderr="fatal: bad tree\n", returncode=128)
        self._files({"tools/deals.js": "x = 1\n"
                     "await copyOverTheLiveFolder(source, target);\n"})
        err = io.StringIO()
        with mock.patch.object(gitutil, "run", side_effect=error):
            with redirect_stderr(err):
                out = same_line_mod.with_same_lines(
                    [_finding()], self.root, config_mod.default_config())
        self.assertNotIn("same_line", out[0])
        self.assertIn("were not searched for tools/deals.js:2 "
                      "(fatal: bad tree)", err.getvalue())
        self.assertNotIn("secret pattern", err.getvalue())

    def test_the_line_is_on_every_surface(self):
        from tests.test_pre_existing_headings import _render

        finding = _finding(verdict="CONFIRMED", origin="introduced",
                           same_at=["tools/a_b.js:3", "tools/c.js:9"])
        line = "Same defect at: `tools/a_b.js:3`, `tools/c.js:9`"
        self.assertIn(line, output_mod.same_at_line(finding))
        self.assertIn(line, _render([dict(
            finding, kind="code", severity_raw="Major", fp="fp-x",
            call="fix now")]))
        self.assertIn(line, "\n".join(
            review_mod._pre_existing_entry_lines(finding)))
        self.assertIn(line, github_mod.comment_body(
            {"id": "r1", "findings": [finding]}, "o/r", "a" * 40))
        for value in (None, [], "tools/c.js:9"):
            self.assertIsNone(output_mod.same_at_line({"same_at": value}))

    def test_a_group_lists_the_places_of_all_its_members(self):
        from radarhound.passes import group as group_mod

        found = [
            _finding("a.js", 1, 1, same_at=["b.js:4", "b.js:6", "c.js:9"]),
            _finding("b.js", 4, 6, same_at=["a.js:1", "d.js:2"])]
        engine = FakeEngine(lambda *_args: '{"groups": [[1, 2]]}')
        group_mod.group_findings(
            found, engine, "fake", self.cfg, str(self.root),
            budget_mod.Budget(9, 30), self.root / "calls.jsonl", "r1")
        head = [item for item in found if item.get("group_head")][0]
        self.assertEqual(sorted(head["same_at"]), ["c.js:9", "d.js:2"])


if __name__ == "__main__":
    unittest.main()
