const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const {
  readConfig,
  readCritical,
  readRan,
  globMatches,
  alwaysRerun,
  decide,
  gather,
  main,
} = require("./fork-merge-skip.cjs");
const { parseList } = require("./fork-owned-paths.cjs");

const SCRIPT = path.join(__dirname, "fork-merge-skip.cjs");
const CONFIG_FILE = path.join(__dirname, "..", "fork-merge-skip.json");
const REPO_ROOT = path.join(__dirname, "..", "..");
const GIT_ENV = {
  ...process.env,
  GIT_CONFIG_GLOBAL: os.devNull,
  GIT_CONFIG_NOSYSTEM: "1",
  GIT_AUTHOR_NAME: "t",
  GIT_AUTHOR_EMAIL: "t@example.invalid",
  GIT_COMMITTER_NAME: "t",
  GIT_COMMITTER_EMAIL: "t@example.invalid",
};
const CONFIG = {
  mode: "log",
  maxMergesOld: 2,
  maxFiles: 3,
  rules: parseList("ci/"),
  ledgers: [["led/", ".json"]],
  critical: ["gate/**"],
  ran: new Set(["tools/run.mjs"]),
};
const facts = (extra = {}) => ({
  base: "b".repeat(40),
  k: 1,
  onMain: true,
  mergeBases: 1,
  prFiles: ["src/a.ts"],
  mainFiles: ["src/b.ts"],
  ...extra,
});

test("row 4: tested main at most max_merges_old merges old and no file on both sides skips the rerun", () => {
  for (const k of [1, 2]) {
    const d = decide(facts({ k }), CONFIG);
    assert.equal(d.row, 4);
    assert.equal(d.verdict, "skip");
    assert.equal(d.would_skip, true);
    assert.equal(d.k, k);
    assert.equal(d.mode, "log");
  }
  // Ledger entries for different files on the two sides skip too.
  const entries = decide(
    facts({ prFiles: ["src/a.ts", "led/src/a.ts.json"], mainFiles: ["led/src/b.ts.json"] }),
    CONFIG,
  );
  assert.deepEqual([entries.row, entries.verdict], [4, "skip"]);
});

test("row 1: k = 0 merges without a rerun, even with a CI file or a shared file", () => {
  const d = decide(facts({ k: 0, prFiles: ["ci/x", "src/a.ts"], mainFiles: ["src/a.ts"] }), CONFIG);
  assert.deepEqual([d.row, d.verdict, d.would_skip], [1, "merge", true]);
});

test("row 3 before row 1: a k of 0 never merges a base main does not hold", () => {
  for (const onMain of [false, undefined, null]) {
    const d = decide(facts({ k: 0, onMain }), CONFIG);
    assert.deepEqual([d.row, d.verdict, d.would_skip], [3, "rerun", false], String(onMain));
  }
});

test("row 2: a k that is no whole number, or several (or no) merge bases, reruns", () => {
  for (const k of [null, undefined, Number.NaN, -1, 1.5, "0"]) {
    const d = decide(facts({ k }), CONFIG);
    assert.deepEqual([d.row, d.verdict], [2, "rerun"], String(k));
  }
  for (const mergeBases of [0, 2, undefined]) {
    const d = decide(facts({ mergeBases }), CONFIG);
    assert.deepEqual([d.row, d.verdict], [2, "rerun"], String(mergeBases));
    assert.match(d.reason, /merge bases/);
  }
});

test("row 2: no tested base, or facts that could not be read, reruns (fail closed)", () => {
  assert.deepEqual(
    [decide({ base: "" }, CONFIG).row, decide({ base: "" }, CONFIG).verdict],
    [2, "rerun"],
  );
  const d = decide({ error: "fatal: bad object" }, CONFIG);
  assert.deepEqual([d.row, d.verdict, d.would_skip], [2, "rerun", false]);
  assert.match(d.reason, /bad object/);
});

