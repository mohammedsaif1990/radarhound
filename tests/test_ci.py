"""``rh ci`` and the GitHub Action around it (#7)."""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import ci as ci_mod
from radarhound import cli
from radarhound import github as github_mod

ROOT = Path(__file__).resolve().parents[1]
REPO = "acme/widget"


class JobTest(unittest.TestCase):
    """A git repository and the environment of a job in it."""

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="rh-test-ci-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=RH Test", "-c",
                 "user.email=rh-test@example.com", "commit", "-q",
                 "--allow-empty", "-m", "first")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.repo)
        self.event = self.repo / "event.json"
        self.env = {"GITHUB_ACTIONS": "true",
                    "GITHUB_EVENT_NAME": "pull_request",
                    "GITHUB_EVENT_PATH": str(self.event),
                    "GITHUB_REPOSITORY": REPO}
        self.write_event({"full_name": "Acme/Widget"})
        self.reviews = []
        self.review_ends = 0

    def git(self, *args):
        subprocess.run(["git", *args], cwd=str(self.repo), check=True)

    def write_event(self, head_repo):
        self.event.write_text(json.dumps({"pull_request": {
            "number": 7, "head": {"repo": head_repo}}}), encoding="utf-8")

    def review(self, argv):
        self.reviews.append(argv)
        if isinstance(self.review_ends, BaseException):
            raise self.review_ends
        return self.review_ends

    def ci(self, *args, found=True):
        """(exit code, engines checked, the output) of ``rh ci``."""
        out = io.StringIO()
        checked = []

        def run_canary(root, names, cfg=None):
            checked.extend(names)
            return {name: {"find": found} for name in names}

        with mock.patch.object(cli, "main", self.review), \
                mock.patch.object(canary_mod, "run_canary", run_canary), \
                redirect_stdout(out), redirect_stderr(out):
            code = ci_mod.run(list(args), env=self.env)
        return code, checked, out.getvalue()

    def test_a_job_of_a_pull_request_reviews_and_posts(self):
        code, checked, out = self.ci("--scope", "latest")
        self.assertEqual(code, 0)
        self.assertEqual(self.reviews, [
            ["review", "--pr", "7", "--post", "--scope", "latest"]])
        self.assertTrue((self.repo / ".radarhound" / "config.toml").is_file())
        self.assertIn("claude", checked)
        self.assertNotIn("not signed in", out)

    def test_the_config_of_the_repository_is_kept(self):
        state = self.repo / ".radarhound"
        state.mkdir()
        (state / "config.toml").write_text(
            'hunt_engines = ["fake"]\n', encoding="utf-8")
        with mock.patch.object(canary_mod, "configured_engines",
                               return_value=["fake", "codex"]), \
                mock.patch.object(canary_mod, "engine_ok",
                                  side_effect=lambda entries, name, *a, **k:
                                  (name == "fake", "")):
            _code, checked, _out = self.ci()
        self.assertEqual(checked, ["codex"])
        self.assertEqual((state / "config.toml").read_text(encoding="utf-8"),
                         'hunt_engines = ["fake"]\n')

    def test_a_dry_run_checks_no_engine(self):
        for option in ("--dry-run", "--dry", "--dr"):
            with self.subTest(option):
                self.reviews.clear()
                _code, checked, _out = self.ci(option)
                self.assertEqual((checked, len(self.reviews)), ([], 1))
                self.assertTrue(cli.build_parser().parse_args(
                    self.reviews[0]).dry_run)
        self.reviews.clear()
        self.assertIn("claude", self.ci("--d")[1])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(self.reviews[0])

    def test_a_failed_check_names_the_key_and_leaves_the_rest_to_the_review(self):
        self.review_ends = SystemExit(3)
        code, _checked, out = self.ci(found=False)
        self.assertEqual((code, len(self.reviews)), (3, 1))
        self.assertIn("ANTHROPIC_API_KEY", out)

    def test_nothing_new_is_a_success(self):
        for ends, code in ((4, 0), (SystemExit(4), 0), (1, 1),
                           (SystemExit(2), 2)):
            with self.subTest(repr(ends)):
                self.review_ends = ends
                self.assertEqual(self.ci("--dry-run")[0], code)

    def test_a_pull_request_from_a_fork_is_left_out(self):
        for head_repo in ({"full_name": "eve/widget"}, None):
            with self.subTest(head_repo):
                self.write_event(head_repo)
                code, checked, out = self.ci()
                self.assertEqual((code, checked, self.reviews), (0, [], []))
                self.assertIn("comes from a fork", out)
                self.assertFalse((self.repo / ".radarhound").exists())

    def test_other_jobs_are_refused(self):
        for name, value, text in (
                ("GITHUB_ACTIONS", "", "rh review --pr N --post"),
                ("GITHUB_EVENT_NAME", "pull_request_target", "secrets"),
                ("GITHUB_EVENT_NAME", "push", "not by push"),
                ("GITHUB_EVENT_PATH", "", "event file"),
                ("GITHUB_EVENT_PATH", str(self.repo / "no.json"),
                 "event file")):
            with self.subTest(name, value=value):
                with mock.patch.dict(self.env, {name: value}):
                    code, checked, out = self.ci()
                self.assertEqual((code, checked, self.reviews), (2, [], []))
                self.assertIn(text, out)
                self.assertEqual(out.count("\n"), 1)
        for text in ("{", "[]", '{"pull_request": {"number": 7}}', *(
                '{"pull_request": {"number": %s, "head": {"repo": '
                '{"full_name": "acme/widget"}}}}' % number
                for number in ("Infinity", "true", "7.9", '"7"'))):
            with self.subTest(text):
                self.event.write_text(text, encoding="utf-8")
                code, _checked, out = self.ci()
                self.assertEqual((code, self.reviews), (2, []))
                self.assertIn("event file", out)

    def test_a_checkout_without_history_is_refused(self):
        (self.repo / ".git" / "shallow").write_text(
            subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(self.repo),
                           capture_output=True, text=True).stdout,
            encoding="utf-8", newline="\n")
        code, _checked, out = self.ci()
        self.assertEqual((code, self.reviews), (2, []))
        self.assertIn("fetch-depth: 0", out)


