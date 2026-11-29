// Fork only: may the merge conveyor merge a green pull request without testing it again on main's tip? Settings in
// .github/fork-merge-skip.json; the change detector's NEVER list always reruns too (one source). Usage:
// fork-merge-skip.cjs --git-dir <repo> --base <tested main> --head <head> --tip <main> [--config <json>]: one JSON
// line, exit 0 whatever it decides (anything unreadable is row 2: rerun), 2 for a usage error. It only reads.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { NEVER, parseList, owned } = require("./fork-owned-paths.cjs");

const CONFIG = path.join(__dirname, "..", "fork-merge-skip.json");
const SHA = /^[0-9a-f]{40}$/;
const SHOWN = 10;

/** The settings, checked: { mode, maxMergesOld, maxFiles, rules } (rules in fork-owned-paths.txt's syntax). */
function readConfig(file = CONFIG) {
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  const int = (key) => {
    const value = raw[key];
    if (!Number.isInteger(value) || value < 0)
      throw new Error(`${key} must be a whole number >= 0`);
    return value;
  };
  if (raw.mode !== "log")
    throw new Error(
      `mode must be "log" (the skip is not turned on yet), not ${JSON.stringify(raw.mode)}`,
    );
  if (!Array.isArray(raw.always_rerun) || !raw.always_rerun.every((p) => typeof p === "string")) {
    throw new Error("always_rerun must be a list of path patterns");
  }
  return {
    mode: raw.mode,
    maxMergesOld: int("max_merges_old"),
    maxFiles: int("max_files"),
    rules: parseList(raw.always_rerun.join("\n")),
  };
}

/** Is a change to `file` one that always reruns? The detector's NEVER list, then the settings' patterns. */
function alwaysRerun(file, rules) {
  return NEVER.some((re) => re.test(file)) || owned(file, rules);
}

// First matching row wins: 2 no tested base or unreadable facts -> rerun; 1 k = 0 -> merge; 3 tested base not on
// main, a CI/dependency/config file on either side, or more than maxFiles files -> rerun; 4 k <= maxMergesOld and no
// file changed on both sides -> skip; 7 anything else -> rerun. facts: { base, k, onMain, prFiles, mainFiles } or
// { error }; k = merges main moved since the tested base.
function decide(facts, config) {
  const out = (row, verdict, reason, extra = {}) => ({
    mode: config.mode,
    row,
    verdict,
    would_skip: verdict !== "rerun",
    reason,
    k: Number.isInteger(facts.k) ? facts.k : null,
    pr_files: Array.isArray(facts.prFiles) ? facts.prFiles.length : null,
    main_files: Array.isArray(facts.mainFiles) ? facts.mainFiles.length : null,
    overlap: [],
    always_rerun: [],
    ...extra,
  });
  if (facts.error) return out(2, "rerun", `not readable: ${facts.error}`);
  if (!facts.base) return out(2, "rerun", "no recorded tested main for this head");
  if (facts.k === 0) return out(1, "merge", "the green run tested main's tip");
  if (!facts.onMain)
    return out(3, "rerun", "the tested main is not in main's history (an upstream catch-up?)");
  const prFiles = facts.prFiles;
  const mainFiles = facts.mainFiles;
  const hard = [...new Set([...prFiles, ...mainFiles])]
    .filter((f) => alwaysRerun(f, config.rules))
    .sort();
  if (hard.length) {
    return out(3, "rerun", `a CI, dependency or config file changed (${hard.length})`, {
      always_rerun: hard.slice(0, SHOWN),
    });
  }
  if (prFiles.length > config.maxFiles) {
    return out(
      3,
      "rerun",
      `the pull request changes ${prFiles.length} files (more than ${config.maxFiles})`,
    );
  }
  const onMain = new Set(mainFiles);
  const overlap = prFiles.filter((f) => onMain.has(f)).sort();
  if (facts.k <= config.maxMergesOld && overlap.length === 0) {
    return out(
      4,
      "skip",
      `tested main is ${facts.k} merge(s) old and no file changed on both sides`,
    );
  }
  const why = overlap.length
    ? `${overlap.length} file(s) changed on both sides`
    : `tested main is ${facts.k} merges old (more than ${config.maxMergesOld})`;
  return out(7, "rerun", why, { overlap: overlap.slice(0, SHOWN) });
}

function git(gitDir, args) {
  return execFileSync("git", ["-C", gitDir, "-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    maxBuffer: 64 * 1024 * 1024,
  });
}

function names(text) {
  return text.split("\0").filter(Boolean);
}

/** The facts for `decide`, read from git; { error } when they cannot be read. */
function gather(gitDir, base, head, tip) {
  try {
    if (!base) return { base: "" };
    for (const [name, sha] of [
      ["base", base],
      ["head", head],
      ["tip", tip],
    ]) {
      if (!SHA.test(sha || "")) return { error: `${name} is not a commit id` };
      git(gitDir, ["cat-file", "-e", `${sha}^{commit}`]);
    }
    if (base === tip) return { base, k: 0, onMain: true };
    let onMain = true;
    try {
      git(gitDir, ["merge-base", "--is-ancestor", base, tip]);
    } catch (error) {
      if (error.status !== 1) throw error;
      onMain = false;
    }
    if (!onMain) return { base, k: null, onMain };
    const k = Number(
      git(gitDir, ["rev-list", "--count", "--first-parent", `${base}..${tip}`]).trim(),
    );
    // The pull request's own change (from where its head left main) and main's change since the tested base.
    const prFiles = names(
      git(gitDir, ["diff", "--name-only", "--no-renames", "-z", `${base}...${head}`]),
    );
    const mainFiles = names(git(gitDir, ["diff", "--name-only", "--no-renames", "-z", base, tip]));
    return { base, k, onMain, prFiles, mainFiles };
  } catch (error) {
    return {
      error: String(error.stderr || error.message || error)
        .trim()
        .split("\n")[0],
    };
  }
}

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 2) {
    const key = argv[i];
    if (
      !["--git-dir", "--base", "--head", "--tip", "--config"].includes(key) ||
      i + 1 >= argv.length
    ) {
      throw new Error(`unknown or incomplete argument ${key}`);
    }
    args[key.slice(2)] = argv[i + 1];
  }
  if (!args["git-dir"]) throw new Error("--git-dir is required");
  return args;
}

function main(argv = process.argv.slice(2)) {
  let args;
  try {
    args = parseArgs(argv);
  } catch (error) {
    console.error(`fork-merge-skip: ${error.message}`);
    return { code: 2 };
  }
  let config;
  try {
    config = readConfig(args.config || CONFIG);
  } catch (error) {
    const fallback = { mode: "log", maxMergesOld: 0, maxFiles: 0, rules: [] };
    return { code: 0, line: decide({ error: `settings: ${error.message}` }, fallback) };
  }
  return {
    code: 0,
    line: decide(gather(args["git-dir"], args.base || "", args.head, args.tip), config),
  };
}

module.exports = { readConfig, alwaysRerun, decide, gather, main };

if (require.main === module) {
  const { code, line } = main();
  if (line) console.log(JSON.stringify(line));
  process.exitCode = code;
}