test("row 3: a tested base that is not on main (catch-up) reruns", () => {
  const d = decide(
    facts({ k: null, onMain: false, prFiles: undefined, mainFiles: undefined }),
    CONFIG,
  );
  assert.deepEqual([d.row, d.verdict], [3, "rerun"]);
  assert.match(d.reason, /not in main's history/);
});

test("row 3: a CI, dependency or config file on either side reruns, named in the answer", () => {
  for (const [prFiles, mainFiles, named] of [
    [
      ["src/a.ts", ".github/workflows/fork-tests.yml"],
      ["src/b.ts"],
      ".github/workflows/fork-tests.yml",
    ],
    [["src/a.ts"], ["pnpm-lock.yaml"], "pnpm-lock.yaml"],
    [["apps/web/package.json"], ["src/b.ts"], "apps/web/package.json"],
    [["src/a.ts"], ["ci/run.sh"], "ci/run.sh"],
    [[".github/fork-ci-x.json"], ["src/b.ts"], ".github/fork-ci-x.json"],
    [["gate/deep/x.py"], ["src/b.ts"], "gate/deep/x.py"],
    [["src/a.ts"], ["tools/run.mjs"], "tools/run.mjs"],
    [["new.toml"], ["src/b.ts"], "new.toml"],
  ]) {
    const d = decide(facts({ prFiles, mainFiles }), CONFIG);
    assert.deepEqual([d.row, d.verdict], [3, "rerun"], named);
    assert.deepEqual(d.always_rerun, [named]);
  }
});

test("row 3: a pull request with more than max_files files reruns", () => {
  const d = decide(facts({ prFiles: ["src/a", "src/b", "src/c", "src/d"] }), CONFIG);
  assert.deepEqual([d.row, d.verdict, d.pr_files], [3, "rerun", 4]);
  assert.equal(decide(facts({ prFiles: ["src/a", "src/b", "src/c"] }), CONFIG).row, 4);
});

test("row 7: a file changed on both sides, or main too many merges ahead, reruns", () => {
  const shared = decide(
    facts({ prFiles: ["src/a.ts", "src/c.ts"], mainFiles: ["src/c.ts", "src/b.ts"] }),
    CONFIG,
  );
  assert.deepEqual([shared.row, shared.verdict, shared.overlap], [7, "rerun", ["src/c.ts"]]);
  // A ledger entry counts as itself and the file it describes: the same entry, or an entry and its file, on the
  // two sides is a file changed on both sides.
  for (const [prFiles, mainFiles, overlap] of [
    [["led/src/c.ts.json"], ["led/src/c.ts.json"], ["led/src/c.ts.json", "src/c.ts"]],
    [["led/src/c.ts.json"], ["src/c.ts"], ["src/c.ts"]],
    [["src/c.ts"], ["led/src/c.ts.json"], ["src/c.ts"]],
  ]) {
    const d = decide(facts({ prFiles, mainFiles }), CONFIG);
    assert.deepEqual([d.row, d.overlap], [7, overlap], JSON.stringify([prFiles, mainFiles]));
  }
  const old = decide(facts({ k: 3 }), CONFIG);
  assert.deepEqual([old.row, old.verdict, old.would_skip], [7, "rerun", false]);
  assert.match(old.reason, /3 merges old/);
});

test("the first matching row wins: catch-up before files, files before age", () => {
  assert.equal(decide(facts({ onMain: false, prFiles: ["ci/x"] }), CONFIG).row, 3);
  assert.equal(decide(facts({ k: 9, prFiles: ["ci/x"] }), CONFIG).row, 3);
  assert.match(
    decide(facts({ k: 9, prFiles: ["ci/x"] }), CONFIG).reason,
    /CI, dependency or config/,
  );
});

test("always-rerun paths: all of .github/, root files, NEVER, critical review paths, workflow-named files", () => {
  const config = readConfig();
  for (const file of [
    ".github/workflows/fork-tests.yml",
    ".github/actions/fork-setup-ci-deps/action.yml",
    "package.json",
    "apps/server/package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "tsconfig.base.json",
    "apps/web/vite.config.ts",
    ".github/scripts/ci-changes.cjs",
    ".github/fork-owned-paths.txt",
    ".github/scripts/fork-ci-tests.cjs",
    ".github/fork-ci-rerun.json",
    ".github/fork-merge-skip.json",
    ".github/scripts/fork-merge-skip.cjs",
    // The review gate's critical paths and the scripts the required checks run.
    "fork-ci/actions/pr-queue/pr_queue.py",
    "fork-kit/gh-apps/x.py",
    "fork-kit/review/x.md",
    "docs/fork/gate-trust.md",
    ".github/fork-pr-queue.json",
    ".github/scripts/fork-seam-check.cjs",
    ".github/scripts/fork-checks-ran.py",
    ".github/scripts/fork-schema-check.cjs",
    ".github/scripts/fork-secret-scan.sh",
    ".github/scripts/fork-vitest-gc-check.cjs",
    ".github/scripts/fork-typecheck-failures.py",
    ".github/scripts/fork-fleet-desk-agent.py",
    ".github/fork-ci-tests.txt",
    ".github/fork-seams.json",
    // A split ledger's folder: any file that is no entry.
    "docs/fork/ci-tests/README.md",
    "docs/fork/seams/README.md",
    "docs/fork/seams/apps/web/src/main.tsx.txt",
    ".github/a-file-added-tomorrow.json",
    "native/resource-monitor/Cargo.toml",
    "native/resource-monitor/Cargo.lock",
    ".gitattributes",
    ".gitleaks.toml",
    ".gitleaksignore",
    "scripts/release-smoke.ts",
    "a-new-root-config.json",
    // Named by a workflow outside .github/ and scripts/.
    "apps/desktop/scripts/verify-preload-bundle.mjs",
  ]) {
    assert.equal(alwaysRerun(file, config), true, file);
  }
  for (const file of [
    "FORK_CHANGES.md",
    "README.md",
    "apps/web/src/a.ts",
    "fork-kit/x/y.py",
    "docs/a.md",
    // The split ledgers' entry files: see row 7 for when they rerun.
    "docs/fork/ci-tests/fork-kit/heavy/tests/facts.test.py.txt",
    "docs/fork/seams/apps/web/src/main.tsx.json",
  ]) {
    assert.equal(alwaysRerun(file, config), false, file);
  }
});

test("the critical paths are the review rules' own, matched in their dialect (its shared vectors)", () => {
  const vectors = JSON.parse(
    fs.readFileSync(path.join(REPO_ROOT, "fork-ci/actions/pr-queue/review.vectors.json"), "utf8"),
  );
  assert.ok(vectors.globs.length > 10);
  for (const [glob, file, expected] of vectors.globs) {
    assert.equal(globMatches(glob, file), expected, `${glob} ${file}`);
  }
  const queue = JSON.parse(
    fs.readFileSync(path.join(REPO_ROOT, ".github/fork-pr-queue.json"), "utf8"),
  );
  const critical = queue.review.rules
    .filter((r) => r.weight === "critical")
    .flatMap((r) => r.paths);
  assert.deepEqual(readCritical(), critical);
});

// A checkout root with the given files ({path: text}); removed by the caller.
function root(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-merge-skip-root-"));
  for (const [file, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), text);
  }
  return dir;
}
const QUEUE_JSON = JSON.stringify({
  review: {
    rules: [
      { name: "gate", weight: "critical", paths: ["gate/**"] },
      { name: "code", weight: "normal", paths: ["**"] },
    ],
  },
});

