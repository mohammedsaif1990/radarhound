"""#187: an incremental range after merging the base into the branch
leaves out the files only that merge changed."""

import io
import json
import shutil
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import gitutil
from radarhound import review as review_mod
from radarhound import scope as scope_mod
from radarhound.engines.fake import FakeEngine
from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _git, _make_repo, _write_config_canary)


class BaseMergedRangeTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.last = _commit(self.repo, "f.py", "feat = 1\n")
        _git(self.repo, "checkout", "-q", "main")
        _commit(self.repo, "merged.py", "merged = 1\n")
        _git(self.repo, "checkout", "-q", "feat")
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        _commit(self.repo, "f.py", "feat = 2\n")

    def test_files_only_the_base_merge_changed_are_left_out(self):
        scope = scope_mod.resolve(self.repo, base="main", head="feat",
                                  state={"feat": self.last}, key="feat")
        self.assertTrue(scope.incremental)
        self.assertEqual([item.path for item in scope.files], ["f.py"])
        self.assertEqual(scope.base_only, ["merged.py"])

    def test_without_a_base_merge_nothing_is_left_out(self):
        _git(self.repo, "reset", "-q", "--hard", self.last)
        _commit(self.repo, "g.py", "g = 1\n")
        scope = scope_mod.resolve(self.repo, base="main", head="feat",
                                  state={"feat": self.last}, key="feat")
        self.assertEqual([item.path for item in scope.files], ["g.py"])
        self.assertEqual(scope.base_only, [])

    def test_a_head_on_the_base_itself_keeps_its_files(self):
        _git(self.repo, "checkout", "-q", "main")
        first = _git(self.repo, "rev-parse", "HEAD").strip()
        _commit(self.repo, "m2.py", "m = 2\n")
        scope = scope_mod.resolve(self.repo, base="main", head="main",
                                  state={"main": first}, key="main")
        self.assertEqual([item.path for item in scope.files], ["m2.py"])
        self.assertEqual(scope.base_only, [])

    def test_the_review_says_what_it_left_out(self):
        from radarhound.review import run_review
        from tests.test_fetch_scope_timing import (
            _chdir_init, _empty_engines, _write_config_canary)

        _git(self.repo, "reset", "-q", "--hard", self.last)
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        with redirect_stderr(io.StringIO()):
            run_review(repo=self.repo, base="main", head="feat",
                       engines=_empty_engines())
        _git(self.repo, "merge", "-q", "--no-edit", "main")
        _commit(self.repo, "f.py", "feat = 3\n")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines())
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py", err.getvalue())
        self.assertEqual([item.path for item in info["scope"].files],
                         ["f.py"])
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py)", md)

    def test_the_mr_scope_leaves_them_out_too(self):
        from radarhound import review as review_mod

        base = _git(self.repo, "rev-parse", "main").strip()
        head = _git(self.repo, "rev-parse", "feat").strip()
        scope = review_mod._resolve_mr_scope(
            self.repo, base, head, "feat", False, {"feat": self.last})
        self.assertTrue(scope.incremental)
        self.assertEqual([item.path for item in scope.files], ["f.py"])
        self.assertEqual(scope.base_only, ["merged.py"])

    def test_the_posted_comment_names_them(self):
        from radarhound import github as github_mod

        payload = {"id": "r1", "findings": [], "scope_choice": "latest",
                   "incremental": True,
                   "scope_note": "1 file changed only by merging the base "
                                 "into the branch left out: merged.py"}
        body = github_mod.comment_body(payload, "o/r", "a" * 40)
        self.assertIn("1 file changed only by merging the base into the "
                      "branch left out: merged.py.", body)

    def test_the_posted_comment_says_what_git_could_not_tell(self):
        from radarhound import github as github_mod

        payload = {"id": "r1", "findings": [], "scope_choice": "latest",
                   "incremental": True,
                   "scope_note": scope_mod.MERGE_UNREAD_NOTE}
        self.assertIn("the review may also show changes of the base.",
                      github_mod.comment_body(payload, "o/r", "a" * 40))


