"""#71: source-text pins in JavaScript and TypeScript tests."""

import shutil
import unittest

from radarhound import structure as structure_mod
from tests.test_structure_pins import _cfg
from tests.test_structure_pins_subject import _change, _make_repo, _scope

READ = 'const src = fs.readFileSync(path.join(DIR, "public", "app.js"), "utf8");\n'


class JsPinTest(unittest.TestCase):
    def _found(self, *tests, name="tests/app.test.mjs"):
        """``(number of the test, line, wants the text)`` per finding.

        The change replaces GONE by NEW in public/app.js.
        """
        files = {"public/app.js": "import { GONE } from './x.js';\n",
                 "public/other.js": "// GONE\n"}
        for number, text in enumerate(tests):
            files[name.replace("app", "app%03d" % number)] = text
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {
            "public/app.js": "import { NEW } from './x.js';\n"})
        return [(int(finding["file"].split("app")[1][:3]),
                 finding["line_start"],
                 "expects contains" in finding["title"])
                for finding in structure_mod.stale_text_pins(
                    repo, _scope(base, head, "public/app.js"), _cfg())]

    def test_reads_what_the_assertion_wants(self):
        wants_it = (
            'assert.ok(src.includes("%s"), "why");',
            "assert(src.includes('{ %s }'));",
            "ok('label', src.includes(`import { %s } from './x.js'`));",
            "T.ok(src.includes('%s } from \\'./x.js\\''));",
            'expect(src).toContain("%s");',
            'expect(src).toContain(\n  "{ %s }",\n);',
            'expect(src).to.include("%s");',
            'expect(src.includes("%s")).toBe(true);',
            'expect(src.includes("%s")).toBeTruthy();')
        wants_none = (
            'assert.ok(!src.includes("%s"), "why");',
            'expect(src).not.toContain("%s");',
            'expect(src).to.not.contain("%s");',
            'expect(src.includes("%s")).toBe(false);',
            'expect(src.includes("%s")).toBeFalsy();')
        says_neither = (
            '// assert.ok(src.includes("%s"));',
            'if (src.includes("%s")) run();',
            'const has = src.includes("%s");',
            'assert.ok(src.includes("%s") || other);',
            'assert.ok(src.includes(`${x}%s`));')
        tests = [READ + shape.replace("%s", word)
                 for shape in wants_it + wants_none + says_neither
                 for word in ("GONE", "NEW")]
        want = [(2 * number, True) for number in range(len(wants_it))]
        want += [(2 * number + 1, False)
                 for number in range(len(wants_it),
                                     len(wants_it + wants_none))]
        self.assertEqual(
            [(number, wanted) for number, _line, wanted
             in self._found(*tests)], want)

    def test_the_text_must_be_the_text_of_the_changed_file(self):
        reads = (
            READ,
            "const src = await readFile(new URL('../public/app.js', "
            "import.meta.url), 'utf8');\n",
            "let src: string = readFileSync(`${DIR}/app.js`).toString();\n",
            "const src = readFileSync(\n  join(DIR, 'app.js'),\n  'utf8',\n"
            ");\n",
            'const src = "";\n' + READ)
        others = (
            'import { src } from "../public/app.js";\n',
            'const src = require("../public/app.js").text;\n',
            'const src = run("app.js");\n',
            'const src = JSON.parse(readFileSync("app.js", "utf8"));\n',
            'const src = readFileSync("app.js", "utf8").toLowerCase();\n',
            'const src = readFileSync("other.js", "utf8"); // "app.js"\n',
            'const src = readFileSync(file); // "app.js"\n',
            READ + 'const src = render();\n')
        tests = [text + 'assert.ok(src.includes("GONE"));\n'
                 for text in reads + others]
        tests.append(
            'ok(fs.readFileSync("app.js", "utf8").includes("GONE"));\n')
        self.assertEqual(
            [number for number, _line, _wanted
             in self._found(*tests, name="src/app.spec.ts")],
            list(range(len(reads))) + [len(tests) - 1])

    def test_the_finding_names_the_line_of_the_assertion(self):
        text = READ + "\nexpect(src)\n  .toContain(\n    'GONE');\n"
        self.assertEqual(self._found(text), [(0, 4, True)])


if __name__ == "__main__":
    unittest.main()
