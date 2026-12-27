"""A link committed in the reviewed tree leads nowhere: the snapshot holds it
as a file, and nothing is read or looked up through a link or outside the
tree."""

import contextlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radarhound import doctype, engines, findings
from radarhound import snapshot as snapshot_mod


def _git(repo, *args, data=None):
    return subprocess.run(["git", "-C", str(repo)] + list(args), input=data,
                          check=True, capture_output=True,
                          text=True).stdout.strip()


def _temp(case):
    path = Path(os.path.realpath(tempfile.mkdtemp(prefix="rh-test-links-")))
    case.addCleanup(shutil.rmtree, str(path), True)
    return path


def _linked(name):
    """``os.path.islink`` with every folder or file called ``name`` as a
    link, so the check runs where no link can be made."""
    real = os.path.islink

    def islink(path):
        return os.path.basename(str(path)) == name or real(path)

    return mock.patch.object(os.path, "islink", islink)


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _temp(self)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.tmp / "outside.txt").write_text("mine\n", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "t")
        # What git sets where it can make links.
        _git(self.repo, "config", "core.symlinks", "true")
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.repo, "add", "a.py")
        blob = _git(self.repo, "hash-object", "-w", "--stdin",
                    data="../../outside.txt")
        _git(self.repo, "update-index", "--add", "--cacheinfo",
             "120000,%s,link.txt" % blob)
        _git(self.repo, "commit", "-qm", "link")

    def test_a_link_of_the_commit_is_a_file_with_its_target(self):
        with snapshot_mod.Snapshot(self.repo, head="HEAD") as snap:
            self.assertFalse(os.path.islink(snap / "link.txt"))
            self.assertEqual(
                (snap / "link.txt").read_text(encoding="utf-8"),
                "../../outside.txt")

    def test_a_cited_path_that_leaves_the_snapshot_is_not_read(self):
        with snapshot_mod.Snapshot(self.repo, head="HEAD") as snap:
            outside = self.tmp / "outside.txt"
            for path in (os.path.relpath(outside, snap), str(outside)):
                self.assertFalse(
                    snapshot_mod.read_path(snap, path).is_file(), path)
                self.assertEqual(findings.anchor_for(snap, path, 1)[0], "")
            for path in ("a.py", str(snap / "a.py")):
                self.assertEqual(
                    findings.anchor_for(snap, path, 1)[0], "x = 1", path)


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _temp(self)
        self.checkout = self.tmp / "checkout"
        (self.checkout / "d").mkdir(parents=True)
        for name in ("a.py", "b.py"):
            (self.checkout / "d" / name).write_text("", encoding="utf-8")
            (self.tmp / name).write_text("", encoding="utf-8")

    def _fires(self, text):
        return doctype._code_refs_fires(text, self.checkout,
                                        lambda token: False)

    def test_a_token_outside_the_checkout_is_not_looked_up(self):
        self.assertFalse(self._fires("`%s` `%s`" % (
            (self.tmp / "a.py").as_posix(), (self.tmp / "b.py").as_posix())))
        self.assertFalse(self._fires("`../a.py` `../b.py`"))

    def test_a_token_through_a_link_is_not_looked_up(self):
        self.assertTrue(self._fires("`d/a.py` `d/b.py`"))
        with _linked("d"):
            self.assertFalse(self._fires("`d/a.py` `d/b.py`"))

    def test_the_mask_looks_no_name_up_through_a_link(self):
        name = "d/" + "n" * 36 + ".py"
        (self.checkout / name).write_text("", encoding="utf-8")
        with contextlib.chdir(self.checkout):
            self.assertEqual(engines._scrub(name), name)
            with _linked("d"):
                self.assertEqual(engines._scrub(name), "***.py")


if __name__ == "__main__":
    unittest.main()
