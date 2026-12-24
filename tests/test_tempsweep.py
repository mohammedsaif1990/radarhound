"""#366: a call's own folder goes away and old radarhound folders are swept."""

import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import fsutil
from radarhound import review as review_mod
from radarhound import running
from radarhound import tempsweep
from radarhound.engines import template as template_mod
from radarhound.engines.fake import FakeEngine


def _old(path, days):
    when = time.time() - days * 86400
    os.utime(path, (when, when))


class SweepStaleTest(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="rh-test-sweep-")
        self.addCleanup(shutil.rmtree, self.base, True)

    def _make(self, name, days):
        path = os.path.join(self.base, name)
        os.mkdir(path)
        _old(path, days)
        return path

    def test_an_old_radarhound_folder_is_removed_and_counted(self):
        old = self._make("rh-env-aaa", 2)
        snap = self._make("rh-snap-bbb", 3)
        self.assertEqual(tempsweep.sweep_stale(self.base), 2)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(snap))

    def test_the_folder_of_the_router_call_is_swept_too(self):
        path = self._make("rh-router-ccc", 3)
        self.assertEqual(tempsweep.sweep_stale(self.base), 1)
        self.assertFalse(os.path.exists(path))

    def test_a_new_folder_and_a_foreign_folder_stay(self):
        new = self._make("rh-env-new", 0)
        other = self._make("other-old", 5)
        plain = self._make("rh-test-old", 5)
        self.assertEqual(tempsweep.sweep_stale(self.base), 0)
        for path in (new, other, plain):
            self.assertTrue(os.path.exists(path), path)

    def test_a_file_with_the_prefix_stays(self):
        path = os.path.join(self.base, "rh-env-file")
        with open(path, "w") as handle:
            handle.write("x")
        _old(path, 5)
        self.assertEqual(tempsweep.sweep_stale(self.base), 0)
        self.assertTrue(os.path.exists(path))

    def test_the_limit_caps_one_call(self):
        for number in range(5):
            self._make("rh-env-%d" % number, 2)
        self.assertEqual(tempsweep.sweep_stale(self.base, limit=3), 3)
        self.assertEqual(tempsweep.sweep_stale(self.base, limit=3), 2)

    def test_a_missing_base_gives_zero(self):
        gone = os.path.join(self.base, "missing")
        self.assertEqual(tempsweep.sweep_stale(gone), 0)


class ReadOnlyFilesTest(unittest.TestCase):
    """Git writes its objects read-only; Windows will not delete those."""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="rh-test-ro-")
        self.addCleanup(fsutil.remove_tree, self.base)

    def _make(self, name):
        path = os.path.join(self.base, name)
        os.makedirs(os.path.join(path, "objects"))
        held = os.path.join(path, "objects", "blob")
        with open(held, "w") as handle:
            handle.write("x")
        os.chmod(held, stat.S_IREAD)
        _old(path, 2)
        return path

    def test_remove_tree_removes_a_folder_with_a_read_only_file(self):
        path = self._make("repo")
        self.assertTrue(fsutil.remove_tree(path))
        self.assertFalse(os.path.exists(path))

    def test_remove_tree_of_a_missing_folder_does_not_raise(self):
        self.assertTrue(fsutil.remove_tree(os.path.join(self.base, "no")))

    def test_remove_tree_says_when_the_folder_stays(self):
        path = self._make("repo")
        with mock.patch.object(fsutil.shutil, "rmtree"):
            self.assertFalse(fsutil.remove_tree(path))

    def test_the_sweep_removes_a_folder_with_a_read_only_file(self):
        path = self._make("rh-canary-old")
        self.assertEqual(tempsweep.sweep_stale(self.base), 1)
        self.assertFalse(os.path.exists(path))

    def test_folders_that_stay_do_not_use_up_the_limit(self):
        for name in ("rh-canary-1", "rh-canary-2", "rh-env-1"):
            self._make(name)
        real = fsutil.remove_tree

        def stuck(path):
            return "canary" not in path and real(path)

        with mock.patch.object(fsutil, "remove_tree", stuck):
            self.assertEqual(tempsweep.sweep_stale(self.base, limit=1), 1)
        self.assertEqual(sorted(os.listdir(self.base)),
                         ["rh-canary-1", "rh-canary-2"])

    def test_a_canary_leaves_no_folder_behind(self):
        old = tempfile.tempdir
        tempfile.tempdir = self.base
        self.addCleanup(setattr, tempfile, "tempdir", old)
        root = os.path.join(self.base, "root")
        os.mkdir(root)
        engine = FakeEngine(responses=lambda *_args: "nothing")
        canary_mod.check_engine(engine)
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            canary_mod.run_canary(Path(root), ["fake"],
                                  engines={"fake": engine})
        self.assertEqual(
            [name for name in os.listdir(self.base)
             if name.startswith("rh-canary-")], [])


