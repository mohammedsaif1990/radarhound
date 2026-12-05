"""#125: a review loads all of radarhound before it starts."""

import io
import sys
import unittest
import unittest.mock as mock
from contextlib import redirect_stderr

from radarhound import cli
from radarhound import review as review_mod


class PreloadTest(unittest.TestCase):
    def test_every_module_is_imported(self):
        review_mod._preload_modules()
        for name in ("radarhound.feedback", "radarhound.passes.verify",
                     "radarhound.engines.template", "radarhound.page"):
            self.assertIn(name, sys.modules)

    def test_an_import_error_says_rerun(self):
        err = io.StringIO()
        with mock.patch.object(
                review_mod, "run_review",
                side_effect=ImportError("cannot import name 'feedback'")):
            with mock.patch.object(cli, "_repo_root", return_value="."):
                with redirect_stderr(err):
                    code = cli.main(["review", "--base", "main"])
        self.assertEqual(code, 2)
        self.assertIn("probably upgraded or reinstalled while this review "
                      "ran. Rerun the review.", err.getvalue())


if __name__ == "__main__":
    unittest.main()
