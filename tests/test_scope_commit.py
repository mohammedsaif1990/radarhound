"""--scope commit (#286): review only the head commit."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import config as config_mod
from radarhound import gitutil
from radarhound import review as review_mod
from tests.test_fetch_scope_timing import _chdir_init, _commit, _git, _make_repo


class ScopeCommitTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        old = os.getcwd()
        os.chdir(str(self.repo))
        self.addCleanup(os.chdir, old)

    def _cli(self, *argv):
        from radarhound.cli import main as cli_main

        err = io.StringIO()
        with redirect_stderr(err), mock.patch(
                "radarhound.review.run_review",
                return_value={}) as run:
            try:
                code = cli_main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, run, err.getvalue()

    def test_parser_accepts_scope_commit(self):
        from radarhound.cli import build_parser

        self.assertEqual(
            build_parser().parse_args(
                ["review", "--scope", "commit"]).scope, "commit")

    def test_scope_commit_reviews_only_the_head_commit(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "f = 1\n")
        parent = _commit(self.repo, "g.py", "g = 1\n")
        head = _commit(self.repo, "h.py", "h = 1\n")
        code, run, err = self._cli(
            "review", "--scope", "commit", "--head", "feat")
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertIsNone(run.call_args.kwargs["base"])
        self.assertIs(run.call_args.kwargs["full"], False)
        self.assertEqual(run.call_args.kwargs["scope_choice"], "commit")
        self.assertEqual(run.call_args.kwargs["head"], "feat")

    def test_scope_commit_refuses_another_range(self):
        _commit(self.repo, "f.py", "f = 1\n")
        for argv in (("--base", "main"), ("--mr", "5"), ("--pr", "7")):
            code, run, err = self._cli(
                "review", "--scope", "commit", *argv)
            self.assertEqual(code, 2)
            self.assertEqual(run.call_count, 0)
            self.assertIn(
                "--scope commit cannot be used with %s" % argv[0], err)

    def test_scope_commit_refuses_a_blank_head(self):
        _commit(self.repo, "f.py", "f = 1\n")
        code, run, err = self._cli(
            "review", "--scope", "commit", "--head", "")
        self.assertEqual(code, 2)
        self.assertEqual(run.call_count, 0)
        self.assertIn(
            "radarhound: --scope commit needs a head; --head is blank", err)

    def test_scope_commit_on_a_root_commit_exits_2(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod._commit_parent(str(self.repo), "HEAD")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(
            "radarhound: --scope commit needs a head commit with a "
            "parent; HEAD has none\n",
            err.getvalue())
        _commit(self.repo, "f.py", "f = 1\n")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                review_mod._commit_parent(str(self.repo), "HEAD"),
                _git(self.repo, "rev-parse", "HEAD~1").strip())
        code, run, err = self._cli("review", "--scope", "latest")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            run.call_args.kwargs["scope_choice"], "latest")
        self.assertIsNone(run.call_args.kwargs["base"])

    def test_parent_is_found_after_the_head_fetch(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "f = 1\n")
        old_head = _commit(self.repo, "g.py", "g = 1\n")
        _chdir_init(self.repo)
        fetched = []

        def fake_fetch(root, head):
            fetched.append(_commit(self.repo, "n.py", "n = 1\n"))
            return False

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(
                review_mod, "_ensure_head_fresh",
                side_effect=fake_fetch), mock.patch.object(
                review_mod, "_ensure_base_fresh",
                return_value=None), redirect_stdout(out), redirect_stderr(err):
            try:
                review_mod.run_review(
                    repo=self.repo, head="feat",
                    scope_choice="commit", dry_run=True)
            except SystemExit:
                pass
        self.assertEqual(len(fetched), 1)
        self.assertIn(
            "range: %s..%s (1 files)" % (old_head, fetched[0]),
            out.getvalue())
        self.assertIn(
            "--scope commit reviews %s against its parent %s"
            % (fetched[0][:7], old_head[:7]),
            err.getvalue())

    def test_a_commit_review_does_not_move_the_branch_state(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "README.md", "hello\n")
        head = _commit(self.repo, "README.md", "hello again\n")
        _chdir_init(self.repo)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            try:
                review_mod.run_review(
                    repo=self.repo, head="feat",
                    scope_choice="commit", no_fetch=True)
            except SystemExit:
                pass
        path = self.repo / ".radarhound" / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.assertNotIn(head, state.values())

    def test_the_final_state_write_is_guarded(self):
        text = (Path(__file__).resolve().parent.parent / "radarhound" / "review.py").read_text(encoding="utf-8")
        self.assertIn(
            '    if (_scope_choice_str != "commit"\n'
            '            and str(status) == "reviewed"):\n'
            "        _remember_head(state, state_file, state_key, scope)",
            text)
        self.assertIn(
            '        if scope.files and _scope_choice_str != "commit":',
            text)

    def test_a_saved_commit_review_does_not_move_the_branch_state(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        parent = _commit(self.repo, "f.py", "f = 1\n")
        head = _commit(self.repo, "g.py", "g = 1\n")
        _chdir_init(self.repo)
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / "20990101-000000-saved.json").write_text(
            json.dumps({"id": "20990101-000000-saved", "range": "%s..%s" % (parent, head), "status": "reviewed", "scope_choice": "commit"}),
            encoding="utf-8")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = review_mod.run_review(repo=self.repo, head="feat", scope_choice="commit", no_fetch=True)
        self.assertIs(result["already_reviewed"], True)
        path = self.repo / ".radarhound" / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.assertNotIn(head, state.values())

    def test_commit_scope_does_not_read_the_target_branch(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "f = 1\n")
        _chdir_init(self.repo)
        config_mod.set_value(self.repo, "target_branch", "--output=x")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            info = review_mod.run_review(
                repo=self.repo, head="feat", scope_choice="commit",
                dry_run=True)
        self.assertEqual([item.path for item in info["scope"].files],
                         ["f.py"])

    def test_commit_scope_skips_the_unfetched_base_note(self):
        _git(self.repo, "checkout", "-q", "-b", "feat")
        _commit(self.repo, "f.py", "f = 1\n")
        _chdir_init(self.repo)
        err = io.StringIO()
        with mock.patch.object(review_mod, "_ensure_head_fresh", return_value=False), mock.patch.object(review_mod, "_ensure_base_fresh", return_value=None), mock.patch.object(review_mod, "_unfetched_base_note", return_value="base main may be behind") as note, redirect_stdout(io.StringIO()), redirect_stderr(err):
            try:
                review_mod.run_review(repo=self.repo, head="feat", scope_choice="commit", dry_run=True)
            except SystemExit:
                pass
        self.assertEqual(note.call_count, 0)
        self.assertNotIn("base main may be behind", err.getvalue())

    def test_shallow_clone_gets_a_deepen_hint(self):
        _commit(self.repo, "f.py", "f = 1\n")
        dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(dest), True)
        clone = dest / "shallow"
        _git(self.repo, "clone", "-q", "--depth", "1", self.repo.resolve().as_uri(), str(clone))
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod._commit_parent(str(clone), "HEAD")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("git fetch --deepen=1", err.getvalue())
        self.assertNotIn("has none", err.getvalue())

    def test_a_missing_parent_in_a_full_clone_gets_no_deepen_hint(self):
        _commit(self.repo, "f.py", "f = 1\n")
        parent = _git(self.repo, "rev-parse", "HEAD^").strip()
        loose = Path(self.repo) / ".git" / "objects" / parent[:2] / parent[2:]
        loose.chmod(0o600)
        loose.unlink()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod._commit_parent(str(self.repo), "HEAD")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("needs the parent of HEAD, which this clone does not "
                      "hold although it is not shallow; run git fsck",
                      err.getvalue())
        self.assertNotIn("git fetch --deepen=1", err.getvalue())

    def test_an_unknown_shallow_state_names_both_fixes(self):
        _commit(self.repo, "f.py", "f = 1\n")
        parent = _git(self.repo, "rev-parse", "HEAD^").strip()
        loose = Path(self.repo) / ".git" / "objects" / parent[:2] / parent[2:]
        loose.chmod(0o600)
        loose.unlink()
        real_run = gitutil.run
        for answer in (gitutil.GitError("unknown option"),
                       "--is-shallow-repository\n"):

            def run(args, cwd=None, **kwargs):
                if "--is-shallow-repository" not in args:
                    return real_run(args, cwd=cwd, **kwargs)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            err = io.StringIO()
            with self.subTest(answer=answer), redirect_stderr(err), \
                    mock.patch.object(gitutil, "run", run):
                with self.assertRaises(SystemExit) as ctx:
                    review_mod._commit_parent(str(self.repo), "HEAD")
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn("git fetch --deepen=1 if it is shallow, else "
                              "git fsck", err.getvalue())
                self.assertNotIn("not shallow", err.getvalue())

    def test_a_mistyped_head_in_a_shallow_clone_is_named(self):
        _commit(self.repo, "f.py", "f = 1\n")
        dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(dest), True)
        clone = dest / "shallow"
        _git(self.repo, "clone", "-q", "--depth", "1", self.repo.resolve().as_uri(), str(clone))
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod._commit_parent(str(clone), "no-such-head")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("no-such-head does not resolve in this clone", err.getvalue())
        self.assertNotIn("git fetch --deepen=1", err.getvalue())

    def test_a_root_commit_in_a_shallow_clone_gets_no_deepen_hint(self):
        root_sha = _git(self.repo, "rev-parse", "HEAD").strip()
        _git(self.repo, "checkout", "-q", "-b", "side")
        _commit(self.repo, "f.py", "f = 1\n")
        _commit(self.repo, "g.py", "g = 1\n")
        _git(self.repo, "branch", "start", root_sha)
        dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(dest), True)
        clone = dest / "shallow"
        _git(self.repo, "clone", "-q", "--depth", "1", "--no-single-branch", self.repo.resolve().as_uri(), str(clone))
        self.assertEqual(_git(clone, "rev-parse", "--is-shallow-repository").strip(), "true")
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                review_mod._commit_parent(str(clone), "origin/start")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("parent; origin/start has none", err.getvalue())
        self.assertNotIn("git fetch --deepen=1", err.getvalue())

    def test_docs_name_scope_commit(self):
        root = Path(__file__).resolve().parent.parent
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn(
            "rh review --scope commit reviews only the head commit, "
            "against its first parent",
            " ".join(changelog.split()))
        self.assertIn("rh review --scope commit", readme)
        self.assertIn(
            "reviews the whole parent range again; it does not move the branch's "
            "last-reviewed head, also when it finds a saved review of the same commit; "
            "a shallow clone gets a git fetch --deepen=1 hint (#286)",
            " ".join(changelog.split()))


if __name__ == "__main__":
    unittest.main()
