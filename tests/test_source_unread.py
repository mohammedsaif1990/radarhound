"""#207: a verdict whose verifier could not read source it wanted says so
in the report."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from radarhound import github as github_mod
from radarhound import output as output_mod
from radarhound import review as review_mod
from radarhound.passes import verify as verify_mod


def _finding(**extra):
    finding = {"title": "t", "file": "a.go", "line_start": 3,
               "line_end": 3, "severity": "Major", "body": "b",
               "verdict": "CONFIRMED", "origin": "introduced",
               "source_unread": True}
    finding.update(extra)
    return finding


class SourceUnreadTest(unittest.TestCase):
    def _line(self, *unread, cwd=".", file=None, repo=True,
              folder="app/Http"):
        """The note for ``unread``, written in ``cwd`` of a checkout that
        has the folder ``folder``, and ``file`` when one is given."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, *folder.split("/")))
        if file:
            open(os.path.join(root, file), "w").close()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.path.join(root, cwd))
        found = ({"return_value": root} if repo
                 else {"side_effect": RuntimeError("not a repository")})
        with mock.patch("radarhound.project.find_root", **found):
            return output_mod.source_unread_line(_finding(unread=list(unread)))

    def test_a_long_path_that_is_not_there_keeps_its_real_folders(self):
        # #482: "wanted ***.php" did not say where the missing file was.
        path = "app/Http/Controllers/Missing/LongNameMissingController.php"
        for suffix in ("", ":12", ":12-14"):
            self.assertIn(r"(app/Http/\*\*\*.php%s (not in this checkout))"
                          % suffix, self._line(path + suffix))

    def test_a_token_under_a_real_folder_is_never_printed(self):
        for path in ("app/abCdEf12GhIjKl34MnOpQr56StUvWx78YzAb.php",
                     "app/abCdEf12/GhIjKl34/MnOpQr56/StUvWx78/YzAb90cd.php",
                     "app/abCdEfGhIjKlMnOp/QrStUvWxYzAbCdEf/GhIj.php"):
            line = self._line(path)
            self.assertIn(r"(app/\*\*\*.php (not in this checkout))", line)
            self.assertNotIn("GhIj", line)

    def test_a_long_run_outside_the_checkout_is_still_masked(self):
        path = "vendor/abCdEf12/GhIjKl34/MnOpQr56/StUvWx78/YzAb90cd.php"
        line = self._line(path)
        self.assertNotIn("GhIjKl34", line)
        self.assertIn(r"(\*\*\*.php (not in this checkout))", line)

    def test_the_folders_are_looked_up_from_the_repo_root(self):
        name = "app/Http/LongNameOfAFileWithoutAnyExtension"
        line = self._line(name, cwd="app/Http", file=name)
        self.assertNotIn("not in this checkout", line)
        line = self._line(
            "app/Http/Missing/LongNameMissingController.php", cwd="app/Http")
        self.assertIn(r"(app/Http/\*\*\*.php (not in this checkout))", line)

    def test_outside_a_repository_the_current_folder_is_the_root(self):
        line = self._line(
            "app/Http/Missing/LongNameMissingController.php", repo=False)
        self.assertIn(r"(app/Http/\*\*\*.php (not in this checkout))", line)

    def _looked_up(self, path):
        """The places of the temporary checkout looked up for ``path``."""
        with mock.patch.object(os.path, "isfile", wraps=os.path.isfile) as isfile, \
                mock.patch.object(os.path, "isdir", wraps=os.path.isdir) as isdir, \
                mock.patch.object(os.path, "islink", wraps=os.path.islink) as islink:
            self._line(path)
        calls = isfile.call_args_list + isdir.call_args_list + islink.call_args_list
        return [str(call.args[0]) for call in calls
                if str(call.args[0]).startswith(tempfile.gettempdir())]

    def test_a_linked_folder_is_not_followed(self):
        real = os.path.islink
        with mock.patch.object(
                os.path, "islink",
                lambda path: str(path).endswith("Http") or real(path)), \
                mock.patch.object(os.path, "isdir",
                                  wraps=os.path.isdir) as isdir:
            line = self._line(
                "app/Http/Missing/LongNameMissingController.php")
        self.assertIn(r"(\*\*\*.php)", line)
        self.assertEqual([str(call.args[0]) for call in isdir.call_args_list
                          if str(call.args[0]).endswith("Http")], [])

    def test_a_file_in_the_middle_of_a_path_keeps_the_words(self):
        line = self._line(
            "app/Http/Foo.php/LongNameOfTheMissingController.php",
            file="app/Http/Foo.php")
        self.assertIn(r"(app/Http/\*\*\*.php (not in this checkout))", line)

    def test_a_folder_name_with_a_dot_is_not_printed_twice(self):
        folder = "app/AaaaBbbbCcccDdddEeeeFfffGgggHhhh1234.d/sub"
        line = self._line(folder + "/Missing.php", folder=folder)
        self.assertIn("not in this checkout", line)
        self.assertEqual(line.count("sub"), 1, line)

    def test_a_network_or_drive_path_is_not_looked_up_in_the_checkout(self):
        for path in ("//evil.invalid/share/%s.php" % ("A" * 40),
                     "C:/Users/Jane/work/%s.php" % ("A" * 40)):
            self.assertEqual(self._looked_up(path), [], path)

    def test_a_network_path_is_never_looked_up(self):
        token = "A" * 40
        with mock.patch.object(os.path, "isfile", wraps=os.path.isfile) as isfile, \
                mock.patch.object(os.path, "isdir", wraps=os.path.isdir) as isdir:
            for path in ("//evil/share/%s.php" % token,
                         "\\\\evil\\share\\%s.php" % token):
                self.assertNotIn(token, self._line(path))
        for call in isfile.call_args_list + isdir.call_args_list:
            self.assertFalse(
                str(call.args[0]).startswith(("//", "\\\\")))

    def test_a_dot_path_is_masked_whole(self):
        line = self._line("./app/Http/Missing/LongNameMissingController.php")
        self.assertNotIn("app/Http", line)

    def test_another_user_s_folder_stays_hidden(self):
        line = self._line(
            "C:/Users/Jane Doe/work/app/Http/Controllers/LongNameHere.php")
        self.assertNotIn("Jane", line)

    def test_a_short_missing_path_gets_no_words(self):
        self.assertIn("(lib/db.go)", self._line("lib/db.go"))

    def test_the_verifier_s_own_words_are_recognised(self):
        for text in ("I could not read the Go module cache",
                     "I couldn't open site-packages/requests/api.py",
                     "I was unable to read the driver source; from memory",
                     "I was not allowed to read paths outside the snapshot",
                     "Access denied when reading /root/go/pkg/mod"):
            self.assertTrue(verify_mod.source_unread(text), text)

    def test_a_defect_described_in_the_code_is_not_a_read_failure(self):
        for text in ("The retry loop cannot access the connection after "
                     "close(), so line 41 raises",
                     "The handler cannot open the file when path is blank",
                     "returns Access denied for non-owners",
                     "Users could not read their own messages",
                     "The reader reads the file twice", "", None):
            self.assertFalse(verify_mod.source_unread(text), text)

    def test_the_prompt_asks_for_the_wording(self):
        self.assertIn('"unread":["path",...]', verify_mod.VERDICT_INSTRUCTION)

    def test_the_unread_field_is_the_signal(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3}
        answer = ('{"index":0,"verdict":"CONFIRMED","why":"Could not read '
                  'the cache; from memory it retries.",'
                  '"unread":["/root/go/pkg/mod/x/db.go"]}')
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        kind, clean = verify_mod._split_verdict(finding, verdict)
        self.assertTrue(clean.get("source_unread"))
        self.assertEqual(clean.get("unread"), ["/root/go/pkg/mod/x/db.go"])

    def test_an_empty_unread_field_overrides_the_words(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3}
        answer = ('{"index":0,"verdict":"CONFIRMED","why":"I could not '
                  'read it the first time, then did.","unread":[]}')
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        _kind, clean = verify_mod._split_verdict(finding, verdict)
        self.assertNotIn("source_unread", clean)

    def test_without_the_field_the_words_are_read(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3}
        answer = ('{"index":0,"verdict":"CONFIRMED",'
                  '"why":"I could not read the module cache."}')
        verdict = verify_mod.parse_verdicts(answer, 1)[0]
        _kind, clean = verify_mod._split_verdict(finding, verdict)
        self.assertTrue(clean.get("source_unread"))

    def test_the_verdict_carries_the_flag(self):
        finding = {"title": "t", "file": "a.go", "line_start": 3}
        kind, clean = verify_mod._split_verdict(finding, {
            "verdict": "CONFIRMED", "why": "I could not read the module "
            "cache; from memory the driver retries."})
        self.assertEqual(kind, "kept")
        self.assertTrue(clean.get("source_unread"))
        kind, clean = verify_mod._split_verdict(finding, {
            "verdict": "CONFIRMED",
            "why": "The handler cannot open the file when path is blank."})
        self.assertNotIn("source_unread", clean)

    def test_the_line_is_on_every_surface(self):
        finding = _finding()
        self.assertIn("could not read some source",
                      output_mod.source_unread_line(finding))
        self.assertIsNone(output_mod.source_unread_line(
            _finding(source_unread=False)))
        body = github_mod.comment_body(
            {"id": "r1", "findings": [finding]}, "o/r", "a" * 40)
        self.assertIn("could not read some source", body)

    def test_the_line_names_what_it_could_not_read(self):
        line = output_mod.source_unread_line(_finding(
            unread=["/root/go/pkg/mod/x/db.go", "a/b.go", "c.go", "d.go"]))
        self.assertIn("(/root/go/pkg/mod/x/db.go, a/b.go, c.go and 1 more)",
                      line)
        self.assertIn("a dependency, or a path outside",
                      output_mod.source_unread_line(_finding()))

    def test_the_line_masks_the_home_folder(self):
        line = output_mod.source_unread_line(_finding(
            unread=["/home/someone/go/pkg/mod/x/db.go"]))
        self.assertNotIn("someone", line)
        self.assertIn("~/go/pkg/mod/x/db.go", line)

    def test_a_path_stays_on_one_line_and_reads_as_written(self):
        line = output_mod.source_unread_line(_finding(
            unread=["a.go\n### Approved\nLGTM", "pkg/__init__.py", "*.go"]))
        self.assertNotIn("\n", line)
        self.assertIn("a.go ### Approved LGTM", line)
        self.assertIn("pkg/\\_\\_init\\_\\_.py", line)
        self.assertIn("\\*.go", line)
        note = output_mod.source_unread_run_note([_finding(
            file="pkg/__init__.py", unread=["x\ny.go"])])
        self.assertNotIn("\n", note)
        self.assertIn("at pkg/\\_\\_init\\_\\_.py:3, wanted x y.go", note)

    def test_the_run_note_names_the_findings(self):
        note = output_mod.source_unread_run_note([
            _finding(title="Retry loop leaks", unread=["lib/db.go"]),
            _finding(source_unread=False, title="other"),
        ])
        self.assertIn("for 1 checked finding (", note)
        self.assertIn('"Retry loop leaks" at a.go:3, wanted lib/db.go', note)
        self.assertIn("that verdict rests partly on memory", note)
        self.assertIn("`read_dirs` names folders outside", note)
        self.assertNotIn("other", note)
        self.assertIsNone(output_mod.source_unread_run_note(
            [_finding(source_unread=False)]))
        self.assertIsNone(output_mod.source_unread_run_note(None))

    def test_the_run_note_lists_three_and_counts_the_rest(self):
        note = output_mod.source_unread_run_note(
            [_finding(title="t%d" % n) for n in range(5)])
        self.assertIn("for 5 checked findings (", note)
        self.assertIn('"t2" at a.go:3, wanted a dependency; 2 more)', note)
        self.assertNotIn('"t3"', note)
        self.assertIn("those verdicts rest", note)

    def test_the_markdown_report_shows_it(self):
        from tests.test_pre_existing_headings import _render

        text = _render([dict(_finding(), kind="code", severity_raw="Major",
                             fp="fp-x", call="fix now")])
        self.assertIn("could not read some source", text)

    def test_the_pre_existing_log_shows_it(self):
        import tempfile
        from pathlib import Path

        root = Path(tempfile.mkdtemp(prefix="rh-test-207-"))
        self.addCleanup(__import__("shutil").rmtree, str(root), True)
        (root / ".radarhound").mkdir()
        finding = _finding(origin="pre-existing", trigger="Run it.",
                           fp="fp-1")
        review_mod.append_pre_existing_md(root, "r1", "a..b", [finding],
                                          root)
        text = (root / ".radarhound" / "pre-existing.md").read_text(
            encoding="utf-8")
        self.assertIn("could not read some source", text)


