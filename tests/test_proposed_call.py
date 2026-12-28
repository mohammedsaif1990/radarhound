"""B10: every finding carries a proposed call.

Covers two items: (severity counts likelihood + origin) and
(suggested call + fix cost): the verify verdict gains six fields,
pre-change texts are staged under ``.rh-base/``, the call and the
rarity cap are computed in code, pre-existing findings get their own
report section, and the store keeps the new fields.
"""

import json
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from radarhound import budget as budget_mod
from radarhound import config as config_mod
from radarhound import findings as findings_mod
from radarhound import gitutil
from radarhound.chunking import Chunk
from radarhound.engines.fake import FakeEngine
from radarhound.passes import group as group_mod
from radarhound.passes import verify as verify_mod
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
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _finding(**overrides):
    base = {
        "severity": "Major",
        "category": "concurrency",
        "file": "a.py",
        "line_start": 3,
        "line_end": 4,
        "title": "Some defect",
        "body": "Something is wrong.",
        "trigger": "Run it twice.",
        "evidence": ["a.py:3"],
        "chunk": 1,
    }
    base.update(overrides)
    return base


def _verdict_line(index, verdict="CONFIRMED", **fields):
    obj = {"index": index, "verdict": verdict, "why": "yes",
           "evidence": ["a.py:3"]}
    obj.update(fields)
    return json.dumps(obj)


def _payload(findings, grouping=None):
    from radarhound import output as output_mod

    scope = Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path="src/a.py", added=10, deleted=2,
                            status="M"),
               ChangedFile(path="src/b.py", added=1, deleted=0,
                            status="A")],
    )
    decision = Decision(review=True, depth="deep", reason="r")
    chunks = [Chunk(files=["src/a.py", "src/b.py"], diff_lines=12)]
    return output_mod.build_payload(
        "r1", scope, decision, chunks, findings, [], [], [], [],
        None, {"hunt": "fake", "verify": "fake"}, 2.5,
        grouping=grouping,
    ), output_mod, chunks, scope


class VerifyFieldsTest(unittest.TestCase):
    def test_parses_all_six_fields(self):
        text = _verdict_line(
            0, origin="introduced", stakes="money", visible=True,
            likelihood="common", cost="quick", why_call="Money is at stake.")
        verdicts = verify_mod.parse_verdicts(text, 1)
        self.assertEqual(verdicts[0]["verdict"], "CONFIRMED")
        self.assertEqual(verdicts[0]["origin"], "introduced")
        self.assertEqual(verdicts[0]["stakes"], "money")
        self.assertIs(verdicts[0]["visible"], True)
        self.assertEqual(verdicts[0]["likelihood"], "common")
        self.assertEqual(verdicts[0]["cost"], "quick")
        self.assertEqual(verdicts[0]["why_call"], "Money is at stake.")

    def test_parses_the_users_stake(self):
        # #99: harm to users that is not money, stock or data.
        verdicts = verify_mod.parse_verdicts(
            _verdict_line(0, stakes="Users"), 1)
        self.assertEqual(verdicts[0]["stakes"], "users")

    def test_instruction_says_what_the_stakes_mean(self):
        text = verify_mod.VERDICT_INSTRUCTION
        self.assertIn('"stakes":"money|stock|data|users|none"', text)
        self.assertIn("what the failure harms, not how the defect looks",
                      text)
        self.assertIn("users: it reaches customers or end users", text)

    def test_missing_fields_still_apply_verdict_with_nones(self):
        verdicts = verify_mod.parse_verdicts(_verdict_line(0), 1)
        self.assertEqual(verdicts[0]["verdict"], "CONFIRMED")
        for field in ("origin", "stakes", "visible", "likelihood",
                      "cost", "why_call"):
            self.assertIsNone(verdicts[0][field], field)

    def test_unknown_values_become_none(self):
        text = _verdict_line(
            0, origin="alien", stakes="gold", visible="maybe",
            likelihood="sometimes", cost="mega", why_call="  ")
        verdicts = verify_mod.parse_verdicts(text, 1)
        self.assertEqual(verdicts[0]["verdict"], "CONFIRMED")
        for field in ("origin", "stakes", "visible", "likelihood",
                      "cost", "why_call"):
            self.assertIsNone(verdicts[0][field], field)

    def test_kept_findings_carry_fields_and_refuted_needs_none(self):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b10-carry-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        cfg = config_mod.default_config()
        (tmp / "a.py").write_text("guard\n", encoding="utf-8")

        def respond(task, workdir, tools, model, effort):
            return "\n".join([
                _verdict_line(
                    0, origin="worsened", stakes="stock", visible=False,
                    likelihood="occasional", cost="heavy",
                    why_call="Silent stock loss."),
                json.dumps({"index": 1, "verdict": "REFUTED",
                            "why": "not real", "evidence": ["a.py:1"]}),
            ])

        engine = FakeEngine(responses=respond)
        kept, refuted, _records = verify_mod.run_verify(
            [_finding(title="Kept one"), _finding(title="Gone")],
            "light", engine, "fake", cfg, tmp,
            budget_mod.Budget(40, 30), tmp / "calls.jsonl", "r1",
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["origin"], "worsened")
        self.assertEqual(kept[0]["stakes"], "stock")
        self.assertIs(kept[0]["visible"], False)
        self.assertEqual(kept[0]["likelihood"], "occasional")
        self.assertEqual(kept[0]["cost"], "heavy")
        self.assertEqual(kept[0]["why_call"], "Silent stock loss.")
        self.assertEqual(len(refuted), 1)

    def test_task_paragraph_names_base_or_unavailable(self):
        task = verify_mod.build_task([_finding()], None, base_available=True)
        self.assertIn(".rh-base/", task)
        self.assertIn("NEW_FILES.txt", task)
        missing = verify_mod.build_task([_finding()], None,
                                        base_available=False)
        self.assertIn("unavailable", missing)


