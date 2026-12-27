"""Template engines: argv, pairs, cwd, inline, ANSI, errors, timeout."""

import fnmatch
import shutil
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

import radarhound
from radarhound.engines import buried_error, failure_reason
from radarhound.engines.template import (
    EngineError,
    SHIPPED_ENGINES,
    TemplateEngine,
    shipped_default,
    strip_ansi,
)


def _workdir(prefix):
    path = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    return path


class TemplateArgvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-template-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_muse_tools_argv(self):
        engine = TemplateEngine("muse", shipped_default("muse"))
        argv, stdin_text, env = engine.build_command(
            "do the thing", self.tmp, "readonly", model="m1", effort="high",
            task_name="task.md")
        self.assertEqual(argv, [
            "opencode", "run", "--agent", "rhread", "--model", "m1",
            "--variant", "high", "--dir", str(self.tmp), "--",
            "Read the file .rh/task.md in this directory and follow it "
            "exactly. Answer only in the format it asks for.",
        ])
        self.assertIsNone(stdin_text)
        self.assertIn("OPENCODE_CONFIG", env)
        self.assertTrue(
            str(env["OPENCODE_CONFIG"]).endswith(
                "opencode-readonly.json"))
        self.assertTrue(Path(env["XDG_CONFIG_HOME"]).is_dir())
        self.assertEqual(env["OPENCODE_DISABLE_CLAUDE_CODE"], "1")

    def test_muse_notools_uses_task_file(self):
        engine = TemplateEngine("muse", shipped_default("muse"))
        argv, stdin_text, _env = engine.build_command(
            "full task text", self.tmp, "none")
        self.assertIn("-f", argv)
        task_file = Path(argv[argv.index("-f") + 1])
        self.assertTrue(task_file.is_file())
        self.assertEqual(
            task_file.read_text(encoding="utf-8"), "full task text")
        self.assertNotIn("full task text", argv)

    def test_muse_both_forms_readonly_shape(self):
        tools = TemplateEngine("muse", shipped_default("muse"))
        argv_tools, _s, env_tools = tools.build_command(
            "t", self.tmp, "readonly")
        self.assertIn("--agent", argv_tools)
        self.assertEqual(
            argv_tools[argv_tools.index("--agent") + 1], "rhread")
        self.assertIn("OPENCODE_CONFIG", env_tools)
        self.assertTrue(
            str(env_tools["OPENCODE_CONFIG"]).endswith(
                "opencode-readonly.json"))
        argv_no, _s2, env_no = tools.build_command(
            "t", self.tmp, "none")
        self.assertIn("--agent", argv_no)
        self.assertEqual(
            argv_no[argv_no.index("--agent") + 1], "rhread")
        self.assertIn("OPENCODE_CONFIG", env_no)
        self.assertTrue(
            str(env_no["OPENCODE_CONFIG"]).endswith(
                "opencode-readonly.json"))

    def test_opencode_notools_uses_file_form(self):
        engine = TemplateEngine("opencode", shipped_default("opencode"))
        long_task = "x" * 50000
        argv, _stdin, _env = engine.build_command(
            long_task, self.tmp, "none")
        self.assertIn("-f", argv)
        task_file = Path(argv[argv.index("-f") + 1])
        self.assertTrue(task_file.is_file())
        self.assertEqual(
            task_file.read_text(encoding="utf-8"), long_task)

    def test_opencode_both_forms_use_rhread_agent(self):
        engine = TemplateEngine("opencode", shipped_default("opencode"))
        argv_tools, _s, _e = engine.build_command(
            "t", self.tmp, "readonly")
        self.assertIn("--agent", argv_tools)
        self.assertEqual(
            argv_tools[argv_tools.index("--agent") + 1], "rhread")
        argv_no, _s2, _e2 = engine.build_command(
            "t", self.tmp, "none")
        self.assertIn("--agent", argv_no)
        self.assertEqual(argv_no[argv_no.index("--agent") + 1], "rhread")
        self.assertIn("-f", argv_no)

    def test_empty_model_drops_flag_pair(self):
        engine = TemplateEngine("codex", shipped_default("codex"))
        argv, _stdin, _env = engine.build_command(
            "some task", self.tmp, "none", model="", effort="")
        self.assertNotIn("-m", argv)
        self.assertEqual(argv[-1], "some task")
        self.assertEqual(argv[:5], [
            "codex", "exec", "-s", "read-only", "--skip-git-repo-check"])

    def test_empty_effort_drops_flag_pair(self):
        engine = TemplateEngine("agy", shipped_default("agy"))
        argv, _stdin, _env = engine.build_command(
            "some task", self.tmp, "none", model="mm", effort="")
        self.assertNotIn("--effort", argv)
        self.assertEqual(argv[:3], ["agy", "--model", "mm"])

    def test_task_name_used_for_rel_and_file(self):
        engine = TemplateEngine("muse", shipped_default("muse"))
        argv, _stdin, _env = engine.build_command(
            "t", self.tmp, "readonly", task_name="task-3.md")
        self.assertIn(".rh/task-3.md", argv[-1])
        self.assertTrue((self.tmp / ".rh" / "task-3.md").is_file())

    def test_opencode_env_placeholders(self):
        engine = TemplateEngine("opencode", shipped_default("opencode"))
        _argv, _stdin, env = engine.build_command(
            "t", self.tmp, "readonly")
        self.assertIn("OPENCODE_CONFIG", env)
        self.assertTrue(
            Path(env["OPENCODE_CONFIG"]).is_file(),
            env["OPENCODE_CONFIG"],
        )
        self.assertTrue(Path(env["XDG_CONFIG_HOME"]).is_dir())
        self.assertEqual(env["OPENCODE_DISABLE_CLAUDE_CODE"], "1")

    def test_claude_prompt_goes_on_stdin(self):
        # Claude's shipped spec is tools "readonly": a readonly call takes
        # the tools-on form (argv holds Read,Grep,Glob; stdin carries the
        # short task-file prompt naming .rh/, not the task text).
        engine = TemplateEngine("claude", shipped_default("claude"))
        argv, stdin_text, _env = engine.build_command(
            "short task", self.tmp, "readonly")
        self.assertIn("Read,Grep,Glob", argv)
        self.assertNotIn("short task", argv)
        self.assertNotIn("short task", stdin_text)
        self.assertIn(".rh/", stdin_text)
        argv_none, stdin_none, _env = engine.build_command(
            "full task body", self.tmp, "none")
        self.assertIn("--tools", argv_none)
        self.assertEqual(stdin_none, "full task body")

    def test_long_inline_without_file_form_fails(self):
        spec = {
            "cmd_tools": ["qwen", "{prompt}"],
            "cmd_notools": ["qwen", "{prompt}"],
            "tools": "none",
        }
        engine = TemplateEngine(
            "qwen", spec, timeout_s=60, inline_max_chars=10)
        with self.assertRaises(EngineError) as raised:
            engine.build_command("x" * 11, self.tmp, "none")
        self.assertIn("task too long for qwen inline", str(raised.exception))

    def test_long_inline_with_stdin_ok_goes_on_stdin(self):
        spec = {
            "cmd_tools": ["qwen", "{prompt}"],
            "cmd_notools": ["qwen", "{prompt}"],
            "tools": "none",
            "stdin_ok": True,
        }
        engine = TemplateEngine(
            "qwen", spec, timeout_s=60, inline_max_chars=10)
        argv, stdin_text, _env = engine.build_command("x" * 11, self.tmp, "none")
        self.assertEqual(stdin_text, "x" * 11)

    def test_strip_ansi(self):
        self.assertEqual(strip_ansi("\x1b[31mhi\x1b[0m"), "hi")


class TemplateRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = _workdir("rh-test-templaterun-")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _engine(self, code, **kwargs):
        spec = {
            "cmd_tools": [sys.executable, "-c", code],
            "cmd_notools": [sys.executable, "-c", code],
            "tools": "readonly",
        }
        params = {"timeout_s": 60, "inline_max_chars": 30000}
        params.update(kwargs)
        return TemplateEngine("t", spec, **params)

    def _reason(self, *lines):
        code = "import sys\n" + "".join(
            "print(%r, file=sys.stderr)\n" % line for line in lines
        ) + "sys.exit(1)"
        result = self._engine(code).run("task", self.tmp, "readonly")
        return failure_reason(result)

    def test_a_named_error_beats_an_object_printed_last(self):
        frames = ["    at frame%d (gemini.js:1)" % i for i in range(200)]
        reason = self._reason(
            "TerminalQuotaError: daily quota used up", *frames,
            "An unexpected critical error occurred:[object Object]")
        self.assertEqual(
            reason, "exit 1: TerminalQuotaError: daily quota used up")

    def test_the_object_line_and_color_codes_name_nothing(self):
        reason = self._reason(
            "\x1b[31mError [ERR_QUOTA]: daily quota used up\x1b[0m",
            *["    at frame%d (gemini.js:1)" % i for i in range(200)],
            "Error: [object Object]\x1b[0m")
        self.assertEqual(
            reason, "exit 1: Error (ERR_QUOTA): daily quota used up")

    def test_an_object_with_no_named_error_keeps_its_line(self):
        self.assertEqual(
            self._reason("retrying", "failed: [object Object]"),
            "exit 1: failed: (object Object)")

    def test_a_last_line_that_says_something_stays(self):
        self.assertEqual(
            self._reason("ValueError: tried again", "fatal: no model"),
            "exit 1: fatal: no model")

    def test_every_form_of_a_named_error_is_found(self):
        for line in ("ValueException: broke", "Error: broke",
                     "Exception: broke"):
            with self.subTest(line=line):
                self.assertEqual(
                    buried_error("  %s  \r\n\r\n[object Object]\r\n" % line),
                    line)

    def test_long_blank_runs_are_read_once(self):
        cause = "Error: a" + " " * 60000 + "b"
        stderr = cause + "\n" * 40000 + "[object Object]"
        started = time.monotonic()
        self.assertEqual(buried_error(stderr), cause)
        self.assertLess(time.monotonic() - started, 3)

    def test_cwd_is_workdir(self):
        engine = self._engine("import os; print(os.getcwd())")
        result = engine.run("task", self.tmp, "readonly")
        self.assertEqual(result.text, str(self.tmp))
        self.assertEqual(result.rc, 0)

    def test_tools_none_gets_full_task_inline(self):
        code = "import sys; print(sys.argv[1])"
        spec = {
            "cmd_tools": [sys.executable, "-c", code, "{prompt}"],
            "cmd_notools": [sys.executable, "-c", code, "{prompt}"],
            "tools": "readonly",
        }
        engine = TemplateEngine(
            "t", spec, timeout_s=60, inline_max_chars=30000)
        result = engine.run("hello inline", self.tmp, "none")
        self.assertEqual(result.text, "hello inline")

    def test_ansi_stripped_and_trimmed(self):
        engine = self._engine("print('\\x1b[1m hi \\x1b[0m')")
        result = engine.run("task", self.tmp, "readonly")
        self.assertEqual(result.text, "hi")

    def test_missing_exe_raises_engine_error(self):
        spec = {
            "cmd_tools": ["definitely-missing-rh-exe-xyz", "{prompt}"],
            "cmd_notools": ["definitely-missing-rh-exe-xyz", "{prompt}"],
            "tools": "readonly",
        }
        engine = TemplateEngine("broken", spec)
        with self.assertRaises(EngineError) as raised:
            engine.run("task", self.tmp, "readonly")
        self.assertIn("broken", str(raised.exception))

    def test_timeout_returns_rc_124(self):
        engine = self._engine("import time; time.sleep(5)", timeout_s=1)
        result = engine.run("task", self.tmp, "readonly")
        self.assertEqual(result.rc, 124)

    def test_env_reaches_subprocess_both_forms(self):
        import os
        code = "import os; print(os.environ.get('RH_PROBE',''))"
        argv = [sys.executable, "-c", code, "{prompt}"]
        spec = {
            "cmd_tools": list(argv),
            "cmd_notools": list(argv),
            "tools": "readonly",
            "env": {"RH_PROBE": "seen"},
        }
        engine = TemplateEngine(
            "t", spec, timeout_s=60, inline_max_chars=30000)
        old = os.environ.pop("RH_PROBE", None)
        try:
            result_tools = engine.run("t", self.tmp, "readonly")
            self.assertEqual(result_tools.text, "seen")
            result_none = engine.run("t", self.tmp, "none")
            self.assertEqual(result_none.text, "seen")
        finally:
            if old is not None:
                os.environ["RH_PROBE"] = old

    def test_shipped_table_has_expected_models(self):
        self.assertEqual(
            SHIPPED_ENGINES["muse"]["model"],
            "opencode-go/muse-spark-1.3-contributor",
        )
        self.assertEqual(SHIPPED_ENGINES["muse"]["effort"], "")
        self.assertEqual(
            SHIPPED_ENGINES["opencode"]["model"],
            "anthropic/claude-sonnet-5-5",
        )
        self.assertEqual(SHIPPED_ENGINES["claude"]["tools"], "readonly")
        self.assertTrue(SHIPPED_ENGINES["gemini"]["experimental"])
        self.assertFalse(SHIPPED_ENGINES["gemini"]["untested"])
        self.assertTrue(SHIPPED_ENGINES["qwen"]["untested"])


