#!/usr/bin/env node
"use strict";

// Thin launcher: Radarhound is a Python package. This runs the matching
// release through uv, pipx, or a copy already installed for Python.

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const version = require("../package.json").version;
const spec = process.env.RADARHOUND_SPEC || `radarhound==${version}`;
const args = process.argv.slice(2);

function missing(result) {
  return Boolean(result.error && result.error.code === "ENOENT");
}

function finish(result) {
  if (result.error) {
    console.error(`radarhound: could not start: ${result.error.message}`);
    process.exit(1);
  }
  process.exit(result.status === null ? 1 : result.status);
}

// On Windows, Node looks for a program in the current folder before PATH, and
// that folder can be the checkout under review: look on PATH only.
function find(command) {
  if (process.platform !== "win32") return command;
  const here = path.resolve(".").toLowerCase();
  for (const entry of (process.env.PATH || "").split(path.delimiter)) {
    const folder = entry.replace(/"/g, "");
    if (!path.isAbsolute(folder)) continue;
    if (path.resolve(folder).toLowerCase() === here) continue;
    for (const extension of [".exe", ".com"]) {
      const file = path.join(folder, command + extension);
      if (fs.existsSync(file)) return file;
    }
  }
  return null;
}

function start(command, commandArgs, stdio) {
  const file = find(command);
  if (!file) return { error: { code: "ENOENT" } };
  return spawnSync(file, commandArgs, { stdio });
}

function run(command, commandArgs) {
    return start(command, commandArgs, "inherit");
}

function installedFor(python) {
  // -P keeps the current folder off the module path: a "radarhound" folder of
  // the checkout must not be imported.
  const probe = start(python, ["-P", "-c", "import radarhound"], "ignore");
  return !probe.error && probe.status === 0;
}

let result = run("uvx", ["--from", spec, "rh", ...args]);
if (!missing(result)) finish(result);

result = run("pipx", ["run", "--spec", spec, "rh", ...args]);
if (!missing(result)) finish(result);

for (const python of ["python3", "python"]) {
  if (installedFor(python)) {
    finish(run(python, ["-P", "-m", "radarhound.cli", ...args]));
  }
}

console.error(
  [
    "radarhound: no way to run the Python package was found.",
    "Install uv (https://docs.astral.sh/uv/), then run this command again.",
    "uv downloads the right Python by itself.",
  ].join("\n")
);
process.exit(1);
