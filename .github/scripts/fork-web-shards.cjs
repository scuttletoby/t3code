// Fork only: Test Web's files for one shard of a split run (a release run, .github/fork-test-timings.md), cut by
// measured seconds the way fork-server-shards.cjs cuts Test Server's: longest first onto the lightest shard.
// Usage: --shard i/n (the shard's files, one absolute path a line), --plan n, --refresh --logs <dir> [--out <file>].
const fs = require("node:fs");
const path = require("node:path");
const url = require("node:url");

const { split, median } = require("./fork-server-shards.cjs");

const root = path.resolve(__dirname, "../..");
const WEB = "apps/web";
const TABLE = ".github/fork-web-test-seconds.json";
// A file's own cost besides its tests (start, import, transform, setup): vitest's Duration line of release runs
// 49112798067 and 50388319906 gives tests 22% of about 2200 summed seconds over 658 files, so about 2.6 s each.
const PER_FILE = 2.6;
// A file the table lacks (a new test, or no usable table) costs the table's median, else this.
const UNRECORDED = 1;

// The table's files ({ "src/x.test.ts": seconds }, keyed relative to apps/web), or {} when it is not usable.
function readTable(text) {
  try {
    const table = JSON.parse(text);
    if (table?.unit !== "seconds" || !table.files || typeof table.files !== "object") return {};
    const files = Object.entries(table.files).filter(
      ([, seconds]) => typeof seconds === "number" && Number.isFinite(seconds) && seconds >= 0,
    );
    return Object.fromEntries(files);
  } catch {
    return {};
  }
}

// vitest runs every file a filter matches, and a filter matches more than its own file when that file's path is
// part of another's (src/a.test.ts of src/a.test.tsx). So files whose paths hold one another (case aside) are one
// unit and go to the same shard: no file runs twice and none is lost.
function units(files) {
  const lower = files.map((file) => file.toLowerCase());
  const parent = files.map((_, i) => i);
  const find = (i) => (parent[i] === i ? i : (parent[i] = find(parent[i])));
  for (let i = 0; i < files.length; i++)
    for (let j = 0; j < files.length; j++)
      if (i !== j && lower[j].includes(lower[i])) parent[find(j)] = find(i);
  const groups = new Map();
  files.forEach((file, i) => {
    const key = find(i);
    groups.set(key, [...(groups.get(key) ?? []), file]);
  });
  return [...groups.values()].map((group) => group.toSorted());
}

// The shards' files: `files` relative to apps/web, weighed by the table (its median for a file it lacks).
function plan(files, tableText, count) {
  const table = readTable(tableText);
  const known = Object.values(table);
  const fallback = known.length ? median(known) : UNRECORDED;
  const groups = units([...new Set(files)].toSorted());
  const seconds = {};
  const members = {};
  for (const group of groups) {
    members[group[0]] = group;
    seconds[group[0]] = group.reduce((sum, file) => sum + (table[file] ?? fallback) + PER_FILE, 0);
  }
  return split(seconds, count).map((shard) => ({
    seconds: shard.seconds,
    files: shard.files.flatMap((key) => members[key]),
  }));
}

// Refresh: vitest prints ` ✓  <project>  <file> (N tests) <t>ms` for each file it finished (the project label
// only with several projects); <t> is the file's test time.
const STAMP = /^\d{4}-\d\d-\d\dT[\d:.]+Z ?/;
const FILE_LINE =
  /^ [✓✔↓×✗]\s+(?:.*?\s)?(\S+\.(?:test|spec)\.[cm]?[jt]sx?) \(.*\)\s+([\d.]+)(ms|s)\s*$/u;
const stripColour = (text) => text.replace(/\x1b\[[0-9;]*m/g, "");

function parseLog(text) {
  const seconds = {};
  for (const raw of stripColour(text).split("\n")) {
    const match = FILE_LINE.exec(raw.replace(STAMP, "").replace(/\r$/, ""));
    if (match) seconds[match[1]] = Number(match[2]) / (match[3] === "ms" ? 1000 : 1);
  }
  return seconds;
}

// One table from the logs of <dir> (<runId>-<jobId>.log): each file's median over the runs, 0.01 s.
function tableFromLogs(dir) {
  const times = {};
  const runs = new Set();
  for (const name of fs.readdirSync(dir).toSorted()) {
    const run = name.match(/^(\d+)-\d+\.log$/)?.[1];
    if (!run) continue;
    runs.add(run);
    for (const [file, value] of Object.entries(
      parseLog(fs.readFileSync(path.join(dir, name), "utf8")),
    ))
      (times[file] ??= []).push(value);
  }
  const files = {};
  for (const file of Object.keys(times).toSorted())
    files[file] = Math.round(median(times[file]) * 100) / 100;
  return { unit: "seconds", runs: [...runs].toSorted(), files };
}

async function discover() {
  const lib = url.pathToFileURL(path.join(root, "scripts/lib/sharded-tests.ts")).href;
  const { shardedTestFiles } = await import(lib);
  const files = await shardedTestFiles(path.join(root, WEB), "1/1");
  return files.map((file) => path.relative(path.join(root, WEB), file).replaceAll("\\", "/"));
}

const readOptional = (file) => {
  try {
    return fs.readFileSync(path.join(root, file), "utf8");
  } catch {
    return undefined;
  }
};

async function main(argv) {
  const arg = (name) => {
    const at = argv.indexOf(name);
    return at === -1 ? undefined : argv[at + 1];
  };
  if (argv.includes("--refresh")) {
    if (!arg("--logs")) throw new Error("--refresh needs --logs <dir> of saved Test Web logs");
    const table = tableFromLogs(arg("--logs"));
    if (Object.keys(table.files).length === 0) throw new Error("no file times in the logs");
    const out = path.resolve(root, arg("--out") ?? TABLE);
    fs.writeFileSync(out, `${JSON.stringify(table, null, 2)}\n`);
    console.log(`${path.relative(root, out)}: ${Object.keys(table.files).length} files`);
    return;
  }
  const match = /^(\d+)\/(\d+)$/.exec(arg("--shard") ?? `1/${arg("--plan") ?? ""}`);
  const index = Number(match?.[1]);
  const count = Number(match?.[2]);
  if (!match || index < 1 || index > count)
    throw new Error("usage: --shard i/n | --plan n | --refresh");
  const tableText = readOptional(TABLE);
  if (!Object.keys(readTable(tableText)).length)
    console.error(
      `::warning::fork-web-shards: ${TABLE} is missing or unusable; every file counts the same`,
    );
  const shards = plan(await discover(), tableText, count);
  if (arg("--plan")) {
    shards.forEach((shard, i) =>
      console.log(
        `Test Web ${i + 1}: ${shard.files.length} files, ~${Math.round(shard.seconds)} s`,
      ),
    );
    return;
  }
  const mine = shards[index - 1].files;
  // An empty list would make vitest run every file.
  if (mine.length === 0) throw new Error(`shard ${index}/${count} has no test files`);
  for (const file of mine) console.log(path.join(root, WEB, file));
}

if (require.main === module)
  main(process.argv.slice(2)).catch((error) => {
    console.error(`fork-web-shards: ${error.message}`);
    process.exit(1);
  });

module.exports = { readTable, units, plan, parseLog, tableFromLogs, PER_FILE, TABLE };
