#!/usr/bin/env node
// Fork: writes three stamps next to the web page of a build, each one hash of source files: equal means the same.
// Usage: node .github/scripts/fork-contracts-stamp.cjs <web build folder>
const { execFileSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

// Which contracts the web build has. A running server serves a newer release's web files only when both stamps are equal
// (apps/server/src/fork/liveWeb.ts). One hash of the whole folder, on purpose: a harmless change waits for a restart.
const STAMP_FILE = "contracts.sha256";
// What the server and its web files run: `t3-golive follow` skips a release whose stamp the running build carries too.
// Every committed file counts, a new folder too, but for NOT_RUN and TEST_CODE. "none: <why>" matches nothing.
const RUNTIME_FILE = "runtime.sha256";
// The same without what only the web app runs: `t3-golive` puts a release live without a restart when the running build
// carries this stamp too. A file of the web app's folders that the server bundle takes in after all counts.
const SERVER_FILE = "server.sha256";
const WEB = /^(apps\/web|packages\/client-runtime)\//;
const ROOT = path.resolve(__dirname, "../..");
const CONTRACTS = path.join(ROOT, "packages/contracts/src");
// Kits, docs, CI, tools and the other apps. The two workflows and the actions that build the release do count.
const NOT_RUN =
  /^(\.(?!github\/workflows\/(fork-release|release-desktop)\.yml$|github\/actions\/|npmrc$|pnpmfile\.cjs$)|(docs|evals|fork-ci|fork-kit|infra|oxlint-plugin-t3code)\/|apps\/(desktop|docs|marketing|mobile|mobile-nitro)\/|[^/]+\.md$)/;
const TEST_CODE = /\.(test|spec)\.[cm]?[jt]sx?$/;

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

const counts = (file) => !NOT_RUN.test(file) && !TEST_CODE.test(file);

/** "<mode> blob <hash>\t<path>" of every file of the commit: not the checkout, where a release rewrites versions. */
function committed(root) {
  const args = ["-C", root, "ls-tree", "-r", "-z", "--full-tree", "HEAD"];
  const listed = execFileSync("git", args, { encoding: "utf8", maxBuffer: 1 << 28 });
  return listed.split("\0").filter(Boolean);
}

function runtimeStamp(root = ROOT, counted = counts) {
  const lines = committed(root).filter((line) => counted(line.slice(line.indexOf("\t") + 1)));
  if (lines.length === 0) throw new Error(`no files in ${root}`);
  return crypto.createHash("sha256").update(lines.sort().join("\0")).digest("hex");
}

/**
 * The files of this repository a bundle took in, as the bundler's source maps list them.
 * `builtIn`: where the maps' relative paths start.
 */
function takenIn(mapDir, builtIn, files) {
  const taken = new Set();
  for (const file of fs.readdirSync(mapDir, { recursive: true, encoding: "utf8" })) {
    const name = file.replaceAll("\\", "/");
    if (!name.endsWith(".map") || (builtIn === "apps/server/dist" && name.startsWith("client/")))
      continue;
    const map = JSON.parse(fs.readFileSync(path.join(mapDir, file), "utf8"));
    for (const source of map.sources ?? []) {
      if (!source || source.includes("node_modules/")) continue;
      const from = [builtIn, path.posix.dirname(name), map.sourceRoot ?? "", source.split("?")[0]];
      const at = path.posix.join(...from);
      if (files.has(at)) taken.add(at);
    }
  }
  return taken;
}

/** Why a stamp cannot be trusted for the build that took these files in, or undefined. */
function doubt(taken, builtIn) {
  if (taken.size === 0) return `no source map of ${builtIn} names a file of this repository`;
  const missed = [...taken].find((file) => !counts(file));
  return missed && `${missed} is in the build, but not in the stamp`;
}

function writeRuntimeStamps(webDir, root = ROOT) {
  const files = new Set(committed(root).map((line) => line.slice(line.indexOf("\t") + 1)));
  const server = takenIn(path.dirname(path.resolve(webDir)), "apps/server/dist", files);
  // The web app is built in its own folder and copied, its maps unchanged, into the server's.
  const web = takenIn(webDir, "apps/web/dist", files);
  const write = (name, why, counted) => {
    const stamp = why === undefined ? runtimeStamp(root, counted) : `none: ${why}`;
    fs.writeFileSync(path.join(webDir, name), `${stamp}\n`);
    return stamp;
  };
  const serverDoubt = doubt(server, "apps/server/dist");
  return {
    [RUNTIME_FILE]: write(RUNTIME_FILE, serverDoubt ?? doubt(web, "apps/web/dist"), counts),
    [SERVER_FILE]: write(
      SERVER_FILE,
      serverDoubt,
      (file) => counts(file) && (!WEB.test(file) || server.has(file)),
    ),
  };
}

module.exports = {
  RUNTIME_FILE,
  SERVER_FILE,
  STAMP_FILE,
  contractsStamp,
  runtimeStamp,
  writeRuntimeStamps,
  writeStamp,
};

if (require.main === module) {
  if (process.argv.length !== 3) {
    console.error("usage: fork-contracts-stamp.cjs <web build folder>");
    process.exit(2);
  }
  console.log(`${STAMP_FILE}: ${writeStamp(process.argv[2])}`);
  for (const [name, stamp] of Object.entries(writeRuntimeStamps(process.argv[2])))
    console.log(`${stamp.startsWith("none") ? "::warning::" : ""}${name}: ${stamp}`);
}
