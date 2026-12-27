"""Paths cited in changed docs that do not exist at head (#148)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from radarhound import docrefs as docrefs_mod
from radarhound import output as output_mod
from radarhound import router as router_mod
from radarhound.config import default_config


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=str(repo), check=True,
                          capture_output=True, text=True).stdout


class CitedPathsTest(unittest.TestCase):
    def test_paths_with_a_folder_and_an_extension(self):
        text = ("See `src/app/main.py:12`, tools/run.sh and docs/a.md. "
                "Not https://host/x/y.py, /usr/lib/z.so, and/or, 1/2, "
                "src/*.py or {src}/x.py.")
        self.assertEqual(docrefs_mod.cited_paths(text),
                         ["src/app/main.py", "tools/run.sh", "docs/a.md"])

    def test_a_systemd_prefixed_absolute_path_is_not_cited(self):
        # #242: "-/etc/app/alert.env" was listed as a missing path; the
        # "-" is systemd's optional-file prefix before an absolute path.
        text = ("EnvironmentFile=-/etc/app/alert.env, "
                "ExecStartPre=+/usr/bin/setup.sh, "
                "ExecStart=-/opt/app/run.sh and etc/app/real.env")
        self.assertEqual(docrefs_mod.cited_paths(text), ["etc/app/real.env"])

    def test_domains_and_ratios_are_not_paths_but_http_folders_are(self):
        # #151 review: bare domains and number ratios were listed as
        # missing paths, and a folder named http/ was never checked.
        text = ("clone github.com/u/r.git, see example.com/docs/a.md, "
                "www.host.org/x.py, ratio 1/2.5; but http/server.py, "
                "httpclient/x.py and v1/api.py are paths.")
        self.assertEqual(docrefs_mod.cited_paths(text),
                         ["http/server.py", "httpclient/x.py", "v1/api.py"])

    def test_missing_refs_resolve_from_root_and_doc_folder(self):
        files = {"src/a.py", "docs/guide/b.md"}
        folders = {"src", "docs", "docs/guide", "old"}
        added = {"docs/guide/index.md": {
            3: "uses src/a.py and ../guide/b.md",
            4: "and ./b.md, src/gone.py",
            9: "old/thing.txt",
        }}
        self.assertEqual(
            docrefs_mod.missing_refs(added, files, folders),
            ([{"doc": "docs/guide/index.md", "line": 4, "ref": "src/gone.py"},
              {"doc": "docs/guide/index.md", "line": 9,
               "ref": "old/thing.txt"}], 2))

    def test_ignored_paths_are_not_listed(self):
        added = {"a.md": {1: "edit .rh/config.toml and src/gone.py"}}
        entries, total = docrefs_mod.missing_refs(
            added, set(), {".rh", "src"},
            ignored=lambda paths: [p for p in paths if p.startswith(".rh/")])
        self.assertEqual([e["ref"] for e in entries], ["src/gone.py"])
        self.assertEqual(total, 1)

    def test_the_list_is_capped(self):
        added = {"a.md": {n: "x/%d.py" % n for n in range(1, 80)}}
        entries, total = docrefs_mod.missing_refs(added, set(), {"x"})
        self.assertEqual(len(entries), docrefs_mod.MAX_PER_REVIEW)
        self.assertEqual(total, 79)

    def test_a_path_under_no_folder_at_head_is_not_listed(self):
        # #224: a runtime or example path a doc describes ("the app writes
        # data/cache/run.json") is not a repository path.
        files = {"src/a.py", "docs/guide/b.md"}
        folders = {"src", "docs", "docs/guide"}
        added = {"docs/guide/index.md": {
            1: "the app writes data/cache/run.json at run time",
            2: "see src/gone.py and ../gone.md",
            3: "and ../../src/lost.py, ../other/c.md",
            4: "and ./local/d.md",
        }}
        self.assertEqual(
            [(e["line"], e["ref"]) for e in docrefs_mod.missing_refs(
                added, files, folders)[0]],
            [(2, "src/gone.py"), (2, "../gone.md"),
             (3, "../../src/lost.py")])

    def test_a_folder_under_the_doc_folder_counts(self):
        folders = {"docs", "docs/guide"}
        added = {"docs/a.md": {1: "guide/gone.md"}}
        self.assertEqual(
            docrefs_mod.missing_refs(added, set(), folders),
            ([{"doc": "docs/a.md", "line": 1, "ref": "guide/gone.md"}], 1))

    def test_a_typo_or_a_base_folder_is_still_listed(self):
        # #232 review: a mistyped top folder, or one the change renamed or
        # removed, is a stale citation, not a runtime path.
        folders = {"radarhound", "src"}
        added = {"a.md": {1: "radarhoud/cli.py, lib/x.py, data/run.json"}}
        self.assertEqual(
            [e["ref"] for e in docrefs_mod.missing_refs(
                added, set(), folders, base_folders={"lib"})[0]],
            ["radarhoud/cli.py", "lib/x.py"])


    def test_a_path_given_as_an_example_is_marked_and_stands_last(self):
        # #368: illustrative paths were listed like stale citations.
        added = {"a.md": {
            1: "- For example, `src/a.py` or `src/b.py`. See `src/c.py`.",
            2: "- Skips generated files, such",
            3: "  as `src/d.py`,",
            4: "  e.g. in `src/e.py`! Then src/f.py",
            5: "- src/g.py is an item of its own",
            7: "An example path: `src/h.py`",
            9: "src/i.py is above, for instance src/i.py",
            11: "examples/x.md names src/j.py for example",
        }}
        entries, total = docrefs_mod.missing_refs(added, set(), {"src"})
        self.assertEqual(
            [entry["ref"][4] for entry in entries if "example" not in entry],
            list("cfgij"))
        self.assertEqual(
            [entry["ref"][4] for entry in entries[5:]], list("abdeh"))
        self.assertEqual(total, 10)

    def test_an_example_ends_with_its_sentence_or_its_block(self):
        lines = ["E.g. `src/a.py`, i.e. `src/b.py`", ""]
        for block in ("## Example files", "| an example |", "```for example"):
            lines += [block, "See `src/x.py`", ""]
        for block in ("+ ", "1. ", "2) ", "# ", "| ", "> ", "``` ", "~~~ "):
            lines += ["For example:", block + "`src/x.py`", ""]
        entries, _total = docrefs_mod.missing_refs(
            {"a.md": dict(enumerate(lines, 1))}, set(), {"src"})
        self.assertEqual([(entry["ref"], entry.get("example", False))
                          for entry in entries],
                         [("src/x.py", False)] * 11
                         + [("src/a.py", True), ("src/b.py", True)])

    def test_a_placeholder_name_is_not_a_path(self):
        self.assertEqual(
            docrefs_mod.cited_paths(
                "path/to/a.py, src/foo.py, foo/b.py, src/bar/c.py; but "
                "src/food.py, bars/d.py and my-path/to.py"),
            ["src/food.py", "bars/d.py", "my-path/to.py"])


class FindInRepoTest(unittest.TestCase):
    def test_only_added_lines_and_only_missing_paths(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-docrefs-"))
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "t")
        (repo / "src").mkdir()
        (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "LIST.md").write_text("old/gone.py\n", encoding="utf-8")
        (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        (repo / "docs").mkdir()
        (repo / "docs" / "caf\u00e9.md").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        base = _git(repo, "rev-parse", "HEAD").strip()
        with open(repo / "LIST.md", "a", encoding="utf-8") as handle:
            handle.write("- src/a.py: kept\n- src/b.py: removed\n"
                         "- build/out.js: generated\n"
                         "- docs/caf\u00e9.md: accented\n")
        _git(repo, "commit", "-qam", "head")
        head = _git(repo, "rev-parse", "HEAD").strip()
        diff = _git(repo, "diff", "%s..%s" % (base, head), "--", "LIST.md")
        found = docrefs_mod.find(repo, head, ["LIST.md"], {"LIST.md": diff})
        # Ignored (build/) and non-ASCII (docs/caf\u00e9.md) are not listed.
        self.assertEqual(found, ([{"doc": "LIST.md", "line": 3,
                                   "ref": "src/b.py"}], 1))

    def test_a_folder_the_change_renamed_is_still_listed(self):
        repo = Path(tempfile.mkdtemp(prefix="rh-test-docrefs-"))
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "t")
        (repo / "lib").mkdir()
        (repo / "lib" / "x.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "README.md").write_text("intro\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        base = _git(repo, "rev-parse", "HEAD").strip()
        _git(repo, "mv", "lib", "src")
        with open(repo / "README.md", "a", encoding="utf-8") as handle:
            handle.write("see lib/x.py; the app writes data/run.json\n")
        _git(repo, "commit", "-qam", "head")
        head = _git(repo, "rev-parse", "HEAD").strip()
        diff = _git(repo, "diff", "%s..%s" % (base, head), "--", "README.md")
        self.assertEqual(
            docrefs_mod.find(repo, head, ["README.md"], {"README.md": diff},
                             base_sha=base),
            ([{"doc": "README.md", "line": 2, "ref": "lib/x.py"}], 1))
        self.assertEqual(
            docrefs_mod.find(repo, head, ["README.md"], {"README.md": diff}),
            ([], 0))

    def test_a_git_failure_returns_nothing(self):
        self.assertEqual(docrefs_mod.find(
            "/nonexistent-rh", "h", ["a.md"], {"a.md": "@@ -0,0 +1 @@\n+x/y.py\n"}),
            ([], 0))


def _scope(files):
    return SimpleNamespace(
        files=[SimpleNamespace(path=p, added=a, deleted=0, status="modified",
                               old_path="") for p, a in files],
        head_sha="h" * 40, base_sha="b" * 40, range_from="b" * 40,
        incremental=False)


class ReasonAndReportTest(unittest.TestCase):
    def test_the_reason_names_prose_documents_not_reviewed(self):
        scope = _scope([("app.py", 5), ("tools/LIST.md", 800),
                        ("notes.md", 3)])
        decision = router_mod.decide(scope, default_config(), {})
        self.assertTrue(decision.review)
        self.assertIn("; not reviewed: 2 prose documents (notes.md, "
                      "tools/LIST.md)", decision.reason)

    def test_the_report_lists_missing_cited_paths(self):
        scope = _scope([("a.md", 2)])
        decision = SimpleNamespace(review=True, depth="light", reason="r")
        payload = output_mod.build_payload(
            "rid1", scope, decision, [], [], [], [], [], [], None,
            {"hunt": "?", "verify": "?"}, 1.0)
        payload["doc_missing_refs"] = [
            {"doc": "a.md", "line": 2, "ref": "src/gone.py"},
            {"doc": "a.md", "line": 3, "ref": "src/x.py", "example": True}]
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn("## Paths cited in changed docs that do not exist", md)
        self.assertIn("- a.md:2 cites `src/gone.py`\n", md)
        self.assertIn("- a.md:3 cites `src/x.py` (as an example)\n", md)
        self.assertNotIn("more not shown", md)
        payload["doc_missing_refs_total"] = 52
        md = output_mod.render_markdown(payload, [], scope)
        self.assertIn("- ... and 50 more not shown", md)
        del payload["doc_missing_refs"]
        self.assertNotIn("Paths cited in changed docs",
                         output_mod.render_markdown(payload, [], scope))


if __name__ == "__main__":
    unittest.main()
