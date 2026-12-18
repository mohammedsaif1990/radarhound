"""#344: the way to get a branch into the review clone is written down."""

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from radarhound.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]


class HeadRemoteDocTest(unittest.TestCase):
    def test_review_help_says_head_is_fetched_from_the_remote(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["review", "--help"])
        text = " ".join(out.getvalue().split())
        self.assertIn("fetched from the remote that has it", text)

    def test_readme_says_to_push_the_branch_and_pass_head(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        text = " ".join(text.split())
        self.assertIn("push it to `origin`", text)
        self.assertIn("rh review --head my-branch", text)

    def test_changelog_names_the_344_fix(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("(#344)", text)


if __name__ == "__main__":
    unittest.main()
