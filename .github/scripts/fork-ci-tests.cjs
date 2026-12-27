// Fork only: every `*.test.*` under .github/scripts, fork-ci and fork-kit is listed (LIST, or ENTRIES below) and runs
// here by extension (RUNNER, Python through fork-ci-unittest.py), FORK_CI_TEST_JOBS at once, or `run by <file>`
// (only fork-tests.yml, or as RUN_ELSEWHERE says). Unlisted, runner-less, or gone-once-listed tests fail.
// FORK_CI_TEST_SPLIT moves proven files between the two prefix sets before selection and sharding.
const childProcess = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "../..");
// The list: the tests some file runs by name (`run by`) in LIST, every other test in its own entry file under
// ENTRIES, so pull requests that add tests never edit the same lines. LIST stays where the kit root job's sparse
// checkout reads it; ENTRIES is in every part job's checkout and, outside .github, not a gate path.
const LIST = ".github/fork-ci-tests.txt";
const ENTRIES = "docs/fork/ci-tests";
const ENTRIES_README = `${ENTRIES}/README.md`;
const entryFile = (test) => `${ENTRIES}/${test}.txt`;
const TEST_DIRS = [".github/scripts", "fork-ci", "fork-kit"];
const TEST_FILE = /\.test\.([^./]+)$/;
const RUNNER = {
  sh: ["bash"],
  py: ["python3"],
  cjs: ["node", "--test"],
  mjs: ["node", "--test"],
  js: ["node", "--test"],
};
const UPSTREAM_WORKFLOW = /^\.github\/workflows\/(?!fork-)[^/]+\.ya?ml$/;

// Words after which a `/` starts a regular expression, not a division.
const BEFORE_REGEX = new Set(
  "return typeof instanceof in of new delete void throw case do else yield await".split(" "),
);

// A JS/TS file's text with its comments blanked (newlines kept): strings, template literals (`${}` nested) and
// regular expressions stay whole, so a `//` or `/*` in one (upstream's `'**/*'`) is no comment. A `/` is a regular
// expression where no value ends before it. Same comments as TypeScript's parser on the tree's JS/TS files, but JSX
// text: there a `//` blanks the rest of its line (removed code: the test counts as not run, the safe side).
function jsCode(text) {
  let out = "";
  let i = 0;
  let valueEnds = false; // the last token can end a value: a `/` after it divides
  const nest = []; // for each open `{`: "code", or "template" for a `${` inside a template literal
  const blank = (part) => part.replace(/[^\n]/g, " ");
  const template = () => {
    // From just after a backtick or a `}` that closes a `${`: to the closing backtick, or into the next `${`.
    const start = i;
    while (i < text.length && text[i] !== "`" && !(text[i] === "$" && text[i + 1] === "{"))
      i += text[i] === "\\" ? 2 : 1;
    if (text[i] === "`") {
      i += 1;
      valueEnds = true;
    } else if (i < text.length) {
      i += 2;
      nest.push("template");
      valueEnds = false;
    }
    out += text.slice(start, i);
  };
  while (i < text.length) {
    const c = text[i];
    const next = text[i + 1];
    if (c === "/" && next === "/") {
      const end = text.indexOf("\n", i);
      const stop = end === -1 ? text.length : end;
      out += blank(text.slice(i, stop));
      i = stop;
    } else if (c === "/" && next === "*") {
      const end = text.indexOf("*/", i + 2);
      const stop = end === -1 ? text.length : end + 2;
      out += blank(text.slice(i, stop));
      i = stop;
    } else if (c === "'" || c === '"') {
      const start = i;
      i += 1;
      while (i < text.length && text[i] !== c && text[i] !== "\n") i += text[i] === "\\" ? 2 : 1;
      i += 1;
      out += text.slice(start, i);
      valueEnds = true;
    } else if (c === "`") {
      out += c;
      i += 1;
      template();
    } else if (c === "/" && !valueEnds) {
      const start = i;
      let inClass = false;
      i += 1;
      while (i < text.length && text[i] !== "\n" && (inClass || text[i] !== "/")) {
        if (text[i] === "\\") i += 1;
        else if (text[i] === "[") inClass = true;
        else if (text[i] === "]") inClass = false;
        i += 1;
      }
      i += 1;
      while (i < text.length && /\w/.test(text[i])) i += 1;
      out += text.slice(start, i);
      valueEnds = true;
    } else if (c === "{") {
      nest.push("code");
      out += c;
      i += 1;
      valueEnds = false;
    } else if (c === "}") {
      i += 1;
      out += c;
      if (nest.pop() === "template") template();
      else valueEnds = true;
    } else if (/[\w$]/.test(c)) {
      const word = text.slice(i).match(/^[\w$]+/)[0];
      out += word;
      i += word.length;
      valueEnds = !BEFORE_REGEX.has(word);
    } else {
      out += c;
      i += 1;
      if (!/\s/.test(c)) valueEnds = c === ")" || c === "]";
    }
  }
  return out;
}

