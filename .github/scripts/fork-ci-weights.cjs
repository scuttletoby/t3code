// Fork only: writes the fork tests' weights from saved test records (docs/fork/ci-tests/README.md, "Refresh the weights").
// Usage: fork-ci-weights.cjs --records <folder of downloaded fork-test-records-* artifacts>. It never calls gh.
// Each job's times are divided by the job's own speed, worked out from the same records: against the old weights, an
// error all of them share would pass as a slow runner and stay.
const fs = require("node:fs");
const path = require("node:path");

const { entryFile, readEntries, SERIAL } = require("./fork-ci-tests.cjs");

const ROOT = path.resolve(__dirname, "../..");
// Fewer jobs than this say too little about what is usual: nothing is written.
const MIN_JOBS = 20;
// A test measured less often keeps what it has (a new one: no weight, so it counts 10 s and starts first).
const MIN_TIMES = 3;
// A shorter test says little about its runner's speed.
const SPEED_SECONDS = 5;
const ROUNDS = 6;

const median = (values) => {
  const sorted = values.toSorted((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};

/** { jobs: [Map(test -> seconds)] of each part, own: Map(test -> [seconds]), bad: [file] } of every record in `dir`. */
function readTimes(dir) {
  const out = { jobs: [], own: new Map(), bad: [] };
  for (const name of fs.readdirSync(dir, { recursive: true }).toSorted()) {
    if (!name.endsWith(".json")) continue;
    let body;
    try {
      body = JSON.parse(fs.readFileSync(path.join(dir, name), "utf8"));
    } catch {
      body = null;
    }
    if (body?.v !== 1 || !Array.isArray(body.results)) {
      out.bad.push(name);
      continue;
    }
    // A failed or stopped test's time says nothing about its usual one.
    const good = body.results.filter(
      (r) => r?.status === 0 && typeof r.test === "string" && Number(r.seconds) >= 0,
    );
    if (body.call?.parts) out.jobs.push(new Map(good.map((r) => [r.test, Number(r.seconds)])));
    else if (good.length && good.length === body.results.length) {
      const seconds = good.reduce((sum, r) => sum + Number(r.seconds), 0);
      out.own.set(good[0].test, [...(out.own.get(good[0].test) ?? []), seconds]);
    }
  }
  return out;
}

/** Map(test -> its seconds on a usual runner) of the tests measured at least MIN_TIMES times. */
function usualSeconds(jobs) {
  let speeds = jobs.map(() => 1);
  let usual = new Map();
  for (let round = 0; round <= ROUNDS; round += 1) {
    const times = new Map();
    jobs.forEach((job, i) => {
      if (speeds[i] === null) return;
      for (const [test, seconds] of job)
        times.set(test, [...(times.get(test) ?? []), seconds / speeds[i]]);
    });
    usual = new Map([...times].map(([test, values]) => [test, median(values)]));
    if (round === ROUNDS)
      return new Map([...usual].filter(([t]) => times.get(t).length >= MIN_TIMES));
    speeds = jobs.map((job) => {
      const ratios = [...job]
        .filter(([test]) => usual.get(test) >= SPEED_SECONDS)
        .map(([test, seconds]) => seconds / usual.get(test));
      return ratios.length >= 3 ? median(ratios) : null;
    });
    const known = speeds.filter((speed) => speed !== null);
    if (known.length === 0) return new Map();
    const middle = median(known);
    speeds = speeds.map((speed) => (speed === null ? null : speed / middle));
  }
  return usual;
}

/** [{ file, from, to }]: the weights to write. One within 3 s or a tenth of the measured time stays. */
function changes(entries, usual) {
  return entries
    .filter((entry) => !entry.runBy && usual.has(entry.file))
    .map((entry) => ({
      file: entry.file,
      from: entry.weight,
      to: Math.max(1, Math.round(usual.get(entry.file))),
    }))
    .filter(({ from, to }) => Math.abs(to - (from ?? 10)) > Math.max(3, to / 10));
}

function main(args = process.argv.slice(2), root = ROOT) {
  if (args.length !== 2 || args[0] !== "--records" || !fs.existsSync(args[1]))
    throw new Error(
      "usage: fork-ci-weights.cjs --records <folder of fork-test-records-* artifacts>",
    );
  const { jobs, own, bad } = readTimes(args[1]);
  for (const name of bad) console.log(`not a readable record, left out: ${name}`);
  const usual = usualSeconds(jobs);
  if (jobs.length < MIN_JOBS || usual.size === 0)
    throw new Error(
      `${jobs.length} jobs' records: at least ${MIN_JOBS} are needed; nothing written`,
    );
  const entries = readEntries(root);
  const list = changes(entries, usual);
  for (const { file, from, to } of list) {
    const at = path.join(root, entryFile(file));
    const text = fs.readFileSync(at, "utf8");
    const comments = text.split("\n").filter((line) => line.trim().startsWith("#"));
    const format = entries.find((entry) => entry.file === file).format;
    fs.writeFileSync(
      at,
      [...comments, [`~${to}s`, format].filter(Boolean).join(" "), ""].join("\n"),
    );
    console.log(`${file}: ${from === null ? "none" : `~${from}s`} -> ~${to}s`);
  }
  for (const [test, seconds] of Object.values(SERIAL).flatMap(Object.entries))
    console.log(
      `${test}, a step of its own: SERIAL in fork-ci-tests.cjs says ${seconds} s, measured ` +
        (own.has(test) ? `${Math.round(median(own.get(test)))} s` : "never"),
    );
  const kept = entries.filter((entry) => !entry.runBy && !usual.has(entry.file));
  console.log(
    `${jobs.length} jobs: ${list.length} weights written, ${kept.length} tests measured fewer than ${MIN_TIMES} times ` +
      `keep theirs${kept.length ? ` (${kept.map((entry) => entry.file).join(", ")})` : ""}`,
  );
}

module.exports = { changes, main, readTimes, usualSeconds };

if (require.main === module) {
  try {
    main();
  } catch (error) {
    console.error(`::error::${error.message}`);
    process.exitCode = 1;
  }
}
