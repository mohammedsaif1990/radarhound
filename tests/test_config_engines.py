"""Config B1b: engine defaults, per-engine overrides, engine type errors."""

import io
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from radarhound import config


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout


def _make_repo():
    repo = Path(tempfile.mkdtemp(prefix="rh-test-configeng-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _write_config(repo, text):
    confdir = repo / ".radarhound"
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "config.toml").write_text(text, encoding="utf-8")


class ConfigEnginesTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)

    def test_b1b_defaults(self):
        cfg = config.load(self.repo)
        self.assertEqual(cfg.hunt_engines, ["claude"])
        self.assertEqual(cfg.verify_engine, "claude")
        self.assertEqual(cfg.engine_timeout_s, 1500)
        self.assertEqual(cfg.inline_max_chars, 30000)
        self.assertEqual(
            cfg.engines["muse"]["model"],
            "opencode-go/muse-spark-1.3-contributor")
        self.assertEqual(cfg.engines["muse"]["effort"], "")
        self.assertEqual(cfg.engines["opencode"]["tools"], "readonly")
        self.assertEqual(cfg.engines["codex"]["model"], "")
        self.assertTrue(cfg.engines["qwen"]["untested"])
        self.assertIn("OPENCODE_CONFIG", cfg.engines["opencode"]["env"])

    def test_default_toml_parses_and_has_engines(self):
        data = tomllib.loads(config.DEFAULT_TOML)
        self.assertEqual(data["hunt_engines"], ["claude"])
        # B3-3: fresh init carries no engine overrides (commented out).
        self.assertNotIn("engines", data)

    def test_single_key_override_keeps_other_shipped_keys(self):
        _write_config(self.repo, '[engines.muse]\neffort = "low"\n')
        cfg = config.load(self.repo)
        self.assertEqual(cfg.engines["muse"]["effort"], "low")
        self.assertEqual(
            cfg.engines["muse"]["model"],
            "opencode-go/muse-spark-1.3-contributor")
        self.assertEqual(cfg.engines["muse"]["tools"], "readonly")
        self.assertIn("{prompt}", cfg.engines["muse"]["cmd_tools"][-1])
        # Other engines untouched.
        self.assertEqual(cfg.engines["opencode"]["effort"], "high")

    def test_top_level_override(self):
        _write_config(
            self.repo,
            'hunt_engines = ["fake"]\nengine_timeout_s = 60\n',
        )
        cfg = config.load(self.repo)
        self.assertEqual(cfg.hunt_engines, ["fake"])
        self.assertEqual(cfg.engine_timeout_s, 60)
        self.assertEqual(cfg.verify_engine, "claude")

    def test_wrong_engine_type_names_key(self):
        _write_config(self.repo, '[engines.muse]\nmodel = 5\n')
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                config.load(self.repo)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("engines.muse.model", err.getvalue())

    def test_wrong_engine_list_type_names_key(self):
        _write_config(self.repo, '[engines.muse]\ncmd_tools = "muse"\n')
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                config.load(self.repo)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("engines.muse.cmd_tools", err.getvalue())

    def test_custom_engine_table_accepted(self):
        _write_config(
            self.repo,
            '[engines.custom]\n'
            'cmd_tools = ["custom", "{prompt}"]\n'
            'cmd_notools = ["custom", "{prompt}"]\n'
            'model = "m"\neffort = "low"\ntools = "none"\n',
        )
        cfg = config.load(self.repo)
        self.assertEqual(cfg.engines["custom"]["model"], "m")


class OverrideWarningOnceTest(unittest.TestCase):
    """#49: each config warning once per process, and only for engines
    the run can use."""

    def setUp(self):
        from radarhound import config as config_mod
        self.config_mod = config_mod
        config_mod._WARNED_OVERRIDES.clear()
        config_mod._WARNED.clear()
        self.addCleanup(config_mod._WARNED_OVERRIDES.clear)
        self.addCleanup(config_mod._WARNED.clear)

    def _cfg(self):
        import copy
        cfg = self.config_mod.default_config()
        name = sorted(self.config_mod.SHIPPED_ENGINES)[0]
        spec = copy.deepcopy(cfg.engines.get(name) or {})
        spec["cmd_tools"] = ["custom", "{prompt}"]
        cfg.engines[name] = spec
        return cfg, name

    def _warnings(self, *calls):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for call in calls:
                call()
        return err.getvalue()

    def test_once_and_only_for_used_engines(self):
        cfg, name = self._cfg()
        warn = self.config_mod.warn_engine_overrides
        text = self._warnings(lambda: warn(cfg, ["other"]))
        self.assertEqual(text, "")
        text = self._warnings(lambda: warn(cfg, [name]),
                              lambda: warn(cfg, [name]),
                              lambda: warn(cfg))
        self.assertEqual(text.count("engines.%s.cmd_tools" % name), 1)

    def test_load_time_warning_once(self):
        import shutil
        import tempfile
        from pathlib import Path
        repo = Path(tempfile.mkdtemp(prefix="rh-test-49-"))
        self.addCleanup(shutil.rmtree, str(repo), True)
        (repo / ".radarhound").mkdir()
        (repo / ".radarhound" / "config.toml").write_text(
            "no_such_key = 1" + chr(10) + "other_key = 2" + chr(10), encoding="utf-8")
        load = self.config_mod.load
        text = self._warnings(lambda: load(repo), lambda: load(repo))
        self.assertEqual(
            text.count("unknown config key 'no_such_key' ignored"), 1)
        self.assertEqual(
            text.count("unknown config key 'other_key' ignored"), 1)

if __name__ == "__main__":
    unittest.main()