class SweepIfDueTest(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="rh-test-due-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.own = tempfile.mkdtemp(prefix="rh-test-own-")
        self.addCleanup(shutil.rmtree, self.own, True)
        patch = mock.patch.dict(os.environ, {running.ENV_DIR: self.own})
        patch.start()
        self.addCleanup(patch.stop)

    def _make(self, name):
        path = os.path.join(self.base, name)
        os.mkdir(path)
        _old(path, 2)
        return path

    def test_a_second_call_within_the_hour_does_not_sweep(self):
        first = self._make("rh-env-one")
        self.assertEqual(tempsweep.sweep_if_due(self.base), 1)
        self.assertFalse(os.path.exists(first))
        second = self._make("rh-env-two")
        self.assertEqual(tempsweep.sweep_if_due(self.base), 0)
        self.assertTrue(os.path.exists(second))

    def test_an_old_stamp_lets_the_next_call_sweep(self):
        self._make("rh-env-one")
        tempsweep.sweep_if_due(self.base)
        _old(os.path.join(self.own, tempsweep.STAMP), 1)
        second = self._make("rh-env-two")
        self.assertEqual(tempsweep.sweep_if_due(self.base), 1)
        self.assertFalse(os.path.exists(second))

    def test_a_sweep_that_hit_the_limit_leaves_the_next_call_due(self):
        for number in range(3):
            self._make("rh-env-%d" % number)
        self.assertEqual(tempsweep.sweep_if_due(self.base, limit=2), 2)
        self.assertEqual(tempsweep.sweep_if_due(self.base, limit=2), 1)

    def test_a_missing_base_gives_zero(self):
        gone = os.path.join(self.base, "missing")
        self.assertEqual(tempsweep.sweep_if_due(gone), 0)

    def test_the_stamp_is_in_the_users_own_folder(self):
        # Another user's stamp in a shared temporary folder must not
        # keep this user's folders from being swept.
        with open(os.path.join(self.base, tempsweep.STAMP), "w"):
            pass
        self._make("rh-env-one")
        self.assertEqual(tempsweep.sweep_if_due(self.base), 1)
        self.assertEqual(os.listdir(self.own), [tempsweep.STAMP])

    def test_no_home_folder_gives_zero(self):
        old = self._make("rh-env-one")
        with mock.patch.object(running, "folder", side_effect=RuntimeError):
            self.assertEqual(tempsweep.sweep_if_due(self.base), 0)
        self.assertTrue(os.path.exists(old))


class CallFolderTest(unittest.TestCase):
    def test_build_command_reports_the_folder_it_made(self):
        engine = template_mod.TemplateEngine(
            "x", {"cmd_notools": ["x", "{fresh_empty_dir}", "{prompt}"],
                  "cmd_tools": ["x", "{fresh_empty_dir}", "{prompt}"]})
        work = tempfile.mkdtemp(prefix="rh-test-call-")
        self.addCleanup(shutil.rmtree, work, True)
        made = []
        argv, _stdin, _env = engine.build_command(
            "task", work, "none", _made=made)
        self.addCleanup(shutil.rmtree, argv[1], True)
        self.assertEqual(made, [argv[1]])
        self.assertTrue(os.path.isdir(argv[1]))

    def test_run_once_removes_the_folder_even_when_the_run_fails(self):
        engine = template_mod.TemplateEngine(
            "x", {"cmd_notools": ["x", "{fresh_empty_dir}", "{prompt}"],
                  "cmd_tools": ["x", "{fresh_empty_dir}", "{prompt}"]})
        work = tempfile.mkdtemp(prefix="rh-test-call-")
        self.addCleanup(shutil.rmtree, work, True)
        seen = []
        real = engine.build_command

        def spy(*args, **kwargs):
            out = real(*args, **kwargs)
            seen.append(out[0][1])
            return out

        with mock.patch.object(engine, "build_command", spy):
            with self.assertRaises(Exception):
                engine._run_once("task", work, "none")
        self.assertEqual(len(seen), 1)
        self.assertFalse(os.path.exists(seen[0]))


class ReviewSweepTest(unittest.TestCase):
    def test_the_sweep_runs_once_and_says_how_many(self):
        review_mod._SWEPT = False
        self.addCleanup(setattr, review_mod, "_SWEPT", True)
        with mock.patch.object(
                tempsweep, "sweep_if_due", return_value=3) as sweep:
            with mock.patch("sys.stderr") as err:
                review_mod._sweep_old_temp_folders()
                review_mod._sweep_old_temp_folders()
        self.assertEqual(sweep.call_count, 1)
        said = "".join(str(c.args[0]) for c in err.write.call_args_list)
        self.assertIn("removed 3 old temporary folders", said)

    def test_a_dry_run_does_not_sweep(self):
        # `--dry-run` promises to write nothing.
        with mock.patch.object(review_mod, "_sweep_old_temp_folders") as sweep:
            with mock.patch.object(
                    review_mod, "_run_review_impl", return_value="dry"):
                self.assertEqual(review_mod.run_review(dry_run=True), "dry")
        self.assertEqual(sweep.call_count, 0)

    def test_a_real_run_sweeps(self):
        with mock.patch.object(review_mod, "_sweep_old_temp_folders",
                               side_effect=KeyError("swept")):
            with self.assertRaisesRegex(KeyError, "swept"):
                review_mod.run_review()


if __name__ == "__main__":
    unittest.main()