// A runner file's lines with its comments removed, so a path kept only in a comment names nothing. A JavaScript or
// TypeScript file goes through jsCode(), so a comment marker inside a string is not a comment. Any other file (YAML,
// shell, Python) loses `#` to the line's end where `#` starts the line or follows a space; where that errs (a ` #`
// inside a string) it removes code, so the test counts as not run: the safe side.
function codeLines(text, file = "") {
  if (/\.[cm]?[jt]sx?$/.test(file)) return jsCode(text).split("\n");
  return text.split("\n").map((line) => line.replace(/(^|\s)#.*/, "$1"));
}

// `entries`: [{ file, runBy, weight }]; `present`: test files in the tree;
// `ever(file)` says whether the file is in the tested commit's history;
// `read(file)` returns a runner file's text, or null when it does not exist; `allowed`: RUN_ELSEWHERE.
function plan(entries, present, ever, read = () => null, allowed = RUN_ELSEWHERE) {
  const listed = entries.map((entry) => entry.file);
  const unlisted = present.filter((file) => !listed.includes(file));
  const missing = listed.filter((file) => !present.includes(file));
  const deleted = missing.filter((file) => ever(file));
  const pending = missing.filter((file) => !deleted.includes(file));
  const here = entries.filter((entry) => !entry.runBy && present.includes(entry.file));
  const noRunner = here
    .filter((entry) => !RUNNER[entry.file.match(TEST_FILE)?.[1]])
    .map((entry) => entry.file);
  const elsewhere = [];
  const notRun = [];
  for (const { file, runBy } of entries) {
    if (!runBy || !present.includes(file)) continue;
    let why = null;
    if (UPSTREAM_WORKFLOW.test(runBy))
      why = `${runBy} is an upstream workflow, disabled in the fork`;
    else if (!elsewhereAllowed({ file, runBy }, allowed))
      why =
        `a listed test is run by ${THIS_WORKFLOW} (a fork test: a part, or its own runs, which it records), or ` +
        `by another runner only where RUN_ELSEWHERE in .github/scripts/fork-ci-tests.cjs names it`;
    else {
      const text = read(runBy);
      if (text === null) why = `${runBy} does not exist`;
      else if (!codeLines(text, runBy).some((line) => line.includes(file)))
        why = `${runBy} does not name ${file} (a comment does not count)`;
    }
    if (why) notRun.push({ file, why });
    else elsewhere.push({ file, runBy });
  }
  return {
    run: here.map((entry) => entry.file).filter((file) => !noRunner.includes(file)),
    unlisted,
    deleted,
    pending,
    noRunner,
    elsewhere,
    notRun,
  };
}

function readList(text) {
  const seen = new Set();
  return text
    .split("\n")
    .map((line) => line.replace(/#.*/, "").trim())
    .filter(Boolean)
    .map((line) => {
      const match = line.match(
        /^(\S+)(?:\s+~([1-9]\d{0,4})s|\s+run by\s+(\S+))?(?:\s+(unittest|ok lines))?$/,
      );
      if (!match)
        throw new Error(
          `${LIST}: cannot read "${line}" (expected "<test>", "<test> ~<seconds>s" or "<test> run by <file>"; ` +
            `a Python test's line then ends in its format: "unittest" or "ok lines")`,
        );
      // One line per test: two would let a part and `--run` each read a different one.
      if (seen.has(match[1]))
        throw new Error(`${LIST}: "${match[1]}" is listed twice (one line per test)`);
      seen.add(match[1]);
      // A Python test has two formats (countTests()), and says which: none is read as the other.
      const python = match[1].endsWith(".py");
      if (match[4] && !python)
        throw new Error(
          `${LIST}: "${line}": only a Python test says "${match[4]}" (a shell test always prints ok lines, a ` +
            `node test never does)`,
        );
      if (!match[4] && python)
        throw new Error(
          `${LIST}: "${line}": a Python test says its format at the end of its line: "unittest" (its tests ` +
            `are unittest tests) or "ok lines" (it prints ok lines and its end line)`,
        );
      return {
        file: match[1],
        // `./a/b` and `a//b` name the same file as `a/b`, so every reader compares one spelling.
        runBy: match[3] ? path.posix.normalize(match[3]) : null,
        weight: match[2] ? Number(match[2]) : null,
        format: match[4] ?? null,
      };
    });
}

// Every listed test: LIST's lines (each `run by` a file), then each entry file under ENTRIES in path order. An entry file
// `<test>.txt` holds the rest of the test's line (its weight, then a Python test's format), `#` comments and blank
// lines aside; an empty one says nothing more. A checkout without ENTRIES (the kit root job's) reads LIST alone: a
// present test then counts as unlisted, and `--run` refuses one listed there.
function readEntries(root = ROOT) {
  const listed = readList(fs.readFileSync(path.join(root, LIST), "utf8"));
  for (const entry of listed)
    if (!entry.runBy)
      throw new Error(
        `${LIST}: "${entry.file}" has no "run by <file>": a test a part runs has its own entry file instead, ` +
          `${entryFile(entry.file)}, holding the rest of its line (${ENTRIES_README}); move it there`,
      );
  const dir = path.join(root, ENTRIES);
  const names = [];
  const walk = (rel) => {
    for (const entry of fs.readdirSync(path.join(dir, rel), { withFileTypes: true })) {
      const name = rel ? `${rel}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(name);
      else if (`${ENTRIES}/${name}` !== ENTRIES_README) names.push(name);
    }
  };
  if (fs.existsSync(dir)) walk("");
  const inList = new Set(listed.map((entry) => entry.file));
  return listed.concat(
    names.toSorted().flatMap((name) => {
      if (!name.endsWith(".txt"))
        throw new Error(
          `${ENTRIES}/${name}: not an entry (one ${entryFile("<test>")} per test, and README.md)`,
        );
      const test = name.slice(0, -".txt".length);
      const lines = fs
        .readFileSync(path.join(dir, name), "utf8")
        .split("\n")
        .map((line) => line.replace(/#.*/, "").trim())
        .filter(Boolean);
      if (lines.length > 1)
        throw new Error(
          `${entryFile(test)}: one line (the rest of the test's line), not ${lines.length}`,
        );
      if (lines[0]?.split(/\s/)[0] === test)
        throw new Error(
          `${entryFile(test)}: holds the rest of the test's line, without the test's path`,
        );
      if (inList.has(test))
        throw new Error(
          `${test} is listed twice: in ${LIST} and by ${entryFile(test)} (one entry per test)`,
        );
      let entries;
      try {
        entries = readList(`${test} ${lines[0] ?? ""}`);
      } catch (error) {
        throw new Error(`${entryFile(test)}: ${error.message.replace(`${LIST}: `, "")}`, {
          cause: error,
        });
      }
      if (entries[0].runBy)
        throw new Error(
          `${entryFile(test)}: a test some file runs by name is listed in ${LIST} ("${test} run by ` +
            `${entries[0].runBy}"), with the step that runs it, not by an entry file`,
        );
      return entries;
    }),
  );
}

// A test without a weight counts this much when shards are split: one over 30 s gets a warning until it has one.
const UNWEIGHTED = 10;

// The files to run in start order: those without a weight first (a new test may be long), in list order, then the
// heaviest first (equal weights in list order). With every slot busy from the start, the longest test sets the time.
function order(files, entries) {
  const weight = new Map(entries.map((entry) => [entry.file, entry.weight]));
  const position = new Map(entries.map((entry, index) => [entry.file, index]));
  const rank = (file) => weight.get(file) ?? Infinity;
  return files.toSorted((a, b) => rank(b) - rank(a) || position.get(a) - position.get(b));
}

// Shard `index` (1-based) of `count`: the files heaviest first (as order() starts them), each onto the shard with the
// least weight so far (the lowest number on a tie). Only the list and the files decide, so every shard of a run makes
// the same split: each file is in exactly one shard.
function shard(files, entries, index, count) {
  const weight = new Map(entries.map((entry) => [entry.file, entry.weight ?? UNWEIGHTED]));
  const load = new Array(count).fill(0);
  const mine = [];
  for (const file of order(
    files,
    entries.map((entry) => ({ ...entry, weight: weight.get(entry.file) })),
  )) {
    const lightest = load.indexOf(Math.min(...load));
    load[lightest] += weight.get(file) ?? UNWEIGHTED;
    if (lightest === index - 1) mine.push(file);
  }
  return mine;
}

// FORK_CI_TEST_SHARD as { index, count }: unset or empty is the whole part (1/1); anything else but `<i>/<n>` with
// 1 <= i <= n throws, so a broken matrix cannot quietly run one shard's tests or none.
function readShard(env = process.env) {
  const value = env.FORK_CI_TEST_SHARD ?? "";
  if (value === "") return { index: 1, count: 1 };
  const match = value.match(/^([1-9]\d*)\/([1-9]\d*)$/);
  if (!match || Number(match[1]) > Number(match[2]))
    throw new Error(`FORK_CI_TEST_SHARD="${value}": expected <index>/<count>, 1 <= index <= count`);
  return { index: Number(match[1]), count: Number(match[2]) };
}

// A test file's time limit in seconds: FORK_CI_TEST_LIMIT when set, else LIMIT_TIMES its weight, at least LIMIT_FLOOR.
// Under the jobs' limits, so a hung test fails with its file named and its output shown. A setting that is not a
// positive number, or is over LIMIT_MAX (a longer setTimeout fires at once), throws, so a typo cannot lift every
// limit. The largest weight the list takes (99999 s) stays under it.
const LIMIT_FLOOR = 240;
const LIMIT_TIMES = 3;
const LIMIT_MAX = Math.floor((2 ** 31 - 1) / 1000);
function fileLimit(weight, env = process.env) {
  const value = env.FORK_CI_TEST_LIMIT ?? "";
  if (value !== "") {
    const seconds = Number(value);
    if (!/^\d+(?:\.\d+)?$/.test(value) || !(seconds > 0))
      throw new Error(`FORK_CI_TEST_LIMIT="${value}": expected a number of seconds above 0`);
    if (seconds > LIMIT_MAX)
      throw new Error(
        `FORK_CI_TEST_LIMIT="${value}": at most ${LIMIT_MAX} s (the longest timer Node keeps)`,
      );
    return seconds;
  }
  return Math.max(LIMIT_FLOOR, LIMIT_TIMES * (weight ?? 0));
}

// Whether `file` is in the part the arguments name: under one of the `<prefix>` ones (any, when there are none),
// and under none of the `!<prefix>` ones.
function inPart(file, parts) {
  const want = parts.filter((part) => !part.startsWith("!"));
  const skip = parts.filter((part) => part.startsWith("!")).map((part) => part.slice(1));
  return (
    (want.length === 0 || want.some((prefix) => file.startsWith(prefix))) &&
    !skip.some((prefix) => file.startsWith(prefix))
  );
}

// How fast this runner ran the tests against their weights: the median of time / weight over the passed tests with a
// weight of at least 10 s (1 with fewer than three). A slow runner takes about the same factor longer on each.
function runSpeed(runs, weights) {
  const ratios = runs
    .filter((run) => run.status === 0 && (weights.get(run.file) ?? 0) >= 10)
    .map((run) => Number(run.seconds) / weights.get(run.file))
    .toSorted((a, b) => a - b);
  if (ratios.length < 3) return 1;
  const middle = Math.floor(ratios.length / 2);
  return ratios.length % 2 ? ratios[middle] : (ratios[middle - 1] + ratios[middle]) / 2;
}

// Why a test's weight must change (null: it need not), from its time on a runner of `speed` (runSpeed()): a weight
// missing on a test over 30 s, or off by more than FAR times and by more than 30 s (load moves times less than that).
// Only a warning, in every run: weights only spread the tests over the shards, and one slow runner can push a test far
// over its weight.
const FAR = 1.5;
function weightNote(file, weight, seconds, speed = 1) {
  const usual = Math.max(1, Math.round(seconds / speed));
  const took = `${file} took ${Math.round(seconds)} s${speed === 1 ? "" : ` (~${usual}s on a usual runner)`}`;
  if (weight === null) return usual > 30 ? `${took} and has no weight: add "~${usual}s"` : null;
  return Math.abs(usual - weight) > 30 && (usual > FAR * weight || usual < weight / FAR)
    ? `${took}, its weight is ~${weight}s: make it "~${usual}s"`
    : null;
}

// Why all weights need a refresh (null: they do not): the tests took more than FAR times theirs. No runner is that slow
// (0.75 to 1.4 in 554 jobs of December 2026), so the weights are too low. No weightNote() shows an error they share.
function speedNote(speed) {
  return speed > FAR
    ? `the tests here took ${speed.toFixed(1)} times their weights, more than a slow runner explains: refresh the ` +
        `weights (docs/fork/ci-tests/README.md, "Refresh the weights")`
    : null;
}

// The paths a pull request changes, from GitHub's merge commit (its first parent is the base, so HEAD^1..HEAD is the
// change), or null: not a pull_request run, or the change cannot be read (a checkout without the parents).
function prChanges(env = process.env, git = gitHere) {
  if (env.GITHUB_EVENT_NAME !== "pull_request") return null;
  try {
    git(["rev-parse", "--verify", "--quiet", "HEAD^2^{commit}"]);
    return git(["diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"])
      .split("\0")
      .filter(Boolean);
  } catch {
    return null;
  }
}

function gitHere(args) {
  return childProcess.execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    cwd: ROOT,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    maxBuffer: 64 * 1024 * 1024,
  });
}

// One shard's results: its failed tests, the passed ones whose weight must change (weightNote(), at the runner's
// speed) and that speed. A failed test's time says nothing about its usual one: it gets no weight note.
function judge(runs, weights) {
  const speed = runSpeed(runs, weights);
  const stale = [];
  for (const run of runs) {
    const note =
      run.status === 0 &&
      weightNote(run.file, weights.get(run.file) ?? null, Number(run.seconds), speed);
    if (note) stale.push({ file: run.file, note });
  }
  return { failed: runs.filter((run) => run.status !== 0).map((run) => run.file), stale, speed };
}

// The seconds `files` should take on a usual runner, `jobs` at once: their weights (UNWEIGHTED for none) over the
// slots, never less than the heaviest (the kit shards' shape test plans each shard the same way).
function expectedSeconds(files, weights, jobs) {
  const each = files.map((file) => weights.get(file) ?? UNWEIGHTED);
  return Math.max(each.reduce((total, seconds) => total + seconds, 0) / jobs, ...each, 0);
}

// Scripts stay put. A changed test that can move does. Count a pin when it would start and break ties towards tooling.
// `serial`: the seconds each job's own steps take after its ordinary tests, one at a time while every slot waits.
function moves(tooling, scripts, entries, canMove, { changed = [], serial = {} } = {}) {
  const weights = new Map(entries.map(({ file, weight }) => [file, weight ?? UNWEIGHTED]));
  const moved = order(tooling, entries).filter((file) => changed.includes(file) && canMove(file));
  let kitLoad = SLOTS * (serial.tooling_tests ?? 0);
  let workflowLoad =
    SLOTS * (serial.workflows ?? 0) +
    [...scripts, ...moved].reduce((sum, file) => sum + weights.get(file), 0);
  for (const file of order(tooling, entries).filter((each) => !moved.includes(each))) {
    if (kitLoad > workflowLoad && canMove(file)) {
      moved.push(file);
      workflowLoad += weights.get(file);
    } else {
      kitLoad += weights.get(file);
    }
  }
  return moved;
}

const TOOLING = ["fork-kit/", "fork-ci/", ".github/scripts/fork-fleet-walls"];
// The tests both jobs run at once: ubuntu-24.04's cores. Fixed, because every job of a run must plan the same.
const SLOTS = 4;
// Usual seconds of each test a job runs in a step of its own after its ordinary ones. runOwn() warns when one is off;
// the secret scan's is not run by this runner, so nothing checks its number.
const SECRET_SCAN = ".github/scripts/fork-secret-scan.test.sh";
const SERIAL = {
  tooling_tests: {
    "fork-kit/heavy/tests/heavy.test.py": 95,
    "fork-kit/gh-apps/tests/root.test.py": 25,
    [SECRET_SCAN]: 230,
  },
  workflows: { ".github/scripts/fork-fleet.test.py": 55 },
};

function serialSeconds(entries, selected, secret) {
  const runs = ({ file }) =>
    file === SECRET_SCAN ? secret : selected === null || selected.has(file);
  const listed = new Set(entries.filter(runs).map(({ file }) => file));
  return Object.fromEntries(
    Object.entries(SERIAL).map(([job, tests]) => [
      job,
      Object.entries(tests).reduce((sum, [file, s]) => sum + (listed.has(file) ? s : 0), 0),
    ]),
  );
}

// Any ordinary tooling test can move, except one that declares a skip: what it skips depends on its job. The checkout
// and set-up of `workflows` hold all of `tooling_tests`' (fork-contracts.test.py), and an undeclared skip is red.
// A pull request that adds or changes such a test runs it in `workflows`, so it has passed there before it merges.
function plannedMoves(ordinary, entries, selected, secret) {
  const files = ordinary.filter((file) => !selected || selected.has(file));
  const changed = prChanges();
  if (changed === null && process.env.GITHUB_EVENT_NAME === "pull_request")
    throw new Error("Cannot read which tests this pull request changes. Re-run all jobs.");
  return moves(
    files.filter((file) => inPart(file, TOOLING)),
    files.filter((file) => !inPart(file, TOOLING)),
    entries,
    (file) => declarations(fs.readFileSync(path.join(ROOT, file), "utf8"), file).skips.length === 0,
    { changed: changed ?? [], serial: serialSeconds(entries, selected, secret) },
  );
}

// Changes owns the decision. Reproduce it from this checkout before starting any test.
function readSplit(to, parts, entries, present, selected, count) {
  const raw = process.env.FORK_CI_TEST_SPLIT;
  // The CI lane uses lane-* job ids and always runs the full original prefix sets.
  if (raw === undefined && !["workflows", "tooling_tests"].includes(to?.job)) return null;
  const fail = () => {
    throw new Error("Missing or inconsistent tooling split. Re-run all jobs in Fork tests.");
  };
  let split;
  try {
    split = JSON.parse(raw);
  } catch {
    fail();
  }
  const ordinary = entries
    .filter((e) => !e.runBy && present.includes(e.file))
    .map((e) => e.file)
    .sort();
  const expected = to?.job === "workflows" ? TOOLING.map((prefix) => "!" + prefix) : TOOLING;
  if (
    !to ||
    !["workflows", "tooling_tests"].includes(to.job) ||
    count !== 1 ||
    JSON.stringify(parts) !== JSON.stringify(expected) ||
    split?.v !== 1 ||
    split.run_id !== to.run_id ||
    split.sha !== headSha() ||
    !Number.isInteger(split.attempt) ||
    split.attempt < 1 ||
    split.attempt > to.run_attempt ||
    split.selection !== process.env.FORK_CI_TEST_SELECT ||
    !["fixed", "balanced"].includes(split.mode) ||
    typeof split.secret !== "boolean" ||
    !ordinary.length ||
    !Array.isArray(split.own) ||
    JSON.stringify(split.ordinary) !== JSON.stringify(ordinary) ||
    JSON.stringify(split.moved) !==
      JSON.stringify(
        split.mode === "fixed" ? [] : plannedMoves(ordinary, entries, selected, split.secret),
      )
  )
    fail();
  return split;
}

// A warning (null: none) when a shard took more than twice its expected time and over a minute more. Each weight is
// judged at the shard's own speed (runSpeed()), so a slowdown all its tests share (a slow runner, or a change that
// slows them all) is no stale weight: without this, only the job's time limit would show it. A runner can be slow,
// so it warns and does not fail.
function slowNote(files, weights, jobs, seconds) {
  const expected = expectedSeconds(files, weights, jobs);
  return seconds > 2 * expected && seconds - expected > 60
    ? `the tests here took ${Math.round(seconds)} s in all, ~${Math.round(expected)}s expected from their weights ` +
        `(${jobs} at once): a slowdown all of them share, which no weight shows; the job's time limit is next`
    : null;
}

function findTests(dir, root = ROOT) {
  const out = [];
  for (const entry of fs.readdirSync(path.join(root, dir), { withFileTypes: true })) {
    const rel = `${dir}/${entry.name}`;
    if (entry.isDirectory()) out.push(...findTests(rel, root));
    else if (TEST_FILE.test(entry.name)) out.push(rel);
  }
  return out.toSorted();
}

// Every test file under TEST_DIRS. A folder that is not there adds none: a listed test in it is then
// missing, which plan() reports (a failure once the tested history had it).
function presentTests(root = ROOT) {
  return TEST_DIRS.filter((dir) => fs.existsSync(path.join(root, dir))).flatMap((dir) =>
    findTests(dir, root),
  );
}

// `--run <test>` runs a test's declared own runs; with FORK_CI_TEST_RECORDS set (CI) each call records what ran.
// FORK_OWN: the fork's own tests (upstream's, in fork-tests.yml's `test` job, are not recorded).
const FORK_OWN = /^(?:fork-kit\/|fork-ci\/|\.github\/scripts\/fork-)\S*\.test\.\w+$/;
const THIS_WORKFLOW = ".github/workflows/fork-tests.yml";
const UNITTEST_SHIM = ".github/scripts/fork-ci-unittest.py";
// The node --test reporter each node test also reports to, which counts its tests (countTests()).
const NODE_COUNTS = ".github/scripts/fork-ci-node-counts.cjs";
// Every test's git: no auto maintenance or gc (a detached one took .git/objects/maintenance.lock while a test removed
// its scratch repo). GIT_TEMPLATE_DIR puts GIT_TEMPLATE's config into each repository a test makes, receive-pack's
// remotes too; QUIET_GIT, read from it, goes after the caller's GIT_CONFIG_* for any other repository. A checkout
// without it (the root job's sparse one, a test's copy of this runner) runs its tests without them.
const GIT_TEMPLATE = ".github/scripts/fork-ci-git-template";
const HAS_GIT_TEMPLATE = fs.existsSync(path.join(ROOT, GIT_TEMPLATE, "config"));
const QUIET_GIT = HAS_GIT_TEMPLATE
  ? gitTemplateConfig(fs.readFileSync(path.join(ROOT, GIT_TEMPLATE, "config"), "utf8"))
  : [];

// [[key, value]] of a git config of plain `[section]` and `key = value` lines (comments and blank lines skipped).
function gitTemplateConfig(text) {
  const out = [];
  let section = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (line === "" || line.startsWith("#") || line.startsWith(";")) continue;
    const head = /^\[([A-Za-z][\w-]*)\]$/.exec(line);
    const entry = /^([A-Za-z][\w-]*)\s*=\s*(\S+)$/.exec(line);
    if (head) section = head[1];
    else if (entry && section) out.push([`${section}.${entry[1]}`, entry[2]]);
    else throw new Error(`${GIT_TEMPLATE}/config: not a plain git config line: ${raw}`);
  }
  return out;
}