class SharedFileTest(unittest.TestCase):
    """#201: the branch and the base both changed ``big.py``."""

    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self._write()
        _git(self.repo, "branch", "dev")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.last = self._write(f5="BEFORE")

    def _write(self, **words):
        """Commit ``big.py``; ``f5="X"`` lets its function f5 return X."""
        return _commit(self.repo, "big.py", "".join(
            "def f%d():\n    return '%s'\n\n\n"
            % (number, words.get("f%d" % number, number))
            for number in range(60)))

    def _merge(self, base="main", **words):
        """``base`` changes f50 (and ``words``) and goes into the branch."""
        _git(self.repo, "checkout", "-q", base)
        self.base = self._write(f50="OF_THE_BASE", **words)
        _git(self.repo, "checkout", "-q", "feat")
        subprocess.run(["git", "merge", "-q", "--no-edit", base],
                       cwd=str(self.repo), capture_output=True)

    def _scopes(self):
        """The scope of a local review and the one of a merge request."""
        head = _git(self.repo, "rev-parse", "feat").strip()
        return (scope_mod.resolve(self.repo, base="main", head="feat",
                                  state={"feat": self.last}, key="feat"),
                review_mod._resolve_mr_scope(
                    self.repo, self.base, head, "feat", False,
                    {"feat": self.last}))

    def _files(self, scope):
        return [(item.path, item.added, item.deleted, item.status)
                for item in scope.files]

    def test_only_the_lines_of_the_branch_are_new(self):
        self._merge()
        self._write(f5="BEFORE", f30="OF_THE_BRANCH", f50="OF_THE_BASE")
        for scope in self._scopes():
            self.assertEqual(self._files(scope), [("big.py", 1, 1, "M")])
            self.assertEqual(scope.range_from, self.last)
            self.assertEqual(scope.baseline_note, "")

    def test_a_file_with_nothing_new_of_the_branch_is_left_out(self):
        self._merge()
        _commit(self.repo, "f.py", "feat = 2\n")
        for scope in self._scopes():
            self.assertEqual(self._files(scope), [("f.py", 1, 0, "A")])
            self.assertEqual(scope.base_only, ["big.py"])

    def test_after_a_conflict_the_file_starts_from_the_base(self):
        self._merge(f5="ALSO_THE_BASE")
        self._write(f5="SETTLED", f50="OF_THE_BASE")
        for scope in self._scopes():
            self.assertEqual(self._files(scope), [("big.py", 1, 1, "M")])
            self.assertEqual(scope.start_of("big.py"), self.base)
            self.assertEqual(
                scope.baseline_note,
                "1 file read from the base on, because merging the base into "
                "the last reviewed commit conflicts there: big.py")

    def test_a_renamed_file_with_a_conflict_starts_from_the_base_too(self):
        self._merge(f5="ALSO_THE_BASE")
        self._write(f5="SETTLED", f50="OF_THE_BASE")
        _git(self.repo, "mv", "big.py", "large.py")
        _git(self.repo, "commit", "-q", "-m", "rename")
        for scope in self._scopes():
            self.assertEqual(self._files(scope), [("large.py", 1, 1, "R")])
            self.assertEqual(scope.start_of("large.py"), self.base)
            self.assertIn("conflicts there: large.py", scope.baseline_note)

    def test_a_git_without_this_merge_reads_the_whole_range(self):
        self._merge()
        self._write(f5="BEFORE", f30="OF_THE_BRANCH", f50="OF_THE_BASE")
        run = gitutil.run

        def old_git(args, *rest, **kwargs):
            if args[0] == "merge-tree":
                raise gitutil.GitError("unknown option", returncode=129)
            return run(args, *rest, **kwargs)

        with mock.patch.object(gitutil, "run", old_git):
            for scope in self._scopes():
                self.assertEqual(self._files(scope), [("big.py", 2, 2, "M")])
                self.assertIn("(git before 2.38 cannot, and a shallow clone "
                              "may lack a commit); the review may also show "
                              "changes of the base", scope.baseline_note)

    def test_a_diff_that_fails_keeps_every_file_and_says_so(self):
        self._merge()
        with mock.patch.object(scope_mod, "changed_files",
                               side_effect=gitutil.GitError("no object")):
            answer = scope_mod.drop_base_only(
                self.repo, ["any file"], self.base, self.last, "feat")
        self.assertEqual(answer, (["any file"], [], {},
                                  scope_mod.MERGE_UNREAD_NOTE))

    def _tasks(self, **kwargs):
        """What a review asks its engine, as one text."""
        tasks = []

        def respond(task, workdir, tools, model, effort):
            tasks.append(task)
            return '{"done": true, "files_read": 1}\n'

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.info = review_mod.run_review(
                repo=self.repo, engines={"fake": FakeEngine(
                    responses=respond)}, **kwargs)
        return "\n".join(tasks)

    def test_the_engine_does_not_get_the_lines_of_the_base(self):
        _chdir_init(self.repo)
        _write_config_canary(self.repo, "related_code = true\n")
        self._tasks(base="main", head="feat")
        self._merge()
        self._write(f5="BEFORE", f30="OF_THE_BRANCH", f50="OF_THE_BASE")
        tasks = self._tasks(base="main", head="feat")
        self.assertIn("OF_THE_BRANCH", tasks)
        self.assertNotIn("OF_THE_BASE", tasks)

    def test_a_resumed_review_uses_the_base_of_the_first(self):
        # The branch goes into "dev", not into the default branch.
        _chdir_init(self.repo)
        _write_config_canary(self.repo, "related_code = true\n")
        config = self.repo / ".radarhound" / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            '"sweep"', '"questions"'), encoding="utf-8")
        self._merge("dev")
        head = self._write(f5="BEFORE", f30="OF_THE_BRANCH",
                           f50="OF_THE_BASE")
        from tests.test_resume import _payload, _question

        source = _payload(
            "20260102-000000-%s" % head[:7], head=head,
            range_from=self.last, base_sha=self.base, incremental=True,
            files=[], decision={"depth": "deep", "reason": "test"},
            calls={"count": 0},
            chunks=[{"files": ["big.py"], "diff_lines": 2}],
            questions=[dict(_question(1, "failed"), file="big.py")])
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        (reviews / (source["id"] + ".json")).write_text(
            json.dumps(source), encoding="utf-8")
        tasks = self._tasks(resume=True)
        self.assertIn("OF_THE_BRANCH", tasks)
        self.assertNotIn("OF_THE_BASE", tasks)


if __name__ == "__main__":
    unittest.main()
