const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { readConfig, alwaysRerun, decide, gather, main } = require("./fork-merge-skip.cjs");
const { parseList } = require("./fork-owned-paths.cjs");

const SCRIPT = path.join(__dirname, "fork-merge-skip.cjs");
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
  rules: parseList(".github/fork-ci-x.json\nci/"),
};
const facts = (extra = {}) => ({
  base: "b".repeat(40),
  k: 1,
  onMain: true,
  prFiles: ["a.ts"],
  mainFiles: ["b.ts"],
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
});

test("row 1: k = 0 merges without a rerun, even with a CI file or a shared file", () => {
  const d = decide(facts({ k: 0, prFiles: ["ci/x", "a.ts"], mainFiles: ["a.ts"] }), CONFIG);
  assert.deepEqual([d.row, d.verdict, d.would_skip], [1, "merge", true]);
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
    [["a.ts", ".github/workflows/fork-tests.yml"], ["b.ts"], ".github/workflows/fork-tests.yml"],
    [["a.ts"], ["pnpm-lock.yaml"], "pnpm-lock.yaml"],
    [["apps/web/package.json"], ["b.ts"], "apps/web/package.json"],
    [["a.ts"], ["ci/run.sh"], "ci/run.sh"],
    [[".github/fork-ci-x.json"], ["b.ts"], ".github/fork-ci-x.json"],
  ]) {
    const d = decide(facts({ prFiles, mainFiles }), CONFIG);
    assert.deepEqual([d.row, d.verdict], [3, "rerun"], named);
    assert.deepEqual(d.always_rerun, [named]);
  }
});

test("row 3: a pull request with more than max_files files reruns", () => {
  const d = decide(facts({ prFiles: ["a", "b", "c", "d"] }), CONFIG);
  assert.deepEqual([d.row, d.verdict, d.pr_files], [3, "rerun", 4]);
  assert.equal(decide(facts({ prFiles: ["a", "b", "c"] }), CONFIG).row, 4);
});

test("row 7: a file changed on both sides, or main too many merges ahead, reruns", () => {
  const shared = decide(facts({ prFiles: ["a.ts", "c.ts"], mainFiles: ["c.ts", "b.ts"] }), CONFIG);
  assert.deepEqual([shared.row, shared.verdict, shared.overlap], [7, "rerun", ["c.ts"]]);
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

test("always-rerun paths: the detector's never-fork-owned list and the settings' patterns, not the ledgers", () => {
  const { rules } = readConfig();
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
  ]) {
    assert.equal(alwaysRerun(file, rules), true, file);
  }
  // Shared ledgers are judged by the both-sides rule (an exemption comes later, after its own log-only numbers).
  for (const file of [
    ".github/fork-ci-tests.txt",
    ".github/fork-seams.json",
    "FORK_CHANGES.md",
    "apps/web/src/a.ts",
    "fork-kit/x/y.py",
  ]) {
    assert.equal(alwaysRerun(file, rules), false, file);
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
    ]) {
      const file = path.join(dir, "c.json");
      fs.writeFileSync(file, JSON.stringify({ ...good, ...bad }));
      assert.throws(() => readConfig(file), undefined, JSON.stringify(bad));
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// A repository: main m0 -> m1 (b.ts) -> m2 (c.ts) -> m3 (.github/workflows/x.yml); a pull request from m0 (a.ts),
// one changing c.ts, and a rewritten main (an upstream catch-up) whose history no longer holds m1.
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
    commit("b.ts", "1\n"),
    commit("c.ts", "2\n"),
    commit(".github/workflows/x.yml", "3\n"),
  ];
  git("checkout", "-q", "-b", "pr", m[0]);
  const pr = commit("a.ts", "pr\n");
  git("checkout", "-q", "-b", "pr2", m[0]);
  const pr2 = commit("c.ts", "pr2\n");
  git("checkout", "-q", "-b", "rewritten", m[0]);
  const rewritten = commit("d.ts", "new\n");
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
    assert.deepEqual([shared.row, shared.overlap], [7, ["c.ts"]]);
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
    assert.deepEqual([f.k, f.prFiles, f.mainFiles.sort()], [2, ["a.ts"], ["b.ts", "c.ts"]]);
  } finally {
    r.cleanup();
    fs.rmSync(bare, { recursive: true, force: true });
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