// A copy of `env` with the template and QUIET_GIT as GIT_CONFIG_KEY_n/VALUE_n after the caller's entries. A count git
// would refuse ("x", "1e1", "2.0") is not added to: its entries are replaced, so git does not reject the whole
// environment. Always a copy, with no template too: command() sets a test's TMPDIR on it, never on this runner's own.
function quietGit(env) {
  if (!HAS_GIT_TEMPLATE) return { ...env };
  const have = env.GIT_CONFIG_COUNT ?? "";
  const start = /^\d{1,6}$/.test(have) ? Number(have) : 0;
  const out = {
    ...env,
    GIT_TEMPLATE_DIR: path.join(ROOT, GIT_TEMPLATE),
    GIT_CONFIG_COUNT: String(start + QUIET_GIT.length),
  };
  QUIET_GIT.forEach(([key, value], i) => {
    out[`GIT_CONFIG_KEY_${start + i}`] = key;
    out[`GIT_CONFIG_VALUE_${start + i}`] = value;
  });
  return out;
}
// The listed tests another workflow or script runs (`run by` it in the list). Any other `run by` names fork-tests.yml:
// a fork test's own runs (recorded) or upstream's tests in its `test` job. This table, not a test's name, decides where
// a test may run, so a fork test named like upstream's cannot leave the records either. fork-contracts.test.py pins it.
const RUN_ELSEWHERE = {
  ".github/scripts/relay-state-output.test.cjs": "scripts/release-smoke.ts",
};
// Fork tests fork-tests.yml runs by a plain step with a gate of its own, so they leave no record: the secret scan's, which
// run only when the scanner's own files change and in the daily run. fork-contracts.test.py pins that step whole.
const PLAIN_STEP = new Set([SECRET_SCAN]);
const DECLARATION = /^\s*(?:#|\/\/)\s*fork-ci:(.*)$/;
// Only a test's own switches: a declaration cannot set PATH, NODE_OPTIONS, PYTHON* or LD_*.
const SWITCH = /^[A-Z][A-Z0-9_]*_TESTS=[\w./:-]*$/;
const RUN_FORM =
  '"fork-ci: run [as root] [with <NAME>_TESTS=value ...] [only <TestClass>[.<test_method>]]"';
const SKIP_FORM = '"fork-ci: may skip <test>"';
// A test's name as a record holds it: `Class.test_method` (Python; `module.Class.test_method` for a test of a module it
// loads), or the word after `skip ` (an ok-lines test).
const TEST_NAME = /^[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)*$/;

// Whether the list's `run by` for a listed test is allowed: fork-tests.yml (plan() checks it names an upstream test),
// or as RUN_ELSEWHERE says.
function elsewhereAllowed({ file, runBy }, elsewhere = RUN_ELSEWHERE) {
  return runBy === THIS_WORKFLOW || elsewhere[file] === runBy;
}

// A test's whole-line `fork-ci:` comments: RUN_FORM is an own run (made by `--run <test>`, it may skip no test);
// SKIP_FORM, one line per test, names a test its run in a part skips (it must skip exactly those). The forms are in
// .github/fork-ci-tests.txt. Returns { runs: [{ root, vars, only }], skips: [<test>], problems }.
function declarations(text, file = "") {
  const out = { runs: [], skips: [], problems: [] };
  for (const line of text.split("\n")) {
    const match = line.match(DECLARATION);
    if (!match) continue;
    const words = match[1].trim().split(/\s+/).filter(Boolean);
    const said = `${file}: "fork-ci:${match[1]}"`;
    if (words[0] === "may" || words[0] === "skips") {
      const ok = words.length === 3 && words[1] === "skip" && TEST_NAME.test(words[2]);
      if (!ok)
        out.problems.push(
          `${said}: expected ${SKIP_FORM} (one test: Class.test_method, or an ok-lines name)`,
        );
      else if (out.skips.includes(words[2]))
        out.problems.push(`${said}: ${words[2]} is named twice`);
      else out.skips.push(words[2]);
      continue;
    }
    if (words[0] !== "run") {
      out.problems.push(`${said}: expected ${RUN_FORM} or ${SKIP_FORM}`);
      continue;
    }
    const run = { root: false, vars: [], only: null };
    let i = 1;
    let bad = null;
    if (words[i] === "as" && words[i + 1] === "root") {
      run.root = true;
      i += 2;
    }
    if (words[i] === "with") {
      i += 1;
      while (i < words.length && SWITCH.test(words[i])) run.vars.push(words[i++]);
      if (run.vars.length === 0) bad = "`with` takes <NAME>_TESTS=value words";
    }
    if (!bad && words[i] === "only") {
      if (file.endsWith(".py") && /^[A-Z]\w*(?:\.[A-Za-z_]\w*)?$/.test(words[i + 1] ?? "")) {
        run.only = words[i + 1];
        i += 2;
      } else bad = "`only` takes one test class or one of its tests, in a Python test";
    }
    if (!bad && i < words.length) bad = `\`${words.slice(i).join(" ")}\` is not understood`;
    const names = run.vars.map((v) => v.split("=")[0]);
    if (!bad && new Set(names).size !== names.length) bad = "a switch comes twice";
    const overlap = (a, b) =>
      a === b || (a && b && (a.startsWith(`${b}.`) || b.startsWith(`${a}.`)));
    if (!bad && out.runs.some((other) => overlap(other.only, run.only)))
      bad = "two own runs of the same tests";
    if (bad) out.problems.push(`${said}: ${bad}; expected ${RUN_FORM}`);
    else out.runs.push(run);
  }
  return out;
}

// A listed test's own runs: those it declares, or, for a fork test the list says fork-tests.yml runs (so no part
// does), one plain run.
function ownRuns(entry, text) {
  const declared = declarations(text ?? "", entry.file);
  if (PLAIN_STEP.has(entry.file)) return declared;
  if (declared.runs.length === 0 && entry.runBy === THIS_WORKFLOW && FORK_OWN.test(entry.file))
    declared.runs.push({ root: false, vars: [], only: null });
  return declared;
}

// The fork's tooling tests, in list order: every listed present test a part runs, a fork test fork-tests.yml runs on
// its own (`--run`, or PLAIN_STEP). Not upstream's tests run by a plain step: they test the app
// and run on every run. fork-tooling-select.py picks a pull request's tests from these (`--tooling-tests`).
function toolingTests(entries, present) {
  return entries
    .filter(
      (entry) =>
        present.includes(entry.file) &&
        (!entry.runBy || (entry.runBy === THIS_WORKFLOW && FORK_OWN.test(entry.file))),
    )
    .map((entry) => entry.file);
}

// FORK_CI_TEST_SELECT: null (unset, empty or `all`: every test), else the set of test files that run (a JSON list).
// Anything else throws, so a broken value cannot quietly run fewer tests.
function readSelect(env = process.env) {
  const value = env.FORK_CI_TEST_SELECT ?? "";
  if (value === "" || value === "all") return null;
  let files;
  try {
    files = JSON.parse(value);
  } catch {
    files = null;
  }
  if (!Array.isArray(files) || !files.every((f) => typeof f === "string" && /^[^\s]+$/.test(f)))
    throw new Error(
      `FORK_CI_TEST_SELECT: expected "all" or a JSON list of test files, not ${JSON.stringify(value.slice(0, 80))}`,
    );
  return new Set(files);
}

// The test file a record key names (runKey()).
const keyFile = (key) => key.split(" ")[0];

// The name of a test's record: the test for its run in a part, `<test> --run [only <TestClass>[.<test_method>]]` for an own run.
function runKey(file, run = null) {
  return run ? `${file} --run${run.only ? ` only ${run.only}` : ""}` : file;
}

// Every record a run of fork-tests.yml must leave (fork-ci-result checks each): one for each listed present test a
// part runs (or should: a fork test with a `run by` elsewhereAllowed() refuses), and one for each own run of a test a
// part or fork-tests.yml runs.
function expectedKeys(entries, present, read) {
  const keys = [];
  for (const entry of entries) {
    if (!present.includes(entry.file)) continue;
    if (!entry.runBy || !elsewhereAllowed(entry)) keys.push(runKey(entry.file));
    if (!entry.runBy || entry.runBy === THIS_WORKFLOW)
      for (const run of ownRuns(entry, read(entry.file)).runs) keys.push(runKey(entry.file, run));
  }
  return keys.toSorted();
}

// The last line an ok-lines test prints on stdout when it reached its end: its own count of ok and skip lines.
const OK_LINES_END = /^all passed: (\d+) ok, (\d+) skipped$/;
const OK_LINES_FORM = '"all passed: <n> ok, <n> skipped"';

// The line fork-ci-unittest.py writes when the test file has ended: the tests its source defines that no run planned.
const isEnd = (u) =>
  Boolean(u) &&
  Object.keys(u).length === 1 &&
  Array.isArray(u.unloaded) &&
  u.unloaded.every((n) => typeof n === "string" && TEST_NAME.test(n));

// What a test ran, { format, tests, skipped, names, unloaded, failed, note }, or null (no count; tests null: none known
// to have run, `note` says why). `how`: the list's Python format (none: no count) and the own run's `only`. Python
// unittest: the shim's plan and counts per run, then its end line, whose `unloaded` tests count as skipped by name;
// node: its one line; else stdout's ok, FAIL and `skip <name>` lines, ending in OK_LINES_FORM with the same counts.
function countTests(file, stdout, stderr, lines = [], how = {}) {
  const ext = file.match(TEST_FILE)?.[1];
  const whole = (n) => Number.isInteger(n) && n >= 0;
  const none = (format, note) => ({
    format,
    tests: null,
    skipped: null,
    names: [],
    unloaded: [],
    failed: null,
    note,
  });
  const format = ext === "py" ? (how.format ?? null) : null;
  if (ext === "py" && format !== "unittest" && format !== "ok lines")
    return none(
      null,
      `its list entry declares no format for it ("unittest" or "ok lines"), so it cannot be read`,
    );
  const shimEnd = ext === "py" && isEnd(lines.at(-1)) ? lines.at(-1) : null;
  if (format === "ok lines") {
    if (lines.length !== 1 || !shimEnd)
      return none(
        "ok lines",
        lines.length === 0
          ? "it stopped before its end (a hard exit: fork-ci-unittest.py wrote no end line)"
          : `its list entry says it prints ok lines, but it ran unittest: remove "ok lines" there`,
      );
    if (shimEnd.unloaded.length)
      return none(
        "ok lines",
        `its list entry says it prints ok lines, but it defines unittest tests no run loaded ` +
          `(${shimEnd.unloaded.slice(0, 5).join(", ")}): run them, or remove "ok lines" there`,
      );
  }
  if (format === "unittest") {
    if (lines.length === 0)
      return none(
        "unittest",
        "fork-ci-unittest.py wrote no line: it stopped hard before its first unittest run (while it loads?) and " +
          `never reached its end; a Python test that prints ok lines says "ok lines" in its list entry, not "unittest"`,
      );
    const runs = [];
    const open = [];
    for (const u of shimEnd ? lines.slice(0, -1) : lines) {
      if (u && Object.keys(u).length === 1 && whole(u.plan)) open.push(u.plan);
      else if (
        u &&
        whole(u.tests) &&
        whole(u.failed) &&
        Array.isArray(u.skipped) &&
        u.skipped.every((n) => typeof n === "string") &&
        open.length &&
        open.pop() === u.tests
      )
        runs.push(u);
      else return null;
    }
    if (open.length)
      return none(
        "unittest",
        `a unittest run of ${open.at(-1)} tests started but never ended (an exit before its end)`,
      );
    if (!shimEnd)
      return none(
        "unittest",
        "its unittest runs ended, but the file never reached its end (a hard exit after them)",
      );
    if (runs.length === 0)
      return none(
        "unittest",
        "it started no unittest run (an exit before unittest.main?); a Python test that prints ok lines says " +
          `"ok lines" in its list entry, not "unittest"`,
      );
    // An own run's `only`: one class (its tests and its nested classes' count), or one test (that test only).
    const unloaded = how.only
      ? shimEnd.unloaded.filter((n) => n === how.only || n.startsWith(`${how.only}.`))
      : shimEnd.unloaded;
    const names = [...runs.flatMap((u) => u.skipped), ...unloaded];
    return {
      format: "unittest",
      tests: runs.reduce((sum, u) => sum + u.tests, 0) + unloaded.length,
      skipped: names.length,
      names,
      unloaded,
      failed: runs.reduce((sum, u) => sum + u.failed, 0),
      note: null,
    };
  }
  if (ext === "cjs" || ext === "mjs" || ext === "js") {
    const [n, ...more] = lines;
    const keys = ["tests", "skipped", "failed", "started", "stopped"];
    if (
      more.length ||
      !n ||
      !keys.every((key) => whole(n[key])) ||
      typeof n.file_test !== "boolean"
    )
      return null;
    if (n.file_test)
      return none(
        "node",
        "node reported only the file itself as a test (no test of its own: none, a return at its top, or an exit " +
          "before its tests reported)",
      );
    if (n.stopped || n.started !== n.tests)
      return none("node", `${n.started} tests started and ${n.tests} ended (an exit half-way)`);
    return {
      format: "node",
      tests: n.tests,
      skipped: n.skipped,
      names: [],
      unloaded: [],
      failed: n.failed,
      note: null,
    };
  }
  const passed = stdout.match(/^ok\s/gm)?.length ?? 0;
  const failed = stdout.match(/^FAIL\s/gm)?.length ?? 0;
  const names = [...stdout.matchAll(/^skip\s+(\S+)/gm)].map((m) => m[1]);
  if (passed + failed + names.length === 0) return null;
  const end = stdout
    .split("\n")
    .filter((line) => line.trim() !== "")
    .at(-1)
    ?.match(OK_LINES_END);
  let note = null;
  if (failed === 0 && !end)
    note = `its stdout does not end in ${OK_LINES_FORM}, so it may have stopped before its end`;
  else if (failed === 0 && (Number(end[1]) !== passed || Number(end[2]) !== names.length))
    note =
      `it says ${end[1]} ok, ${end[2]} skipped, but its stdout has ${passed} ok and ${names.length} skip lines ` +
      `(a child's lines in its output?)`;
  return {
    format: "ok lines",
    tests: note ? null : passed + failed + names.length,
    skipped: names.length,
    names,
    unloaded: [],
    failed,
    note,
  };
}

// Why one record does not prove its tests ran ([]: it does): a failure, no count, no test run that was not skipped, a
// skip without a name, or skips other than exactly those `allowed` names (an own run: none). Tight both ways: a skip
// not declared is red, and so is a declared one that ran (remove its line), so a declaration never covers another.
function recordProblems(record) {
  const problems = [];
  const name = record.key;
  if (record.status !== 0)
    problems.push(
      record.timed_out
        ? `${name} timed out after ${record.timed_out} s`
        : `${name} failed (exit ${record.status})`,
    );
  if (record.tests === null)
    problems.push(
      `${name}: its output shows no test count${record.note ? ` (${record.note})` : ""}, so no test is known to ` +
        `have run`,
    );
  else {
    const skipped = record.skipped_tests ?? [];
    const allowed = record.allowed ?? [];
    if (record.tests - record.skipped <= 0)
      problems.push(`${name} ran no test (${record.tests} found, ${record.skipped} skipped)`);
    if (skipped.length !== record.skipped || new Set(skipped).size !== skipped.length)
      problems.push(
        `${name} skipped ${record.skipped} tests, ${new Set(skipped).size} of them by a name of their own: every ` +
          `skip must name its test, once`,
      );
    const extra = [...new Set(skipped)].filter((test) => !allowed.includes(test));
    const unloaded = extra.filter((test) => (record.unloaded ?? []).includes(test));
    if (extra.length)
      problems.push(
        `${name} skipped ${extra.join(", ")}, which it does not declare` +
          (unloaded.length
            ? ` (${unloaded.join(", ")}: defined in its source, but no unittest run loaded ` +
              `${unloaded.length > 1 ? "them" : "it"}: a class defined only under a condition, a load_tests ` +
              `that leaves ${unloaded.length > 1 ? "them" : "it"} out, or a mixin of such a class? If one is no test ` +
              `(a test* method of a mixin no loaded class uses, or of a class a del removed), give it a name ` +
              `that does not start with "test")`
            : "") +
          `: run ${extra.length > 1 ? "them" : "it"} ` +
          `(a switch the test declares in a ${RUN_FORM} line) or, if ${extra.length > 1 ? "they" : "it"} cannot ` +
          `run here, declare ${SKIP_FORM} for each (a part run only)`,
      );
    const ran = allowed.filter((test) => !skipped.includes(test));
    if (ran.length)
      problems.push(
        `${name} declares ${SKIP_FORM} for ${ran.join(", ")}, which did not skip: remove ${ran.length > 1 ? "those lines" : "that line"}`,
      );
    if (record.failed > 0) problems.push(`${name}: ${record.failed} failed`);
  }
  return problems;
}

// `allowed`: the tests the run may and must skip, from the test's declarations (the plan), never from what ran.
// `format`: a Python test's, as the list declares it (readList(); none: no count).
function record(key, file, run, result, allowed, format = null) {
  const counts = countTests(file, result.stdout ?? "", result.stderr ?? "", result.unittest ?? [], {
    format,
    only: run?.only ?? null,
  });
  return {
    key,
    test: file,
    own: run !== null,
    root: run?.root ?? false,
    vars: run?.vars ?? [],
    only: run?.only ?? null,
    status: result.status,
    // The limit in seconds a test was stopped at (status null), else null.
    timed_out: result.timed_out ?? null,
    seconds: Number(result.seconds),
    format: counts?.format ?? null,
    tests: counts?.tests ?? null,
    skipped: counts?.skipped ?? null,
    skipped_tests: counts?.names ?? [],
    // Of those, the tests the file defines that it never loaded (no run planned them).
    unloaded: counts?.unloaded ?? [],
    failed: counts?.failed ?? null,
    note: counts?.note ?? null,
    allowed: [...allowed].toSorted(),
  };
}

// The records folder of this call (null: none written), from FORK_CI_TEST_RECORDS, with the run and job they belong
// to; with the folder set, a missing GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT or GITHUB_JOB throws.
function recordsTo(env = process.env) {
  const dir = env.FORK_CI_TEST_RECORDS ?? "";
  if (dir === "") return null;
  for (const name of ["GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"])
    if (!/^[\w-]+$/.test(env[name] ?? ""))
      throw new Error(
        `FORK_CI_TEST_RECORDS is set but ${name} is not: the records cannot be keyed`,
      );
  return {
    dir,
    run_id: env.GITHUB_RUN_ID,
    run_attempt: Number(env.GITHUB_RUN_ATTEMPT),
    job: env.GITHUB_JOB,
  };
}

// Writes one call's records file; never over an existing one (a second call of the same part in a job fails).
function writeRecords(to, name, body) {
  fs.mkdirSync(to.dir, { recursive: true });
  const file = path.join(to.dir, `${name.replace(/[^\w.-]+/g, "_")}.json`);
  fs.writeFileSync(
    file,
    JSON.stringify(
      { v: 1, run_id: to.run_id, run_attempt: to.run_attempt, job: to.job, ...body },
      null,
      1,
    ) + "\n",
    { flag: "wx" },
  );
  return file;
}

function headSha() {
  try {
    return git(["rev-parse", "HEAD"]);
  } catch {
    return null;
  }
}

function git(args) {
  return childProcess.execFileSync("git", args, { cwd: ROOT, encoding: "utf8" }).trim();
}

// A shallow checkout first fetches the full history of HEAD, trees only.
function everInHistory(file) {
  if (git(["rev-parse", "--is-shallow-repository"]) === "true")
    git([
      "fetch",
      "--quiet",
      "--no-tags",
      "--filter=blob:none",
      "--unshallow",
      "origin",
      git(["rev-parse", "HEAD"]),
    ]);
  return git(["log", "-1", "--format=%h", "HEAD", "--", file]) !== "";
}

function readFile(file) {
  try {
    return fs.readFileSync(path.join(ROOT, file), "utf8");
  } catch (error) {
    if (error.code === "ENOENT") return null;
    throw error;
  }
}

// Calls start(item) for every item, at most `jobs` at once, each as soon as a slot is free.
// start returns a promise; the results come back in the items' order.
async function runAll(items, jobs, start) {
  const results = new Array(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const index = next++;
      results[index] = await start(items[index]);
    }
  }
  await Promise.all(Array.from({ length: Math.max(1, Math.min(jobs, items.length)) }, worker));
  return results;
}

