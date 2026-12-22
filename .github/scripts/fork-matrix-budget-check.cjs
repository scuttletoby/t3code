// Fork only: refuses a change that adds parallel CI jobs (#2387 S4). Hosted CI job volume is a budget: speed work
// cuts jobs, never adds parallel shards (owner 12-12: compute over wall time).
// Usage: fork-matrix-budget-check.cjs <base> <head>
//
// Each job of <head>'s .github/workflows/fork-*.yml with a strategy.matrix gets its width: the product of its axes
// plus its `include` rows (an `exclude` is not taken off: never too few). An axis read from another job's output,
// `${{ fromJSON(needs.JOB.outputs.OUT).KEY }}` (fork-tests.yml's shards, worked out at run time), is as wide as the
// longest KEY list among the JSON literals that job can give OUT: the default in the output's expression and each
// `echo 'OUT={...}' >> "$GITHUB_OUTPUT"` of its steps. So the place where the shard counts are set is what is read.
// A matrix made from other data (one row per pull request head) is named by its expression instead.
//
// The budget is <base>'s .github/fork-matrix-budget.json (a gate file: a raise is its own reviewed pull request),
// never <head>'s, so a change cannot raise its own. A <base> without the file (the change that adds it) reads
// <head>'s; neither has one: an empty budget. Refused: a job wider than its budget, a matrix job the budget does not
// name, a data matrix whose expression is not the budget's. Nothing runs; git only reads.
// Tests: fork-matrix-budget-check.test.cjs.

const { execFileSync } = require("node:child_process");
const { parseYaml } = require("./fork-ci-cache-keys.cjs");

const BUDGET = ".github/fork-matrix-budget.json";
const WORKFLOW = /^\.github\/workflows\/fork-[^/]+\.ya?ml$/;
const FROM_OUTPUT =
  /^\$\{\{\s*fromJSON\(\s*needs\.([\w-]+)\.outputs\.([\w-]+)\s*\)\.([\w-]+)\s*\}\}$/;
