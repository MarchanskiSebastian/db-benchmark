#!/usr/bin/env node
// Runs Python from the project venv, else the first interpreter found (python3, python, py).
const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const root = path.join(__dirname, "..");
const venvPython = [".venv/Scripts/python.exe", ".venv/bin/python"]
  .map((p) => path.join(root, p))
  .find((p) => fs.existsSync(p));

function works(cmd) {
  const r = spawnSync(cmd, ["--version"], { encoding: "utf8" });
  return !r.error && r.status === 0 && /Python 3/.test(r.stdout + r.stderr);
}

const python = venvPython || ["python3", "python", "py"].find(works);
if (!python) {
  console.error("Python 3 not found. Install it from python.org (tick 'Add to PATH') and retry.");
  process.exit(1);
}
if (process.argv[2] === "--path") {
  console.log(python);
  process.exit(0);
}
const r = spawnSync(python, process.argv.slice(2), { stdio: "inherit", cwd: root });
process.exit(r.status === null ? 1 : r.status);