function jobCount(env = process.env) {
  const jobs = Number(env.FORK_CI_TEST_JOBS);
  return Number.isInteger(jobs) && jobs > 0 ? jobs : os.availableParallelism();
}

// A test's command: by extension (RUNNER), Python through UNITTEST_SHIM writing to `counts`; an own run (ownRuns())
// with -I -B and its class, as root under `sudo -n env` (which keeps no environment, so switches, GITHUB_ACTIONS and
// the counts file go on its line). The caller's records folder and counts file never reach the test: a test of this
// runner must not write into them. `tmp`: the test's TMPDIR (not as root: this user could not remove root's files).
function command(file, run = null, env = process.env, counts = null, tmp = null) {
  const childEnv = quietGit(env);
  if (tmp && !run?.root) childEnv.TMPDIR = tmp;
  delete childEnv.FORK_CI_TEST_RECORDS;
  delete childEnv.FORK_CI_TEST_SPLIT;
  delete childEnv.FORK_CI_TEST_COUNTS;
  // A runner run by node --test (its own tests) must not hand that on: node would report to it, not to the reporters.
  delete childEnv.NODE_TEST_CONTEXT;
  const py = file.endsWith(".py");
  // A Python test runs through fork-ci-unittest.py, which counts each of its tests (countTests()) into `counts`.
  // A node test also reports to fork-ci-node-counts.cjs, which counts its tests into `counts`; its log shows spec.
  const node = RUNNER[file.match(TEST_FILE)[1]][0] === "node";
  const shim = py
    ? [UNITTEST_SHIM]
    : node && counts
      ? [
          "--test-reporter=spec",
          "--test-reporter-destination=stdout",
          `--test-reporter=./${NODE_COUNTS}`,
          `--test-reporter-destination=${counts}`,
        ]
      : [];
  const count = py && counts ? [`FORK_CI_TEST_COUNTS=${counts}`] : [];
  if (py && counts) childEnv.FORK_CI_TEST_COUNTS = counts;
  if (!run) return { argv: [...RUNNER[file.match(TEST_FILE)[1]], ...shim, file], env: childEnv };
  const base = py ? ["python3", "-I", "-B"] : RUNNER[file.match(TEST_FILE)[1]];
  const argv = [...base, ...shim, file, ...(run.only ? ["-v", run.only] : [])];
  if (run.root) {
    const pass = env.GITHUB_ACTIONS === undefined ? [] : [`GITHUB_ACTIONS=${env.GITHUB_ACTIONS}`];
    const git = Object.entries(quietGit({})).map(([k, v]) => `${k}=${v}`);
    return {
      argv: ["sudo", "-n", "env", ...run.vars, ...pass, ...git, ...count, ...argv],
      env: childEnv,
    };
  }
  for (const word of run.vars) {
    const at = word.indexOf("=");
    childEnv[word.slice(0, at)] = word.slice(at + 1);
  }
  return { argv, env: childEnv };
}

