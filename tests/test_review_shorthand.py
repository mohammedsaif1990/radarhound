"""#115: `rh review !N` and `#N` are the forms GitLab and GitHub print."""

import unittest

from radarhound import cli


class ShorthandTest(unittest.TestCase):
    def test_mr_and_pr_forms(self):
        self.assertEqual(cli._shorthand_refs(["review", "!439"]),
                         ["review", "--mr", "439"])
        self.assertEqual(cli._shorthand_refs(["review", "#12", "--post"]),
                         ["review", "--pr", "12", "--post"])
        self.assertEqual(cli._shorthand_refs(["review", "PR#7"]),
                         ["review", "--pr", "7"])

    def test_values_and_other_commands_are_left_alone(self):
        self.assertEqual(
            cli._shorthand_refs(["review", "--title", "#5", "!6"]),
            ["review", "--title", "#5", "--mr", "6"])
        self.assertEqual(cli._shorthand_refs(["feedback", "!4"]),
                         ["feedback", "!4"])
        self.assertEqual(cli._shorthand_refs(["review", "!x"]),
                         ["review", "!x"])

    def test_abbreviations_dash_dash_zero_and_top_level_options(self):
        # #115 review: argparse takes --tit for --title.
        self.assertEqual(cli._shorthand_refs(["review", "--tit", "#5"]),
                         ["review", "--tit", "#5"])
        self.assertEqual(cli._shorthand_refs(["review", "--", "#5"]),
                         ["review", "--", "#5"])
        self.assertEqual(cli._shorthand_refs(["review", "!0", "#0"]),
                         ["review", "!0", "#0"])
        self.assertEqual(
            cli._shorthand_refs(["--memory-dir", "m", "review", "!12"]),
            ["--memory-dir", "m", "review", "--mr", "12"])

    def test_main_reads_the_shorthand(self):
        import unittest.mock as mock
        from radarhound import review as review_mod

        seen = {}

        def fake_run_review(**kwargs):
            seen.update(kwargs)
            return {"id": "x", "md": "x.md", "status": "reviewed"}

        with mock.patch.object(review_mod, "run_review",
                               side_effect=fake_run_review),                 mock.patch.object(cli, "_repo_root", return_value="."):
            try:
                cli.main(["review", "!439"])
            except SystemExit:
                pass
        self.assertEqual(str(seen.get("mr")), "439")

    def test_the_parser_takes_the_rewritten_form(self):
        args = cli.build_parser().parse_args(
            cli._shorthand_refs(["review", "!439", "--scope", "latest"]))
        self.assertEqual(args.mr, "439")
        self.assertEqual(args.scope, "latest")


if __name__ == "__main__":
    unittest.main()
