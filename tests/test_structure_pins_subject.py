"""B29: a source-text pin is checked only against the file its subject reads."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import structure as structure_mod
from radarhound.scope import ChangedFile, Scope
from tests.test_structure_pins import _cfg, _git


def _make_repo(files):
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b29-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", *files.keys())
    _git(repo, "commit", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD").strip()


def _change(repo, files):
    for rel, content in files.items():
        (repo / rel).write_text(content, encoding="utf-8")
    _git(repo, "add", *files.keys())
    _git(repo, "commit", "-m", "change")
    return _git(repo, "rev-parse", "HEAD").strip()


def _scope(base, head, *paths):
    return Scope(
        base_sha=base, head_sha=head, range_from=base,
        files=[ChangedFile(path=p, added=1, deleted=1,
                            status="M", old_path=None) for p in paths],
        incremental=False)


PIN_TEST = (
    'private fun source(path: String): String = java.io.File(path).readText()\n'
    'val printer = source("x/ReceiptPrinter.kt")\n'
    'val other = source("x/CartViewModel.kt")\n'
    'assertThat(printer).doesNotContain("isActive ==")\n'
)

PRINTER_BASE = "class ReceiptPrinter\nval mode = 1\n"
CART_BASE = "class CartViewModel\nval mode = 1\n"


class A91PinScopeTest(unittest.TestCase):
    def test_change_to_unnamed_file_gives_nothing(self):
        files = {
            "src/ReceiptPrinter.kt": PRINTER_BASE,
            "src/CartViewModel.kt": CART_BASE,
            "tests/PrinterPinTest.kt": PIN_TEST,
        }
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(
            repo, {"src/CartViewModel.kt":
                   CART_BASE + "val check = isActive == true\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/CartViewModel.kt"), _cfg())
        self.assertEqual(findings, [])

    def test_change_to_read_file_blames_it(self):
        files = {
            "src/ReceiptPrinter.kt": PRINTER_BASE,
            "src/CartViewModel.kt": CART_BASE,
            "tests/PrinterPinTest.kt": PIN_TEST,
        }
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(
            repo, {"src/ReceiptPrinter.kt":
                   PRINTER_BASE + "val check = isActive == true\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/ReceiptPrinter.kt"), _cfg())
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["file"], "tests/PrinterPinTest.kt")
        self.assertEqual(finding["line_start"], 4)
        self.assertIn('expects no "isActive ==" in ReceiptPrinter.kt',
                      finding["title"])
        self.assertEqual(finding["evidence"][1], "src/ReceiptPrinter.kt")


SCOPED_TEST = (
    'val host = source("x/A.kt")\n'
    'val other = source("x/B.kt")\n'
    'val body = host.substringAfter("fun go(")\n'
    'assertThat(body).contains("lock")\n'
)

A_BASE = "header fun go( lock tail\n"
B_BASE = "lock stuff\n"


class ScopedFilePinTest(unittest.TestCase):
    def test_scoped_change_to_other_named_file_gives_nothing(self):
        files = {
            "src/A.kt": A_BASE,
            "src/B.kt": B_BASE,
            "tests/ScopedFileTest.kt": SCOPED_TEST,
        }
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {"src/B.kt": "stuff\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/B.kt"), _cfg())
        self.assertEqual(findings, [])

    def test_scoped_change_to_read_file_is_found(self):
        files = {
            "src/A.kt": A_BASE,
            "src/B.kt": B_BASE,
            "tests/ScopedFileTest.kt": SCOPED_TEST,
        }
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {"src/A.kt": "header fun go(  tail\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/A.kt"), _cfg())
        self.assertEqual(len(findings), 1)
        self.assertIn('(scoped)', findings[0]["title"])
        self.assertIn('in A.kt (scoped)', findings[0]["title"])


class UnresolvableSubjectTest(unittest.TestCase):
    def test_unknown_ident_keeps_old_behaviour(self):
        test = (
            'val t = read("src/Foo.kt")\n'
            'fun check(host: String) {\n'
            'assertThat(host).doesNotContain("x")\n'
            '}\n'
        )
        files = {"src/Foo.kt": "val a = 1\n",
                 "tests/FooTest.kt": test}
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {"src/Foo.kt": "val a = 1\nx\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/Foo.kt"), _cfg())
        self.assertEqual(len(findings), 1)
        self.assertIn('expects no "x" in Foo.kt', findings[0]["title"])


class AssertionDirectionTest(unittest.TestCase):
    def test_a_finding_needs_a_text_the_test_wants(self):
        # #367: "isFalse()" was read as "the file must hold this text".
        # GONE leaves the file, NEW comes in.
        wants_it = (
            'assertThat(host).contains("%s")',
            'assertThat(host)\n    .contains("%s")',
            'assertThat(host).isNotNull().contains("%s")',
            'assertWithMessage("a (").that(host.contains("%s")).isTrue()',
            'assertThat(!host.contains("%s")).isFalse()',
            'assertThat(host.contains("%s")).isEqualTo(true)',
            'assertTrue(\n    host.contains("%s"),\n    "why")',
            'assertTrue { read("src/Foo.kt").contains("%s") }',
            "check(host.contains(\"%s\")) // :)",
            'require(host.contains("%s")) { "why" }',
            'XCTAssertTrue(host.contains("%s"))',
            '#expect(host.contains("%s"))',
            '#require(host.contains("%s"))',
            'expectThat(host).not().not().contains("%s")',
            'assert!(host.contains("%s"));',
            'expectThat(host).contains("%s")',
            "fun `isn't (gone`() = assertThat(host).contains(\"%s\") // it's",
            "assertThat(host) /* ( */ .contains(\"%s\")",
            "add('('); assertThat(host).contains(\"%s\")")
        wants_none = (
            'assertThat(host).doesNotContain("%s")',
            'assertWithMessage("a").that(host.contains("%s")).isFalse()',
            'assertThat(host.contains("%s"))\n    .isFalse()',
            'assertThat(host.contains("%s")).isEqualTo(false)',
            'assertFalse("why", host.contains("%s"))',
            'assertTrue(!host.contains("%s"))',
            'expect(host.contains("%s")).toBe(false)',
            'assertFalse { host.contains("%s") }',
            'assert!(!host.contains("%s"));',
            'expectThat(host).not().contains("%s")')
        says_neither = (
            'assertThat(host) // .contains("%s")',
            'assertThat(host) /* .contains("%s") */',
            'assertThat(host // its text\n    .trim()).contains("%s")',
            'assertTrue(host /* cut */ .trim().contains("%s"))',
            'if (host.contains("%s")) return',
            'val has = host.contains("%s")',
            'assertTrue(host.lines().none { it.contains("%s") })',
            'assertFalse(host.contains("%s") && other)',
            'assertThat(host.contains("%s")).isNotNull()',
            'assertThat(other.contains("%s")).isTrue()')
        lines = ['val host = read("src/Foo.kt")',
                 'val other = read("src/Bar.kt")']
        want = []
        for shapes, stale in ((wants_it, "GONE"), (wants_none, "NEW"),
                              (says_neither, None)):
            for shape in shapes:
                for word in ("GONE", "NEW"):
                    text = shape % word
                    if word == stale:
                        want.append(text)
                    lines.extend(text.split("\n"))
        repo, base = _make_repo({"src/Foo.kt": "val a = GONE\n",
                                 "tests/FooTest.kt": "\n".join(lines)})
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {"src/Foo.kt": "val a = NEW\n"})
        findings = structure_mod.stale_text_pins(
            repo, _scope(base, head, "src/Foo.kt"), _cfg())
        self.assertEqual(
            [finding["evidence"][0] for finding in findings],
            [line.strip() for text in want for line in text.split("\n")
             if ".contains(" in line or ".doesNotContain(" in line])
        self.assertEqual(
            ['expects contains "GONE"' in finding["title"]
             for finding in findings],
            [True] * len(wants_it) + [False] * len(wants_none))
        self.assertIn('expects no "NEW"', findings[-1]["title"])


class ValFilesHelperTest(unittest.TestCase):
    def test_literal_alias_chain_and_cycle(self):
        text = (
            'val a = source("x/A.kt")\n'
            'val b = a\n'
            'val s = a.substringAfter("fun go(")\n'
            'val c = b\n'
            'val x = y\n'
            'val y = x\n'
        )
        val_files = structure_mod._collect_val_files(text)
        self.assertEqual(val_files["a"], "A.kt")
        self.assertEqual(val_files["b"], "A.kt")
        self.assertEqual(val_files["s"], "A.kt")
        self.assertEqual(val_files["c"], "A.kt")
        self.assertNotIn("x", val_files)
        self.assertNotIn("y", val_files)

    def test_subject_file_shapes(self):
        val_files = {"printer": "ReceiptPrinter.kt", "host": "A.kt",
                     "body": "A.kt"}
        valid = {"body": ("host", [], "host.substringAfter")}
        self.assertEqual(
            structure_mod._subject_file("printer", val_files, valid),
            "ReceiptPrinter.kt")
        self.assertEqual(
            structure_mod._subject_file("printer.text", val_files, valid),
            "ReceiptPrinter.kt")
        self.assertEqual(
            structure_mod._subject_file("body", val_files, valid), "A.kt")
        self.assertEqual(
            structure_mod._subject_file(
                'source("x/ReceiptPrinter.kt")', {}, {}),
            "ReceiptPrinter.kt")
        self.assertEqual(
            structure_mod._subject_file(
                'File("x/A.kt").readText()', {}, {}), "A.kt")
        self.assertIsNone(
            structure_mod._subject_file("readAll()", {}, {}))
        self.assertIsNone(
            structure_mod._subject_file("host", {}, {}))


if __name__ == "__main__":
    unittest.main()