class GeminiPolicyTest(unittest.TestCase):
    """Gemini CLI gets a policy that denies every tool but reading (#16)."""

    READERS = {"read_file", "read_many_files", "grep_search", "glob",
               "list_directory"}

    def _policy(self, name):
        resources = Path(radarhound.__file__).parent / "resources"
        with open(resources / name, "rb") as handle:
            return tomllib.load(handle)["rule"]

    def test_each_form_gets_its_policy_and_the_task_on_stdin(self):
        engine = TemplateEngine("gemini", shipped_default("gemini"))
        for tools, policy in (("readonly", "gemini-readonly.toml"),
                              ("none", "gemini-notools.toml")):
            with self.subTest(tools=tools), \
                    tempfile.TemporaryDirectory() as folder:
                argv, stdin_text, _env = engine.build_command(
                    "the task", Path(folder), tools)
                path = Path(argv[argv.index("--policy") + 1])
                self.assertEqual(path.name, policy)
                self.assertTrue(path.is_file())
                self.assertIn("--skip-trust", argv)
                self.assertEqual(argv[argv.index("--extensions") + 1], "none")
                self.assertNotIn("--model", argv)
                self.assertNotIn("-p", argv)
                if tools == "none":
                    self.assertEqual(stdin_text, "the task")
                else:
                    self.assertIn("Read the file .rh/", stdin_text)

    def test_the_policies_allow_reading_at_most(self):
        for name, allowed in (("gemini-readonly.toml", self.READERS),
                              ("gemini-notools.toml", set())):
            with self.subTest(policy=name):
                rules = self._policy(name)
                denied = [rule for rule in rules if rule["decision"] == "deny"]
                self.assertEqual(
                    sorted((rule["toolName"], rule.get("mcpName", ""))
                           for rule in denied),
                    [("*", ""), ("*", "*")])
                granted = set()
                for rule in rules:
                    if rule["decision"] == "deny":
                        continue
                    self.assertEqual(rule["decision"], "allow")
                    self.assertGreater(
                        rule["priority"],
                        max(other["priority"] for other in denied))
                    granted.update(rule["toolName"])
                self.assertEqual(granted, allowed)

    def test_a_missing_policy_file_stops_the_call(self):
        spec = shipped_default("gemini")
        spec["cmd_tools"] = ["gemini", "--policy", "{resource:no-such.toml}"]
        engine = TemplateEngine("gemini", spec)
        with tempfile.TemporaryDirectory() as folder, \
                self.assertRaisesRegex(EngineError, "no-such.toml"):
            engine.build_command("the task", Path(folder), "readonly")

    def test_every_resource_is_packaged(self):
        root = Path(radarhound.__file__).parent
        with open(root.parent / "pyproject.toml", "rb") as handle:
            globs = tomllib.load(handle)["tool"]["setuptools"][
                "package-data"]["radarhound.resources"]
        missing = [path.name for path in (root / "resources").iterdir()
                   if path.is_file() and path.suffix != ".py"
                   and not any(fnmatch.fnmatch(path.name, glob)
                               for glob in globs)]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
