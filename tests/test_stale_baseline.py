"""#66: a stored baseline that is already in the base is not used."""

import io
import shutil
import unittest
from contextlib import redirect_stderr

from tests.test_fetch_scope_timing import (
    _chdir_init, _commit, _empty_engines, _git, _make_repo, _payload_of,
    _write_config_canary)


class StaleBaselineTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        # An old "feat" was reviewed at old_head and merged into main.
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.old_head = _commit(self.repo, "old.py", "old = 1\n")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "-q", "--no-ff", "-m", "merge feat", "feat")
        _commit(self.repo, "m.py", "base = 1\n")
        # A new branch reuses the name, cut from the newer main.
        _git(self.repo, "branch", "-D", "feat")
        _git(self.repo, "checkout", "-q", "-b", "feat")
        (self.repo / "m.py").write_text("base = 1\nmine = 2\n",
                                        encoding="utf-8")
        _git(self.repo, "add", "m.py")
        _commit(self.repo, "g.py", "g = 1\n")
        self.main = _git(self.repo, "rev-parse", "main").strip()

    def test_resolve_falls_back_to_the_merge_base(self):
        from radarhound import scope as scope_mod
        scope = scope_mod.resolve(self.repo, "main", "feat",
                                  state={"feat": self.old_head}, key="feat")
        self.assertFalse(scope.incremental)
        self.assertEqual(scope.range_from, self.main)
        self.assertEqual(sorted(f.path for f in scope.files),
                         ["g.py", "m.py"])
        m = [f for f in scope.files if f.path == "m.py"][0]
        self.assertEqual((m.added, m.deleted), (1, 0))
        self.assertIn("already in the base", scope.baseline_note)

    def test_a_baseline_on_the_branch_stays_incremental(self):
        from radarhound import scope as scope_mod
        head = _git(self.repo, "rev-parse", "feat").strip()
        _commit(self.repo, "h.py", "h = 1\n")
        scope = scope_mod.resolve(self.repo, "main", "feat",
                                  state={"feat": head}, key="feat")
        self.assertTrue(scope.incremental)
        self.assertEqual([f.path for f in scope.files], ["h.py"])
        self.assertEqual(scope.baseline_note, "")

    def test_the_wide_range_check_skips_a_review_in_the_base(self):
        import json
        from radarhound.review import _find_latest_reviewed_ancestor
        reviews = self.repo / ".radarhound" / "reviews"
        reviews.mkdir(parents=True)
        (reviews / "r1.json").write_text(json.dumps(
            {"id": "r1", "head_sha": self.old_head, "branch": "feat"}),
            encoding="utf-8")
        head = _git(self.repo, "rev-parse", "feat").strip()
        self.assertIsNone(_find_latest_reviewed_ancestor(
            self.repo, head, self.main, "feat"))
        # Without the merge-base it is still found (the old behaviour).
        self.assertEqual(_find_latest_reviewed_ancestor(
            self.repo, head, None, "feat"), (self.old_head, "r1"))

    def test_the_note_reaches_the_report(self):
        _chdir_init(self.repo)
        _write_config_canary(self.repo)
        import json
        (self.repo / ".radarhound" / "state.json").write_text(
            json.dumps({"feat": self.old_head}), encoding="utf-8")
        from radarhound.review import run_review
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=self.repo, base="main", head="feat",
                              engines=_empty_engines())
        self.assertIn("already in the base", err.getvalue())
        self.assertIn("already in the base",
                      _payload_of(info)["scope_note"])
        self.assertFalse(info["scope"].incremental)

    def test_mr_scope_falls_back_too(self):
        from radarhound.review import _resolve_mr_scope
        head = _git(self.repo, "rev-parse", "feat").strip()
        scope = _resolve_mr_scope(self.repo, self.main, head, "feat",
                                  False, {"feat": self.old_head})
        self.assertFalse(scope.incremental)
        self.assertEqual(scope.range_from, self.main)
        self.assertIn("already in the base", scope.baseline_note)


if __name__ == "__main__":
    unittest.main()