test("a script a new workflow runs always reruns from the day the workflow names it", () => {
  const dir = root({
    ".github/fork-pr-queue.json": QUEUE_JSON,
    ".github/workflows/new.yml":
      "jobs:\n  a:\n    steps:\n      - run: node tools/new-check.mjs && ./ci/x.sh\n",
    ".github/actions/a/action.yml": "runs:\n  steps:\n    - run: bash lint/run.sh\n",
  });
  try {
    const config = { ...readConfig(CONFIG_FILE, dir), maxFiles: 100 };
    for (const file of ["tools/new-check.mjs", "ci/x.sh", "lint/run.sh", "gate/a/b.txt"]) {
      assert.equal(alwaysRerun(file, config), true, file);
      const d = decide(facts({ prFiles: ["src/a.ts"], mainFiles: [file] }), config);
      assert.deepEqual([d.row, d.always_rerun], [3, [file]], file);
    }
    assert.equal(alwaysRerun("tools/other.mjs", config), false);
    assert.ok(readRan(dir).has("tools/new-check.mjs"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("no workflow, or no critical review rule, to read is refused (row 2), never an empty rule", () => {
  for (const files of [
    { ".github/fork-pr-queue.json": QUEUE_JSON },
    { ".github/workflows/a.txt": "x", ".github/fork-pr-queue.json": QUEUE_JSON },
    { ".github/workflows/a.yml": "run: x" },
    { ".github/workflows/a.yml": "run: x", ".github/fork-pr-queue.json": "{}" },
    {
      ".github/workflows/a.yml": "run: x",
      ".github/fork-pr-queue.json": JSON.stringify({
        review: { rules: [{ weight: "normal", paths: ["**"] }] },
      }),
    },
  ]) {
    const dir = root(files);
    try {
      assert.throws(
        () => readConfig(CONFIG_FILE, dir),
        undefined,
        JSON.stringify(Object.keys(files)),
      );
      const r = main(["--git-dir", dir, "--base", "", "--root", dir]);
      assert.deepEqual([r.code, r.line.row], [0, 2]);
      assert.match(r.line.reason, /settings/);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
});

test("the real settings: log mode only, and every always-rerun pattern still names a file in the tree", () => {
  const config = readConfig();
  assert.equal(config.mode, "log");
  assert.equal(config.maxMergesOld, 2);
  const tracked = execFileSync("git", ["-C", REPO_ROOT, "ls-files", "-z"], {
    encoding: "utf8",
    env: GIT_ENV,
    maxBuffer: 64 * 1024 * 1024,
  })
    .split("\0")
    .filter(Boolean);
  const raw = JSON.parse(
    fs.readFileSync(path.join(REPO_ROOT, ".github/fork-merge-skip.json"), "utf8"),
  );
  for (const pattern of raw.always_rerun) {
    const [rule] = parseList(pattern);
    assert.ok(
      tracked.some((file) => rule.match(file)),
      `${pattern} names no file: renamed or deleted?`,
    );
  }
  assert.ok(config.ledgers.length > 0);
  for (const [folder, suffix] of config.ledgers) {
    assert.ok(
      tracked.some((file) => file.startsWith(folder) && file.endsWith(suffix)),
      `ledger ${folder} holds no ${suffix} entry: renamed or deleted?`,
    );
  }
});

test("settings that are not log mode or not whole numbers are refused", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-merge-skip-cfg-"));
  try {
    const good = { mode: "log", max_merges_old: 2, max_files: 100, always_rerun: [] };
    for (const bad of [
      { mode: "skip" },
      { max_merges_old: -1 },
      { max_files: 1.5 },
      { always_rerun: "x" },
      { always_rerun: ["/abs"] },
      { always_rerun: ["scripts/", "!scripts/x.ts"] },
      { ledgers: null },
      { ledgers: ["docs/x/"] },
      { ledgers: { "docs/x": ".json" } },
      { ledgers: { "/docs/x/": ".json" } },
      { ledgers: { "docs/../x/": ".json" } },
      { ledgers: { "docs/x/": "json" } },
      { ledgers: { "docs/x/": "" } },
    ]) {
      const file = path.join(dir, "c.json");
      fs.writeFileSync(file, JSON.stringify({ ...good, ...bad }));
      assert.throws(() => readConfig(file), undefined, JSON.stringify(bad));
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// A repository: main m0 -> m1 (src/b.ts) -> m2 (src/c.ts) -> m3 (.github/workflows/x.yml); a pull request from m0
// (src/a.ts), one changing src/c.ts, and a rewritten main (an upstream catch-up) whose history no longer holds m1.
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-merge-skip-"));
  const git = (...args) =>
    execFileSync("git", ["-C", dir, ...args], { encoding: "utf8", env: GIT_ENV }).trim();
  const commit = (file, text) => {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), text);
    git("add", "-A");
    git("commit", "-q", "-m", file);
    return git("rev-parse", "HEAD");
  };
  git("init", "-q", "-b", "main");
  const m = [
    commit("base.txt", "0\n"),
    commit("src/b.ts", "1\n"),
    commit("src/c.ts", "2\n"),
    commit(".github/workflows/x.yml", "3\n"),
  ];
  git("checkout", "-q", "-b", "pr", m[0]);
  const pr = commit("src/a.ts", "pr\n");
  git("checkout", "-q", "-b", "pr2", m[0]);
  const pr2 = commit("src/c.ts", "pr2\n");
  git("checkout", "-q", "-b", "rewritten", m[0]);
  const rewritten = commit("src/d.ts", "new\n");
  return {
    dir,
    m,
    pr,
    pr2,
    rewritten,
    cleanup: () => fs.rmSync(dir, { recursive: true, force: true }),
  };
}

test("gather + decide on a real repository: each row from git's facts", () => {
  const r = fixture();
  try {
    const config = { ...readConfig(), maxFiles: 100 };
    const at = (base, head, tip) => decide(gather(r.dir, base, head, tip), config);
    assert.equal(at(r.m[1], r.pr, r.m[1]).row, 1);
    const skip = at(r.m[1], r.pr, r.m[2]);
    assert.deepEqual([skip.row, skip.k, skip.pr_files, skip.main_files], [4, 1, 1, 1]);
    assert.equal(at(r.m[0], r.pr, r.m[2]).row, 4);
    const shared = at(r.m[0], r.pr2, r.m[2]);
    assert.deepEqual([shared.row, shared.overlap], [7, ["src/c.ts"]]);
    const ci = at(r.m[1], r.pr, r.m[3]);
    assert.deepEqual([ci.row, ci.always_rerun], [3, [".github/workflows/x.yml"]]);
    assert.equal(at(r.m[1], r.pr, r.rewritten).row, 3);
    assert.equal(at("", r.pr, r.m[2]).row, 2);
    assert.match(at("1".repeat(40), r.pr, r.m[2]).reason, /not readable/);
    assert.match(at("main", r.pr, r.m[2]).reason, /base is not a commit id/);
  } finally {
    r.cleanup();
  }
});

test("gather counts main's merges, not the pull request's commits, and reads a blob-less bare clone", () => {
  const r = fixture();
  const bare = fs.mkdtempSync(path.join(os.tmpdir(), "fork-merge-skip-bare-"));
  try {
    execFileSync("git", ["-C", r.dir, "config", "uploadpack.allowFilter", "true"], {
      env: GIT_ENV,
    });
    execFileSync("git", ["clone", "-q", "--bare", "--filter=blob:none", `file://${r.dir}`, bare], {
      env: GIT_ENV,
    });
    execFileSync("git", ["-C", bare, "fetch", "-q", "origin", "+refs/heads/*:refs/heads/*"], {
      env: GIT_ENV,
    });
    const f = gather(bare, r.m[0], r.pr, r.m[2]);
    assert.deepEqual(
      [f.k, f.mergeBases, f.prFiles, f.mainFiles.sort()],
      [2, 1, ["src/a.ts"], ["src/b.ts", "src/c.ts"]],
    );
  } finally {
    r.cleanup();
    fs.rmSync(bare, { recursive: true, force: true });
  }
});

test("gather: a head with several merge bases on the tested main (a criss-cross) reruns", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-merge-skip-cross-"));
  const git = (...args) =>
    execFileSync("git", ["-C", dir, ...args], { encoding: "utf8", env: GIT_ENV }).trim();
  const commit = (file) => {
    fs.mkdirSync(path.join(dir, "src"), { recursive: true });
    fs.writeFileSync(path.join(dir, "src", file), `${file}\n`);
    git("add", "-A");
    git("commit", "-q", "-m", file);
    return git("rev-parse", "HEAD");
  };
  try {
    git("init", "-q", "-b", "main");
    const m0 = commit("m0");
    const x1 = commit("x1");
    git("checkout", "-q", "-b", "y", m0);
    const y1 = commit("y1");
    git("checkout", "-q", "main");
    git("merge", "-q", "--no-ff", "-m", "x2", y1);
    const base = git("rev-parse", "HEAD");
    const tip = commit("m3");
    git("checkout", "-q", "y");
    git("merge", "-q", "--no-ff", "-m", "y2", x1);
    const head = commit("pr");
    const f = gather(dir, base, head, tip);
    assert.equal(f.mergeBases, 2);
    const d = decide(f, readConfig());
    assert.deepEqual([d.row, d.verdict, d.would_skip], [2, "rerun", false]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("the command line: one JSON line, exit 0 whatever it decides; 2 for a usage error", () => {
  const r = fixture();
  try {
    const run = (...args) =>
      spawnSync(process.execPath, [SCRIPT, ...args], { encoding: "utf8", env: GIT_ENV });
    const ok = run("--git-dir", r.dir, "--base", r.m[1], "--head", r.pr, "--tip", r.m[2]);
    assert.equal(ok.status, 0, ok.stderr);
    const line = JSON.parse(ok.stdout);
    assert.deepEqual(
      [line.row, line.verdict, line.would_skip, line.mode],
      [4, "skip", true, "log"],
    );
    assert.equal(ok.stdout.trim().split("\n").length, 1);
    const none = run("--git-dir", r.dir, "--base", "", "--head", r.pr, "--tip", r.m[2]);
    assert.deepEqual([none.status, JSON.parse(none.stdout).row], [0, 2]);
    const cfg = path.join(r.dir, "bad.json");
    fs.writeFileSync(cfg, "{");
    const bad = run(
      "--git-dir",
      r.dir,
      "--base",
      r.m[1],
      "--head",
      r.pr,
      "--tip",
      r.m[2],
      "--config",
      cfg,
    );
    assert.deepEqual([bad.status, JSON.parse(bad.stdout).row], [0, 2]);
    assert.match(JSON.parse(bad.stdout).reason, /settings/);
    assert.equal(run("--base", r.m[1]).status, 2);
    assert.equal(run("--git-dir", r.dir, "--what", "x").status, 2);
  } finally {
    r.cleanup();
  }
});

test("main() is what the command line runs", () => {
  assert.equal(main(["--nope"]).code, 2);
});