class ProposeCallTest(unittest.TestCase):
    def _call(self, **fields):
        finding = {"origin": None, "stakes": None, "visible": None,
                   "likelihood": None}
        finding.update(fields)
        return findings_mod.propose_call(finding)

    def test_pre_existing_is_separate_task(self):
        self.assertEqual(
            self._call(origin="pre-existing", stakes="money",
                       visible=True, likelihood="common"),
            "separate task")

    def test_introduced_money_is_fix_now(self):
        self.assertEqual(
            self._call(origin="introduced", stakes="money",
                       visible=True, likelihood="common"),
            "fix now")

    def test_introduced_rare_visible_users_is_fix_now(self):
        # #99: the same finding with stakes "none" is lean (next test).
        self.assertEqual(
            self._call(origin="introduced", stakes="users",
                       visible=True, likelihood="rare"),
            "fix now")

    def test_introduced_rare_visible_no_stakes_is_lean(self):
        self.assertEqual(
            self._call(origin="introduced", stakes="none",
                       visible=True, likelihood="rare"),
            "lean")

    def test_silent_rare_is_fix_now(self):
        self.assertEqual(
            self._call(origin="introduced", stakes="none",
                       visible=False, likelihood="rare"),
            "fix now")

    def test_silent_rare_no_stakes_heavy_is_lean(self):
        # #44: rare, nothing at stake, and the fix is a redesign.
        self.assertEqual(
            self._call(origin="introduced", stakes="none", visible=False,
                       likelihood="rare", cost="heavy"),
            "lean")

    def test_heavy_with_stakes_or_not_rare_is_fix_now(self):
        self.assertEqual(
            self._call(origin="introduced", stakes="data", visible=False,
                       likelihood="rare", cost="heavy"),
            "fix now")
        self.assertEqual(
            self._call(origin="introduced", stakes="none", visible=False,
                       likelihood="occasional", cost="heavy"),
            "fix now")
        self.assertEqual(
            self._call(origin="introduced", stakes=None, visible=False,
                       likelihood="rare", cost="heavy"),
            "fix now")

    def test_parsed_heavy_verdict_is_lean(self):
        # The cost as the verify parser reads it ("Heavy" normalized).
        answer = json.dumps({
            "index": 0, "verdict": "CONFIRMED", "why": "w",
            "origin": "introduced", "stakes": "none", "visible": False,
            "likelihood": "Rare", "cost": "Heavy", "why_call": "w"})
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        _kind, kept = verify_mod._split_verdict(_finding(), verdict)
        findings_mod.annotate_calls([kept])
        self.assertEqual(kept["call"], "lean")

    def test_all_none_is_fix_now(self):
        self.assertEqual(findings_mod.propose_call({}), "fix now")
        self.assertEqual(self._call(), "fix now")


class CappedSeverityTest(unittest.TestCase):
    def test_rare_no_stakes_visible_major_caps_to_minor(self):
        finding = {"severity": "Major", "likelihood": "rare",
                   "stakes": "none", "visible": True}
        self.assertEqual(findings_mod.capped_severity(finding), "Minor")

    def test_money_rare_major_stays_major(self):
        finding = {"severity": "Major", "likelihood": "rare",
                   "stakes": "money", "visible": True}
        self.assertEqual(findings_mod.capped_severity(finding), "Major")

    def test_users_rare_major_from_the_verifier_stays_major(self):
        # #99: the answer as the verify parser reads it.
        verdict = verify_mod.parse_verdicts(
            _verdict_line(0, origin="introduced", stakes="users",
                          visible=True, likelihood="rare"), 1)[0]
        _kind, kept = verify_mod._split_verdict(
            dict(_finding(), severity="Major"), verdict)
        self.assertEqual(findings_mod.capped_severity(kept), "Major")

    def test_annotate_sets_call_raw_and_capped(self):
        findings = [
            {"severity": "Major", "origin": "introduced",
             "stakes": "none", "visible": True, "likelihood": "rare",
             "cost": "quick"},
            {"severity": "Major", "origin": "introduced",
             "stakes": "money", "visible": True, "likelihood": "rare",
             "cost": "quick"},
        ]
        findings_mod.annotate_calls(findings)
        self.assertEqual(findings[0]["severity_raw"], "Major")
        self.assertEqual(findings[0]["severity"], "Minor")
        self.assertEqual(findings[0]["call"], "lean")
        self.assertEqual(findings[1]["severity_raw"], "Major")
        self.assertEqual(findings[1]["severity"], "Major")
        self.assertEqual(findings[1]["call"], "fix now")


