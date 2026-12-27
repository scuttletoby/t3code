#!/usr/bin/env node
// Fork: writes which contracts a web build was built from, next to its page. A running server serves a
// newer release's web files only when both stamps are equal (apps/server/src/fork/liveWeb.ts). One hash of the whole
// folder, on purpose: a change that could have been harmless waits for the next server restart, it is not judged here.
// Usage: node .github/scripts/fork-contracts-stamp.cjs <web build folder>
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const STAMP_FILE = "contracts.sha256";
const CONTRACTS = path.resolve(__dirname, "../../packages/contracts/src");

function contractsStamp(directory = CONTRACTS) {
  const files = fs
    .readdirSync(directory, { recursive: true, encoding: "utf8" })
    .map((file) => file.replaceAll("\\", "/"))
    .filter((file) => /\.(ts|json)$/.test(file) && !/\.test\.ts$/.test(file))
    .sort();
  if (files.length === 0) throw new Error(`no contracts in ${directory}`);
  const hash = crypto.createHash("sha256");
  for (const file of files) {
    const text = fs.readFileSync(path.join(directory, file), "utf8").replaceAll("\r\n", "\n");
    hash.update(`${file}\0${text}\0`);
  }
  return hash.digest("hex");
}

function writeStamp(webDir, directory = CONTRACTS) {
  if (!fs.existsSync(path.join(webDir, "index.html"))) throw new Error(`no web build in ${webDir}`);
  const stamp = contractsStamp(directory);
  fs.writeFileSync(path.join(webDir, STAMP_FILE), `${stamp}\n`);
  return stamp;
}

module.exports = { STAMP_FILE, contractsStamp, writeStamp };

if (require.main === module) {
  if (process.argv.length !== 3) {
    console.error("usage: fork-contracts-stamp.cjs <web build folder>");
    process.exit(2);
  }
  console.log(`${STAMP_FILE}: ${writeStamp(process.argv[2])}`);
}
