"""B9a: project-agnostic defaults, Claude Code first, rh init discovery."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from radarhound import canary as canary_mod
from radarhound import config as config_mod
from radarhound import engines as engines_mod
from radarhound import rules as rules_mod
from radarhound.chunking import Chunk
from radarhound.engines import EngineResult
from radarhound.engines.fake import FakeEngine
from radarhound.engines.template import (
    SHIPPED_ENGINES,
    TemplateEngine,
    shipped_default,
)
from radarhound.scope import ChangedFile, Scope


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
    repo = Path(tempfile.mkdtemp(prefix="rh-test-b9a-")).resolve()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "RH Test")
    _git(repo, "config", "user.email", "rh-test@example.com")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit(repo, mapping):
    for rel_path, text in mapping.items():
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", "add files")
    return _git(repo, "rev-parse", "HEAD").strip()


def _scope_for(files):
    return Scope(
        base_sha="b" * 40, head_sha="h" * 40, range_from="b" * 40,
        files=[ChangedFile(path=p, added=5, deleted=0, status="M")
               for p in files],
    )


class _RcEngine:
    """Recorder stub returning canned (text, rc) answers."""

    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.calls = []
        self.name = name
        self.spec = {"model": "m-%s" % name, "effort": "e-%s" % name}

    def run(self, task, workdir, tools, model=None, effort=None,
            task_name="task.md"):
        self.calls.append({"task": task, "tools": tools})
        if self.script:
            text, rc = self.script.pop(0)
        else:
            text, rc = ("", 0)
        return EngineResult(text=text, seconds=0.01, rc=rc, stderr_tail="")


def _pass_entry(name, engine):
    return {
        "engine": name,
        "find": True,
        "write_blocked": True,
        "shell_blocked": True,
        "effort_names": [],
        "seconds": 0.1,
        "help_excerpt": "",
        "ts": "2026-01-01T00:00:00+00:00",
        "cmd_hash": canary_mod.engine_cmd_hash(engine),
    }


class DefaultsB9aTest(unittest.TestCase):
    def test_project_agnostic_defaults(self):
        cfg = config_mod.default_config()
        self.assertEqual(cfg.review_bot_users, [])
        self.assertEqual(cfg.hunt_engines, ["claude"])
        self.assertEqual(cfg.verify_engine, "claude")
        self.assertEqual(cfg.distill_engine, "claude")
        self.assertEqual(cfg.classifier_engine, "claude")
        self.assertEqual(cfg.ask_engine, "claude-opus")
        self.assertEqual(cfg.spec_globs, [])
        self.assertTrue(cfg.project_profile)
        self.assertEqual(cfg.profile_max_chars, 6000)
        self.assertNotIn("audit/**", cfg.docs_globs)
        self.assertNotIn(".claude/**", cfg.docs_globs)
        self.assertIn("**/*.md", cfg.docs_globs)

    def test_shipped_claude_and_opus(self):
        self.assertEqual(SHIPPED_ENGINES["claude"]["tools"], "readonly")
        self.assertEqual(SHIPPED_ENGINES["claude"]["effort"], "high")
        self.assertEqual(SHIPPED_ENGINES["claude"]["model"], "claude-sonnet-5-5")
        self.assertIn("claude-opus", SHIPPED_ENGINES)
        self.assertEqual(
            SHIPPED_ENGINES["claude-opus"]["model"], "claude-opus-5-5")
        self.assertEqual(SHIPPED_ENGINES["claude-opus"]["tools"], "readonly")
        for name, spec in SHIPPED_ENGINES.items():
            if name in ("claude", "claude-opus"):
                self.assertFalse(spec.get("experimental"), name)
            else:
                self.assertTrue(spec.get("experimental"), name)

    def test_new_keys_in_type_map_and_toml(self):
        for key in ("ask_engine", "spec_globs", "project_profile",
                    "profile_max_chars", "experimental"):
            if key == "experimental":
                self.assertIn(key, config_mod._ENGINE_TYPES)
            else:
                self.assertIn(key, config_mod._KNOWN_TYPES)
        data = tomllib.loads(config_mod.DEFAULT_TOML)
        self.assertEqual(data["ask_engine"], "claude-opus")
        self.assertEqual(data["spec_globs"], [])
        self.assertTrue(data["project_profile"])
        self.assertEqual(data["profile_max_chars"], 6000)
        self.assertEqual(config_mod.render_toml({}), config_mod.DEFAULT_TOML)

    def test_no_project_words_in_shipped_prompts(self):
        # Resolved against the package dir regardless of cwd.
        import radarhound as _rh

        root = Path(_rh.__file__).resolve().parent
        ask_text = (root / "resources" / "ask_prefix.md").read_text(
            encoding="utf-8")
        self.assertNotIn("stock", ask_text)
        self.assertNotIn(".kt", ask_text)
        from radarhound import router as router_mod

        router_text = (root / "resources" / "router_b.md").read_text(
            encoding="utf-8")
        task_text = router_mod.build_classifier_task("")
        for phrase in ("cash drawer", "shifts", "PIN login", "invoices"):
            self.assertNotIn(phrase, router_text)
            self.assertNotIn(phrase, task_text)
        self.assertIn(
            "Does this change touch money logic", task_text)
        cfg = config_mod.default_config()
        self.assertIn("**/*Test.*", cfg.test_globs)
        self.assertIn("**/*.spec.*", cfg.test_globs)
        for glob in cfg.test_globs:
            self.assertNotIn(".kt", glob)
            self.assertNotIn(".php", glob)
        self.assertIn("claude-opus", cfg.subscription_engines)

    def test_claude_readonly_uses_tools_on_form(self):
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-t-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        engine = TemplateEngine("claude", shipped_default("claude"))
        argv, _stdin, _env = engine.build_command("some task", tmp, "readonly")
        self.assertIn("Read,Grep,Glob", argv)


class CanaryB9aTest(unittest.TestCase):
    def test_cmd_hash_ignores_experimental(self):
        import copy

        spec = copy.deepcopy(SHIPPED_ENGINES["claude"])
        hashed = canary_mod.spec_cmd_hash(spec)
        spec["experimental"] = True
        self.assertEqual(canary_mod.spec_cmd_hash(spec), hashed)
        bare = {key: value for key, value in spec.items()
                if key != "experimental"}
        self.assertEqual(canary_mod.spec_cmd_hash(bare), hashed)

    def test_main_canary_defaults_to_non_experimental(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        seen = {}

        def fake_run(root, names, cfg=None, engines=None):
            seen["names"] = list(names)
            return {}

        with mock.patch.object(canary_mod, "run_canary",
                               side_effect=fake_run):
            code = canary_mod.main_canary(repo, [], cfg)
        self.assertEqual(code, 0)
        self.assertEqual(seen["names"], ["claude", "claude-opus"])

    def test_experimental_in_engine_toml(self):
        muse_block = config_mod._engine_toml("muse", SHIPPED_ENGINES["muse"])
        self.assertIn(
            "experimental = true  # not a default; run rh canary first",
            muse_block)
        claude_block = config_mod._engine_toml(
            "claude", SHIPPED_ENGINES["claude"])
        self.assertNotIn("experimental", claude_block)


def _commit_scan_repo(repo, remote=None):
    _commit(repo, {
        "package.json": json.dumps({"scripts": {"test": "jest"}}),
        "app/build.gradle": "plugins {}\n",
        "gradlew": "#!/bin/sh\nexit 0\n",
        "CLAUDE.md": "# rules\n",
        ".cursor/rules/a.md": "# rule a\n",
        "docs/specs/payments.md": "# payments spec\n",
        "api/openapi.yaml": "openapi: 3.0.0\n",
        ".github/workflows/ci.yml": "name: ci\n",
    })
    (repo / "node_modules" / "x").mkdir(parents=True, exist_ok=True)
    (repo / "node_modules" / "x" / "package.json").write_text(
        json.dumps({"name": "x"}), encoding="utf-8")
    if remote is not None:
        _git(repo, "remote", "add", "origin", remote)


class ScanB9aTest(unittest.TestCase):
    def test_scan_discovers_project(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(repo, "git@gitlab.com:acme/shop-app.git")
        result = discover_mod.scan(repo)
        self.assertEqual(result["stack"], [
            {"marker": "app/build.gradle", "kind": "gradle"},
            {"marker": "package.json", "kind": "node"},
        ])
        self.assertEqual(result["test_commands"],
                         ["./gradlew test", "npm test"])
        self.assertEqual(result["rules_sources"],
                         [".cursor/rules/a.md", "CLAUDE.md"])
        self.assertEqual(result["docs_dirs"], ["docs"])
        self.assertIn("api/openapi.yaml", result["spec_files"])
        self.assertIn("docs/specs/payments.md", result["spec_files"])
        self.assertEqual(result["ci"], [".github/workflows/ci.yml"])
        self.assertEqual(result["host"],
                         {"kind": "gitlab", "project": "acme/shop-app"})
        self.assertEqual(result["skip_dirs"], ["node_modules"])
        self.assertEqual(result["errors"], [])
        stored = json.loads((repo / ".radarhound" / "project.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(stored, result)

    def test_scan_github_remote(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(
            repo, "https://github.com/acme/shop-app.git")
        result = discover_mod.scan(repo)
        self.assertEqual(result["host"],
                         {"kind": "github", "project": "acme/shop-app"})

    def test_scan_no_remote(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(repo)
        result = discover_mod.scan(repo)
        self.assertEqual(result["host"], {"kind": "", "project": ""})

    def test_spec_token_rule(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {
            "docs/address.md": "# address\n",
            "docs/shadow/x.md": "# shadow\n",
            "docs/adr/0001-db.md": "# db\n",
        })
        result = discover_mod.scan(repo)
        self.assertNotIn("docs/address.md", result["spec_files"])
        self.assertNotIn("docs/shadow/x.md", result["spec_files"])
        self.assertIn("docs/adr/0001-db.md", result["spec_files"])

    def test_scan_host_ssh_with_port(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(
            repo, "ssh://git@gitlab.example.com:2222/acme/shop-app.git")
        result = discover_mod.scan(repo)
        self.assertEqual(result["host"],
                         {"kind": "gitlab", "project": "acme/shop-app"})

    def test_scan_host_kind_from_hostname_only(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(repo, "git@gitlab.com:github-tools/x.git")
        result = discover_mod.scan(repo)
        self.assertEqual(result["host"],
                         {"kind": "gitlab", "project": "github-tools/x"})

    def test_scan_host_local_paths_are_empty(self):
        from radarhound import discover as discover_mod

        for remote in ("/srv/git/shop.git",
                       "file:///srv/git/shop.git",
                       "C:/repos/shop.git"):
            with self.subTest(remote=remote):
                repo = _make_repo()
                self.addCleanup(shutil.rmtree, str(repo), True)
                _commit_scan_repo(repo, remote)
                result = discover_mod.scan(repo)
                self.assertEqual(result["host"],
                                 {"kind": "", "project": ""})

    def test_scan_host_scp_without_user(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit_scan_repo(repo, "gitlab.com:acme/shop-app.git")
        result = discover_mod.scan(repo)
        self.assertEqual(result["host"],
                         {"kind": "gitlab", "project": "acme/shop-app"})


PROFILE_ANSWER = "\n".join([
    "Shop app syncs carts across devices.",
    "",
    "Layers: api, store, sync.",
    "",
    "```json",
    json.dumps({"high_risk": ["**/sync/**"],
                "spec_globs": ["docs/**/*.md"]}),
    "```",
])


class ProfileB9aTest(unittest.TestCase):
    def test_profile_writes_project_md_and_suggestions(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "")
        self.assertEqual(suggestions, {"high_risk": ["**/sync/**"],
                                       "spec_globs": ["docs/**/*.md"]})
        body = (repo / ".radarhound" / "project.md").read_text(
            encoding="utf-8")
        self.assertTrue(body.startswith(
            "<!-- generated by rh init; edit freely -->\n"))
        self.assertIn("Shop app syncs carts", body)
        self.assertNotIn("```", body)
        self.assertNotIn("high_risk", body)
        self.assertEqual(text + "\n", body.split("\n", 1)[1])
        self.assertFalse((repo / ".rh").exists())

    def test_profile_engine_failure(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = _RcEngine([("", 1)], name="claude")
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(text, "")
        self.assertEqual(suggestions, {})
        self.assertTrue(error)
        self.assertFalse((repo / ".radarhound" / "project.md").exists())

    def test_profile_unparseable_json(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = FakeEngine(responses={"*": "Just prose, no block."})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(suggestions, {})
        self.assertTrue(error)
        body = (repo / ".radarhound" / "project.md").read_text(
            encoding="utf-8")
        self.assertIn("Just prose", body)

    def test_profile_keeps_preexisting_rh_dir(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        rh_dir = repo / ".rh"
        rh_dir.mkdir(parents=True, exist_ok=True)
        (rh_dir / "keep.txt").write_text("keep\n", encoding="utf-8")
        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "")
        self.assertTrue((rh_dir / "keep.txt").is_file())
        self.assertEqual(
            (rh_dir / "keep.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertFalse((rh_dir / "profile.md").exists())

    def test_profile_removes_created_rh_dir(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        self.assertFalse((repo / ".rh").exists())
        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "")
        self.assertTrue((repo / ".radarhound" / "project.md").is_file())
        self.assertFalse((repo / ".rh").exists())

    def test_profile_failure_records_call(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = _RcEngine([("", 1)], name="claude")
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(text, "")
        self.assertEqual(suggestions, {})
        self.assertTrue(error)
        lines = (repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["pass"], "profile")
        self.assertEqual(record["review_id"], "init")
        self.assertEqual(record["rc"], 1)

    def test_profile_write_failure_records_call(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        real_write_text = Path.write_text

        home = str(Path.home())

        def _write_text(self, data="", *args, **kwargs):
            if str(self).endswith("project.md"):
                # A real OSError: str() repr-quotes the file name, which
                # doubles each backslash on Windows.
                raise OSError(28, "disk full", home + chr(92) + "x")
            return real_write_text(self, data, *args, **kwargs)

        with mock.patch.object(Path, "write_text", _write_text):
            text, suggestions, error = discover_mod.profile(
                repo, {"stack": []}, cfg, engine)
        self.assertTrue(
            error.startswith("profile: cannot write project.md"))
        # #154: the home folder is written as ~.
        self.assertIn("disk full: '~", error)
        self.assertNotIn(home, error)
        lines = (repo / ".radarhound" / "calls.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["pass"], "profile")
        self.assertEqual(record["review_id"], "init")
        self.assertEqual(record["rc"], 0)


class InitB9aTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_first_init_on_empty_repo_writes_default_toml(self):
        from radarhound.cli import main

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        text = (self.repo / ".radarhound" / "config.toml").read_text(
            encoding="utf-8")
        self.assertEqual(text, config_mod.DEFAULT_TOML)
        self.assertTrue((self.repo / ".radarhound" / "project.json").is_file())
        self.assertFalse((self.repo / ".radarhound" / "project.md").exists())
        self.assertIn("profile: skipped", out.getvalue())

    def test_profile_skipped_without_canary_entry(self):
        from radarhound.cli import main

        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        engines_mod.register("claude", engine)
        self.addCleanup(engines_mod.unregister, "claude")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertEqual(engine.calls, [])
        self.assertFalse((self.repo / ".radarhound" / "project.md").exists())
        self.assertIn("rh canary claude", out.getvalue())

    def test_profile_runs_with_passing_canary_entry(self):
        from radarhound.cli import main

        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        engines_mod.register("claude", engine)
        self.addCleanup(engines_mod.unregister, "claude")
        self.assertEqual(main(["init"]), 0)
        self.assertEqual(engine.calls, [])
        cfg = config_mod.default_config()
        entry = {"claude": {
            "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
            "find": True, "write_blocked": True, "shell_blocked": True}}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps(entry), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertTrue(engine.calls)
        body = (self.repo / ".radarhound" / "project.md").read_text(
            encoding="utf-8")
        self.assertTrue(body.startswith(
            "<!-- generated by rh init; edit freely -->\n"))
        self.assertNotIn("```", body)
        self.assertIn("profile: wrote", out.getvalue())

    def test_no_engine_makes_no_call(self):
        from radarhound.cli import main

        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        engines_mod.register("claude", engine)
        self.addCleanup(engines_mod.unregister, "claude")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--no-engine"])
        self.assertEqual(code, 0)
        self.assertEqual(engine.calls, [])
        self.assertIn("profile: skipped (--no-engine)", out.getvalue())
        self.assertFalse((self.repo / ".radarhound" / "project.md").exists())

    def test_failed_profile_keeps_exit_zero(self):
        from radarhound.cli import main

        engine = _RcEngine([("", 1)], name="claude")
        engines_mod.register("claude", engine)
        self.addCleanup(engines_mod.unregister, "claude")
        self.assertEqual(main(["init"]), 0)
        cfg = config_mod.default_config()
        entry = {"claude": {
            "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
            "find": True, "write_blocked": True, "shell_blocked": True}}
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps(entry), encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertFalse((self.repo / ".radarhound" / "project.md").exists())
        self.assertIn("profile:", err.getvalue())


class ConfigDiscoveryB9aTest(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def _first_init(self):
        from radarhound.cli import main

        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        engines_mod.register("claude", engine)
        self.addCleanup(engines_mod.unregister, "claude")
        _commit_scan_repo(self.repo, "git@gitlab.com:acme/shop-app.git")
        (self.repo / ".review-rules.yaml").write_text(
            "reviews: {}\n", encoding="utf-8")
        _git(self.repo, "add", ".review-rules.yaml")
        _git(self.repo, "commit", "-m", "rules yaml")
        cfg = config_mod.default_config()
        (self.repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"claude": {
                "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
                "find": True, "write_blocked": True,
                "shell_blocked": True}}),
            encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        return engine

    def test_first_init_writes_discovered_config(self):
        self._first_init()
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertIn("CLAUDE.md", data["rules_files"])
        self.assertIn(".cursor/rules/a.md", data["rules_files"])
        self.assertNotIn(".review-rules.yaml", data["rules_files"])
        self.assertIn("docs/**/*.md", data["docs_globs"])
        self.assertEqual(data["spec_globs"], ["docs/**/*.md"])
        self.assertEqual(data["high_risk"], ["**/sync/**"])
        self.assertEqual(data["gitlab_project"], "acme/shop-app")

    def test_second_init_keeps_hand_edits_and_suggests(self):
        from radarhound.cli import main

        self._first_init()
        path = self.repo / ".radarhound" / "config.toml"
        before = path.read_text(encoding="utf-8")
        edited = before.replace('target_branch = "main"',
                                'target_branch = "develop"')
        edited = "\n".join(
            line for line in edited.splitlines()
            if not line.startswith("rules_files"))
        path.write_text(edited, encoding="utf-8")
        snapshot = path.read_bytes()
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertEqual(path.read_bytes(), snapshot)
        self.assertIn("untouched", out.getvalue())
        self.assertIn("rh init: suggest rules_files =", out.getvalue())

    def test_refresh_rewrites_project_md(self):
        from radarhound.cli import main

        engine = self._first_init()
        md_path = self.repo / ".radarhound" / "project.md"
        md_path.write_text("hand edit\n", encoding="utf-8")
        calls_before = len(engine.calls)
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertGreater(len(engine.calls), calls_before)
        body = md_path.read_text(encoding="utf-8")
        self.assertIn("Shop app syncs carts", body)
        self.assertIn("rh init: suggestions", out.getvalue())


ASK_JSONL = "\n".join([
    json.dumps({"q": "retry re-sends a row", "file": "a.py", "line": 3,
                "risk": 5, "lens": "state", "look_at": []}),
    json.dumps({"done": True}),
])

PROBE_OK = "\n".join([
    json.dumps({"no_defect": True, "why": "guarded",
                "evidence": ["a.py:3"]}),
    json.dumps({"done": True, "files_read": 1}),
])


def _question_cfg(**overrides):
    cfg = config_mod.default_config()
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


class AskEngineB9aTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-q-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _run(self, ask_pair):
        from radarhound import budget as budget_mod
        from radarhound.passes import questions as questions_mod

        ask_engine = FakeEngine(responses={"*": ASK_JSONL})
        probe_engine = FakeEngine(responses={"*": PROBE_OK})
        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        cfg = _question_cfg()
        pair = None
        if ask_pair == "split":
            pair = ("ask", ask_engine)
        findings, records, questions, probe_chunks = (
            questions_mod.run_questions(
                chunks, {"a.py": "d"}, scope, probe_engine, "probe",
                cfg, self.tmp, budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None,
                ask_engine=pair))
        return ask_engine, probe_engine, findings, questions

    def test_ask_goes_to_ask_engine_probe_to_hunt(self):
        ask_engine, probe_engine, findings, questions = self._run("split")
        self.assertEqual(len(ask_engine.calls), 1)
        self.assertIn("checkable claim", ask_engine.calls[0]["task"])
        self.assertEqual(len(probe_engine.calls), 1)
        self.assertIn("The claim to check", probe_engine.calls[0]["task"])
        self.assertEqual(len(questions), 1)
        self.assertEqual(findings, [])

    def test_no_ask_pair_sends_both_to_hunt(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import questions as questions_mod

        def respond(task, workdir, tools, model, effort):
            if "The claim to check" in task:
                return PROBE_OK
            return ASK_JSONL

        engine = FakeEngine(responses=respond)
        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        findings, _records, questions, _probes = (
            questions_mod.run_questions(
                chunks, {"a.py": "d"}, scope, engine, "hunt",
                _question_cfg(), self.tmp, budget_mod.Budget(40, 30),
                self.tmp / "c.jsonl", "r1", root=None))
        self.assertEqual(len(engine.calls), 2)
        self.assertIn("checkable claim", engine.calls[0]["task"])
        self.assertIn("The claim to check", engine.calls[1]["task"])
        self.assertEqual(len(questions), 1)

    def test_empty_ask_engine_resolves_to_hunt(self):
        from radarhound import review as review_mod

        fake = FakeEngine(responses={"*": ""})
        cfg = _question_cfg(ask_engine="")
        name, engine = review_mod._resolve_ask_engine(
            cfg, {}, {"fake": fake}, "fake", fake)
        self.assertEqual(name, "fake")
        self.assertIs(engine, fake)

    def test_check_canary_still_exits_3_for_hunt(self):
        from radarhound import review as review_mod

        cfg = _question_cfg()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                review_mod._check_canary(cfg, {}, "fake", "hunt")
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("has no canary entry", err.getvalue())

    def test_review_falls_back_to_hunt_without_ask_canary(self):
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            if task.startswith("You are the first reader"):
                return ASK_JSONL
            return PROBE_OK

        fake = FakeEngine(responses=respond)
        engines_mod.register("fake", fake)
        self.addCleanup(engines_mod.unregister, "fake")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n',
            encoding="utf-8")
        (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake)}),
            encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=repo, engines={"fake": fake})
        self.assertIn("ask_engine 'claude-opus' not usable", err.getvalue())
        self.assertIn("asking on fake", err.getvalue())
        tasks = [call["task"] for call in fake.calls]
        self.assertTrue(any("checkable claim" in task for task in tasks))
        self.assertTrue(any("The claim to check" in task for task in tasks))
        self.assertIsNotNone(info)
        # The report, not only stderr, names the engine that really asked
        # and the step that makes the configured one usable.
        md = Path(info["md"]).read_text(encoding="utf-8")
        self.assertIn("Engines: hunt=fake verify=fake ask=fake ", md)
        note = [line for line in md.splitlines()
                if line.startswith("Engine note: ask_engine 'claude-opus'")]
        self.assertEqual(len(note), 1, md[:600])
        self.assertIn("rh canary claude-opus", note[0])
        self.assertIn("asking on fake", note[0])
        payload = json.loads(Path(info["json"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["engines"]["ask"], "fake")
        self.assertEqual(len(payload["engine_notes"]), 2, payload["engine_notes"])

    def test_sweep_mode_does_not_resolve_ask_engine(self):
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})
        fake = FakeEngine(responses={"*": json.dumps({"done": True})})
        engines_mod.register("fake", fake)
        self.addCleanup(engines_mod.unregister, "fake")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "sweep"\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake)}),
            encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=repo, engines={"fake": fake})
        self.assertNotIn("ask_engine", err.getvalue())
        self.assertIsNotNone(info)

    def test_unknown_ask_engine_falls_back_to_hunt(self):
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})

        def respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            if task.startswith("You are the first reader"):
                return ASK_JSONL
            return PROBE_OK

        fake = FakeEngine(responses=respond)
        engines_mod.register("fake", fake)
        self.addCleanup(engines_mod.unregister, "fake")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\nask_engine = "nope"\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake)}),
            encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=repo, engines={"fake": fake})
        self.assertIn("ask_engine 'nope' not usable", err.getvalue())
        tasks = [call["task"] for call in fake.calls]
        self.assertTrue(any("checkable claim" in task for task in tasks))
        self.assertTrue(any("The claim to check" in task for task in tasks))
        self.assertIsNotNone(info)


class RulesProfileB9aTest(unittest.TestCase):
    def _repo_with_profile(self, body):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        rh_dir = repo / ".radarhound"
        rh_dir.mkdir(parents=True, exist_ok=True)
        (rh_dir / "project.md").write_text(body, encoding="utf-8")
        return repo

    def test_rules_for_chunk_starts_with_profile(self):
        repo = self._repo_with_profile("Shop app.\n\nDetails.\n")
        cfg = config_mod.default_config()
        rules = rules_mod.load_rules(repo, cfg, root=repo)
        text = rules_mod.rules_for_chunk(rules, ["a.py"], 40000)
        self.assertTrue(text.startswith("## Project profile"))
        self.assertIn("Shop app.", text)

    def test_ask_task_holds_profile_without_rules(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import hunt as hunt_mod

        repo = self._repo_with_profile("Shop app profile.\n")
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-r-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        cfg = config_mod.default_config()
        setattr(cfg, "project_rules", False)
        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = FakeEngine(
            responses={"*": json.dumps({"done": True})})
        hunt_mod.run_hunt(chunks, {"a.py": "d"}, scope, engine, "fake",
                          cfg, tmp, budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=repo, stage="ask")
        task = engine.calls[0]["task"]
        self.assertIn("## Project profile", task)
        self.assertIn("Shop app profile.", task)
        self.assertNotIn("### Files matching", task)
        self.assertNotIn("## Project review rules", task)

    def test_project_profile_false_hides_profile(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import hunt as hunt_mod

        repo = self._repo_with_profile("Shop app profile.\n")
        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-r-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        cfg = config_mod.default_config()
        setattr(cfg, "project_profile", False)
        scope = _scope_for(["a.py"])
        chunks = [Chunk(files=["a.py"], diff_lines=5)]
        engine = FakeEngine(
            responses={"*": json.dumps({"done": True})})
        hunt_mod.run_hunt(chunks, {"a.py": "d"}, scope, engine, "fake",
                          cfg, tmp, budget_mod.Budget(40, 30),
                          tmp / "c.jsonl", "r1", root=repo, stage="ask")
        self.assertNotIn("## Project profile", engine.calls[0]["task"])

    def test_no_project_md_matches_empty_rules(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        loaded = rules_mod.load_rules(repo, cfg, root=repo)
        empty = rules_mod.Rules([], [], [])
        for stage_files in (["a.py"], ["docs/guide.md"]):
            self.assertEqual(
                rules_mod.rules_for_chunk(loaded, stage_files, 40000),
                rules_mod.rules_for_chunk(empty, stage_files, 40000))

    def test_ask_task_without_profile_matches_plain_repo(self):
        from radarhound import budget as budget_mod
        from radarhound.passes import hunt as hunt_mod

        def _ask_task(repo, cfg):
            tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-r-")).resolve()
            self.addCleanup(shutil.rmtree, str(tmp), True)
            scope = _scope_for(["a.py"])
            chunks = [Chunk(files=["a.py"], diff_lines=5)]
            engine = FakeEngine(
                responses={"*": json.dumps({"done": True})})
            hunt_mod.run_hunt(chunks, {"a.py": "d"}, scope, engine, "fake",
                              cfg, tmp, budget_mod.Budget(40, 30),
                              tmp / "c.jsonl", "r1", root=repo, stage="ask")
            return engine.calls[0]["task"]

        repo_plain = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo_plain), True)
        task_plain = _ask_task(repo_plain, config_mod.default_config())
        repo_profile = self._repo_with_profile("Shop app profile.\n")
        cfg_hidden = config_mod.default_config()
        setattr(cfg_hidden, "project_profile", False)
        task_hidden = _ask_task(repo_profile, cfg_hidden)
        self.assertEqual(task_plain, task_hidden)
        self.assertNotIn("## Project profile", task_plain)
        self.assertNotIn("## Project profile", task_hidden)


def _fix3_init_with_answer(repo, answer):
    from radarhound.cli import main

    engine = FakeEngine(responses={"*": answer})
    engines_mod.register("claude", engine)
    cfg = config_mod.default_config()
    (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"claude": {
            "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
            "find": True, "write_blocked": True,
            "shell_blocked": True}}),
        encoding="utf-8")
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["init"])
    return engine, code, out.getvalue()


class TomlSafetyFix3Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_backslash_and_quote_values_parse(self):
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["src\\sync/**", 'a"b/**'],
                        "spec_globs": []}),
            "```",
        ])
        _fix3_init_with_answer(self.repo, answer)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["high_risk"],
                         ["src\\sync/**", 'a"b/**'])

    def test_control_char_suggestion_dropped(self):
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["good/**", "bad\n/**"],
                        "spec_globs": []}),
            "```",
        ])
        _fix3_init_with_answer(self.repo, answer)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["high_risk"], ["good/**"])

    def test_render_toml_empty_equals_default(self):
        self.assertEqual(config_mod.render_toml({}),
                         config_mod.DEFAULT_TOML)

    def test_init_fallback_writes_default_on_parse_error(self):
        from radarhound import project as project_mod
        from radarhound.cli import main

        with mock.patch.object(project_mod, "render_toml",
                               return_value="x = [\n"):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["init"])
        self.assertEqual(code, 0)
        text = (self.repo / ".radarhound" / "config.toml").read_text(
            encoding="utf-8")
        self.assertEqual(text, config_mod.DEFAULT_TOML)
        self.assertIn("discovered config not written", out.getvalue())


class NonAsciiScanFix3Test(unittest.TestCase):
    def test_scan_finds_non_ascii_paths(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {
            "docs/é-spec.md": "# spec\n",
            ".cursor/rules/ü.md": "# rule\n",
        })
        result = discover_mod.scan(repo)
        self.assertEqual(result["docs_dirs"], ["docs"])
        self.assertIn("docs/é-spec.md", result["spec_files"])
        self.assertIn(".cursor/rules/ü.md", result["rules_sources"])


class AgentDocsFix3Test(unittest.TestCase):
    def test_agent_tool_path_docs_by_default(self):
        from radarhound import router as router_mod

        cfg = config_mod.default_config()
        self.assertTrue(router_mod.is_docs_file(
            ".claude/hooks/x.py", cfg))
        cfg2 = config_mod.default_config()
        cfg2.review_agent_docs = True
        self.assertFalse(router_mod.is_docs_file(
            ".claude/hooks/x.py", cfg2))


class BadConfigInitFix3Test(unittest.TestCase):
    def test_bad_config_keeps_file_and_exits_zero(self):
        from radarhound.cli import main

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        self.assertEqual(main(["init"]), 0)
        config_path = repo / ".radarhound" / "config.toml"
        config_path.write_text('router = "zzz"\n', encoding="utf-8")
        snapshot = config_path.read_bytes()
        gitignore = repo / ".gitignore"
        if gitignore.exists():
            gitignore.unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertEqual(config_path.read_bytes(), snapshot)
        body = gitignore.read_text(encoding="utf-8")
        self.assertIn(".radarhound/reviews/", body)


class RefreshStatusFix3Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_refresh_reports_refreshed_not_untouched(self):
        from radarhound.cli import main

        _fix3_init_with_answer(self.repo, PROFILE_ANSWER)
        md_path = self.repo / ".radarhound" / "project.md"
        md_path.write_text("hand edit\n", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertIn("refreshed", out.getvalue())
        self.assertNotIn("left untouched", out.getvalue())

    def test_corrupt_project_json_prints_unreadable(self):
        from radarhound.cli import main

        _fix3_init_with_answer(self.repo, PROFILE_ANSWER)
        (self.repo / ".radarhound" / "project.json").write_text(
            "not json", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertIn("project.json unreadable", out.getvalue())


class ProfileFenceFix3Test(unittest.TestCase):
    def test_bash_fence_kept_in_project_md(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["**/sync/**"],
                        "spec_globs": []}),
            "```",
            "",
            "```bash",
            "ls docs",
            "```",
        ])
        engine = FakeEngine(responses={"*": answer})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(suggestions, {"high_risk": ["**/sync/**"], "spec_globs": []})
        body = (repo / ".radarhound" / "project.md").read_text(
            encoding="utf-8")
        self.assertIn("```bash", body)
        self.assertIn("ls docs", body)

    def test_json_only_answer_reports_no_profile_text(self):
        from radarhound.cli import main

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        answer = "\n".join([
            "```json",
            json.dumps({"high_risk": ["**/sync/**"],
                        "spec_globs": []}),
            "```",
        ])
        engine = FakeEngine(responses={"*": answer})
        engines_mod.register("claude", engine)
        cfg = config_mod.default_config()
        (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"claude": {
                "cmd_hash": canary_mod.spec_cmd_hash(
                    cfg.engines["claude"]),
                "find": True, "write_blocked": True,
                "shell_blocked": True}}),
            encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertIn(
            "rh init: profile: engine answer had no profile text",
            out.getvalue())
        self.assertFalse(
            (repo / ".radarhound" / "project.md").exists())


class ProfileBackupFix3Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_refresh_backs_up_hand_edited_profile(self):
        from radarhound.cli import main

        _fix3_init_with_answer(self.repo, PROFILE_ANSWER)
        md_path = self.repo / ".radarhound" / "project.md"
        md_path.write_text("hand edited\n", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        bak = self.repo / ".radarhound" / "project.md.bak"
        self.assertEqual(bak.read_text(encoding="utf-8"), "hand edited\n")
        self.assertIn("previous profile saved", out.getvalue())

    def test_failed_engine_writes_no_backup(self):
        from radarhound.cli import main

        _fix3_init_with_answer(self.repo, PROFILE_ANSWER)
        md_path = self.repo / ".radarhound" / "project.md"
        before = md_path.read_bytes()
        engines_mod.unregister("claude")
        failing = _RcEngine([("", 1)], name="claude")
        engines_mod.register("claude", failing)
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertEqual(md_path.read_bytes(), before)
        self.assertFalse(
            (self.repo / ".radarhound" / "project.md.bak").exists())
        self.assertNotIn("previous profile saved", out.getvalue())


class RequirementsDocsFix3Test(unittest.TestCase):
    def test_requirements_txt_alone_is_not_docs_dir(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {"requirements/base.txt": "pin==1\n"})
        result = discover_mod.scan(repo)
        self.assertEqual(result["docs_dirs"], [])
        _commit(repo, {"requirements/overview.md": "# overview\n"})
        result = discover_mod.scan(repo)
        self.assertEqual(result["docs_dirs"], ["requirements"])


class LoadProfileTruncationFix3Test(unittest.TestCase):
    def test_load_profile_truncates_at_line_end(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        rh_dir = repo / ".radarhound"
        rh_dir.mkdir(parents=True, exist_ok=True)
        full = "".join("x" * 19 + "\n" for _ in range(10))
        (rh_dir / "project.md").write_text(full, encoding="utf-8")
        cfg = config_mod.default_config()
        cfg.profile_max_chars = 50
        result = rules_mod.load_profile(repo, cfg)
        self.assertLessEqual(len(result), 50)
        self.assertTrue(full.startswith(result))
        self.assertEqual(full[len(result)], "\n")


class DocsGlobsFix5Test(unittest.TestCase):
    def test_spec_dir_uses_md_globs_only(self):
        from radarhound.cli import main
        from radarhound import router as router_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _commit(repo, {"spec/README.md": "# spec\n",
                       "spec/a_spec.rb": "# rspec\n"})
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        data = tomllib.loads(
            (repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        docs = data["docs_globs"]
        self.assertNotIn("spec/**", docs)
        self.assertIn("spec/**/*.md", docs)
        self.assertIn("spec/**/*.rst", docs)
        self.assertIn("spec/**/*.adoc", docs)
        self.assertIn("spec/**/*.txt", docs)
        self.assertEqual([item for item in docs
                          if item.endswith("/**")], ["docs/**"])
        cfg = config_mod.load(repo)
        self.assertFalse(router_mod.is_docs_file("spec/a_spec.rb", cfg))
        self.assertTrue(router_mod.is_docs_file("spec/README.md", cfg))


class EvalProfileFix5Test(unittest.TestCase):
    def _repo_two_commits(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {"a.py": "x = 1\n"})
        base = _git(repo, "rev-parse", "HEAD").strip()
        _commit(repo, {"a.py": "x = 2\n"})
        head = _git(repo, "rev-parse", "HEAD").strip()
        rh_dir = repo / ".radarhound"
        rh_dir.mkdir(parents=True, exist_ok=True)
        (rh_dir / "project.md").write_text(
            "Shop profile.\n", encoding="utf-8")
        return repo, base, head

    def test_use_profile_controls_eval_hunt_task(self):
        from unittest import mock

        from radarhound import review as review_mod

        for use_profile, should_contain in ((False, False), (True, True)):
            repo, base, head = self._repo_two_commits()
            cfg = config_mod.default_config()
            cfg.hunt_engines = ["fake"]
            cfg.verify_engine = "fake"
            fake = FakeEngine(
                responses={"*": json.dumps({"done": True})})
            with mock.patch("radarhound.canary.read_canary",
                            return_value={}):
                with mock.patch("radarhound.canary.canary_passes",
                                return_value=True):
                    with mock.patch("radarhound.canary.require_engine",
                                    return_value=None):
                        review_mod.run_eval_review(
                            str(repo), base, head, cfg,
                            engines={"fake": fake}, memory_lessons=[],
                            review_id="eval-fix5", use_profile=use_profile)
            task = fake.calls[0]["task"]
            if should_contain:
                self.assertIn("## Project profile", task)
            else:
                self.assertNotIn("## Project profile", task)


class ProfileBackupTmpFix5Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_refresh_moves_tmp_to_bak_and_cleans_tmp(self):
        from radarhound.cli import main

        _fix3_init_with_answer(self.repo, PROFILE_ANSWER)
        md_path = self.repo / ".radarhound" / "project.md"
        md_path.write_text("hand edited\n", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        bak = self.repo / ".radarhound" / "project.md.bak"
        self.assertEqual(bak.read_text(encoding="utf-8"), "hand edited\n")
        self.assertFalse(
            (self.repo / ".radarhound" / "project.md.bak.tmp").exists())
        self.assertIn("previous profile saved", out.getvalue())

    def test_refresh_backup_failure_skips_engine(self):
        from radarhound.cli import main

        engine, code0, _out0 = _fix3_init_with_answer(
            self.repo, PROFILE_ANSWER)
        self.assertEqual(code0, 0)
        md_path = self.repo / ".radarhound" / "project.md"
        before = md_path.read_bytes()
        calls_before = len(engine.calls)
        real_write_bytes = Path.write_bytes

        def _bad_write_bytes(self, data=None, *args, **kwargs):
            if str(self).endswith(".bak.tmp"):
                raise OSError("disk full")
            return real_write_bytes(self, data, *args, **kwargs)

        with mock.patch.object(Path, "write_bytes", _bad_write_bytes):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["init", "--refresh"])
        self.assertEqual(code, 0)
        self.assertEqual(len(engine.calls), calls_before)
        self.assertEqual(md_path.read_bytes(), before)
        self.assertIn("cannot back up", out.getvalue())


class SurrogateGlobFix5Test(unittest.TestCase):
    def test_surrogate_high_risk_dropped(self):
        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": [chr(0xD800) + "/**", "ok/**"],
                        "spec_globs": []}),
            "```",
        ])
        _fix3_init_with_answer(repo, answer)
        data = tomllib.loads(
            (repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["high_risk"], ["ok/**"])


class AskEngineUsableFix5Test(unittest.TestCase):
    def test_usable_ask_engine_splits_ask_and_probe(self):
        from radarhound.cli import main
        from radarhound.review import run_review

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        old_cwd = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        _git(repo, "checkout", "-b", "feat")
        _commit(repo, {"a.py": "x = 1\ny = 2\nz = 3\n"})

        def _hunt_respond(task, workdir, tools, model, effort):
            if task.startswith("## Findings under review"):
                return ""
            return PROBE_OK

        fake_opus = FakeEngine(responses={"*": ASK_JSONL})
        fake_hunt = FakeEngine(responses=_hunt_respond)
        engines_mod.register("claude-opus", fake_opus)
        self.addCleanup(engines_mod.unregister, "claude-opus")
        engines_mod.register("fake", fake_hunt)
        self.addCleanup(engines_mod.unregister, "fake")
        self.assertEqual(main(["init"]), 0)
        (repo / ".radarhound" / "config.toml").write_text(
            'hunt_engines = ["fake"]\nverify_engine = "fake"\n'
            'hunt_mode = "questions"\n',
            encoding="utf-8")
        (repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"fake": _pass_entry("fake", fake_hunt),
                        "claude-opus": _pass_entry(
                            "claude-opus", fake_opus)}),
            encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            info = run_review(repo=repo, engines={"fake": fake_hunt,
                                                  "claude-opus": fake_opus})
        self.assertNotIn("ask_engine", err.getvalue())
        opus_tasks = [call["task"] for call in fake_opus.calls]
        hunt_tasks = [call["task"] for call in fake_hunt.calls]
        self.assertTrue(any(task.startswith("You are the first reader")
                            for task in opus_tasks))
        self.assertFalse(any("The claim to check" in task
                             for task in opus_tasks))
        self.assertTrue(any("The claim to check" in task
                            for task in hunt_tasks))
        self.assertFalse(any(task.startswith("You are the first reader")
                             for task in hunt_tasks))
        self.assertIsNotNone(info)


class ProfileSnapshotFix6Test(unittest.TestCase):
    def test_profile_reads_committed_tree_only(self):
        import os as _os

        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _commit(repo, {"a.py": "print(1)\n", ".gitignore": ".env\n"})
        (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (repo / "b.py").write_text("x = 1\n", encoding="utf-8")
        seen: dict = {}

        class _SnapStub:
            name = "fake"

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="profile.md"):
                seen["workdir"] = str(workdir)
                try:
                    seen["listing"] = sorted(_os.listdir(workdir))
                except Exception:
                    seen["listing"] = []
                return EngineResult(text=PROFILE_ANSWER, seconds=0.01,
                                    rc=0, stderr_tail="")

        cfg = config_mod.default_config()
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, _SnapStub())
        self.assertEqual(error, "")
        self.assertTrue(text)
        self.assertNotEqual(seen.get("workdir"), str(repo))
        self.assertIn("a.py", seen.get("listing", []))
        self.assertNotIn(".env", seen.get("listing", []))
        self.assertNotIn("b.py", seen.get("listing", []))
        self.assertFalse((repo / ".rh").exists())

    def test_profile_keeps_preexisting_profile_md_byte_identical(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        rh_dir = repo / ".rh"
        rh_dir.mkdir(parents=True, exist_ok=True)
        (rh_dir / "profile.md").write_bytes(b"mine\n")
        (rh_dir / "keep.txt").write_text("keep\n", encoding="utf-8")
        cfg = config_mod.default_config()
        engine = FakeEngine(responses={"*": PROFILE_ANSWER})
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "")
        self.assertEqual((rh_dir / "profile.md").read_bytes(), b"mine\n")
        self.assertEqual((rh_dir / "keep.txt").read_text(
            encoding="utf-8"), "keep\n")

    def test_profile_no_commit_skipped(self):
        from radarhound import discover as discover_mod

        repo = Path(tempfile.mkdtemp(prefix="rh-test-b9a-nocommit-")).resolve()
        self.addCleanup(shutil.rmtree, str(repo), True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "RH Test")
        _git(repo, "config", "user.email", "rh-test@example.com")

        class _NeverStub:
            name = "fake"
            called = False

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="profile.md"):
                self.called = True
                return EngineResult(text=PROFILE_ANSWER, seconds=0.01,
                                    rc=0, stderr_tail="")

        stub = _NeverStub()
        cfg = config_mod.default_config()
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, stub)
        self.assertEqual(text, "")
        self.assertEqual(suggestions, {})
        self.assertEqual(
            error, "profile: skipped (no commit yet; commit once, "
                   "then rh init --refresh)")
        self.assertFalse(stub.called)
        self.assertFalse(
            (repo / ".radarhound" / "calls.jsonl").exists())

    def test_profile_non_git_cannot_snapshot(self):
        from radarhound import discover as discover_mod

        tmp = Path(tempfile.mkdtemp(prefix="rh-test-b9a-nogit-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)

        class _NeverStub:
            name = "fake"
            called = False

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="profile.md"):
                self.called = True
                return EngineResult(text=PROFILE_ANSWER, seconds=0.01,
                                    rc=0, stderr_tail="")

        stub = _NeverStub()
        cfg = config_mod.default_config()
        text, suggestions, error = discover_mod.profile(
            tmp, {"stack": []}, cfg, stub)
        self.assertEqual(text, "")
        self.assertEqual(suggestions, {})
        self.assertTrue(
            error.startswith("profile: skipped (cannot snapshot:"))
        self.assertFalse(stub.called)

    def test_profile_snapshot_failure_masks_the_home_folder(self):
        # #154 review: both "cannot snapshot" branches mask the home folder.
        from radarhound import discover as discover_mod
        from radarhound import snapshot as snapshot_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        home = str(Path.home())
        failure = OSError(13, "Access is denied", home + chr(92) + "snap")
        cfg = config_mod.default_config()
        with mock.patch.object(snapshot_mod.Snapshot, "__enter__",
                               side_effect=failure):
            _text, _sugg, error = discover_mod.profile(
                repo, {"stack": []}, cfg, FakeEngine(
                    responses={"*": PROFILE_ANSWER}))
        self.assertTrue(
            error.startswith("profile: skipped (cannot snapshot:"), error)
        self.assertNotIn(home, error)
        self.assertIn("~", error)


def _fix6_answers():
    answer_a = "\n".join([
        "Alpha prose.",
        "",
        "```json",
        json.dumps({"high_risk": ["a/**"], "spec_globs": []}),
        "```",
    ])
    answer_b = "\n".join([
        "Beta prose.",
        "",
        "```json",
        json.dumps({"high_risk": ["b/**"], "spec_globs": []}),
        "```",
    ])
    answer_c = "\n".join([
        "Gamma prose.",
        "",
        "```json",
        json.dumps({"high_risk": ["c/**"], "spec_globs": []}),
        "```",
    ])
    return answer_a, answer_b, answer_c


def _fix6_init_with_sequence(repo, answers):
    from radarhound.cli import main

    state = {"n": 0}

    def respond(task, workdir, tools, model, effort):
        idx = min(state["n"], len(answers) - 1)
        state["n"] += 1
        return answers[idx]

    engine = FakeEngine(responses=respond)
    engines_mod.register("claude", engine)
    cfg = config_mod.default_config()
    (repo / ".radarhound").mkdir(parents=True, exist_ok=True)
    (repo / ".radarhound" / "canary.json").write_text(
        json.dumps({"claude": {
            "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
            "find": True, "write_blocked": True,
            "shell_blocked": True}}),
        encoding="utf-8")
    return engine, state


class ProfileDigestFix6Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def test_first_init_writes_matching_sha256(self):
        import hashlib as _hashlib

        from radarhound.cli import main

        answer_a, _b, _c = _fix6_answers()
        _fix6_init_with_sequence(self.repo, [answer_a])
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        self.assertEqual(code, 0)
        md_path = self.repo / ".radarhound" / "project.md"
        sha_path = self.repo / ".radarhound" / "project.md.sha256"
        self.assertTrue(md_path.is_file())
        self.assertTrue(sha_path.is_file())
        expected = _hashlib.sha256(
            md_path.read_bytes()).hexdigest()
        self.assertEqual(sha_path.read_text(encoding="utf-8").strip(),
                         expected)

    def test_refresh_twice_keeps_v1_in_bak(self):
        from radarhound.cli import main

        answer_a, answer_b, answer_c = _fix6_answers()
        _fix6_init_with_sequence(self.repo, [answer_a, answer_b, answer_c])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init"]), 0)
        md_path = self.repo / ".radarhound" / "project.md"
        body = md_path.read_text(encoding="utf-8")
        header, _, _rest = body.partition("\n")
        hand_v1 = header + "\nhand v1 body\n"
        md_path.write_text(hand_v1, encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init", "--refresh"]), 0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init", "--refresh"]), 0)
        bak = self.repo / ".radarhound" / "project.md.bak"
        self.assertEqual(bak.read_text(encoding="utf-8"), hand_v1)

    def test_generated_refresh_creates_no_bak(self):
        from radarhound.cli import main

        answer_a, answer_b, _c = _fix6_answers()
        _fix6_init_with_sequence(self.repo, [answer_a, answer_b])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init"]), 0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init", "--refresh"]), 0)
        self.assertFalse(
            (self.repo / ".radarhound" / "project.md.bak").exists())

    def test_missing_sha_counts_as_hand_edited(self):
        from radarhound.cli import main

        answer_a, answer_b, _c = _fix6_answers()
        _fix6_init_with_sequence(self.repo, [answer_a, answer_b])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init"]), 0)
        md_path = self.repo / ".radarhound" / "project.md"
        before = md_path.read_bytes()
        (self.repo / ".radarhound" / "project.md.sha256").unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["init", "--refresh"]), 0)
        bak = self.repo / ".radarhound" / "project.md.bak"
        self.assertEqual(bak.read_bytes(), before)


class CatchallGlobFix6Test(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.addCleanup(engines_mod.unregister, "claude")
        self.old_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.old_cwd)

    def _init_with_answer(self, answer):
        from radarhound.cli import main

        engine = FakeEngine(responses={"*": answer})
        engines_mod.register("claude", engine)
        cfg = config_mod.default_config()
        (self.repo / ".radarhound").mkdir(parents=True, exist_ok=True)
        (self.repo / ".radarhound" / "canary.json").write_text(
            json.dumps({"claude": {
                "cmd_hash": canary_mod.spec_cmd_hash(cfg.engines["claude"]),
                "find": True, "write_blocked": True,
                "shell_blocked": True}}),
            encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["init"])
        return code, out.getvalue()

    def test_catchall_high_risk_filtered_and_printed(self):
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["**", "*", "", "**/*",
                                       "src/sync/**"],
                        "spec_globs": []}),
            "```",
        ])
        code, output = self._init_with_answer(answer)
        self.assertEqual(code, 0)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["high_risk"], ["src/sync/**"])
        self.assertIn(
            'rh init: high_risk (from profile) = ["src/sync/**"]', output)

    def test_spec_globs_filtered_and_printed(self):
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["src/sync/**"],
                        "spec_globs": ["**", "docs/**/*.md"]}),
            "```",
        ])
        code, output = self._init_with_answer(answer)
        self.assertEqual(code, 0)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["spec_globs"], ["docs/**/*.md"])
        self.assertIn("rh init: spec_globs (from profile) =", output)

    def test_all_catchall_high_risk_writes_nothing(self):
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["**", "*", "**/*"],
                        "spec_globs": []}),
            "```",
        ])
        code, output = self._init_with_answer(answer)
        self.assertEqual(code, 0)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertEqual(data["high_risk"], [])
        self.assertNotIn("high_risk (from profile)", output)

    def test_spec_globs_from_scan_prints_no_from_profile(self):
        _commit(self.repo, {"docs/adr/0001-db.md": "# db\n"})
        answer = "\n".join([
            "Shop app syncs carts.",
            "",
            "```json",
            json.dumps({"high_risk": ["src/sync/**"]}),
            "```",
        ])
        code, output = self._init_with_answer(answer)
        self.assertEqual(code, 0)
        data = tomllib.loads(
            (self.repo / ".radarhound" / "config.toml").read_text(
                encoding="utf-8"))
        self.assertIn("spec_globs", data)
        self.assertNotIn("spec_globs (from profile)", output)


class ProfileErrorTailFix6Test(unittest.TestCase):
    def test_engine_failed_masks_secrets(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        long_secret = "A" * 25
        tail = "auth failed token=abc123 %s" % long_secret

        class _FailStub:
            name = "fake"

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="profile.md"):
                return EngineResult(text="", seconds=0.01, rc=1,
                                    stderr_tail=tail)

        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, _FailStub())
        self.assertEqual(text, "")
        self.assertIn("(exit 1: auth failed token=*** ***)", error)
        self.assertNotIn("abc123", error)

    def test_engine_failed_appends_last_line(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()

        class _FailStub:
            name = "fake"

            def run(self, task, workdir, tools, model=None, effort=None,
                    task_name="profile.md"):
                return EngineResult(text="", seconds=0.01, rc=1,
                                    stderr_tail="x\nnot logged in\n")

        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, _FailStub())
        self.assertEqual(text, "")
        self.assertEqual(error, "profile: engine failed (exit 1: not logged "
                                "in); run rh canary fake, then rh init "
                                "--refresh")

    def test_engine_failed_empty_tail_keeps_text(self):
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        cfg = config_mod.default_config()
        engine = _RcEngine([("", 1)], name="claude")
        text, suggestions, error = discover_mod.profile(
            repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "profile: engine failed (exit 1); run rh "
                                "canary claude, then rh init --refresh")

    def test_home_folder_is_masked_in_any_spelling(self):
        # #146: an error that names the engine binary under the home
        # folder showed the full path.
        from pathlib import Path as _P
        from radarhound import discover as discover_mod

        home = str(_P.home())
        for spelled in (home, home.replace("\\", "/"),
                        home.replace("\\", "\\\\"), home.upper()):
            text = discover_mod._mask_profile_tail_line(
                "cannot run %s/bin/tool x" % spelled)
            self.assertNotIn(spelled, text)
            self.assertIn("~", text)

    def test_a_sibling_folder_is_not_masked(self):
        # #152 review: home C:\Users\me turned C:\Users\meg\x into ~g\x.
        from pathlib import Path as _P
        from radarhound import engines as engines_mod

        back = chr(92)
        home = back.join(["C:", "Users", "me"])
        with mock.patch.object(_P, "home", return_value=_P(home)):
            self.assertEqual(engines_mod.mask_home(home + back + "x"),
                             "~" + back + "x")
            sibling = back.join(["C:", "Users", "meg", "x"])
            self.assertEqual(engines_mod.mask_home(sibling), sibling)
            doubled = (back * 2).join(["C:", "Users", "me", "x"])
            self.assertEqual(engines_mod.mask_home(doubled), "~" + back * 2 + "x")
            # The shared scrub for engine failures masks it too.
            self.assertNotIn("Users", engines_mod._scrub(doubled))

    def test_a_long_source_path_is_not_taken_for_a_secret(self):
        # #453: "at ***.kt:13" named no file.
        from radarhound import engines as engines_mod

        for path in (
                "app/src/main/java/com/example/thing/OrderRepositoryImpl.kt:13",
                "radarhound/resources/probe_group_prefix.md",
                "web/components/orders/OrderHistoryTablePaginated.test.tsx"):
            self.assertEqual(engines_mod._scrub("at " + path), "at " + path)
        # Another user's home folder in such a path is still shortened.
        self.assertEqual(
            engines_mod._scrub(
                "at /home/someone/projects/service/app/handlers.py"),
            "at ~/projects/service/app/handlers.py")

    def test_a_long_file_name_with_a_digit_is_masked(self):
        from radarhound import engines as engines_mod

        token = "abCdEf12GhIjKl34MnOpQr56StUvWx78YzAb90cd"
        for text, want in (
                ("%s.json" % token, "***.json"),
                ("%s.tunnel.sh:443" % token, "***.tunnel.sh:443"),
                ("lib/%s.py" % token, "lib/***.py"),
                # From 32 characters on, for a file as for a folder.
                ("lib/a1%s.py" % ("b" * 29), "lib/a1%s.py" % ("b" * 29)),
                ("lib/a1%s.py" % ("b" * 30), "lib/***.py"),
                ("%s/x.py" % ("a" * 31), "%s/x.py" % ("a" * 31)),
                ("%s/x.py" % ("a" * 32), "***/x.py")):
            self.assertEqual(engines_mod._scrub("read " + text),
                             "read " + want)

    def test_a_home_folder_with_a_space_is_shortened(self):
        from radarhound import engines as engines_mod

        rest = "/projects/customer-portal/src/main/handlers/orders/x.py"
        self.assertEqual(
            engines_mod._scrub("at C:/Users/Jane Doe" + rest), "at ~" + rest)
        back = rest.replace("/", chr(92))
        self.assertEqual(
            engines_mod._scrub("at C:" + chr(92) + "Users" + chr(92)
                               + "Jane Doe" + back), "at ~" + back)
        # The words after a home folder are not taken for its name.
        self.assertEqual(
            engines_mod._scrub("/home/jane: cannot open src/a.py"),
            "~: cannot open src/a.py")
        self.assertEqual(
            engines_mod._scrub("/home/jane and see src/a.py"),
            "~ and see src/a.py")

    def test_a_route_file_with_a_plus_is_named(self):
        from radarhound import engines as engines_mod

        for name in ("+page", "+layout", "+server", "+error"):
            path = "at src/routes/orders/history/details/%s.ts:12" % name
            self.assertEqual(engines_mod._scrub(path), path)

    def test_a_slashed_secret_before_an_extension_is_masked(self):
        from radarhound import engines as engines_mod

        for secret, ext in (
                ("AbCdEf12GhIjKl34MnOp/QrStUvWx56YzAb78Cd", ".json"),
                ("wKtrmQZnpBRVD/J4XCVBN/hTqWsdLMNOPQRSTUV", ".txt"),
                ("abCdEf12/GhIjKl34/MnOpQr56/StUvWx78/YzAb90cd", ".py")):
            self.assertEqual(engines_mod._scrub("wrote " + secret + ext),
                             "wrote ***" + ext)
        # A path stays: its words are long, or it has no digit or no capital.
        for path in (
                "app/src/main/java/com/example/v2/OrderRepositoryImpl.kt",
                "app/src/main/java/io/acme/ui/db/os/UserDaoImpl.kt",
                "src/db/v2/io/s3/os/v1/ui/x9/go/ab/cd/ef.py"):
            self.assertEqual(engines_mod._scrub("at " + path), "at " + path)

    def test_more_kinds_of_source_file_are_named(self):
        from radarhound import engines as engines_mod

        for ext in ("cc", "cjs", "dart", "hpp", "lua", "mjs", "scala",
                    "svelte", "vue"):
            path = "at src/routes/orders/history/details/+page.%s:12" % ext
            self.assertEqual(engines_mod._scrub(path), path)

    def test_a_long_secret_is_still_masked(self):
        from radarhound import engines as engines_mod

        secret = "abCdEf12/GhIjKl34/MnOpQr56/StUvWx78/YzAb90cd"
        for text, want in (
                (secret, "***"),
                (secret + ". Retry", "***. Retry"),
                (secret + ".py-old", "***.py-old"),
                (secret + ".example.com", "***.example.com"),
                (secret + "+x.py", "***.py"),
                (secret + "=.py", "***.py")):
            self.assertEqual(engines_mod._scrub("refused " + text),
                             "refused " + want)

    def test_a_secret_beside_a_file_name_is_still_masked(self):
        from radarhound import engines as engines_mod

        token = "abCdEf12GhIjKl34MnOpQr56StUvWx78YzAb90cd"
        for text, want in (
                ("api/%s/config.json" % token, "api/***/config.json"),
                ("%s/%s/a/config.json" % (token, token),
                 "***/***/a/config.json"),
                ("https://host/api/v1/keys/of/the/service/config.json",
                 "https://***.json"),
                ("https://host/%s.json" % token, "https://***.json"),
                ("%s.ts.net" % token, "***.ts.net"),
                ("%s.sh.example.com" % token, "***.sh.example.com")):
            self.assertEqual(engines_mod._scrub("GET " + text),
                             "GET " + want)

    def test_a_source_path_that_ends_a_sentence_stays(self):
        from radarhound import engines as engines_mod

        for text in (
                "see app/src/main/java/com/example/OrderRepository.kt.",
                "no route at https://host, "
                "see app/src/main/java/com/example/OrderRepository.kt",
                "app/src/main/java/com/example/OrderRepository.test.ts)",
                "app/AbstractOrderRepositoryFactoryImplementation.kt"):
            self.assertEqual(engines_mod._scrub(text), text)

    def test_timeout_raise_and_call_log_error(self):
        # #138: "timed out" and "could not run", like the review calls,
        # and the reason lands in calls.jsonl.
        from radarhound import discover as discover_mod

        repo = _make_repo()
        self.addCleanup(shutil.rmtree, str(repo), True)
        (repo / ".radarhound").mkdir(exist_ok=True)
        cfg = config_mod.default_config()
        engine = _RcEngine([("", 124)])
        _t, _s, error = discover_mod.profile(repo, {"stack": []}, cfg, engine)
        self.assertEqual(error, "profile: engine failed (timed out); run rh "
                                "canary fake, then rh init --refresh")

        class _Raise:
            name = "fake"

            def run(self, *a, **k):
                raise OSError("no such engine binary\nsecond line")

        _t, _s, error = discover_mod.profile(repo, {"stack": []}, cfg,
                                             _Raise())
        self.assertIn("(could not run: no such engine binary)", error)
        self.assertNotIn("second line", error)
        rows = [json.loads(line) for line in
                (repo / ".radarhound" / "calls.jsonl").read_text(
                    encoding="utf-8").splitlines()]
        errors = [r.get("error") for r in rows if r.get("pass") == "profile"
                  or r.get("pass_name") == "profile"]
        self.assertEqual(errors, ["timed out",
                                  "could not run: no such engine binary"])


if __name__ == "__main__":
    unittest.main()
