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


class MergeCountersTest(unittest.TestCase):
    def test_counts_recorded_meanwhile_are_added(self):
        from radarhound import lessons as lessons_mod
        start_list = [{"id": "L1", "hits": 2, "accepted": 1},
                      {"id": "L2", "hits": 0}]
        start = lessons_mod.counters(start_list)
        # The distillation's own list: L1 strengthened, L3 added.
        mine = [{"id": "L1", "hits": 2, "accepted": 2},
                {"id": "L2", "hits": 0}, {"id": "L3", "hits": 0}]
        # On disk meanwhile: L1 accepted once more, L2 used by a review,
        # L3 written by someone else under the same id.
        disk = [{"id": "L1", "hits": 2, "accepted": 2},
                {"id": "L2", "hits": 1}, {"id": "L3", "hits": 7}]
        lessons_mod.merge_counters(mine, start, disk)
        self.assertEqual(mine[0]["accepted"], 3)
        self.assertEqual(mine[1]["hits"], 1)
        self.assertEqual(mine[2]["hits"], 0)


if __name__ == "__main__":
    unittest.main()