// How an own run is named in the log.
function runLabel(run) {
  return [
    run.root && "as root",
    run.vars.length && `with ${run.vars.join(" ")}`,
    run.only && `only ${run.only}`,
  ]
    .filter(Boolean)
    .join(" ");
}

// The lines a test's counter (fork-ci-unittest.py, fork-ci-node-counts.cjs) wrote to `file` (a line that is not JSON
// is null: countTests() then counts nothing).
function readCounts(file) {
  let text = "";
  try {
    text = fs.readFileSync(file, "utf8");
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  return text
    .split("\n")
    .filter(Boolean)
    .map((line) => {
      try {
        return JSON.parse(line);
      } catch {
        return null;
      }
    });
}

// The names of the tests a Python file's unittest runs failed, from fork-ci-unittest.py's lines (null for a class or
// module fixture's failure), in order; null when a run line has no names (a shim from before them, or no run).
function failedTestNames(lines) {
  const runs = lines.filter((u) => u && Number.isInteger(u.tests));
  if (runs.length === 0 || !runs.every((u) => Array.isArray(u.failed_names))) return null;
  const names = runs.flatMap((u) => u.failed_names);
  return names.every((n) => n === null || typeof n === "string") ? names : null;
}

// The failure annotation's end naming a unittest file's failed tests (": T.test_a, T.test_b and 3 more"), so a reader
// of the run's annotations (the gardener's flakes check) knows which tests failed; "" when none is named.
const NAMED_FAILURES = 10;
function namedFailures(lines) {
  const names = [...new Set((failedTestNames(lines) ?? []).filter(Boolean))];
  if (names.length === 0) return "";
  const more = names.length - NAMED_FAILURES;
  return `: ${names.slice(0, NAMED_FAILURES).join(", ")}${more > 0 ? ` and ${more} more` : ""}`;
}

// The last lines of a test's output a failure repeats outside its group (GitHub shows a group folded), each cut to
// TAIL_WIDTH, between stop-commands markers so a test's own `::error` line there is not a second annotation.
const TAIL_LINES = 20;
const TAIL_WIDTH = 500;
function tailText(text) {
  const tail = text.trimEnd().split("\n").slice(-TAIL_LINES);
  const token = `fork-ci-tail-${crypto.randomUUID()}`;
  const lines = tail.map((line) =>
    line.length > TAIL_WIDTH ? `${line.slice(0, TAIL_WIDTH)}...` : line,
  );
  return {
    count: tail.length,
    text: `::stop-commands::${token}\n${lines.join("\n")}\n::${token}::`,
  };
}
// Each test runs in its own process group (detached), so its limit stops what it started too. Those groups are not
// in this script's group, so a stop of this script (Ctrl-C, a cancel) passes on to them.
const groups = new Set();
let passingStops = false;
function passStopsOn() {
  if (passingStops) return;
  passingStops = true;
  for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"])
    process.once(sig, () => {
      for (const pid of groups) signalGroup(pid, "SIGTERM");
      process.kill(process.pid, sig);
    });
}
function signalGroup(pid, sig) {
  try {
    process.kill(-pid, sig);
    return true;
  } catch {
    return false;
  }
}
// After a test's time limit: SIGTERM, then SIGKILL this long after, then the test counts as ended this long after that
// even if it has not (a process as root this user cannot signal).
const KILL_GRACE_MS = 5000;

// Runs one test file (`run`: one of its own runs), its output shown as one group when it ends and each stream kept
// (countTests()), with its counts (`unittest`, readCounts()) from a file in a new folder made here (so a run as root
// adds to a file this user owns) that also holds its TMPDIR, then removed with what the test left there.
// `limit`: seconds (fileLimit()) after which the test is stopped and fails as timed out; none without one.
function runTest(file, run = null, { limit = null } = {}) {
  const countsDir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-ci-counts-"));
  const counts = path.join(countsDir, "counts.jsonl");
  fs.writeFileSync(counts, "", { flag: "wx", mode: 0o644 });
  const tmp = path.join(countsDir, "tmp");
  fs.mkdirSync(tmp, { mode: 0o700 });
  const { argv, env } = command(file, run, process.env, counts, tmp);
  const [cmd, ...args] = argv;
  const started = Date.now();
  return new Promise((resolve) => {
    passStopsOn();
    const child = childProcess.spawn(cmd, args, {
      cwd: ROOT,
      env,
      stdio: ["ignore", "pipe", "pipe"],
      detached: true,
    });
    if (child.pid) groups.add(child.pid);
    const output = [];
    const stdout = [];
    const stderr = [];
    child.stdout.on("data", (chunk) => {
      output.push(chunk);
      stdout.push(chunk);
    });
    child.stderr.on("data", (chunk) => {
      output.push(chunk);
      stderr.push(chunk);
    });
    let ended = false;
    let timedOut = false;
    const timers = [];
    const done = (status, signal) => {
      if (ended) return;
      ended = true;
      groups.delete(child.pid);
      for (const timer of timers) clearTimeout(timer);
      // Stop reading pipes a left-behind process still holds, so they do not keep this script alive.
      child.stdout.destroy();
      child.stderr.destroy();
      if (timedOut) child.unref(); // a process it could not stop must not keep this script alive either
      const seconds = ((Date.now() - started) / 1000).toFixed(1);
      const label = run ? ` --run ${runLabel(run)}`.trimEnd() : "";
      const text = Buffer.concat(output);
      process.stdout.write(`::group::${file}${label} (${seconds} s)\n`);
      process.stdout.write(text);
      process.stdout.write("\n::endgroup::\n");
      if (timedOut) status = null;
      const unittest = readCounts(counts);
      if (status !== 0) {
        const why = timedOut ? `timed out after ${limit} s` : `failed (exit ${status ?? signal})`;
        console.log(`::error file=${file}::${file}${label} ${why}${namedFailures(unittest)}`);
        const tail = tailText(text.toString("utf8"));
        console.log(`Last ${tail.count} line(s) of ${file}${label}:\n${tail.text}`);
      }
      try {
        fs.rmSync(countsDir, { recursive: true, force: true });
      } catch (error) {
        console.log(`::warning file=${file}::${file} left ${countsDir}: ${error.message}`);
      }
      resolve({
        file,
        status,
        timed_out: timedOut ? limit : null,
        seconds,
        stdout: Buffer.concat(stdout).toString("utf8"),
        stderr: Buffer.concat(stderr).toString("utf8"),
        unittest,
      });
    };
    child.on("error", (error) => {
      output.push(Buffer.from(`cannot start ${cmd}: ${error.message}\n`));
      done(null, "spawn error");
    });
    child.on("close", done);
    // A process the test left behind may hold the pipes open: the test is done when it exits.
    child.on("exit", (status, signal) => setTimeout(() => done(status, signal), 5000).unref());
    // A test that never ends (a thread, a child or a read that waits for ever) is stopped at its limit and fails.
    // The whole group (a process as root in it this user cannot signal: the test's own process at least).
    const stop = (sig) => {
      if (!signalGroup(child.pid, sig))
        try {
          child.kill(sig);
        } catch {}
    };
    if (limit !== null)
      timers.push(
        setTimeout(() => {
          timedOut = true;
          output.push(
            Buffer.from(
              `\nfork-ci-tests: ${file} did not end within ${limit} s: stopping it (SIGTERM, then SIGKILL)\n`,
            ),
          );
          stop("SIGTERM");
          timers.push(setTimeout(() => stop("SIGKILL"), KILL_GRACE_MS));
          timers.push(setTimeout(() => done(null, "timeout"), 2 * KILL_GRACE_MS));
        }, limit * 1000),
      );
  });
}

// `--run <test>`: the test's own runs (ownRuns()), one after another, each recorded. Only a listed, present test the
// list says a part or fork-tests.yml runs, with at least one own run, and no `fork-ci:` line it cannot read.
async function runOwn(args, { runTest: run = runTest } = {}) {
  const to = recordsTo();
  const [file, ...extra] = args;
  const entry = readEntries().find((e) => e.file === file);
  const text = file ? readFile(file) : null;
  let why = null;
  if (!file || extra.length) why = "--run takes one listed test";
  else if (!entry) why = `${file} is not listed (${LIST}, or its entry file ${entryFile(file)})`;
  else if (text === null) why = `${file} is not present`;
  else if (entry.runBy && entry.runBy !== THIS_WORKFLOW)
    why = `${LIST} says ${entry.runBy} runs ${file}`;
  const own = why ? null : ownRuns(entry, text);
  if (own && own.problems.length) why = own.problems.join("; ");
  else if (own && own.runs.length === 0)
    why = `${file} declares no own run (${RUN_FORM}); a part runs it`;
  if (why) {
    console.log(`::error::${why}`);
    process.exitCode = 1;
    return;
  }
  // Not among a pull request's affected tests: an empty record (fork-ci-result then wants none of its runs).
  const selected = readSelect();
  if (selected && !selected.has(file)) {
    console.log(
      `::notice::${file}: not affected by this pull request, not run (the full suite runs it on main)`,
    );
    if (to)
      writeRecords(to, `run-${file}`, {
        sha: headSha(),
        call: { run: file },
        all: null,
        owed: [],
        results: [],
      });
    return;
  }
  const results = [];
  for (const how of own.runs) {
    const result = await run(file, how, { limit: fileLimit(entry.weight) });
    results.push(record(runKey(file, how), file, how, result, [], entry.format));
  }
  const usual = Object.values(SERIAL).find((tests) => tests[file])?.[file] ?? null;
  const took = results.reduce((sum, r) => sum + Number(r.seconds), 0);
  const note = results.every((r) => r.status === 0) && weightNote(file, usual, took);
  if (note)
    console.log(`::warning file=${file}::its own step ${note} (SERIAL in fork-ci-tests.cjs)`);
  let failed = results.filter((r) => r.status !== 0).length;
  if (to) {
    // A failed run has its error already; the others' problems fail the call here, before fork-ci-result.
    for (const r of results.filter((each) => each.status === 0))
      for (const problem of recordProblems(r)) {
        failed += 1;
        console.log(`::error file=${file}::${problem}`);
      }
    writeRecords(to, `run-${file}`, {
      sha: headSha(),
      call: { run: file },
      all: null,
      owed: results.map((r) => r.key),
      results,
    });
  }
  const summary = process.env.GITHUB_STEP_SUMMARY;
  if (summary)
    fs.appendFileSync(
      summary,
      [
        `### Fork test own runs (${file})`,
        "",
        "| Run | Result | Tests | Skipped | Time |",
        "| --- | --- | --- | --- | --- |",
        ...results.map(
          (r) =>
            `| \`${r.key}\` | ${r.status === 0 ? "passed" : "**failed**"} | ${r.tests ?? "?"} | ${r.skipped ?? "?"} | ${r.seconds} s |`,
        ),
        "",
      ].join("\n") + "\n",
    );
  if (failed) process.exitCode = 1;
}

// Quarantine, LOG ONLY: for a failed test a live entry of QUARANTINE_DIR names (one file per entry, format in its
// README.md), the runner says and records whether quarantine would excuse it. It never turns a failure into a pass:
// blocking less needs the record check in fork-tests.yml to read the verdict.
const QUARANTINE_DIR = ".github/fork-quarantine";
const QUARANTINE_HOURS = 48;
const QUARANTINE_MIN_AGE_DAYS = 7;
const QUARANTINE_KEYS = ["issue", "name", "since", "test", "until"];
const ISO_TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?Z$/;
// How far a `since` may lie ahead of the runner's clock (clock drift), so no entry can push its own end out.
const QUARANTINE_SKEW_MS = 10 * 60 * 1000;

// The ledger at `nowMs`: its live entries, the expired ones (a warning: remove them), and its problems (each fails
// the part: an entry that cannot be read is a mistake in the pull request that adds it). No folder: no entries.
function readQuarantine(nowMs, { root = ROOT, listed = [] } = {}) {
  const out = { live: [], expired: [], problems: [] };
  let names;
  try {
    names = fs.readdirSync(path.join(root, QUARANTINE_DIR)).toSorted();
  } catch (error) {
    if (error.code === "ENOENT") return out;
    throw error;
  }
  const unittest = new Map(listed.map((entry) => [entry.file, entry.format === "unittest"]));
  for (const base of names) {
    const file = `${QUARANTINE_DIR}/${base}`;
    if (base === "README.md") continue;
    const bad = (why) => out.problems.push({ file, why });
    if (!base.endsWith(".json")) {
      bad("not a .json entry (only entries and README.md belong in this folder)");
      continue;
    }
    let entry;
    try {
      entry = JSON.parse(fs.readFileSync(path.join(root, file), "utf8"));
    } catch (error) {
      bad(`cannot be read as JSON (${error.message})`);
      continue;
    }
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      bad("is not a JSON object");
      continue;
    }
    const keys = Object.keys(entry).toSorted();
    if (keys.join() !== QUARANTINE_KEYS.join()) {
      bad(
        `must have exactly the keys ${QUARANTINE_KEYS.join(", ")} (it has ${keys.join(", ") || "none"})`,
      );
      continue;
    }
    const { test, name, issue, since, until } = entry;
    if (typeof test !== "string" || !unittest.get(test)) {
      bad(`"test" ${JSON.stringify(test)} is no Python test listed in ${LIST} as "unittest"`);
      continue;
    }
    if (typeof name !== "string" || !TEST_NAME.test(name)) {
      bad(
        `"name" ${JSON.stringify(name)} is no test name (Class.test_name, as the failed run names it)`,
      );
      continue;
    }
    if (!Number.isSafeInteger(issue) || issue <= 0) {
      bad(
        `"issue" must be the number of the issue that tracks the fix (it is ${JSON.stringify(issue)})`,
      );
      continue;
    }
    const times = [since, until].map((t) =>
      typeof t === "string" && ISO_TIME.test(t) ? Date.parse(t) : NaN,
    );
    if (!times.every(Number.isFinite)) {
      bad(`"since" and "until" must be UTC times like 2026-11-30T12:00:00Z`);
      continue;
    }
    const [from, to] = times;
    if (to <= from || to - from > QUARANTINE_HOURS * 3600 * 1000) {
      bad(`"until" must come after "since", by at most ${QUARANTINE_HOURS} h`);
      continue;
    }
    if (from > nowMs + QUARANTINE_SKEW_MS) {
      bad(`"since" ${since} lies in the future`);
      continue;
    }
    (to > nowMs ? out.live : out.expired).push({ file, test, name, issue, since, until });
  }
  return out;
}

