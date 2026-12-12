// Fork only: may the merge conveyor merge a green PR without retesting it on main's tip? Settings: fork-merge-skip.json.
// CI, gate and config files always rerun (.github/, root files but Markdown, NEVER, critical paths, workflow-named
// paths); a ledger entry only when it or its file changed on both sides. Usage: --git-dir --base --head --tip
// [--config] [--root]; one JSON line, exit 0 (anything unreadable is row 2: rerun), 2 on a usage error. Reads only.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { NEVER, parseList } = require("./fork-owned-paths.cjs");

const ROOT = path.join(__dirname, "..", "..");
const CONFIG = path.join(ROOT, ".github", "fork-merge-skip.json");
const QUEUE = ".github/fork-pr-queue.json";
const SHA = /^[0-9a-f]{40}$/;
const SHOWN = 10;

/** Does `glob`, in the review rules' dialect, match `file`? A port of fork-ci/actions/pr-queue/review_glob.py
 * (`**` = any number of whole segments, `*` and `?` stay inside one segment), tested on its vectors. */
function globMatches(glob, file) {
  // By code point, as Python does: `?` matches one emoji, not half of one.
  const segment = (gs, ss) => {
    const g = [...gs];
    const s = [...ss];
    let i = 0;
    let j = 0;
    let star = -1;
    let mark = 0;
    while (j < s.length) {
      if (i < g.length && g[i] === "*") {
        star = i;
        mark = j;
        i += 1;
      } else if (i < g.length && (g[i] === "?" || g[i] === s[j])) {
        i += 1;
        j += 1;
      } else if (star >= 0) {
        mark += 1;
        i = star + 1;
        j = mark;
      } else return false;
    }
    while (i < g.length && g[i] === "*") i += 1;
    return i === g.length;
  };
  const p = file.split("/");
  let reach = [true, ...p.map(() => false)];
  for (const seg of glob.split("/")) {
    if (seg === "**") {
      let seen = false;
      reach = reach.map((r) => (seen = seen || r));
    } else {
      reach = [false, ...p.map((part, j) => reach[j] && segment(seg, part))];
    }
    if (!reach.some(Boolean)) return false;
  }
  return reach[p.length];
}

/** The review rules' critical paths (.github/fork-pr-queue.json review.rules, weight critical). */
function readCritical(root = ROOT) {
  const raw = JSON.parse(fs.readFileSync(path.join(root, QUEUE), "utf8"));
  const globs = (raw.review?.rules || [])
    .filter((rule) => rule.weight === "critical")
    .flatMap((rule) => rule.paths || []);
  if (!globs.length || !globs.every((g) => typeof g === "string" && g)) {
    throw new Error(`${QUEUE}: no critical review rule paths`);
  }
  return globs;
}

// A repository path a workflow or action names: a word with a `/` (`./x/y`, `scripts/a.ts`), or a file name with a
// script's ending. More than the files it runs (an output path, a URL's tail) only reruns more: safe.
const NAMED =
  /(?:^|[^\w./@-])(?:\.\/)?([\w.@-]+(?:\/[\w.@-]+)+|[\w.@-]+\.(?:sh|bash|py|cjs|mjs|js|ts|mts|cts))/g;

/** Every path the workflows and actions under `root` name (see NAMED). None found is an error (fail closed). */
function readRan(root = ROOT) {
  const files = [];
  const walk = (rel) => {
    for (const entry of fs.readdirSync(path.join(root, rel), { withFileTypes: true })) {
      const child = `${rel}/${entry.name}`;
      if (entry.isDirectory()) walk(child);
      else if (/\.ya?ml$/.test(entry.name)) files.push(child);
    }
  };
  walk(".github/workflows");
  if (fs.existsSync(path.join(root, ".github/actions"))) walk(".github/actions");
  if (!files.some((f) => f.startsWith(".github/workflows/"))) {
    throw new Error(`no workflow under ${root}/.github/workflows`);
  }
  const ran = new Set();
  for (const file of files) {
    for (const m of fs.readFileSync(path.join(root, file), "utf8").matchAll(NAMED)) ran.add(m[1]);
  }
  return ran;
}

/** The settings, checked: { mode, maxMergesOld, maxFiles, rules, ledgers, critical, ran } (rules in
 * fork-owned-paths.txt's syntax, with no `!` exceptions: nothing may take a file out of always-rerun; ledgers as
 * [folder, entry ending] pairs). */
function readConfig(file = CONFIG, root = ROOT) {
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
  const rules = parseList(raw.always_rerun.join("\n"));
  if (rules.some((rule) => !rule.owned)) throw new Error("always_rerun takes no ! exceptions");
  const shape = "ledgers" in raw ? raw.ledgers : {};
  const isFolder = (folder) =>
    folder.endsWith("/") &&
    folder
      .split("/")
      .slice(0, -1)
      .every((part) => part !== "" && part !== "." && part !== "..");
  if (
    shape === null ||
    typeof shape !== "object" ||
    Array.isArray(shape) ||
    !Object.entries(shape).every(
      ([folder, suffix]) =>
        isFolder(folder) && typeof suffix === "string" && /^\.[^/]+$/.test(suffix),
    )
  ) {
    throw new Error('ledgers must map a folder ("docs/x/") to its entry files\' ending (".json")');
  }
  const ledgers = Object.entries(shape);
  return {
    mode: raw.mode,
    maxMergesOld: int("max_merges_old"),
    maxFiles: int("max_files"),
    rules,
    ledgers,
    critical: readCritical(root),
    ran: readRan(root),
  };
}