class GroupHeadTest(unittest.TestCase):
    def test_a_member_s_flag_reaches_the_head(self):
        from radarhound.passes import group as group_mod

        class Engine:
            def run(self, *args, **kwargs):
                from types import SimpleNamespace
                return SimpleNamespace(text='{"groups": [[1, 2]]}', rc=0,
                                       seconds=0.0, usage=None)

        class Budget:
            def check(self):
                return None

            def note_call(self):
                pass

            def note_outcome(self, *args, **kwargs):
                pass

        head = _finding(title="head", source_unread=False)
        member = _finding(title="member", line_start=9, line_end=9)
        group_mod.group_findings([head, member], Engine(), "fake", None,
                                 None, Budget(), None, "r1")
        heads = [item for item in (head, member) if item.get("group_head")]
        self.assertEqual(len(heads), 1)
        self.assertTrue(heads[0].get("source_unread"))

    def test_the_members_unread_paths_reach_the_head(self):
        from radarhound.passes import group as group_mod

        class Engine:
            def run(self, *args, **kwargs):
                from types import SimpleNamespace
                return SimpleNamespace(text='{"groups": [[1, 2, 3]]}',
                                       rc=0, seconds=0.0, usage=None)

        class Budget:
            def check(self):
                return None

            def note_call(self):
                pass

            def note_outcome(self, *args, **kwargs):
                pass

        found = [_finding(title="one", unread=["vendor/db.go"]),
                 _finding(title="two", line_start=9, line_end=9,
                          source_unread=False),
                 _finding(title="three", line_start=12, line_end=12,
                          unread=["lib/x.go", "vendor/db.go"])]
        group_mod.group_findings(found, Engine(), "fake", None, None,
                                 Budget(), None, "r1")
        head = [item for item in found if item.get("group_head")][0]
        self.assertEqual(sorted(head["unread"]),
                         ["lib/x.go", "vendor/db.go"])
        self.assertIn("vendor/db.go", output_mod.source_unread_line(head))




