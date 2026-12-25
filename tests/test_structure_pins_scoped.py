"""B26: scoped structure pins follow scoped pins, one git grep (red at base)."""

import shutil
import unittest
from pathlib import Path

from radarhound import gitutil as gitutil_mod
from radarhound import structure as structure_mod
from tests.test_structure_pins import _change_foo, _cfg, _commit, _git, _make_repo, _scope


def _repo(head_foo, test_text, base_foo="base\n", extra=None):
    repo, base = _make_repo(foo=base_foo, test=test_text, extra=extra)
    head = _change_foo(repo, content=head_foo)
    return repo, base, head


class ScopedPinsTest(unittest.TestCase):
    def test_scoped_named_a84(self):
        base_foo = "a.setOnDismissListener { keepMe } .show()\n"
        head_foo = "b.setOnDismissListener { other } .show()\n" + base_foo
        test = (
            'val t = read("src/Foo.kt")\n'
            'val scoped = t.substringAfter(".setOnDismissListener").substringBefore(".show()")\n'
            'assertThat(scoped).contains("keepMe")\n'
        )
        repo, base, head = _repo(head_foo, test, base_foo=base_foo)
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["file"], "tests/FooTest.kt")
        self.assertEqual(finding["line_start"], 3)
        self.assertIn('(scoped)', finding["title"])
        self.assertIn('expects contains "keepMe" in Foo.kt (scoped)', finding["title"])
        self.assertIn("Scope:", finding["body"])

    def test_inline_scope(self):
        base_foo = "a.setOnDismissListener { keepMe } .show()\n"
        head_foo = "b.setOnDismissListener { other } .show()\n" + base_foo
        test = (
            'val t = read("src/Foo.kt")\n'
            'assertThat(t.substringAfter(".setOnDismissListener").substringBefore(".show()")).contains("keepMe")\n'
        )
        repo, base, head = _repo(head_foo, test, base_foo=base_foo)
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(len(findings), 1)
        self.assertIn("(scoped)", findings[0]["title"])
        self.assertIn("Scope:", findings[0]["body"])

    def test_the_scope_is_named_without_its_comments(self):
        test = (
            'val t = read("src/Foo.kt")\n'
            'assertThat(t.substringAfter("x") // the body\n'
            '    .substringBefore("y")).contains("keep")\n'
        )
        repo, base, head = _repo("x[ gone ]y", test, base_foo="x[ keep ]y")
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(len(findings), 1)
        self.assertIn('.substringAfter("x") .substringBefore("y").',
                      findings[0]["body"])

    def test_chained_named_scope(self):
        base_foo = "x[ keep ]y tail"
        head_foo = "x[ gone ]y tail"
        test = (
            'val t = read("src/Foo.kt")\n'
            'val a = t.substringAfter("x")\n'
            'val b = a.substringBefore("y")\n'
            'assertThat(b).contains("keep")\n'
        )
        repo, base, head = _repo(head_foo, test, base_foo=base_foo)
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["line_start"], 4)
        self.assertIn("in Foo.kt (scoped)", finding["title"])

    def test_missing_delimiter_green_guard(self):
        # Delimiter absent in base and head: scoped text is the whole text,
        # literal present in both ends gives no finding before and after.
        base_foo = "hello keepMe world\n"
        head_foo = "hello keepMe world plus\n"
        test = (
            'val t = read("src/Foo.kt")\n'
            'val s = t.substringAfter("zzzNoSuchDelimiter")\n'
            'assertThat(s).contains("keepMe")\n'
        )
        repo, base, head = _repo(head_foo, test, base_foo=base_foo)
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(findings, [])

    def test_unknown_scope_skipped(self):
        base_foo = "val x = oldName\n"
        head_foo = "val x = newName\n"
        test = (
            'val t = read("src/Foo.kt")\n'
            'val s = t.substringAfter(marker)\n'
            'assertThat(s).contains("oldName")\n'
        )
        repo, base, head = _repo(head_foo, test, base_foo=base_foo)
        self.addCleanup(shutil.rmtree, str(repo), True)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(findings, [])


class SpeedPathTest(unittest.TestCase):
    def test_show_text_runs_once_for_single_hit(self):
        test_hit = (
            'val host = read("src/Foo.kt")\n'
            'assertThat(host).contains("oldName")\n'
        )
        extra = {
            "tests/BarTest.kt": 'val x = 1\nassertThat(x).contains("zzz")\n',
            "tests/BazTest.kt": 'val y = 2\nassertThat(y).contains("qqq")\n',
        }
        repo, base = _make_repo(test=test_hit, extra=extra)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change_foo(repo)
        calls = []
        original = structure_mod._show_text

        def counting(root, sha, path):
            if str(path).endswith("Test.kt"):
                calls.append(str(path))
            return original(root, sha, path)

        structure_mod._show_text = counting
        try:
            structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        finally:
            structure_mod._show_text = original
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("FooTest.kt"))

    def test_grep_no_match_green_guard(self):
        test = 'val t = read("src/Other.kt")\nassertThat(t).contains("zzz")\n'
        repo, base = _make_repo(test=test)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change_foo(repo)
        findings = structure_mod.stale_text_pins(repo, _scope(base, head), _cfg())
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