/** The path a ledger entry file describes (docs/fork/seams/apps/x.ts.json -> apps/x.ts), or null for any other file. */
function ledgerEntry(file, config) {
  for (const [folder, suffix] of config.ledgers || []) {
    if (
      file.startsWith(folder) &&
      file.endsWith(suffix) &&
      file.length > folder.length + suffix.length
    ) {
      return file.slice(folder.length, -suffix.length);
    }
  }
  return null;
}

/** Is a change to `file` one that always reruns? Anything under .github/, a root file but Markdown, the detector's
 * NEVER list, a critical review path, a file a workflow or action names, a settings pattern, or a file in a ledger's
 * folder that is no entry (its README). A ledger entry itself does not: see `touched`. */
function alwaysRerun(file, config) {
  return (
    file.startsWith(".github/") ||
    ((config.ledgers || []).some(([folder]) => file.startsWith(folder)) &&
      ledgerEntry(file, config) === null) ||
    (!file.includes("/") && !/\.md$/i.test(file)) ||
    NEVER.some((re) => re.test(file)) ||
    (config.critical || []).some((glob) => globMatches(glob, file)) ||
    Boolean(config.ran?.has(file)) ||
    (config.rules || []).some((rule) => rule.match(file))
  );
}

// First matching row wins: 2 no base, unreadable, k no whole number or a criss-cross (several merge bases) -> rerun;
// 3 base not on main (checked before k = 0) -> rerun; 1 k = 0 -> merge; 3 a CI/config file or too many files -> rerun;
// 4 k <= maxMergesOld and no file changed on both sides -> skip; 7 else rerun. k = merges main moved since the base.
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
  if (facts.onMain !== true)
    return out(3, "rerun", "the tested main is not in main's history (an upstream catch-up?)");
  if (!Number.isInteger(facts.k) || facts.k < 0)
    return out(2, "rerun", `not readable: merges since the tested main: ${facts.k}`);
  if (facts.k === 0) return out(1, "merge", "the green run tested main's tip");
  if (facts.mergeBases !== 1) {
    return out(
      2,
      "rerun",
      `the head and the tested main have ${facts.mergeBases ?? "no known"} merge bases (one is needed)`,
    );
  }
  const prFiles = facts.prFiles;
  const mainFiles = facts.mainFiles;
  const hard = [...new Set([...prFiles, ...mainFiles])]
    .filter((f) => alwaysRerun(f, config))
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
  // A ledger entry stands for itself and the file it describes: an entry on one side and its file (or the same
  // entry) on the other is a file changed on both sides, so the pair was never tested together.
  const touched = (files) =>
    new Set(files.flatMap((f) => [f, ledgerEntry(f, config)].filter((x) => x !== null)));
  const onMain = touched(mainFiles);
  const overlap = [...touched(prFiles)].filter((f) => onMain.has(f)).sort();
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
    const count = git(gitDir, ["rev-list", "--count", "--first-parent", `${base}..${tip}`]).trim();
    // base != tip and base is on main: at least one merge. Anything else is no count (row 2), never k = 0.
    if (!/^\d+$/.test(count) || Number(count) < 1) {
      return { error: `rev-list counted ${JSON.stringify(count)} merges since the tested main` };
    }
    const k = Number(count);
    // `base...head` diffs from one merge base; with several (a criss-cross) that one is arbitrary: row 2.
    const mergeBases = git(gitDir, ["merge-base", "--all", base, head])
      .split("\n")
      .filter(Boolean).length;
    if (mergeBases !== 1) return { base, k, onMain, mergeBases };
    // The pull request's own change (from where its head left main) and main's change since the tested base.
    const prFiles = names(
      git(gitDir, ["diff", "--name-only", "--no-renames", "-z", `${base}...${head}`]),
    );
    const mainFiles = names(git(gitDir, ["diff", "--name-only", "--no-renames", "-z", base, tip]));
    return { base, k, onMain, mergeBases, prFiles, mainFiles };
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
      !["--git-dir", "--base", "--head", "--tip", "--config", "--root"].includes(key) ||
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
    config = readConfig(args.config || CONFIG, args.root || ROOT);
  } catch (error) {
    const fallback = { mode: "log", maxMergesOld: 0, maxFiles: 0, rules: [] };
    return { code: 0, line: decide({ error: `settings: ${error.message}` }, fallback) };
  }
  return {
    code: 0,
    line: decide(gather(args["git-dir"], args.base || "", args.head, args.tip), config),
  };
}

module.exports = {
  readConfig,
  readCritical,
  readRan,
  globMatches,
  alwaysRerun,
  decide,
  gather,
  main,
};

if (require.main === module) {
  const { code, line } = main();
  if (line) console.log(JSON.stringify(line));
  process.exitCode = code;
}
