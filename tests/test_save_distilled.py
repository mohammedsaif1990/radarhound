"""#74: distillation keeps feedback recorded while it ran."""

import shutil
import tempfile
import unittest
from pathlib import Path

from radarhound import feedback as feedback_mod


class SaveDistilledTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rh-test-distilled-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        (self.root / ".radarhound").mkdir()

    def _item(self, n, **extra):
        item = {"ts": "2026-01-0%dT00:00:00+00:00" % n, "kind": "accepted",
                "fp": "fp%d" % n, "file": "a.py", "title": "t%d" % n,
                "distilled": False}
        item.update(extra)
        return item

    def test_items_written_meanwhile_are_kept(self):
        feedback_mod.save_feedback(self.root, [self._item(1)])
        started = feedback_mod.load_feedback(self.root)
        # rh feedback, while the distillation runs: a new item, and the
        # first one superseded.
        feedback_mod.save_feedback(self.root, [
            self._item(1, superseded=True), self._item(2)])
        started[0]["distilled"] = True
        feedback_mod.save_distilled(self.root, started)
        items = feedback_mod.load_feedback(self.root)
        self.assertEqual([item["fp"] for item in items], ["fp1", "fp2"])
        self.assertTrue(items[0]["distilled"])
        self.assertTrue(items[0]["superseded"])
        self.assertFalse(items[1]["distilled"])

    def test_an_item_not_distilled_stays_pending(self):
        feedback_mod.save_feedback(self.root, [self._item(1), self._item(2)])
        started = feedback_mod.load_feedback(self.root)
        started[1]["distilled"] = True
        feedback_mod.save_distilled(self.root, started)
        items = feedback_mod.load_feedback(self.root)
        self.assertEqual([item["distilled"] for item in items],
                         [False, True])


if __name__ == "__main__":
    unittest.main()