const QUOTED_JSON = /'(\{.*?\})'/g;
// parseYaml keeps a flow list (`[a, b]`) as its text: counted when its items are plain words.
const FLOW_LIST = /^\[([^[\]{}'"]*)\]$/;

function git(args) {
  return execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
    stdio: ["ignore", "pipe", "pipe"],
  });
}

/** The text of `file` at `rev`, or null when it is not there. */
function textAt(rev, file) {
  try {
    return git(["show", `${rev}:${file}`]);
  } catch {
    return null;
  }
}

/** The longest KEY list needs.JOB.outputs.OUT can hold, or null when that cannot be read. */
function outputWidth(expr, jobs) {
  const match = expr.trim().match(FROM_OUTPUT);
  const job = match && jobs[match[1]];
  if (!job || typeof job !== "object") return null;
  const [, , out, key] = match;
  const literals = [...String(job.outputs?.[out] ?? "").matchAll(QUOTED_JSON)].map((m) => m[1]);
  const escaped = out.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const echo = new RegExp(`echo\\s+['"]${escaped}=(\\{.*?\\})['"]\\s*>>\\s*"?\\$GITHUB_OUTPUT`, "g");
  for (const step of Array.isArray(job.steps) ? job.steps : []) {
    literals.push(...[...String(step?.run ?? "").matchAll(echo)].map((m) => m[1]));
  }
  const sizes = [];
  for (const text of literals) {
    let value;
    try {
      value = JSON.parse(text)[key];
    } catch {
      return null;
    }
    if (!Array.isArray(value)) return null;
    sizes.push(value.length);
  }
  return sizes.length > 0 ? Math.max(...sizes) : null;
}

/** A whole number, or the matrix's expression (text) for one made from other data. */
function width(matrix, jobs) {
  if (typeof matrix === "string") return matrix.trim();
  if (!matrix || typeof matrix !== "object" || Array.isArray(matrix)) return JSON.stringify(matrix);
  let n = 1;
  let axes = false;
  for (const [axis, value] of Object.entries(matrix)) {
    if (axis === "include" || axis === "exclude") continue;
    const flow = typeof value === "string" && value.trim().match(FLOW_LIST);
    const size = Array.isArray(value)
      ? value.length
      : flow
        ? flow[1].split(",").filter((item) => item.trim()).length
        : typeof value === "string"
          ? outputWidth(value, jobs)
          : null;
    if (size === null) return `${axis}: ${typeof value === "string" ? value.trim() : JSON.stringify(value)}`;
    n *= size;
    axes = true;
  }
  const include = matrix.include;
  if (typeof include === "string") return `include: ${include.trim()}`;
  return (axes ? n : 0) + (Array.isArray(include) ? include.length : 0);
}

/** {"<workflow>#<job>": width} for every matrix job of `rev`'s fork workflows. */
function widthsAt(rev) {
  const out = {};
  const files = git(["ls-tree", "-r", "--name-only", rev, "--", ".github/workflows/"])
    .split("\n")
    .filter((file) => WORKFLOW.test(file))
    .sort();
  for (const file of files) {
    const jobs = parseYaml(textAt(rev, file) ?? "")?.jobs ?? {};
    for (const [name, job] of Object.entries(jobs)) {
      const matrix = job?.strategy?.matrix;
      if (matrix !== undefined) out[`${file.split("/").pop()}#${name}`] = width(matrix, jobs);
    }
  }
  return out;
}

/** The budget's jobs, or throws with what is wrong. */
function parseBudget(text) {
  const jobs = JSON.parse(text)?.jobs;
  const ok = (v) => (Number.isInteger(v) && v > 0) || (typeof v === "string" && v !== "");
  if (!jobs || typeof jobs !== "object" || Array.isArray(jobs) || !Object.values(jobs).every(ok)) {
    throw new Error(
      `${BUDGET} must hold "jobs": {"<workflow>#<job>": <a whole number above 0, or a data matrix's expression>}`,
    );
  }
  return jobs;
}

/** One line per job past its budget. */
function overBudget(have, allowed) {
  const out = [];
  for (const [key, n] of Object.entries(have).sort(([a], [b]) => a.localeCompare(b))) {
    const cap = allowed[key];
    if (cap === undefined) out.push(`${key}: a matrix job (${JSON.stringify(n)}) that ${BUDGET} does not name`);
    else if (Number.isInteger(n) && Number.isInteger(cap)) {
      if (n > cap) out.push(`${key}: ${n} parallel jobs, the budget is ${cap}`);
    } else if (n !== cap) out.push(`${key}: its matrix is ${JSON.stringify(n)}, the budget names ${JSON.stringify(cap)}`);
  }
  return out;
}

function main(argv, log = console.log, error = console.error) {
  if (argv.length !== 2) {
    error("Usage: fork-matrix-budget-check.cjs <base> <head>");
    return 2;
  }
  const [base, head] = argv;
  let allowed, have, where;
  try {
    let text = textAt(base, BUDGET);
    where = `${base}'s`;
    if (text === null) [text, where] = [textAt(head, BUDGET), `${head}'s (the base has none yet)`];
    if (text === null) where = "an empty (neither commit has one)";
    allowed = text === null ? {} : parseBudget(text);
    have = widthsAt(head);
  } catch (e) {
    error(`fork-matrix-budget-check: cannot check: ${e instanceof Error ? e.message : e}`);
    return 1;
  }
  const found = overBudget(have, allowed);
  if (found.length > 0) {
    error(`fork-matrix-budget-check: this change adds parallel CI jobs (${where} ${BUDGET}; #2387):`);
    for (const line of found) error(`  ${line}`);
    error(
      "Hosted CI job volume is a budget: speed work cuts jobs, never adds parallel shards. Make the work faster " +
        `on the jobs there are; a bigger budget is an owner decision, its own pull request changing ${BUDGET} alone.`,
    );
    return 1;
  }
  log(`fork-matrix-budget-check: ${Object.keys(have).length} matrix job(s) within ${where} budget`);
  return 0;
}

module.exports = { main, overBudget, parseBudget, width, widthsAt };

if (require.main === module) process.exitCode = main(process.argv.slice(2));
