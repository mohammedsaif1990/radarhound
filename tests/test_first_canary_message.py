"""#122: a new clone's first review names every engine that needs a canary."""

import dataclasses
import io
import unittest
from contextlib import redirect_stderr

from radarhound import canary as canary_mod
from radarhound import review as review_mod
from radarhound.config import default_config


def _passed(name, cfg):
    """An entry as `rh canary` writes it, with the current command hash."""
    return {"find": True, "write_blocked": True, "shell_blocked": True,
            "cmd_hash": canary_mod.current_cmd_hash(name, cfg=cfg)}


class FirstCanaryTest(unittest.TestCase):
    def _cfg(self, **extra):
        values = dict(hunt_engines=["claude"], verify_engine="claude",
                      ask_engine="claude-opus", triage_engine="claude-opus",
                      classifier_engine="claude", distill_engine="claude")
        values.update(extra)
        return dataclasses.replace(default_config(), **values)

    def test_no_canary_at_all_names_one_command_for_every_engine(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                review_mod._pick_hunt_engine(self._cfg(), {}, None)
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("(tried: claude); run `rh canary claude claude-opus` "
                      "first", err.getvalue())

    def test_engines_that_passed_are_left_out(self):
        cfg = self._cfg()
        self.assertEqual(review_mod._engines_without_canary(
            cfg, {"claude": _passed("claude", cfg)}), ["claude-opus"])
        self.assertEqual(review_mod._engines_without_canary(
            cfg, {"claude": _passed("claude", cfg),
                  "claude-opus": _passed("claude-opus", cfg)}), [])

    def test_blank_keys_resolve_as_a_review_does(self):
        # A blank verify/classifier means claude; a blank distill means
        # the verify engine; blank ask and triage use none of their own.
        cfg = self._cfg(hunt_engines=["claude-opus"], verify_engine="",
                        classifier_engine="", distill_engine="",
                        ask_engine="", triage_engine="")
        self.assertEqual(review_mod._engines_without_canary(cfg, {}),
                         ["claude-opus", "claude"])

    def test_an_entry_without_the_current_command_hash_does_not_count(self):
        cfg = self._cfg()
        stale = dict(_passed("claude-opus", cfg), cmd_hash="old")
        self.assertIn("claude-opus", review_mod._engines_without_canary(
            cfg, {"claude": _passed("claude", cfg), "claude-opus": stale}))
        bare = {"find": True, "write_blocked": True, "shell_blocked": True}
        self.assertIn("claude", review_mod._engines_without_canary(
            cfg, {"claude": bare}))

    def test_a_tools_off_hunt_engine_is_left_out(self):
        cfg = self._cfg(hunt_engines=["offline"], verify_engine="claude",
                        ask_engine="", triage_engine="",
                        classifier_engine="claude", distill_engine="")
        cfg = dataclasses.replace(cfg, engines={"offline": {
            "cmd": ["offline", "{task}"], "tools": "none"}})
        self.assertEqual(review_mod._engines_without_canary(cfg, {}),
                         ["claude"])


if __name__ == "__main__":
    unittest.main()
