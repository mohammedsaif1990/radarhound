"""B34 FIX1: ``rh page`` plus the two counting rules.

T1-T8 (temp repos the way ``tests/test_config_cli_slash.py``
builds them), plus T9 (dry-run / missing-``json`` info never refreshes
the page) and T10 (``kind == "test"`` -> "tests" column, unknown
severities -> "other" column).
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import cli as cli_mod
from radarhound import config as config_mod
from radarhound import page as page_mod


def _workdir(prefix):
    return Path(tempfile.mkdtemp(prefix=prefix)).resolve()


def _write_config(root, text):
    conf_dir = root / ".radarhound"
    conf_dir.mkdir(parents=True, exist_ok=True)
    (conf_dir / "config.toml").write_text(text, encoding="utf-8")


def _write_review(root, name, payload):
    reviews_dir = root / ".radarhound" / "reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    (reviews_dir / (name + ".json")).write_text(
        json.dumps(payload), encoding="utf-8")


def _payload(rid, status="reviewed", findings=None, files=None,
              minutes=1.0, calls=2, budget="", scope="mr"):
    return {
        "id": rid,
        "range": "abcdef1234567890..1234567890abcdef",
        "scope_choice": scope,
        "status": status,
        "files": ["a.py"] if files is None else files,
        "minutes": minutes,
        "calls": {"count": calls, "seconds": 1.0},
        "budget_hit": budget,
        "findings": [] if findings is None else findings,
    }


@contextlib.contextmanager
def _chdir(path):
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_mod.main(argv)
    return code, out.getvalue(), err.getvalue()


class BuildPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b34-page-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_t1_default_config_one_row_per_key_in_order_no_changed(self):
        rows = config_mod.describe(self.tmp)
        self.assertTrue(rows)
        html = page_mod.build_page(self.tmp)
        positions = []
        for row in rows:
            marker = "<td>%s</td>" % row["key"]
            self.assertIn(marker, html)
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('class="changed"', html)

    def test_t2_changed_key_shows_changed_and_other_choices(self):
        _write_config(self.tmp, 'report_mode = "scout"\n')
        html = page_mod.build_page(self.tmp)
        self.assertIn('class="changed"', html)
        marker = "<td>report_mode</td>"
        self.assertIn(marker, html)
        row_start = html.index(marker)
        row_end = html.index("</tr>", row_start)
        self.assertIn('class="changed"', html[row_start:row_end])
        self.assertIn("rh config set report_mode hound", html)

    def test_t3_three_reviews_newest_first_with_counts_and_totals(self):
        _write_review(self.tmp, "2026-01-01t00",
                       _payload("r1", status="skipped"))
        _write_review(self.tmp, "2026-01-02t00",
                       _payload("r2", status="incomplete",
                                budget="over budget"))
        _write_review(self.tmp, "2026-01-03t00",
                       _payload("r3", status="reviewed", findings=[
                           {"title": "c1", "severity": "Critical"},
                           {"title": "m1", "severity": "Major"},
                           {"title": "m2", "severity": "Major"},
                           {"title": "d1", "kind": "doc",
                            "severity": "Minor"},
                       ]))
        rows = page_mod._read_reviews(self.tmp, 30)
        self.assertEqual([row["id"] for row in rows], ["r3", "r2", "r1"])
        reviewed = rows[0]
        self.assertEqual(reviewed["critical"], 1)
        self.assertEqual(reviewed["major"], 2)
        self.assertEqual(reviewed["minor"], 0)
        self.assertEqual(reviewed["docs"], 1)
        self.assertIn("over budget",
                      page_mod.build_page(self.tmp))
        html = page_mod.build_page(self.tmp)
        self.assertIn("Critical 1", html)
        self.assertIn("Major 2", html)
        self.assertIn("docs 1", html)

    def test_t4_unreadable_json_gives_unreadable_row(self):
        reviews_dir = self.tmp / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        (reviews_dir / "zzz-bad.json").write_text(
            "{not json", encoding="utf-8")
        html = page_mod.build_page(self.tmp)
        self.assertIn("unreadable", html)
        self.assertIn("</html>", html)

    def test_t5_escaping_no_raw_script_beyond_copy_button(self):
        _write_config(
            self.tmp, 'target_branch = "<script>alert(1)</script>"\n')
        _write_review(self.tmp, "2026-01-01t00",
                       _payload("r1", findings=[
                           {"title": "<script>alert(2)</script>",
                            "severity": "Major"},
                       ]))
        html = page_mod.build_page(self.tmp)
        self.assertIn("&lt;script&gt;", html)
        self.assertEqual(html.count("<script"), 1)


class WritePageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b34-write-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_t6_write_page_writes_file_without_temp_and_print_writes_nothing(self):
        target = self.tmp / ".radarhound" / "page.html"
        path = page_mod.write_page(self.tmp)
        self.assertEqual(path, target)
        self.assertTrue(target.is_file())
        self.assertFalse(
            (self.tmp / ".radarhound" / "page.html.tmp").exists())
        target.unlink()
        with _chdir(self.tmp):
            code, out, _err = _run_cli(["page", "--print"])
        self.assertEqual(code, 0)
        self.assertIn("<html", out)
        self.assertFalse(target.exists())


class SummaryTest(unittest.TestCase):
    """#369: the command says what is on the page, the path last."""

    def setUp(self):
        self.tmp = _workdir("rh-test-page-summary-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _page(self, *argv):
        with _chdir(self.tmp):
            code, out, _err = _run_cli(["page"] + list(argv))
        self.assertEqual(code, 0)
        return out.splitlines()

    def test_changed_options_then_runs_then_the_path(self):
        _write_config(self.tmp, 'report_mode = "scout"\n')
        _write_review(self.tmp, "2026-01-01t00",
                      _payload("r1", status="incomplete"))
        _write_review(self.tmp, "2026-01-02t00", _payload("r2", findings=[
            {"title": "m1", "severity": "Major"}]))
        lines = self._page()
        total = len(config_mod.describe(self.tmp))
        self.assertEqual(lines[:-1], [
            "options: 1 of %d differ from the default:" % total,
            '  report_mode = "scout"',
            "recent runs (newest first):",
            "  r2  reviewed, 1 files, 1.0 min, "
            "Critical 0, Major 1, Minor 0",
            "  r1  incomplete, 1 files, 1.0 min, "
            "Critical 0, Major 0, Minor 0",
        ])
        self.assertEqual(
            lines[-1], str(self.tmp / ".radarhound" / "page.html"))

    def test_no_changes_and_no_runs_say_so(self):
        lines = self._page()
        total = len(config_mod.describe(self.tmp))
        self.assertEqual(lines[:-1], [
            "options: 0 of %d differ from the default" % total,
            "recent runs: none",
        ])

    def test_at_most_five_runs_and_never_more_than_the_limit(self):
        for number in range(7):
            _write_review(self.tmp, "2026-01-0%dt00" % (number + 1),
                          _payload("r%d" % number))
        self.assertEqual(
            sum(1 for line in self._page() if line.startswith("  r")), 5)
        self.assertEqual(
            sum(1 for line in self._page("--limit", "2")
                if line.startswith("  r")), 2)

    def test_an_unreadable_run_and_a_long_value_stay_one_short_line(self):
        _write_config(self.tmp, "docs_globs = [%s]\n" % ", ".join(
            '"folder%d/**"' % number for number in range(30)))
        reviews_dir = self.tmp / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        (reviews_dir / "zzz-bad.json").write_text(
            "{not json", encoding="utf-8")
        lines = self._page()
        self.assertIn("  zzz-bad  unreadable", lines)
        globs = [line for line in lines if "docs_globs" in line]
        self.assertEqual(len(globs), 1)
        self.assertTrue(globs[0].endswith("..."))
        self.assertLess(len(globs[0]), 80)

    def test_control_characters_do_not_reach_the_terminal(self):
        _write_review(self.tmp, "2026-01-01t00", _payload(
            "\x1b[2Jr1", status="\x1b[31mreviewed\x9b\x07"))
        self.assertIn(
            "  [2Jr1  [31mreviewed, 1 files, 1.0 min, "
            "Critical 0, Major 0, Minor 0", self._page())

    def test_an_option_and_an_unreadable_run_print_no_control_character(self):
        _write_config(self.tmp, 'docs_globs = ["\\u009b2J/**"]\n')
        reviews_dir = self.tmp / ".radarhound" / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        (reviews_dir / "zz\x9b2Jbad.json").write_text(
            "{not json", encoding="utf-8")
        lines = self._page()
        self.assertIn('  docs_globs = [" 2J/**"]', lines)
        self.assertIn("  zz 2Jbad  unreadable", lines)

    def test_print_writes_the_html_without_the_summary(self):
        _write_review(self.tmp, "2026-01-01t00", _payload("r1"))
        lines = self._page("--print")
        self.assertIn("</html>", lines)
        self.assertFalse([line for line in lines if line.startswith(
            ("options: ", "recent runs"))])

    def test_a_limit_of_zero_or_less_lists_no_run(self):
        _write_review(self.tmp, "2026-01-01t00", _payload("r1"))
        for limit in ("0", "-1"):
            with self.subTest(limit=limit):
                self.assertIn(
                    "recent runs: none", self._page("--limit=" + limit))


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b34-refresh-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_t7_config_set_refreshes_only_when_page_exists(self):
        _write_config(self.tmp, 'report_mode = "hound"\n')
        with _chdir(self.tmp):
            code, _out, _err = _run_cli(["page"])
            self.assertEqual(code, 0)
            target = self.tmp / ".radarhound" / "page.html"
            self.assertTrue(target.is_file())
            code, _out, _err = _run_cli(
                ["config", "set", "report_mode", "scout"])
            self.assertEqual(code, 0)
            self.assertIn("scout", target.read_text(encoding="utf-8"))
            target.unlink()
            code, _out, _err = _run_cli(
                ["config", "set", "report_mode", "hound"])
            self.assertEqual(code, 0)
            self.assertFalse(target.exists())


class SlashPageTest(unittest.TestCase):
    def setUp(self):
        self.shadow = _workdir("rh-test-b34-shadow-")
        self.addCleanup(shutil.rmtree, str(self.shadow), True)
        self.cmds = _workdir("rh-test-b34-cmds-")
        self.addCleanup(shutil.rmtree, str(self.cmds), True)

    def test_t8_slash_install_writes_page_command_with_hint(self):
        _write_config(self.shadow, 'report_mode = "hound"\n')
        with _chdir(self.shadow):
            code, _out, _err = _run_cli(
                ["slash", "install", "--dir", str(self.cmds)])
        self.assertEqual(code, 0)
        page_file = self.cmds / "rh-page.md"
        self.assertTrue(page_file.is_file())
        self.assertIn("[--limit N]",
                      page_file.read_text(encoding="utf-8"))


class DryRunRefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b34-dry-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _patch_review(self, info):
        import radarhound.review as review_mod

        real = review_mod.run_review

        def fake(**kwargs):
            return dict(info)

        review_mod.run_review = fake
        self.addCleanup(setattr, review_mod, "run_review", real)

    def test_t9_missing_json_never_creates_or_rewrites_page(self):
        _write_config(self.tmp, 'report_mode = "hound"\n')
        target = self.tmp / ".radarhound" / "page.html"
        with _chdir(self.tmp):
            self._patch_review({"id": "x", "status": "reviewed"})
            code, _out, _err = _run_cli(["review", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertFalse(target.exists())
            page_mod.write_page(self.tmp)
            before = target.read_bytes()
            code, _out, _err = _run_cli(["review", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertEqual(target.read_bytes(), before)

    def test_t9_none_or_missing_report_path_never_refreshes(self):
        _write_config(self.tmp, 'report_mode = "hound"\n')
        target = self.tmp / ".radarhound" / "page.html"
        with _chdir(self.tmp):
            page_mod.write_page(self.tmp)
            before = target.read_bytes()
            self._patch_review({"id": "x", "status": "reviewed",
                                "json": None})
            code, _out, _err = _run_cli(["review", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertEqual(target.read_bytes(), before)
            missing = str(self.tmp / ".radarhound" / "reviews"
                          / "nope.json")
            self._patch_review({"id": "x", "status": "incomplete",
                                "json": missing})
            code, _out, _err = _run_cli(["review"])
            self.assertEqual(code, 1)
            self.assertEqual(target.read_bytes(), before)


class CountingRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-b34-count-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_t10_test_kind_docs_and_other_columns(self):
        _write_review(self.tmp, "2026-01-01t00",
                       _payload("r1", findings=[
                           {"title": "t1", "kind": "test",
                            "severity": "Critical"},
                           {"title": "t2", "kind": "TEST",
                            "severity": "minor"},
                           {"title": "d1", "kind": "doc",
                            "severity": "Major"},
                           {"title": "n1", "severity": "Nit"},
                           {"title": "e1", "severity": ""},
                           {"title": "c1", "severity": "Critical"},
                       ]))
        rows = page_mod._read_reviews(self.tmp, 30)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["critical"], 1)
        self.assertEqual(row["major"], 0)
        self.assertEqual(row["minor"], 0)
        self.assertEqual(row["tests"], 2)
        self.assertEqual(row["docs"], 1)
        self.assertEqual(row["other"], 2)
        html = page_mod.build_page(self.tmp)
        self.assertIn("tests 2", html)
        self.assertIn("docs 1", html)
        self.assertIn("other 2", html)


if __name__ == "__main__":
    unittest.main()