class CommandTest(unittest.TestCase):
    def test_the_options_behind_ci_go_to_the_review(self):
        with mock.patch.object(ci_mod, "run", return_value=0) as run:
            self.assertEqual(cli.main(
                ["ci", "--scope", "latest", "--mode", "scout", "--again"]), 0)
            self.assertEqual(cli.main(["ci"]), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["--scope", "latest", "--mode", "scout", "--again"], []])

    def test_other_commands_still_refuse_an_unknown_option(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            cli.main(["stats", "--bogus"])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("unrecognized arguments: --bogus", err.getvalue())


class ViewerTest(unittest.TestCase):
    def test_the_token_of_a_job_asks_graphql_for_its_name(self):
        def api(path, method="GET", fields=None):
            if path == "user":
                raise github_mod.GhError("403")
            self.assertEqual((path, method), ("graphql", "POST"))
            return answer

        client = mock.Mock(api=api)
        answer = {"data": {"viewer": {"login": "github-actions[bot]"}}}
        self.assertEqual(github_mod._viewer(client), "github-actions[bot]")
        for answer in (None, {"data": None}, {"data": {"viewer": None}}):
            with self.subTest(answer):
                with self.assertRaises(github_mod.GhError):
                    github_mod._viewer(client)


class ActionFileTest(unittest.TestCase):
    def test_no_input_is_pasted_into_a_script(self):
        text = (ROOT / "action.yml").read_text(encoding="utf-8")
        scripts = re.findall(r"^      run: \|\n((?:        .*\n|\n)+)", text,
                             re.MULTILINE)
        self.assertEqual(len(scripts), text.count("run: "))
        self.assertEqual(len(scripts), 2)
        for script in scripts:
            self.assertNotIn("${{", script)
        self.assertIn("rh ci $REVIEW_ARGS", scripts[1])

    def test_what_is_kept_is_what_is_brought_back(self):
        text = (ROOT / "action.yml").read_text(encoding="utf-8")
        paths = re.findall(r"path: \|\n((?:          .*\n)+)", text)
        self.assertEqual(len(paths), 2)
        self.assertEqual(paths[0], paths[1])
        # An engine is installed anew in each job, so its check is not kept.
        self.assertNotIn("config.toml", paths[0])
        self.assertNotIn("canary.json", paths[0])

    def test_the_guide_shows_a_safe_workflow(self):
        text = (ROOT / "docs" / "CI.md").read_text(encoding="utf-8")
        workflow = text.split("```yaml\n")[1].split("```")[0]
        for needle in ("on: pull_request\n", "contents: read",
                       "pull-requests: write", "fetch-depth: 0",
                       "head.repo.full_name == github.repository"):
            self.assertIn(needle, workflow)

    def test_the_action_runs_in_our_own_workflow_without_a_key(self):
        text = (ROOT / ".github" / "workflows" / "action-dry-run.yml"
                ).read_text(encoding="utf-8")
        for needle in ("\n  pull_request:\n", "uses: ./",
                       'engine-package: ""', "args: --dry-run",
                       "fetch-depth: 0", "viewer{login}",
                       "= 'github-actions[bot]'"):
            self.assertIn(needle, text)
        self.assertNotIn("write", text)
        self.assertNotIn("secrets.", text)


if __name__ == "__main__":
    unittest.main()
