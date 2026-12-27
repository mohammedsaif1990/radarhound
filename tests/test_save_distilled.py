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


class MergeRunTest(unittest.TestCase):
    def _lesson(self, lid, text, **extra):
        lesson = {"id": lid, "text": text, "retired": False, "accepted": 1,
                  "miss_catches": 0, "source": ["a"]}
        lesson.update(extra)
        return lesson

    def test_what_others_saved_meanwhile_stands(self):
        from radarhound import lessons as lessons_mod
        start = [self._lesson("L1", "one"), self._lesson("L2", "two"),
                 self._lesson("L3", "three")]
        # The run: L1 reworded, strengthened and confirmed, L2 retired,
        # L3 reworded, two lessons added.
        mine = [
            self._lesson("L1", "one, mine", accepted=2, miss_catches=1,
                         source=["a", "b"]),
            self._lesson("L2", "two", retired="distill: stale"),
            self._lesson("L3", "three, mine"),
            self._lesson("L4", "mine A"), self._lesson("L5", "mine B")]
        # On disk meanwhile: L1 reworded and counted, L3 removed, a
        # lesson added under the id the run gave its first one.
        disk = [
            self._lesson("L1", "one, theirs", accepted=4, miss_catches=2,
                         source=["a", "c"]),
            self._lesson("L2", "two"),
            self._lesson("L4", "added by hand")]
        merged = lessons_mod.merge_run(mine, start, disk)
        self.assertEqual(
            [(item["id"], item["text"]) for item in merged],
            [("L1", "one, theirs"), ("L2", "two"), ("L4", "added by hand"),
             ("L5", "mine A"), ("L6", "mine B")])
        self.assertEqual(
            (merged[0]["accepted"], merged[0]["miss_catches"],
             merged[0]["source"]), (5, 3, ["a", "c", "b"]))
        self.assertEqual(merged[1]["retired"], "distill: stale")


if __name__ == "__main__":
    unittest.main()
