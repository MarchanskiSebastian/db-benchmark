#!/usr/bin/env node
// Creates .venv, copies .env.example to .env and installs requirements.
const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");

const root = path.join(__dirname, "..");
const py = (...args) =>
  spawnSync(process.execPath, [path.join(__dirname, "py.js"), ...args], { stdio: "inherit", cwd: root }).status;

const envFile = path.join(root, ".env");
if (!fs.existsSync(envFile)) {
  fs.copyFileSync(path.join(root, ".env.example"), envFile);
  console.log("Created .env");
}
if (!fs.existsSync(path.join(root, ".venv")) && py("-m", "venv", ".venv") !== 0) process.exit(1);
if (py("-m", "pip", "install", "-r", "requirements.txt") !== 0) process.exit(1);
console.log("\nDone. Next: yarn docker:dev, yarn generate, yarn load, yarn bench");