// Whether `name` (Class.test_x) is defined in `file` as it was QUARANTINE_MIN_AGE_DAYS ago on the first-parent line
// (on a pull request's merge commit: its base), so a new test, or a new test in an old file, is never quarantined.
// Any doubt (no such commit, no file, a git error) is false.
function quarantineOldEnough(file, name, nowMs, gitRun = git) {
  try {
    if (gitRun(["rev-parse", "--is-shallow-repository"]) === "true")
      gitRun([
        "fetch",
        "--quiet",
        "--no-tags",
        "--filter=blob:none",
        "--unshallow",
        "origin",
        gitRun(["rev-parse", "HEAD"]),
      ]);
    const before = Math.floor(nowMs / 1000) - QUARANTINE_MIN_AGE_DAYS * 24 * 3600;
    const old = gitRun(["rev-list", "-1", "--first-parent", `--before=${before}`, "HEAD"]);
    if (!/^[0-9a-f]{40,64}$/.test(old)) return false;
    const text = gitRun(["show", `${old}:${file}`]);
    return definesMethod(text, name);
  } catch {
    return false;
  }
}

// Whether Python source `text` defines `name`'s method (Class.test_x, maybe with a module prefix) in the body of
// that class: from its `class` line to the next non-blank line indented no deeper. Anything else is false.
function definesMethod(text, name) {
  const parts = name.split(".");
  if (parts.length < 2) return false;
  const [cls, method] = parts.slice(-2);
  if (![cls, method].every((part) => /^\w+$/.test(part))) return false;
  const lines = text.split("\n");
  const indent = (line) => line.length - line.trimStart().length;
  for (let i = 0; i < lines.length; i++) {
    if (!new RegExp(`^\\s*class\\s+${cls}\\s*[(:]`).test(lines[i])) continue;
    const top = indent(lines[i]);
    for (let j = i + 1; j < lines.length; j++) {
      if (lines[j].trim() === "") continue;
      if (indent(lines[j]) <= top) break;
      if (new RegExp(`^\\s*(?:async\\s+)?def\\s+${method}\\s*\\(`).test(lines[j])) return true;
    }
  }
  return false;
}

