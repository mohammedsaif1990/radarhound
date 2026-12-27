"""A path that names another machine is never looked up: on Windows the
lookup opens a connection to it."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from radarhound import doctype as doctype_mod
from radarhound import findings as findings_mod
from radarhound import rules as rules_mod
from radarhound.passes import questions as questions_mod
from radarhound.snapshot import read_path

NETWORK = ("//host.invalid/share/a.py", "\\\\host.invalid\\share\\a.py",
           "\\/host.invalid/share/a.py")


class NetworkPathTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def _looked_up(self, call):
        """What ``call`` returns, after asserting that it asked the file
        system about no network path."""
        patches = [mock.patch.object(owner, name, wraps=getattr(owner, name))
                   for owner, name in ((os, "stat"), (os.path, "realpath"),
                                       (os.path, "exists"),
                                       (os.path, "isfile"), (os.path, "isdir"))]
        spies = [patch.start() for patch in patches]
        try:
            result = call()
        finally:
            for patch in patches:
                patch.stop()
        for spy in spies:
            for seen in spy.call_args_list:
                self.assertFalse(
                    str(seen.args[0]).startswith(("//", "\\\\")),
                    seen.args[0])
        return result

    def test_the_snapshot_reader_stays_in_the_snapshot(self):
        for path in NETWORK + ("//C:/x.txt", "\\\\C:\\x.txt", "//C:x.txt",
                               "//../x.txt"):
            own = read_path(self.root, path)
            self.assertIn(Path(self.root), own.parents, path)
            self.assertNotIn("..", own.parts, path)
            self.assertFalse(own.exists(), path)

    def test_a_cited_network_path_opens_nothing(self):
        for path in NETWORK:
            self.assertFalse(self._looked_up(lambda: findings_mod.opens_a_cite(
                [path + ":1"], self.root)))

    def test_a_network_path_in_a_document_is_not_looked_up(self):
        for path in NETWORK:
            self._looked_up(lambda: doctype_mod._code_refs_fires(
                "see `%s`" % path, self.root, lambda token: False))

    def test_a_network_path_is_not_inside_the_snapshot(self):
        for path in NETWORK:
            self.assertFalse(self._looked_up(
                lambda: questions_mod._inside_snapshot(self.root, path)))

    def test_a_network_rules_file_is_not_looked_up(self):
        for path in NETWORK:
            cfg = SimpleNamespace(rules_yaml=True, rules_yaml_file=path,
                                  rules_files=[])
            rules = self._looked_up(
                lambda: rules_mod.load_rules(self.root, cfg))
            self.assertIn("names another machine", " ".join(rules.errors))

    def test_a_plain_path_is_read_as_before(self):
        self.assertEqual(read_path(self.root, "a/b.py"),
                         Path(self.root) / "a/b.py")


if __name__ == "__main__":
    unittest.main()
