"""#71: source-text pins in JavaScript and TypeScript tests."""

import shutil
import unittest
from unittest import mock

from radarhound import structure as structure_mod
from tests.test_structure_pins import _cfg
from tests.test_structure_pins_subject import _change, _make_repo, _scope

READ = 'const src = fs.readFileSync(path.join(DIR, "public", "app.js"), "utf8");\n'


class JsPinTest(unittest.TestCase):
    def _found(self, *tests, name="tests/app.test.mjs"):
        """``(number of the test, line, wants the text)`` per finding.

        The change replaces GONE by NEW in public/app.js.
        """
        files = {"public/app.js": "import { GONE } from './x.js';\n"
                                  "// GONE \U0001f600\n",
                 "public/other.js": "// GONE\n"}
        for number, text in enumerate(tests):
            files[name.replace("app", "app%03d" % number)] = text
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {
            "public/app.js": "import { NEW } from './x.js';\n"
                             "// NEW \U0001f600\n"})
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
            "const src = await fs.promises.readFile('app.js', 'utf8');\n",
            "const src = readFileSync('app.js').toString('utf8')"
            ".toString();\n",
            'const src = "";\n' + READ,
            '{ const src = render(); }\n' + READ,
            READ + 'if (src === other.src) same(src, { src });\n',
            READ + 'if (!src) {\n  fail();\n}\n',
            READ + 'while (src.length) { stop(); }\n',
            READ + 'seen[src] = 1;\n')
        others = (
            'import { src } from "../public/app.js";\n',
            'const src = require("../public/app.js").text;\n',
            'const src = run("app.js");\n',
            'const src = JSON.parse(readFileSync("app.js", "utf8"));\n',
            'const src = readFileSync("app.js", "utf8").toLowerCase();\n',
            'const src = readFileSync("other.js", "utf8"); // "app.js"\n',
            'const src = readFileSync(file); // "app.js"\n',
            READ + 'const src = render();\n',
            'const src = readFileSync("app.js").toString().trim();\n',
            'const src = readFileSync("app.js")?.slice(1);\n',
            'const src = readFileSync("app.js") + "more";\n',
            'const src = vol.readFileSync("app.js", "utf8");\n',
            '{ ' + READ + '}\n',
            READ + 'src = render();\n',
            READ + 'src += "more";\n',
            READ + 'for (const src of all)\n',
            READ + 'const { a, src } = render();\n',
            READ + 'function check(src) {\n',
            READ + 'const check = (name, src) => {\n',
            READ + 'const check = (src: string): void =>\n',
            READ + 'const check = src =>\n')
        tests = [text + 'assert.ok(src.includes("GONE"));\n'
                 for text in reads + others]
        tests.append(
            'ok(fs.readFileSync("app.js", "utf8").includes("GONE"));\n')
        self.assertEqual(
            [number for number, _line, _wanted
             in self._found(*tests, name="src/app.spec.ts")],
            list(range(len(reads))) + [len(tests) - 1])

    def test_the_path_tells_files_of_one_name_apart(self):
        index = "packages/a/src/index.ts"
        changed = [index, "packages/a/main.ts", "packages/a/lib/only.ts"]
        files = dict.fromkeys(changed + [
            "src/index.ts", "packages/b/src/index.ts", "packages/b/main.ts",
            "public/index.js", "lib/index.js"], "GONE")
        near = "packages/a/tests/%s.test.ts"
        found = {
            near % "dirname": "join(__dirname, '..', 'src', 'index.ts')",
            near % "url": "new URL('../src/index.ts', import.meta.url)",
            near % "template": "`${__dirname}/../src/index.ts`",
            near % "run": "'main.ts'",
            near % "folder": "join(process.cwd(), 'main.ts')",
            near % "base": "new URL('./only.ts', base)",
            near % "lines": "new URL(\n  '../src/index.ts',\n"
                            "  import.meta.url,\n)",
            near % "module": "require.resolve('../src/index.ts')",
            near % "meta": "fileURLToPath(import.meta.resolve("
                           "'../src/index.ts'))",
            near % "resolved": "require.resolve(`${__dirname}/../main.ts`)",
            "tests/filled.test.ts": "`packages/${name}/lib/only.ts`",
            "tests/full.test.ts": "join(DIR, 'packages', 'a/src/index.ts')",
            "tests/run_root.test.ts": "'packages/a/src/index.ts'",
            "tests/one.test.ts": "join(DIR, 'packages', name, 'lib/only.ts')"}
        not_found = {
            near % "above": "join(__dirname, '../../../src/index.ts')",
            near % "none": "join(__dirname, 'main.ts')",
            near % "variable": "join(DIR, 'src/index.ts')",
            near % "beside": "require.resolve('./only.ts')",
            near % "package": "require.resolve('a/lib/only.ts')",
            near % "scope": "import.meta.resolve(`${name}/lib/only.ts`)",
            near % "paths": "require.resolve('../main.ts', {paths: [DIR]})",
            near % "joined": "join(DIR, require.resolve('../main.ts'))",
            "packages/b/tests/b.test.ts": "join(__dirname, '../main.ts')",
            "packages/b/tests/run.test.ts": "'main.ts'",
            "tests/root.test.ts": "'src/index.ts'",
            "tests/unclear.test.ts": "'main.ts'",
            "tests/template.test.ts": "`packages/${name}/main.ts`",
            "tests/either.test.ts": "old ? 'x.ts' : 'lib/only.ts'"}
        for name, read in {**found, **not_found}.items():
            files[name] = ("const src = readFileSync(%s, 'utf8');\n"
                           "assert.ok(src.includes('GONE'));\n" % read)
        repo, base = _make_repo(files)
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, dict.fromkeys(changed, "NEW"))
        self.assertEqual(
            sorted(finding["file"] for finding in
                   structure_mod.stale_text_pins(
                       repo, _scope(base, head, *changed), _cfg())),
            sorted(found))

    def test_a_quote_in_a_regular_expression_opens_no_string(self):
        clean = "const clean = (s) => s.replace(/[/`]/g, '');\n"
        self.assertEqual(
            [number for number, _line, _wanted in self._found(
                clean + READ + "assert.ok(src.includes('GONE'));\n"
                "const sample = `x`;\n",
                "// `\nconst half = (a) / 2;\n" + READ
                + "assert.ok(src.includes('GONE'));\n")], [0, 1])

    def test_a_template_over_several_lines_is_no_code(self):
        sample = "const sample = `\n%sassert.ok(src.includes('GONE'));\n`;\n"
        self.assertEqual(self._found(
            READ + sample % "",
            sample % READ + "assert.ok(src.includes('GONE'));\n",
            READ + sample % "" + "assert.ok(src.includes('GONE'));\n"),
            [(2, 5, True)])

    def test_reads_the_escapes_of_javascript(self):
        pair = "'GONE ~uD83D~uDE00'".replace("~", "\\")
        tests = [READ + "assert.ok(src.includes(%s));\n" % text
                 for text in (r"'\x47ONE'", r"'\u0047ONE'", r"'\u{47}ONE'",
                              r"'GONE } from \'.\/x.js'", "'GO\\\nNE'", pair)]
        self.assertEqual([number for number, _line, _wanted
                          in self._found(*tests)], list(range(6)))

    def test_other_tests_do_not_use_up_the_limit(self):
        repo, base = _make_repo({
            "app.js": "GONE", "tests/test_a.py": "name = 'app.js'\n",
            "tests/z.test.js": 'ok(readFileSync("app.js").includes("GONE"))'})
        self.addCleanup(shutil.rmtree, str(repo), True)
        head = _change(repo, {"app.js": "NEW"})
        for listed in (None, structure_mod._grep_candidate_paths(
                repo, head, ["app.js"])):
            with mock.patch.object(structure_mod, "_grep_candidate_paths",
                                   return_value=listed):
                found = structure_mod.stale_text_pins(
                    repo, _scope(base, head, "app.js"),
                    _cfg(structure_pins_max_files=1))
            self.assertEqual([finding["file"] for finding in found],
                             ["tests/z.test.js"])

    def test_the_finding_names_the_line_of_the_assertion(self):
        text = READ + "\nexpect(src)\n  .toContain(\n    'GONE');\n"
        self.assertEqual(self._found(text), [(0, 4, True)])


if __name__ == "__main__":
    unittest.main()
