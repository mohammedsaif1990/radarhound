"""macOS runs on every push in its own workflow and gates nothing."""

import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


class MacosOffGateTest(unittest.TestCase):
    def _text(self, name):
        return (WORKFLOWS / name).read_text(encoding="utf-8")

    def test_the_gating_workflows_do_not_run_macos(self):
        for name in ("tests.yml", "release.yml"):
            self.assertNotIn("macos", self._text(name), name)

    def test_macos_has_its_own_workflow_that_runs_the_tests(self):
        text = self._text("tests-macos.yml")
        for needle in ("runs-on: macos-latest", '"3.12"', '"3.13"',
                       "pull_request:", "python -m pip install .",
                       "python -m unittest discover -s tests"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