// The quarantine verdict on one finished test (null: it passed, or no live entry names its file):
// {excused, why, entries}. Excused only when every failed test of the file has a live entry, the file failed
// through its tests alone (each failure named, none in a class or module fixture, no time-out), the pull request
// changes neither the test nor any of those entries (null `changes`: unknown, so still blocks), and each test is old.
function quarantineVerdict(run, counts, live, { changes = null, oldEnough = () => false } = {}) {
  if (run.status === 0) return null;
  const mine = live.filter((entry) => entry.test === run.file);
  if (mine.length === 0) return null;
  const no = (why) => ({ excused: false, why, entries: mine.map((entry) => entry.file) });
  if (run.timed_out) return no(`it timed out after ${run.timed_out} s: no failed test to match`);
  const names = counts?.failedNames ?? null;
  if (!Array.isArray(names) || !Number.isInteger(counts?.failed) || counts.failed === 0)
    return no(`it failed outside its tests (exit ${run.status}): no failed test to match`);
  if (names.length !== counts.failed || names.some((n) => typeof n !== "string"))
    return no("a class or module fixture failed, not a single test");
  const used = [];
  const open = [...new Set(names)].filter((n) => {
    const entry = mine.find((each) => each.name === n);
    if (entry && !used.includes(entry)) used.push(entry);
    return !entry;
  });
  if (open.length) return no(`not quarantined: ${open.join(", ")}`);
  const files = used.map((entry) => entry.file);
  if (!Array.isArray(changes))
    return {
      excused: false,
      why: "cannot tell what this change touches (not a pull_request run, or its merge commit cannot be read)",
      entries: files,
    };
  if (changes.includes(run.file))
    return { excused: false, why: "this pull request changes the test", entries: files };
  const changed = files.filter((file) => changes.includes(file));
  if (changed.length)
    return {
      excused: false,
      why: `this pull request adds or changes ${changed.join(", ")} (an entry counts once it is on the base)`,
      entries: files,
    };
  const young = used
    .filter((entry) => !oldEnough(entry.test, entry.name))
    .map((entry) => entry.name);
  if (young.length)
    return {
      excused: false,
      why: `not ${QUARANTINE_MIN_AGE_DAYS} days old on the base (or its age is unknown): ${young.join(", ")}`,
      entries: files,
    };
  const until = used.map((entry) => entry.until).toSorted()[0];
  const issues = [...new Set(used.map((entry) => `#${entry.issue}`))].join(", ");
  return {
    excused: true,
    why: `every failed test is quarantined until ${until} (${issues})`,
    entries: files,
  };
}