class BaseFilesTest(unittest.TestCase):
    def setUp(self):
        # the names of Windows and macOS, wherever the tests run
        patcher = mock.patch.object(verify_mod, "_NAMES_FOLD", True,
                                    create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _make_repo(self, extra=()):
        """A repository of two commits; ``extra`` holds ``(path, bytes at
        the base, bytes at the head)``."""
        repo = Path(tempfile.mkdtemp(prefix="rh-test-b10-base-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")
        (repo / "a.py").write_text("base text\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        for name, before, _after in extra:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(before)
            _git(repo, "add", "-f", name)
        _git(repo, "commit", "-m", "base")
        base_sha = _git(repo, "rev-parse", "HEAD").strip()
        (repo / "a.py").write_text("head text\n", encoding="utf-8")
        (repo / "b.py").write_text("brand new\n", encoding="utf-8")
        _git(repo, "add", "a.py", "b.py")
        for name, _before, after in extra:
            (repo / name).write_bytes(after)
            _git(repo, "add", "-f", name)
        _git(repo, "commit", "-m", "head")
        return repo, base_sha

    def test_changed_file_staged_and_added_file_listed(self):
        repo, base_sha = self._make_repo()
        cfg = config_mod.default_config()
        finding = _finding(file="a.py", evidence=["a.py:1", "b.py:1"])

        def respond(task, workdir, tools, model, effort):
            self.assertIn(".rh-base/", task)
            return _verdict_line(
                0, origin="introduced", stakes="none", visible=True,
                likelihood="common", cost="quick", why_call="New bug.")

        engine = FakeEngine(responses=respond)
        kept, _refuted, _records = verify_mod.run_verify(
            [finding], "light", engine, "fake", cfg, str(repo),
            budget_mod.Budget(40, 30), str(repo / "calls.jsonl"), "r1",
            base_sha=base_sha,
        )
        self.assertEqual(kept[0]["origin"], "introduced")
        self.assertEqual(
            (repo / ".rh-base" / "a.py").read_text(encoding="utf-8"),
            "base text\n")
        new_files = (repo / ".rh-base" / "NEW_FILES.txt").read_text(
            encoding="utf-8")
        self.assertIn("b.py", new_files)

    def _verify(self, repo, base_sha, path):
        seen = {}

        def respond(task, workdir, tools, model, effort):
            seen["task"] = task
            return _verdict_line(0)

        verify_mod.run_verify(
            [_finding(file=path, evidence=[path + ":1"])], "light",
            FakeEngine(responses=respond), "fake", config_mod.default_config(),
            str(repo), budget_mod.Budget(40, 30), str(repo / "calls.jsonl"),
            "r1", base_sha=base_sha,
        )
        return seen["task"]

    def test_a_changed_file_no_finding_names_is_staged(self):
        repo, base_sha = self._make_repo()
        task = self._verify(repo, base_sha, "b.py")
        self.assertIn("do not take it for new", task)
        self.assertEqual(
            (repo / ".rh-base" / "a.py").read_text(encoding="utf-8"),
            "base text\n")

    def test_a_new_file_no_finding_names_is_listed(self):
        repo, base_sha = self._make_repo()
        self._verify(repo, base_sha, "a.py")
        self.assertIn("b.py", (repo / ".rh-base" / "NEW_FILES.txt").read_text(
            encoding="utf-8").splitlines())

    def test_only_what_the_commit_changes_and_no_agent_file_is_staged(self):
        repo, base_sha = self._make_repo(extra=(
            ("CLAUDE.md", b"old\n", b"new\n"),
            ("sub/.claude/x.md", b"old\n", b"new\n"),
            ("same.py", b"same\n", b"same\n"),
        ))
        (repo / "same.py").unlink()
        self._verify(repo, base_sha, "b.py")
        self.assertFalse((repo / ".rh-base" / "CLAUDE.md").exists())
        self.assertFalse((repo / ".rh-base" / "sub").exists())
        self.assertFalse((repo / ".rh-base" / "same.py").exists())

    def test_a_big_or_binary_file_is_staged_only_when_named(self):
        big = b"x" * (verify_mod._BASE_CHANGED_BYTES + 1)
        repo, base_sha = self._make_repo(extra=(
            ("big.txt", big, b"small\n"),
            ("edge.txt", big[1:], b"small\n"),
            ("bin.dat", b"\0\1\2", b"\0\3"),
        ))
        self._verify(repo, base_sha, "b.py")
        self.assertFalse((repo / ".rh-base" / "big.txt").exists())
        self.assertFalse((repo / ".rh-base" / "bin.dat").exists())
        self.assertTrue((repo / ".rh-base" / "edge.txt").is_file())
        self._verify(repo, base_sha, "big.txt")
        self.assertTrue((repo / ".rh-base" / "big.txt").is_file())

    def test_the_changed_files_staged_have_a_limit(self):
        repo, base_sha = self._make_repo(extra=(("c.py", b"old\n", b"new\n"),))
        with mock.patch.object(verify_mod, "_BASE_CHANGED_MAX", 1):
            self._verify(repo, base_sha, "b.py")
        self.assertTrue((repo / ".rh-base" / "a.py").is_file())
        self.assertFalse((repo / ".rh-base" / "c.py").exists())

    def test_the_limit_counts_only_the_copies(self):
        repo, base_sha = self._make_repo(extra=(
            ("0.bin", b"\0\1", b"\0\2"),))
        with mock.patch.object(verify_mod, "_BASE_CHANGED_MAX", 1):
            self._verify(repo, base_sha, "b.py")
        self.assertTrue((repo / ".rh-base" / "a.py").is_file())
        # the list of the first run must not pass for the second
        (repo / ".rh-base" / "NEW_FILES.txt").unlink()
        with mock.patch.object(verify_mod, "_BASE_CHANGED_MAX", 0):
            self._verify(repo, base_sha, "a.py")
        self.assertIn("b.py", self._new_files(repo))

    def test_a_new_agent_file_that_a_finding_names_is_listed(self):
        repo, base_sha = self._make_repo()
        (repo / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
        _git(repo, "add", "-f", "CLAUDE.md")
        _git(repo, "commit", "-m", "rules")
        self._verify(repo, base_sha, "CLAUDE.md")
        self.assertIn("CLAUDE.md", self._new_files(repo))
        self.assertFalse((repo / ".rh-base" / "CLAUDE.md").exists())

    def test_a_base_that_reads_as_an_option_writes_no_file(self):
        repo, _base_sha = self._make_repo()
        target = repo / "keep.txt"
        target.write_text("precious\n", encoding="utf-8")
        self._verify(repo, "--output=" + str(target), "a.py")
        self.assertEqual(target.read_text(encoding="utf-8"), "precious\n")

    def test_a_file_that_is_not_utf8_or_too_many_bytes_is_left_out(self):
        wide = "\u00e9".encode("utf-8") * (
            verify_mod._BASE_CHANGED_BYTES // 2 + 1)
        repo, base_sha = self._make_repo(extra=(
            ("latin.txt", b"caf\xe9\n", b"x\n"),
            ("wide.txt", wide, b"x\n"),
        ))
        self._verify(repo, base_sha, "b.py")
        self.assertFalse((repo / ".rh-base" / "latin.txt").exists())
        self.assertFalse((repo / ".rh-base" / "wide.txt").exists())

    def test_a_renamed_file_has_its_old_text_and_is_not_new(self):
        repo, base_sha = self._make_repo(extra=(
            ("old.py", b"one\ntwo\nthree\n", b"one\ntwo\nthree\n"),))
        _git(repo, "mv", "old.py", "moved.py")
        _git(repo, "commit", "-m", "move")
        self._verify(repo, base_sha, "b.py")
        self.assertEqual(
            (repo / ".rh-base" / "moved.py").read_text(encoding="utf-8"),
            "one\ntwo\nthree\n")
        self.assertNotIn("moved.py", self._new_files(repo))

    def test_the_list_of_new_files_is_never_a_copy(self):
        repo, _base_sha = self._make_repo()
        (repo / "NEW_FILES.txt").write_text("a.py\n", encoding="utf-8")
        _git(repo, "add", "NEW_FILES.txt")
        _git(repo, "commit", "-m", "list")
        base_sha = _git(repo, "rev-parse", "HEAD").strip()
        (repo / "NEW_FILES.txt").write_text("x\n", encoding="utf-8")
        _git(repo, "commit", "-am", "edit")
        self._verify(repo, base_sha, "NEW_FILES.txt")
        self.assertFalse((repo / ".rh-base" / "NEW_FILES.txt").exists())

    def test_the_paths_tried_have_a_limit_too(self):
        repo, base_sha = self._make_repo(extra=(
            ("0.bin", b"\0\1", b"\0\2"),
            ("1.bin", b"\0\1", b"\0\2"),))
        with mock.patch.object(verify_mod, "_BASE_CHANGED_MAX", 1):
            self._verify(repo, base_sha, "b.py")
        self.assertFalse((repo / ".rh-base" / "a.py").exists())

    def test_a_named_binary_file_gets_no_base_copy(self):
        repo, base_sha = self._make_repo(extra=(
            ("bin.dat", b"\0\1\2", b"\0\3"),))
        self._verify(repo, base_sha, "bin.dat")
        self.assertFalse((repo / ".rh-base" / "bin.dat").exists())

    def test_a_second_path_in_another_case_does_not_overwrite(self):
        repo, base_sha = self._make_repo(extra=(
            ("other.txt", b"other\n", b"changed\n"),))
        changed = (["a.py", "A.PY"], set(), {"A.PY": "other.txt"})
        with mock.patch.object(verify_mod, "_changed_paths",
                               return_value=changed):
            self._verify(repo, base_sha, "b.py")
        copies = [item for item in (repo / ".rh-base").iterdir()
                  if item.name.casefold() == "a.py"]
        self.assertEqual(
            [(item.name, item.read_text(encoding="utf-8")) for item in copies],
            [("a.py", "base text\n")])

    def test_a_name_that_is_not_utf8_is_not_listed_as_new(self):
        repo, base_sha = self._make_repo()
        name = "caf\ufffd.txt"
        for added in (set(), {name}):
            with self.subTest(added=added), \
                    mock.patch.object(verify_mod, "_changed_paths",
                                      return_value=([name], added, {})):
                self._verify(repo, base_sha, "a.py")
                self.assertFalse(
                    (repo / ".rh-base" / "NEW_FILES.txt").exists())

    def test_a_named_file_with_a_replacement_character_is_copied(self):
        data = "a \ufffd b\n".encode("utf-8")
        repo, base_sha = self._make_repo(extra=(("mark.txt", data, b"x\n"),))
        self._verify(repo, base_sha, "mark.txt")
        self.assertEqual((repo / ".rh-base" / "mark.txt").read_bytes(), data)

    def test_a_copy_holds_the_bytes_of_the_base(self):
        repo, base_sha = self._make_repo(extra=(
            ("cr.txt", b"one\rtwo\n", b"x\n"),))
        self._verify(repo, base_sha, "cr.txt")
        self.assertEqual(
            (repo / ".rh-base" / "cr.txt").read_bytes(), b"one\rtwo\n")

    def test_a_path_the_diff_has_is_never_listed_as_new(self):
        repo, base_sha = self._make_repo()
        real = gitutil.run

        def no_lookup(args, **kwargs):
            if args[0] == "cat-file":
                raise gitutil.GitError("no such object")
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", no_lookup):
            for named in ("a.py", "b.py"):
                self._verify(repo, base_sha, named)
                self.assertEqual(self._new_files(repo), ["b.py"])

    def test_another_spelling_of_a_name_does_not_overwrite(self):
        for first, second in (("a.py", "a.py."), ("a.py", "a.py "),
                              ("caf\u00e9.py", "cafe\u0301.py")):
            with self.subTest(second=second):
                repo, base_sha = self._make_repo(extra=(
                    ("other.txt", b"other\n", b"changed\n"),))
                changed = ([first, second], set(),
                           {first: "a.py", second: "other.txt"})
                with mock.patch.object(verify_mod, "_changed_paths",
                                       return_value=changed):
                    self._verify(repo, base_sha, "b.py")
                self.assertEqual(
                    [item.read_text(encoding="utf-8")
                     for item in (repo / ".rh-base").iterdir()
                     if item.name != "NEW_FILES.txt"],
                    ["base text\n"])

    def test_a_failed_binary_git_call_reports_text(self):
        repo, _base_sha = self._make_repo()
        with self.assertRaises(gitutil.GitError) as caught:
            gitutil.run(["show", "no-such:a.py"], cwd=str(repo), binary=True)
        self.assertIn("no-such", caught.exception.stderr)
        self.assertEqual(caught.exception.stdout, "")

    def _staged(self, repo, base_sha, renamed, named="b.py"):
        """The names in .rh-base/ when the diff has the ``{path: path at
        the base}`` of ``renamed``."""
        with mock.patch.object(verify_mod, "_changed_paths",
                               return_value=(list(renamed), set(), renamed)):
            self._verify(repo, base_sha, named)
        return sorted(item.name for item in repo.glob(".rh-base/*"))

    def test_no_spelling_of_an_agent_file_is_copied(self):
        for path in ("CLAUDE.md.", "claude.md ", "CLAUDE.md::$DATA",
                     ".claude./x.md"):
            with self.subTest(path=path):
                repo, base_sha = self._make_repo()
                self.assertEqual(self._staged(
                    repo, base_sha, {path: "a.py", "c.py": "a.py"}), ["c.py"])

    def test_a_name_of_the_diff_stays_taken_when_its_lookup_fails(self):
        repo, base_sha = self._make_repo()
        self.assertEqual(self._staged(repo, base_sha, {
            "a.py": "gone.py", "A.PY": "a.py", "c.py": "a.py"}), ["c.py"])

    def test_the_name_of_a_skipped_file_stays_taken(self):
        repo, base_sha = self._make_repo(extra=(
            ("bin.dat", b"\0\1", b"\0\2"),))
        self.assertNotIn("BIN.DAT", self._staged(
            repo, base_sha, {"bin.dat": "bin.dat", "BIN.DAT": "a.py"},
            named="bin.dat"))

    def test_agent_files_use_up_no_tries(self):
        repo, base_sha = self._make_repo()
        with mock.patch.object(verify_mod, "_BASE_CHANGED_MAX", 1):
            self.assertIn("a.py", self._staged(repo, base_sha, {
                ".claude/1.md": "a.py", ".claude/2.md": "a.py",
                "a.py": "a.py"}))

    def test_a_big_file_no_finding_names_is_never_read(self):
        repo, base_sha = self._make_repo()
        real, shown = gitutil.run, []

        def note_shows(args, **kwargs):
            if args[:2] == ["cat-file", "blob"] or args[0] == "show":
                shown.append(args[-1])
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", note_shows), \
                mock.patch.object(verify_mod, "_BASE_CHANGED_BYTES", 3):
            self._verify(repo, base_sha, "b.py")
            self.assertEqual(shown, [])
            self._verify(repo, base_sha, "a.py")
            self.assertEqual(shown, [base_sha + ":a.py"])

    def test_names_that_differ_in_case_are_two_files_on_linux(self):
        repo, base_sha = self._make_repo(extra=(
            ("other.txt", b"other\n", b"changed\n"),))
        real, read = gitutil.run, []

        def note_reads(args, **kwargs):
            if args[0] in ("cat-file", "show") and args[1] != "-s":
                read.append(args[-1].split(":")[1])
            return real(args, **kwargs)

        renamed = {"a.py": "a.py", "A.PY": "other.txt"}
        for folds, expected in ((True, ["a.py"]),
                                (False, ["a.py", "other.txt"])):
            read.clear()
            with self.subTest(folds=folds), \
                    mock.patch.object(verify_mod, "_NAMES_FOLD", folds,
                                      create=True), \
                    mock.patch.object(gitutil, "run", note_reads):
                self._staged(repo, base_sha, renamed)
                self.assertEqual(read, expected)

    def test_a_name_no_file_has_is_not_new_and_blocks_no_copy(self):
        for named in ("A.py", "nowhere.py"):
            with self.subTest(named=named):
                repo, base_sha = self._make_repo()
                self._verify(repo, base_sha, named)
                self.assertEqual(self._new_files(repo), ["b.py"])
                self.assertEqual(
                    [item.name for item in (repo / ".rh-base").iterdir()
                     if item.name != "NEW_FILES.txt"], ["a.py"])

    def test_macos_takes_a_colon_or_a_dot_as_part_of_a_name(self):
        repo, base_sha = self._make_repo(extra=(
            ("other.txt", b"other\n", b"changed\n"),))
        for second, expected in (("a.py:1", 2), ("a.py.", 2), ("A.PY", 1)):
            with self.subTest(second=second), \
                    mock.patch.object(verify_mod, "_NAMES_FOLD", "macos"), \
                    mock.patch.object(gitutil, "run",
                                      wraps=gitutil.run) as run:
                self._staged(repo, base_sha,
                             {"a.py": "a.py", second: "other.txt"})
                blobs = [call for call in run.call_args_list
                         if call.args[0][:2] == ["cat-file", "blob"]]
                self.assertEqual(len(blobs), expected)

    def test_a_base_that_reads_as_an_option_is_unavailable(self):
        repo, _base_sha = self._make_repo()
        task = self._verify(repo, "--path=x", "a.py")
        self.assertIn("The pre-change base is unavailable", task)
        self.assertFalse((repo / ".rh-base").exists())

    def test_a_folder_that_a_finding_names_is_not_copied(self):
        repo, base_sha = self._make_repo(extra=(
            ("src/c.py", b"old\n", b"new\n"),))
        self._verify(repo, base_sha, "src")
        self.assertEqual(
            (repo / ".rh-base" / "src" / "c.py").read_bytes(), b"old\n")

    def test_a_folder_with_the_name_of_the_list_is_not_copied(self):
        repo, base_sha = self._make_repo(extra=(
            ("NEW_FILES.txt/x.py", b"old\n", b"new\n"),))
        self._verify(repo, base_sha, "NEW_FILES.txt/x.py")
        self.assertEqual(self._new_files(repo), ["b.py"])

    def test_copies_that_failed_are_not_promised(self):
        repo, base_sha = self._make_repo()
        with mock.patch.object(verify_mod, "_write_base_files",
                               side_effect=ValueError("null byte")):
            task = self._verify(repo, base_sha, "a.py")
        self.assertIn("The pre-change base is unavailable", task)

    def _new_files(self, repo):
        return (repo / ".rh-base" / "NEW_FILES.txt").read_text(
            encoding="utf-8").splitlines()

    def test_a_named_agent_file_gets_no_base_copy(self):
        repo, base_sha = self._make_repo(extra=(
            ("CLAUDE.md", b"old\n", b"new\n"),))
        self._verify(repo, base_sha, "CLAUDE.md")
        self.assertFalse((repo / ".rh-base" / "CLAUDE.md").exists())

    def test_a_failed_diff_still_stages_the_named_files(self):
        repo, base_sha = self._make_repo()
        real = gitutil.run

        def no_diff(args, **kwargs):
            if args[0] == "diff":
                raise gitutil.GitError("diff failed")
            return real(args, **kwargs)

        with mock.patch.object(gitutil, "run", no_diff):
            task = self._verify(repo, base_sha, "a.py")
        self.assertTrue((repo / ".rh-base" / "a.py").is_file())
        self.assertIn(".rh-base/", task)
        self.assertNotIn("do not take it for new", task)

    def test_absolute_and_parent_paths_skipped(self):
        repo, base_sha = self._make_repo()
        cfg = config_mod.default_config()
        finding = _finding(file="a.py",
                           evidence=["../evil.py", "/abs.py:1", "a.py:1"])
        engine = FakeEngine(responses=_verdict_line(0))
        verify_mod.run_verify(
            [finding], "light", engine, "fake", cfg, str(repo),
            budget_mod.Budget(40, 30), str(repo / "calls.jsonl"), "r1",
            base_sha=base_sha,
        )
        self.assertFalse((repo / ".rh-base" / "evil.py").exists())
        self.assertFalse((repo / ".rh-base" / "abs.py").exists())

    def test_no_base_sha_writes_nothing_and_says_unavailable(self):
        repo, _base_sha = self._make_repo()
        cfg = config_mod.default_config()
        seen = {}

        def respond(task, workdir, tools, model, effort):
            seen["task"] = task
            return _verdict_line(0)

        engine = FakeEngine(responses=respond)
        verify_mod.run_verify(
            [_finding()], "light", engine, "fake", cfg, str(repo),
            budget_mod.Budget(40, 30), str(repo / "calls.jsonl"), "r1",
            base_sha=None,
        )
        self.assertFalse((repo / ".rh-base").exists())
        self.assertIn("unavailable", seen["task"])


def _code_finding(title, severity, origin, **overrides):
    finding = {
        "severity": severity, "category": "c", "file": "src/a.py",
        "line_start": 1, "line_end": 1, "title": title,
        "body": "body", "trigger": "t", "evidence": ["src/a.py:1"],
        "verdict": "CONFIRMED", "origin": origin, "stakes": "none",
        "visible": True, "likelihood": "common", "cost": "quick",
        "why_call": "Why %s." % title,
    }
    finding.update(overrides)
    return finding


class GroupingB10Test(unittest.TestCase):
    def _group(self, findings, groups):
        cfg = config_mod.default_config()
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b10-group-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        fake = FakeEngine(responses=json.dumps({"groups": groups}))
        out, info, _records = group_mod.group_findings(
            findings, fake, "fake", cfg, str(tmp), budget_mod.Budget(40, 30),
            str(tmp / "calls.jsonl"), "r1")
        self.assertTrue(info["ran"])
        return out

    def test_a_mixed_group_is_split_by_origin(self):
        # #94: the model grouped an older Major with a defect this change
        # introduced; the new one must not hide under the old headline.
        findings = [
            _code_finding("Head defect", "Major", "pre-existing",
                          file="src/a.py", line_start=1,
                          evidence=["src/a.py:1"]),
            _code_finding("New defect", "Minor", "introduced",
                          file="src/a.py", line_start=2,
                          evidence=["src/a.py:2"]),
            _code_finding("Old defect", "Minor", "pre-existing",
                          file="src/a.py", line_start=3,
                          evidence=["src/a.py:3"]),
        ]
        self._group(findings, [[1, 2, 3]])
        self.assertTrue(findings[1]["group_head"])
        self.assertEqual(findings[1].get("also"), [])
        # The old part keeps its two members: the Major heads, the Minor
        # is its Also line.
        self.assertTrue(findings[0]["group_head"])
        self.assertFalse(findings[2]["group_head"])
        self.assertEqual(findings[0]["group"], findings[2]["group"])
        self.assertNotEqual(findings[0]["group"], findings[1]["group"])
        self.assertEqual([m["title"] for m in findings[0]["also"]],
                         ["Old defect"])
        findings_mod.annotate_calls(findings)
        payload, output_mod, chunks, scope = _payload(findings, None)
        text = output_mod.render_markdown(payload, chunks, scope)
        major_section = text.split("## Major", 1)[1].split("## Minor", 1)[0]
        self.assertNotIn("Head defect", major_section)
        minor_section = text.split("## Minor", 1)[1].split(
            "## Pre-existing (not from this change)", 1)[0]
        self.assertIn("New defect", minor_section)
        pre_section = text.split(
            "## Pre-existing (not from this change)", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertIn("Head defect", pre_section)
        self.assertNotIn("New defect", pre_section)
        self.assertIn("Old defect", text)

    def test_all_preexisting_group_moves(self):
        findings = [
            _code_finding("Old head", "Major", "pre-existing"),
            _code_finding("Old tail", "Minor", "pre-existing",
                          line_start=2, evidence=["src/a.py:2"]),
        ]
        self._group(findings, [[1, 2]])
        findings_mod.annotate_calls(findings)
        payload, output_mod, chunks, scope = _payload(findings, None)
        text = output_mod.render_markdown(payload, chunks, scope)
        major_section = text.split("## Major", 1)[1].split("## Minor", 1)[0]
        self.assertNotIn("Old head", major_section)
        pre_section = text.split(
            "## Pre-existing (not from this change)", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertIn("Old head", pre_section)

    def test_capped_member_lowers_group_severity(self):
        findings = [
            _code_finding("Rare no-stakes bug", "Major", "introduced",
                          likelihood="rare"),
            _code_finding("Small bug", "Minor", "introduced",
                          line_start=2, evidence=["src/a.py:2"]),
        ]
        findings_mod.annotate_calls(findings)
        self.assertEqual(findings[0]["severity"], "Minor")
        self._group(findings, [[1, 2]])
        self.assertEqual(findings[0]["group_severity"], "Minor")


class RenderB10Test(unittest.TestCase):
    def test_preexisting_call_proposed_and_capped_note(self):
        old = _code_finding("Old major", "Major", "pre-existing")
        new = _code_finding("New major", "Major", "introduced",
                            file="src/b.py",
                            line_start=2, evidence=["src/b.py:2"],
                            stakes="money", why_call="Money at stake.")
        capped = {"severity": "Minor", "severity_raw": "Major",
                  "category": "c", "file": "src/a.py",
                  "line_start": 4, "line_end": 4,
                  "title": "Flaky dialog bug", "body": "rare body",
                  "trigger": "t", "evidence": ["src/a.py:4"],
                  "verdict": "CONFIRMED", "origin": "introduced",
                  "stakes": "none", "visible": True,
                  "likelihood": "rare", "cost": "quick",
                  "why_call": "Rare but real.", "call": "lean"}
        for finding in (old, new):
            findings_mod.annotate_calls([finding])
        payload, output_mod, chunks, scope = _payload([old, new, capped])
        text = output_mod.render_markdown(payload, chunks, scope)
        major_section = text.split("## Major", 1)[1].split("## Minor", 1)[0]
        self.assertNotIn("Old major", major_section)
        pre_section = text.split(
            "## Pre-existing (not from this change)", 1)[1].split(
            "## Tests and docs", 1)[0]
        self.assertIn("Old major", pre_section)
        self.assertIn("Call: separate task", pre_section)
        self.assertIn("Call: fix now", text)
        self.assertIn("Why: Money at stake.", text)
        self.assertIn("Proposed: 1 fix now, 1 lean, 1 separate task", text)
        self.assertIn("(was Major: rare, no stakes, visible)", text)


class StoreB10Test(unittest.TestCase):
    def test_apply_review_stores_new_fields(self):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b10-store-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        store_path = tmp / "findings.jsonl"
        snap = tmp / "snap"
        snap.mkdir()
        (snap / "a.py").write_text("line one\nline two\nline three\n",
                                   encoding="utf-8")
        finding = _finding(title="Stored defect")
        for key, value in (("origin", "introduced"), ("stakes", "money"),
                           ("visible", True), ("likelihood", "common"),
                           ("cost", "quick"), ("why_call", "Money."),
                           ("call", "fix now"),
                           ("severity_raw", "Major")):
            finding[key] = value
        folded = findings_mod.apply_review(
            str(store_path), "r1", [finding], ["a.py"], str(snap))
        self.assertEqual(len(folded["findings"]), 1)
        stored = findings_mod.load_store(str(store_path))
        record = next(iter(stored.values()))
        for key in ("origin", "stakes", "visible", "likelihood", "cost",
                    "why_call", "call", "severity_raw"):
            self.assertEqual(record[key], finding[key], key)
        # A later review refreshes the fields (latest verdict wins).
        finding["origin"] = "worsened"
        finding["call"] = "fix now"
        findings_mod.apply_review(
            str(store_path), "r2", [finding], ["a.py"], str(snap))
        refreshed = findings_mod.load_store(str(store_path))
        record = next(iter(refreshed.values()))
        self.assertEqual(record["origin"], "worsened")


if __name__ == "__main__":
    unittest.main()
