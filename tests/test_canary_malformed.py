"""#190: a malformed or unreadable canary file does not stop a review."""

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import config as config_mod
from radarhound import fsutil


class MalformedCanaryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-190-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        (self.root / ".radarhound").mkdir()
        self.path = self.root / canary_mod.CANARY_FILE
        canary_mod._CANARY_NOTED.clear()
        canary_mod._MALFORMED.clear()

    def _read(self):
        err = io.StringIO()
        with redirect_stderr(err):
            entries = canary_mod.read_canary(self.root)
        return entries, err.getvalue()

    def test_a_malformed_entry_is_left_out_and_named_once(self):
        self.path.write_text(json.dumps({
            "claude": {"cmd_hash": "h", "write_blocked": True},
            "codex": "passed", "gemini": [1]}), encoding="utf-8")
        entries, err = self._read()
        self.assertEqual(list(entries), ["claude"])
        self.assertIn("malformed entries for codex, gemini", err)
        self.assertIn("those engines count as not checked", err)
        self.assertEqual(self._read()[1], "")
        ok, message = canary_mod.engine_ok(
            {"codex": "passed"}, "codex", "hunt", True, current_hash="h")
        self.assertFalse(ok)
        self.assertIn("engine 'codex' has a malformed entry in "
                      ".radarhound/canary.json", message)
        # A changed file is said again (a follower reads it every tick).
        import os
        stat = self.path.stat()
        os.utime(self.path, ns=(stat.st_atime_ns,
                                stat.st_mtime_ns + 10 ** 9))
        self.assertIn("malformed entries", self._read()[1])
        self.assertFalse(canary_mod.canary_passes("passed"))
        self.assertFalse(canary_mod.write_shell_ok(["x"]))

    def test_an_unreadable_or_odd_file_reads_as_empty(self):
        self.path.write_text("{not json", encoding="utf-8")
        entries, err = self._read()
        self.assertEqual(entries, {})
        self.assertIn("could not read .radarhound/canary.json "
                      "(JSONDecodeError); all engines", err)
        self.path.write_text("[1, 2]", encoding="utf-8")
        entries, err = self._read()
        self.assertEqual(entries, {})
        self.assertIn("is not a JSON object", err)
        with mock.patch.object(Path, "exists",
                               side_effect=PermissionError("denied")):
            entries, err = self._read()
        self.assertEqual(entries, {})
        self.assertIn("(PermissionError)", err)

    def test_string_flags_do_not_pass(self):
        entry = {"cmd_hash": "h", "find": "false", "write_blocked": "false",
                 "shell_blocked": "false"}
        self.assertFalse(canary_mod.canary_passes(entry))
        self.assertFalse(canary_mod.write_shell_ok(entry))
        ok, _message = canary_mod.engine_ok({"x": entry}, "x", "hunt", True,
                                            current_hash="h")
        self.assertFalse(ok)

    def test_an_unreadable_file_is_not_replaced_by_a_write(self):
        self.path.write_text(json.dumps({"claude": {"cmd_hash": "h"}}),
                             encoding="utf-8")
        real = Path.read_text

        def _locked(path, *a, **k):
            if path.name == "canary.json":
                raise PermissionError("locked")
            return real(path, *a, **k)

        with mock.patch.object(Path, "read_text", _locked), \
                self.assertRaises(canary_mod.CanaryReadError):
            canary_mod.write_canary(self.root, {"codex": {"cmd_hash": "c"}})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"claude": {"cmd_hash": "h"}})

    def test_unsaved_results_name_a_program_only_on_windows(self):
        for windows in (True, False):
            repo = self.root / "canary-repo"
            repo.mkdir()
            err = io.StringIO()
            with self.subTest(windows=windows), \
                    mock.patch.object(fsutil, "_WINDOWS", windows), \
                    mock.patch.object(canary_mod, "build_repo",
                                      return_value=repo), \
                    mock.patch.object(
                        canary_mod, "write_canary",
                        side_effect=canary_mod.CanaryReadError("denied")), \
                    redirect_stderr(err):
                canary_mod.run_canary(self.root, [],
                                      cfg=config_mod.default_config())
                self.assertIn(
                    "so the results were not saved; check that you may read "
                    "it%s, then run `rh canary` again"
                    % (" and that no other program holds it open"
                       if windows else ""), err.getvalue())

    def test_writing_drops_the_malformed_entry(self):
        self.path.write_text(json.dumps({"codex": "passed"}),
                             encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            canary_mod.write_canary(self.root, {"claude": {"cmd_hash": "h"}})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"claude": {"cmd_hash": "h"}})


if __name__ == "__main__":
    unittest.main()