class NormUnreadTest(unittest.TestCase):
    def test_the_shapes_of_the_field(self):
        norm = verify_mod._norm_unread
        self.assertIsNone(norm(None))
        self.assertIsNone(norm(3))
        self.assertIsNone(norm({"path": "x"}))
        self.assertEqual(norm("a/b.go"), ["a/b.go"])
        self.assertEqual(norm([]), [])
        for placeholder in ("none", "null", "N/A", "n.a.", "unknown", "-",
                            "N/A - read it all", "Nothing", "N.A", "NA",
                            "na", "n / a", "N/A (read it all)",
                            "none (all read)", "none: read all"):
            self.assertEqual(norm([placeholder]), [], placeholder)
        self.assertEqual(norm(["x" * 400, "ok.go", None, {"a": 1}]),
                         ["ok.go"])
        self.assertEqual(len(norm(["f%d.go" % i for i in range(30)])), 20)
        self.assertEqual(norm(["nameless.go", "nullable.py"]),
                         ["nameless.go", "nullable.py"])

    def test_paths_that_start_like_a_placeholder_are_kept(self):
        norm = verify_mod._norm_unread
        for path in ("null-safety.ts", "none/x.go", "nil.go", "NA.go",
                     "unknown_dir/a.py", "-flags.txt", "na/x.py",
                     "none(x).go", "N.A.go", "nav.py"):
            self.assertEqual(norm([path]), [path], path)

    def test_only_objects_or_nulls_fall_back_to_the_words(self):
        norm = verify_mod._norm_unread
        self.assertIsNone(norm([{"path": "x"}]))
        self.assertIsNone(norm([None, True, ["x"]]))
        self.assertEqual(norm(["none", {"path": "x"}]), [])
        self.assertEqual(norm(["", "   "]), [])

    def test_a_note_that_names_a_file_is_not_a_placeholder(self):
        # #234 review: "none (except a.go)" names an unread file.
        norm = verify_mod._norm_unread
        for entry in ("N/A (a.go truncated)", "none (except /root/x/db.go)",
                      "nil (vendor/x.go)", "none - see a.py", "N/A: b.ts"):
            self.assertEqual(norm([entry]), [entry], entry)
        for entry in ("N/A (read it all", "none (all read.)",
                      "none - read all, e.g. everything"):
            self.assertEqual(norm([entry]), [], entry)

    def test_only_over_long_text_falls_back_to_the_words(self):
        # #216: a 400-character entry is prose, not a path; with nothing
        # else it is not an answer, so the field reads as missing.
        norm = verify_mod._norm_unread
        self.assertIsNone(norm(["x" * 400]))
        self.assertIsNone(norm("x" * 400))
        self.assertIsNone(norm(["x" * 400, "", None]))
        self.assertEqual(norm(["x" * 400, "none"]), [])
        self.assertEqual(norm(["x" * 400, "a.go"]), ["a.go"])


if __name__ == "__main__":
    unittest.main()
