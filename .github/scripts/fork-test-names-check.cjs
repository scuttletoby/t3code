// Refuses new tooling test names that carry a PR, issue or fix round (docs/fork/tooling-tests.md);
// today's are in the config's allow list (default .github/fork-test-names.json), which may only shrink.
// Usage: [--config <path>] <base> <head> (the branch's changed test files under the base's roots)
//        [--config <path>] --list [<rev>] (every flagged name, as an allow list; default the work tree)

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const DEFAULT_CONFIG = ".github/fork-test-names.json";
const NUMBER_WORDS = new Set(
  "one two three four five six seven eight nine ten first second third fourth fifth".split(" "),
);

function git(args, options = {}) {
  return execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    maxBuffer: 512 * 1024 * 1024,
    ...options,
  });
}

/** A name's words, lowercase: camelCase, snake_case, kebab-case and letter-digit runs split. */
function words(name) {
  return name
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
    .replace(/([A-Za-z])(\d)/g, "$1 $2")
    .replace(/(\d)([A-Za-z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean);
}

/**
 * What makes `name` a PR- or round-named test ("pr 1234", "round 2", ...), or undefined. A PR, issue or
 * repro number counts in any name. A round counts only in a file or class name (`whole`): a test
 * function or title may be about the review rounds the tooling handles ("round three needs the lens").
 */
function marker(name, whole = true) {
  const w = words(name);
  for (let i = 0; i < w.length; i += 1) {
    const next = w[i + 1] ?? "";
    const number = /^\d+$/.test(next);
    if ((w[i] === "pr" || w[i] === "repro" || w[i] === "issue") && number) return `${w[i]} ${next}`;
    if (!whole) continue;
    if (w[i] === "round" && (number || NUMBER_WORDS.has(next))) return `round ${next}`;
    // Pr1477FixRound, FixRoundTest; not FixRoundBriefTest (the fix-round brief is a thing tested).
    const after = w[i + 2] ?? "";
    if (
      w[i] === "fix" &&
      next === "round" &&
      (after === "" || after === "test" || /^\d+$/.test(after))
    ) {
      return "fix round";
    }
    // A trailing _r2 (repro_x_r2, Sec1R2); R2 inside a name is often the storage product.
    if (w[i] === "r" && number && i > 0 && i + 2 === w.length) return `r${next}`;
  }
  return undefined;
}

/** A file whose names are judged: under a root, and a test by its name or folder. */
function isTestFile(file, roots) {
  if (!roots.some((root) => file.startsWith(root))) return false;
  const base = path.posix.basename(file);
  return (
    base.includes(".test.") ||
    base.startsWith("test_") ||
    base.startsWith("repro") ||
    file
      .split("/")
      .slice(0, -1)
      .some((part) => part === "tests" || part === "test")
  );
}

/** The test classes, functions and test titles `text` defines (a file of `file`'s kind), each once. */
function definedNames(file, text) {
  // [pattern, whole]: whole names are classes; functions and titles are judged by marker(name, false).
  const patterns = file.endsWith(".py")
    ? [
        [/^\s*class\s+(\w+)/gm, true],
        [/^\s*(?:async\s+)?def\s+(\w+)/gm, false],
      ]
    : file.endsWith(".sh")
      ? [[/^\s*(?:function\s+)?([\w-]+)\s*\(\)\s*\{/gm, false]]
      : /\.[cm]?[jt]s$/.test(file)
        ? [
            [/^\s*(?:export\s+)?class\s+(\w+)/gm, true],
            [/\bfunction\s*\*?\s+(\w+)/g, false],
            [
              /\b(?:test|it|describe|suite)(?:\.\w+)?\(\s*(?:"([^"\n]*)"|'([^'\n]*)'|`([^`\n]*)`)/g,
              false,
            ],
          ]
        : [];
  const names = new Map();
  for (const [pattern, whole] of patterns) {
    for (const match of text.matchAll(pattern)) {
      const name = match.slice(1).find((group) => group !== undefined);
      if (name && !names.has(name)) names.set(name, whole);
    }
  }
  return [...names].map(([name, whole]) => ({ name, whole }));
}

/** Every flagged name of one test file: its own basename, then what it defines. */
function flaggedNames(file, text) {
  return [{ name: path.posix.basename(file), whole: true }, ...definedNames(file, text)]
    .filter(({ name, whole }) => marker(name, whole) !== undefined)
    .map(({ name }) => name);
}

/** The config at `rev` (undefined: the working tree), or undefined when it has none. */
function readConfig(configPath, rev) {
  let text;
  try {
    text =
      rev === undefined
        ? fs.readFileSync(configPath, "utf8")
        : git(["show", `${rev}:${configPath}`, "--"], { stdio: "pipe" });
  } catch {
    return undefined;
  }
  const config = JSON.parse(text);
  return { roots: config.roots ?? [], allow: config.allow ?? {} };
}

const allowed = (allow, file) => new Set(allow[file] ?? []);

/**
 * One reason per refusal. `changed`: [{path, text}] for each test file the branch adds or changes (text
 * at head; undefined when deleted). `baseAllow`/`headAllow`: the allow lists of the base's and the
 * branch's config, and the same for their roots.
 */
function judge(changed, baseAllow, headAllow, baseRoots = [], headRoots = []) {
  const reasons = [];
  // Fewer roots would hide test files from the next branch's check, as a longer allow list would.
  for (const root of baseRoots.filter((root) => !headRoots.includes(root))) {
    reasons.push(`roots: this branch leaves out "${root}"; the roots may not shrink`);
  }
  // An entry goes with its name, in the branch that changes the file; else the next branch to touch it is blamed.
  const touched = new Set(changed.map((entry) => entry.path));
  for (const [file, names] of Object.entries(baseAllow)) {
    const kept = allowed(headAllow, file);
    for (const name of names.filter((name) => !kept.has(name) && !touched.has(file))) {
      reasons.push(
        `${file}: "${name}" is removed from the allow list, but this branch does not change the file`,
      );
    }
  }
  for (const [file, names] of Object.entries(headAllow)) {
    const before = allowed(baseAllow, file);
    for (const name of names) {
      if (!before.has(name)) {
        reasons.push(`${file}: "${name}" is added to the allow list, which may only shrink`);
      }
    }
  }
  for (const { path: file, text } of changed) {
    const flagged = text === undefined ? [] : flaggedNames(file, text);
    const ok = allowed(headAllow, file);
    for (const name of flagged) {
      if (!ok.has(name)) {
        reasons.push(
          `${file}: "${name}" names a PR, issue or round; name it after the behaviour, or fold it into the existing case`,
        );
      }
    }
    const present = new Set(flagged);
    for (const name of ok) {
      if (!present.has(name)) {
        reasons.push(`${file}: "${name}" is gone; remove it from the allow list too`);
      }
    }
  }
  return reasons;
}

function changedTestFiles(mergeBase, head, roots) {
  const out = git(["diff", "--name-status", "-z", "--no-renames", mergeBase, head, "--"]);
  const fields = out.split("\0").filter(Boolean);
  const changed = [];
  for (let i = 0; i + 1 < fields.length; i += 2) {
    const [status, file] = [fields[i], fields[i + 1]];
    if (!isTestFile(file, roots)) continue;
    changed.push({
      path: file,
      text: status === "D" ? undefined : git(["show", `${head}:${file}`]),
    });
  }
  return changed;
}

function listAll(configPath, rev) {
  const config = readConfig(configPath, rev);
  if (!config) {
    console.error(`No ${configPath}${rev ? ` at ${rev}` : ""}.`);
    return 2;
  }
  const files =
    rev === undefined
      ? git(["ls-files", "-z"]).split("\0")
      : git(["ls-tree", "-r", "-z", "--name-only", rev]).split("\0");
  const allow = {};
  for (const file of files.filter((name) => isTestFile(name, config.roots)).sort()) {
    const text =
      rev === undefined ? fs.readFileSync(file, "utf8") : git(["show", `${rev}:${file}`]);
    const flagged = flaggedNames(file, text);
    if (flagged.length > 0) allow[file] = flagged;
  }
  console.log(JSON.stringify(allow, null, 2));
  return 0;
}

function main(argv) {
  const args = [...argv];
  let configPath = DEFAULT_CONFIG;
  const at = args.indexOf("--config");
  if (at !== -1) [, configPath] = args.splice(at, 2);
  if (args[0] === "--list") return listAll(configPath, args[1]);
  const [base, head] = args;
  if (!base || !head || args.length !== 2) {
    console.error(
      "Usage: fork-test-names-check.cjs [--config <path>] <base> <head> | --list [<rev>]",
    );
    return 2;
  }
  const baseConfig = readConfig(configPath, base);
  if (!baseConfig) {
    console.log(`Test names: the base has no ${configPath}; nothing to check.`);
    return 0;
  }
  // The branch's own change is judged against where it left main: a list main shrank since (a cleanup merged)
  // is no growth of this branch's. A branch from before the config is held to main's list.
  const mergeBase = git(["merge-base", base, head]).trim();
  const fromConfig = readConfig(configPath, mergeBase);
  const headConfig = readConfig(configPath, head) ?? (fromConfig ? undefined : baseConfig);
  const before = fromConfig ?? baseConfig;
  if (!headConfig) {
    console.error(
      `Test names: this branch deletes ${configPath}; keep it (its allow list may only shrink).`,
    );
    return 1;
  }
  // Main's tip decides which files count.
  const changed = changedTestFiles(mergeBase, head, baseConfig.roots);
  const reasons = judge(changed, before.allow, headConfig.allow, before.roots, headConfig.roots);
  if (reasons.length === 0) {
    console.log(
      `Test names: no new PR- or round-named tests (${changed.length} changed test files).`,
    );
    return 0;
  }
  console.error("Test names (docs/fork/tooling-tests.md):");
  for (const reason of reasons) console.error(`- ${reason}`);
  return 1;
}

module.exports = { definedNames, isTestFile, judge, main, marker };

if (require.main === module) {
  process.exitCode = main(process.argv.slice(2));
}