// `runTest`, `now` and `changes` are the real ones unless a test hands in fakes (a shard's time, its slow warning, the
// paths a pull request changes, for the quarantine verdict).
async function main(
  parts = process.argv.slice(2),
  {
    runTest: run = runTest,
    now = Date.now,
    changes: readChanges = prChanges,
    oldEnough = quarantineOldEnough,
  } = {},
) {
  if (parts[0] === "--run") return runOwn(parts.slice(1), { runTest: run });
  if (parts[0] === "--tooling-tests") {
    for (const file of toolingTests(readEntries(), presentTests())) console.log(file);
    return;
  }
  const to = recordsTo();
  const { index, count } = readShard();
  const listed = readEntries();
  const selected = readSelect();
  if (parts[0] === "--partition") {
    const { tests, ordinary, balance, secret } = JSON.parse(fs.readFileSync(0, "utf8"));
    const own = expectedKeys(listed, tests, readFile).filter((key) => key.includes(" "));
    const moved = balance ? plannedMoves(ordinary, listed, selected, secret) : [];
    console.log(JSON.stringify({ own, moved }));
    return;
  }
  const everyPresent = presentTests();
  const split = readSplit(to, parts, listed, everyPresent, selected, count);
  const moved = new Set(split?.moved);
  const belongs = (file) => inPart(file, parts) !== moved.has(file);
  const entries = listed.filter((entry) => belongs(entry.file));
  const present = everyPresent.filter(belongs);
  const result = plan(entries, present, everInHistory, readFile);
  const weight = new Map(entries.map((entry) => [entry.file, entry.weight]));
  const rows = [];
  let failed =
    result.unlisted.length + result.deleted.length + result.noRunner.length + result.notRun.length;
  // A `fork-ci:` line that cannot be read fails the part the test is in (every shard of it).
  const declared = new Map(
    entries
      .filter((entry) => present.includes(entry.file))
      .map((entry) => [entry.file, declarations(readFile(entry.file) ?? "", entry.file)]),
  );
  for (const [file, { problems }] of declared)
    for (const problem of problems) {
      failed += 1;
      console.log(`::error file=${file}::${problem}`);
    }
  // A pull request's selection: only its affected tests run, the shards split those. Each part still checks the
  // whole list above (unlisted, deleted, no runner), selected or not.
  const mine = shard(
    selected ? result.run.filter((file) => selected.has(file)) : result.run,
    entries,
    index,
    count,
  );
  const jobs = jobCount();
  const started = now();
  // The ledger at the part's start (one clock read: `now` also times the part).
  const ledgerAt = started;
  const ledger = readQuarantine(ledgerAt, { listed });
  for (const { file, why } of ledger.problems) {
    failed += 1;
    console.log(`::error file=${file}::quarantine entry ${file} ${why}`);
  }
  for (const entry of ledger.expired.filter((each) => belongs(each.test)))
    console.log(
      `::warning file=${entry.file}::quarantine entry ${entry.file} (${entry.test} ${entry.name}) ended at ` +
        `${entry.until}: remove it`,
    );
  const limits = new Map(mine.map((file) => [file, fileLimit(weight.get(file))]));
  const runs = await runAll(order(mine, entries), jobs, (file) =>
    run(file, null, { limit: limits.get(file) }),
  );
  const seconds = (now() - started) / 1000;
  const judged = judge(runs, weight);
  const { speed } = judged;
  const stale = judged.stale.map(({ note }) => note);
  const formats = new Map(listed.map((entry) => [entry.file, entry.format]));
  const quarantined = runs.filter(
    (r) => r.status !== 0 && ledger.live.some((entry) => entry.test === r.file),
  );
  const changes = quarantined.length ? readChanges() : null;
  for (const r of quarantined) {
    const counts = countTests(r.file, r.stdout ?? "", r.stderr ?? "", r.unittest ?? [], {
      format: formats.get(r.file),
    });
    r.quarantine = quarantineVerdict(
      r,
      counts && { failed: counts.failed, failedNames: failedTestNames(r.unittest ?? []) },
      ledger.live,
      { changes, oldEnough: (file, name) => oldEnough(file, name, ledgerAt) },
    );
    if (r.quarantine)
      console.log(
        `::notice file=${r.file}::quarantine (log only): ${r.file} ` +
          `${r.quarantine.excused ? "would not block" : "still blocks"}: ${r.quarantine.why} ` +
          `(${r.quarantine.entries.join(", ")}); it fails this run either way`,
      );
  }
  failed += judged.failed.length;
  if (to) {
    const format = new Map(entries.map((entry) => [entry.file, entry.format]));
    const records = runs.map((r) => ({
      ...record(
        runKey(r.file),
        r.file,
        null,
        r,
        declared.get(r.file)?.skips ?? [],
        format.get(r.file),
      ),
      // Log only: the record check in fork-tests.yml does not read it yet (the run still fails).
      ...(r.quarantine ? { quarantine: r.quarantine } : {}),
    }));
    // A failed test has its error already; the others' problems fail the part here, before fork-ci-result.
    for (const r of records.filter((each) => each.status === 0))
      for (const problem of recordProblems(r)) {
        failed += 1;
        console.log(`::error file=${r.test}::${problem}`);
      }
    // `every`: what a full run records; `all`: what this run must (the selected ones). fork-ci-result checks both.
    const every = expectedKeys(listed, everyPresent, readFile);
    const sha = headSha();
    writeRecords(to, `part-${index}of${count}-${parts.join("_") || "all"}`, {
      sha,
      ...(split && { split }),
      call: { parts, shard: `${index}/${count}` },
      every,
      all: selected ? every.filter((key) => selected.has(keyFile(key))) : every,
      owed: mine.map((file) => runKey(file)).toSorted(),
      results: records,
    });
  }
  for (const { file, note } of judged.stale)
    console.log(`::warning file=${file}::${note} in ${entryFile(file)}`);
  const old = speedNote(judged.speed);
  if (old) console.log(`::warning::${old}`);
  const slow = slowNote(mine, weight, jobs, seconds);
  if (slow) console.log(`::warning::${slow}`);
  for (const run of runs) {
    rows.push(
      `| \`${run.file}\` | ${run.status === 0 ? "passed" : run.quarantine?.excused ? "**failed** (quarantine would excuse it: log only)" : "**failed**"} | ${run.seconds} s | ${weight.get(run.file) ? `~${weight.get(run.file)}s` : ""} |`,
    );
  }
  for (const file of result.unlisted)
    console.log(
      `::error file=${file}::${file} is not listed; add its entry file ${entryFile(file)} (${ENTRIES_README} ` +
        `says what it holds), or a "run by" line in ${LIST}`,
    );
  for (const file of result.deleted)
    console.log(
      `::error::${file} is listed but was deleted; restore it or remove its entry (${entryFile(file)}, or its ` +
        `line in ${LIST})`,
    );
  for (const file of result.noRunner)
    console.log(
      `::error file=${file}::${file}: no runner for this extension (${Object.keys(RUNNER).join(", ")}); ` +
        `rename it or list it as "run by <file>"`,
    );
  for (const { file, why } of result.notRun)
    console.log(`::error file=${file}::${file} is not run: ${why}`);
  // A part that runs nothing is a wrong argument (a typo, a renamed folder): its tests would never run. Not when a
  // selection leaves it nothing: fork-ci-result checks every selected test has its record.
  const empty = !selected && (parts.length > 0 || count > 1) && mine.length === 0;
  if (selected)
    console.log(
      `::notice::affected tests only (a pull request): ${mine.length} of this ${count > 1 ? "shard" : "part"}'s ` +
        `tests run; the full suite runs on main, in merge trains and on ready-to-merge pull requests`,
    );
  const named = [...parts, ...(count > 1 ? [`shard ${index}/${count}`] : [])].join(" ");
  if (empty) {
    failed += 1;
    console.log(
      `::error::the part ${named} runs no test here: fix the argument of this fork-ci-tests.cjs call ` +
        `(a typo or a renamed folder?) or its number of shards, or its tests never run.`,
    );
  }
  for (const { file, runBy } of result.elsewhere)
    rows.push(`| \`${file}\` | run by \`${runBy}\` | | |`);
  for (const file of result.pending)
    rows.push(`| \`${file}\` | not present: its PR has not merged | | |`);
  for (const file of result.unlisted) rows.push(`| \`${file}\` | **not listed** | | |`);
  for (const file of result.deleted) rows.push(`| \`${file}\` | **deleted while listed** | | |`);
  for (const file of result.noRunner)
    rows.push(`| \`${file}\` | **no runner for its extension** | | |`);
  for (const { file, why } of result.notRun) rows.push(`| \`${file}\` | **not run: ${why}** | | |`);

  const summary = process.env.GITHUB_STEP_SUMMARY;
  if (summary)
    fs.appendFileSync(
      summary,
      [
        `### Fork script tests${named ? ` (${named})` : ""}`,
        "",
        ...(empty ? [`**No test runs in this part: check its argument.**`, ""] : []),
        ...(slow ? [`**Slow:** ${slow}.`, ""] : []),
        ...(stale.length
          ? [
              `**Weights to update in \`${ENTRIES}/\`** (this runner's speed: ${speed.toFixed(2)}x the weights):`,
              "",
              ...stale.map((note) => `- ${note}`),
              "",
            ]
          : []),
        "| Test | Result | Time | Weight |",
        "| --- | --- | --- | --- |",
        ...rows,
        "",
      ].join("\n") + "\n",
    );
  if (failed) process.exitCode = 1;
}

module.exports = {
  plan,
  fileLimit,
  jsCode,
  readList,
  readEntries,
  entryFile,
  order,
  shard,
  readShard,
  inPart,
  runSpeed,
  weightNote,
  judge,
  prChanges,
  expectedSeconds,
  moves,
  SERIAL,
  serialSeconds,
  slowNote,
  speedNote,
  findTests,
  presentTests,
  runAll,
  jobCount,
  declarations,
  elsewhereAllowed,
  RUN_ELSEWHERE,
  UNITTEST_SHIM,
  NODE_COUNTS,
  GIT_TEMPLATE,
  QUIET_GIT,
  gitTemplateConfig,
  quietGit,
  ownRuns,
  runKey,
  expectedKeys,
  toolingTests,
  readSelect,
  keyFile,
  countTests,
  readCounts,
  failedTestNames,
  readQuarantine,
  quarantineVerdict,
  quarantineOldEnough,
  QUARANTINE_DIR,
  QUARANTINE_HOURS,
  recordProblems,
  record,
  recordsTo,
  writeRecords,
  command,
  runOwn,
  main,
};

if (require.main === module)
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
