// Fork only: keeps the shard timing tables current (.github/fork-test-timings.md). A split release run's Timings job
// refreshes each table from this run's logs (the table's own script, --refresh) and merges it into the table the
// run's shards used:
//   node fork-test-timings.cjs <used.json> <fresh.json> <out.json> [--under <dir>]
// --under: the folder the table's keys are relative to (apps/server for Test Server's).
const childProcess = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "../..");
// The runs a table names: its newest few.
const KEEP_RUNS = 5;

const usable = (table) =>
  table && typeof table === "object" && table.files && typeof table.files === "object";
const round = (value) => Math.round(value * 100) / 100;

// A file this run measured: the mean of its old and new time (one slow run moves it half way). A file it did not
// (a cached file, or one whose line the parser skipped): its old time. A file git no longer has: dropped. Every
// other field (the unit, the comment, Test's fitted model) stays the used table's.
function merge(used, fresh, tracked) {
  if (!usable(fresh)) throw new Error("the fresh table has no files");
  const old = usable(used) ? used : { unit: "seconds", runs: [], files: {} };
  const files = {};
  for (const file of [
    ...new Set([...Object.keys(old.files), ...Object.keys(fresh.files)]),
  ].toSorted()) {
    if (!tracked(file)) continue;
    const before = old.files[file];
    const now = fresh.files[file];
    const valid = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
    if (valid(now)) files[file] = valid(before) ? round((before + now) / 2) : now;
    else if (valid(before)) files[file] = before;
  }
  const runs = [...new Set([...(old.runs ?? []), ...(fresh.runs ?? [])].map(String))].slice(
    -KEEP_RUNS,
  );
  return { ...old, unit: "seconds", runs, files };
}

function main(argv) {
  const under = argv.includes("--under") ? argv[argv.indexOf("--under") + 1] : "";
  const [usedFile, freshFile, outFile] = argv.filter(
    (word, i) => word !== "--under" && argv[i - 1] !== "--under",
  );
  if (!outFile) throw new Error("usage: <used.json> <fresh.json> <out.json> [--under <dir>]");
  let used;
  try {
    used = JSON.parse(fs.readFileSync(usedFile, "utf8"));
  } catch {
    used = undefined;
  }
  const fresh = JSON.parse(fs.readFileSync(freshFile, "utf8"));
  const listed = new Set(
    childProcess
      .execFileSync("git", ["ls-files", "-z"], { cwd: root, encoding: "utf8", maxBuffer: 1 << 26 })
      .split("\0"),
  );
  const table = merge(used, fresh, (file) => listed.has(under ? `${under}/${file}` : file));
  fs.writeFileSync(outFile, `${JSON.stringify(table, null, 2)}\n`);
  console.log(
    `${outFile}: ${Object.keys(table.files).length} files (${Object.keys(fresh.files).length} measured now)`,
  );
}

module.exports = { merge, KEEP_RUNS };

if (require.main === module) main(process.argv.slice(2));
