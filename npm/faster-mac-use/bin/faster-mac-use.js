#!/usr/bin/env node
// SPDX-License-Identifier: MIT
// Thin npx launcher for Faster Mac Use (https://github.com/lifan-builds/faster-mac-use)
"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const SELF_REAL = fs.realpathSync(__filename);

function findExecutable(name, skipSelf) {
  const dirs = (process.env.PATH || "").split(path.delimiter).filter(Boolean);
  for (const dir of dirs) {
    const candidate = path.join(dir, name);
    try {
      fs.accessSync(candidate, fs.constants.X_OK);
      if (skipSelf && fs.realpathSync(candidate) === SELF_REAL) continue;
      return candidate;
    } catch {
      // Keep scanning PATH
    }
  }
  return null;
}

function run(cmd, args) {
  const res = spawnSync(cmd, args, { stdio: "inherit" });
  if (res.error) {
    process.stderr.write(`faster-mac-use launcher error: ${res.error.message}\n`);
    process.exit(1);
  }
  if (res.signal) {
    process.kill(process.pid, res.signal);
  }
  process.exit(res.status ?? 0);
}

const args = process.argv.slice(2);

const fmuBin = findExecutable("fmu", true);
if (fmuBin) {
  run(fmuBin, args);
}

const uvxBin = findExecutable("uvx", false);
if (uvxBin) {
  run(uvxBin, ["faster-mac-use", ...args]);
}

const pythonBin = findExecutable("python3", false);
if (pythonBin) {
  const probe = spawnSync(pythonBin, ["-c", "import fmu"], { stdio: "ignore" });
  if (probe.status === 0) {
    run(pythonBin, ["-m", "fmu.cli", ...args]);
  }
}

process.stderr.write(
  [
    "faster-mac-use requires `fmu` or `uv` (uvx) on macOS.",
    "Install uv:   curl -LsSf https://astral.sh/uv/install.sh | sh",
    "Or Homebrew:  brew install lifan-builds/tap/fmu",
    "Docs & demo:  https://clifan.com/faster-mac-use/",
  ].join("\n") + "\n"
);
process.exit(1);
