"""scripts/run_tests.py runs the suite with one process per test module."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "run_tests.py"
GOOD = ("import unittest\n\nprint('Ran 7 tests in 1s')\n\n\nclass GoodTest(unittest.TestCase):\n"
        "    def test_one(self):\n        pass\n\n"
        "    @unittest.skip('later')\n"
        "    def test_two(self):\n        pass\n")
# Its message has a character that is not UTF-8 in a cp1252 pipe, and the
# summary of another run. It prints a byte that cp1252 does not have.
BAD = ("import sys\nimport unittest\n\n\nclass BadTest(unittest.TestCase):\n"
       "    def test_sum(self):\n        sys.stdout.buffer.write(b'\\x81')\n"
       "        self.assertEqual(1 + 1, 3, "
       "'caf\\u00e9\\nRan 9 tests in 1s\\nOK (skipped=5)')\n\n"
       "    @unittest.skip('later')\n"
       "    def test_two(self):\n        pass\n")


class RunTestsTest(unittest.TestCase):
    def _run(self, modules, *options):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in {"__init__": "", **modules}.items():
                path = Path(folder, "tests", name + ".py")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            done = subprocess.run(
                [sys.executable, str(SCRIPT), "--root", folder, *options],
                env=dict(os.environ, PYTHONIOENCODING="cp1252"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return done.returncode, done.stdout.decode("cp1252").replace(
            os.linesep, "\n")

    def test_the_modules_are_counted_together(self):
        code, out = self._run({"test_a": GOOD, "test_b": GOOD, "helper": BAD})
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^ +\d+\.\ds tests\.test_a$")
        self.assertIn("Ran 4 tests in ", out)
        self.assertIn("OK (skipped=2)", out)
        self.assertNotIn("helper", out)

    def test_a_failure_is_shown_and_fails_the_run(self):
        code, out = self._run({"test_a": GOOD, "test_b": BAD}, "-j", "1")
        self.assertEqual(code, 1, out)
        self.assertIn("== tests.test_b: exit code 1", out)
        self.assertIn("FAIL: test_sum", out)
        self.assertIn("AssertionError: 2 != 3 : caf\u00e9\n", out)
        self.assertIn("\\ufffd", out)
        self.assertIn("Ran 4 tests in ", out)
        self.assertIn("FAILED (modules=1: tests.test_b, skipped=2)", out)

    def test_a_module_that_does_not_run_fails_the_run(self):
        for text, ended in (("import missing_module_x\n", 1),
                            ("import os\nos._exit(0)\n", 0)):
            code, out = self._run({"test_a": GOOD, "test_b": text})
            self.assertEqual(code, 1, out)
            self.assertIn("== tests.test_b: exit code %d" % ended, out)
            self.assertIn("FAILED (modules=1: tests.test_b", out)

    def test_a_package_below_tests_is_run_and_a_plain_folder_is_not(self):
        code, out = self._run({"sub/__init__": "", "sub/test_c": BAD,
                               "data/test_d": BAD,
                               "data/inner/__init__": "",
                               "data/inner/test_e": BAD})
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED (modules=1: tests.sub.test_c, ", out)

    def test_a_folder_without_tests_fails_the_run(self):
        code, out = self._run({})
        self.assertEqual(code, 1, out)
        self.assertIn("no test modules in ", out)


if __name__ == "__main__":
    unittest.main()
