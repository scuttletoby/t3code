// Fork only: runs one leg of fork-windows-tests.yml to its end and lists the test files that failed, in the log and the
// job summary (`vp run` stops at the first package that fails). `node <this> "<leg>" [--list]`: "fork 1/3" is a third of
// the fork's own test files, which must pass; "packages" every package but apps/server and apps/web; "web 1/2" and
// "server 1/8" a vitest shard of that package. --list only prints the vp commands.
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { readWorkspace } = require("./ci-changes.cjs");
const { CONFIG, forkFileTest } = require("./fork-seam-check.cjs");

const root = path.resolve(__dirname, "../..");
const OWN_LEG = { web: "apps/web", server: "apps/server" };

// The fork's own vitest files, as git lists them.
function forkTestFiles() {
  const isOwn = forkFileTest(
    JSON.parse(fs.readFileSync(path.join(root, CONFIG), "utf8")).forkFiles,
  );
  return execFileSync("git", ["ls-files", "*.test.ts", "*.test.tsx"], {
    cwd: root,
    encoding: "utf8",
    maxBuffer: 1 << 26,
  })
    .split("\n")
    .filter((file) => file !== "" && !file.startsWith(".repos/") && isOwn(file));
}

// A package's test script as arguments for vp, which the workspace's scripts all start with.
function testArgs(dir) {
  const { scripts } = JSON.parse(fs.readFileSync(path.join(root, dir, "package.json"), "utf8"));
  const [command, ...args] = scripts.test.split(" ");
  if (command !== "vp" || args[0] !== "test")
    throw new Error(`${dir}: its test script is not \`vp test ...\`: ${scripts.test}`);
  return args;
}

// The vp runs of a leg, as [folder, arguments].
function runsOf(leg) {
  if (leg === "packages")
    return readWorkspace()
      .filter(({ dir, hasTest }) => hasTest && !Object.values(OWN_LEG).includes(dir))
      .map(({ dir }) => [dir, testArgs(dir)]);
  const [, kind, index, count] = leg.match(/^(fork|web|server) ([1-9]\d*)\/([1-9]\d*)$/) ?? [];
  if (!kind || Number(index) > Number(count)) throw new Error(`no such leg: ${leg}`);
  if (kind !== "fork")
    return [[OWN_LEG[kind], [...testArgs(OWN_LEG[kind]), `--shard=${index}/${count}`]]];
  const files = forkTestFiles().filter((_, i) => i % count === index - 1);
  if (files.length === 0) throw new Error("no test files of the fork's own found");
  return [[".", ["test", "run", ...files]]];
}

// The files that failed in vitest's JSON report, as [file, failed tests]: 0 when the file itself did not load.
function failedFiles(report) {
  return report.testResults
    .filter(({ status }) => status === "failed")
    .map(({ name, assertionResults }) => [
      path.relative(root, name).replaceAll("\\", "/"),
      assertionResults.filter((test) => test.status === "failed").length,
    ])
    .sort(([a, x], [b, y]) => y - x || (a < b ? -1 : 1));
}

function readReport(file) {
  if (!fs.existsSync(file)) return undefined;
  try {
    const report = JSON.parse(fs.readFileSync(file, "utf8"));
    return Array.isArray(report?.testResults) ? report : undefined;
  } catch {
    return undefined;
  }
}

function runVp(dir, args) {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), "fork-windows-tests-"));
  try {
    const out = path.join(temp, "report.json");
    // vp's own file, not the vp command: on Windows that can be a .cmd, whose line holds 8191 characters.
    const vp = path.join(root, "node_modules/vite-plus/bin/vp");
    const reporters = ["--reporter=default", "--reporter=json", `--outputFile.json=${out}`];
    const { status, error } = spawnSync(process.execPath, [vp, ...args, ...reporters], {
      cwd: path.join(root, dir),
      stdio: ["ignore", "inherit", "inherit"],
    });
    if (error) throw error;
    return { status, report: readReport(out) };
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
}

function say(line) {
  console.log(line);
  // After each run, not at the end: a leg that hits its time limit still shows what ran before.
  if (process.env.GITHUB_STEP_SUMMARY)
    fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${line}\n`);
}

function main([leg = "", list]) {
  const runs = runsOf(leg);
  if (list === "--list") {
    for (const [dir, args] of runs) console.log(`${dir}: vp ${args.join(" ")}`);
    return;
  }
  say(`### ${leg}\n`);
  for (const [dir, args] of runs) {
    const { status, report } = runVp(dir, args);
    const failed = report ? failedFiles(report) : [];
    const name = dir === "." ? leg : dir;
    if (status === 0) {
      say(`- ${name}: passed (${report?.numPassedTests ?? 0} tests)`);
      continue;
    }
    process.exitCode = 1;
    const why = failed.length
      ? `${failed.length} files failed (${report.numFailedTests} tests)`
      : "no test failed; its log says why";
    say(`- ${name}: exit code ${status}, ${why}`);
    for (const [file, tests] of failed) say(`  - ${file}: ${tests || "did not load"}`);
  }
}

module.exports = { runsOf, failedFiles };

if (require.main === module) main(process.argv.slice(2));
