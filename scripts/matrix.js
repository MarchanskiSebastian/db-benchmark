#!/usr/bin/env node
// Runs scripts/run_matrix.sh with the project Python (needs bash; on Windows use Git Bash).
const { spawnSync } = require("child_process");
const path = require("path");

const root = path.join(__dirname, "..");
const py = spawnSync(process.execPath, [path.join(__dirname, "py.js"), "--path"], { encoding: "utf8" });
if (py.status !== 0) process.exit(py.status || 1);
const r = spawnSync("bash", [path.join("scripts", "run_matrix.sh"), ...process.argv.slice(2)], {
  stdio: "inherit",
  cwd: root,
  env: { ...process.env, PYTHON: py.stdout.trim() },
});
process.exit(r.status === null ? 1 : r.status);
