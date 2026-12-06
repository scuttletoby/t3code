// The runner's quarantine (log only for now): the ledger, the verdict on a failed test, the age check, the
// shim's failed test names and main(), which reports and records a verdict but never turns a failure into a pass.
const assert = require("node:assert/strict");
const childProcess = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
  readQuarantine,
  quarantineVerdict,
  quarantineOldEnough,
  failedTestNames,
  QUARANTINE_DIR,
  QUARANTINE_HOURS,
} = require("./fork-ci-tests.cjs");

const NOW = Date.parse("2026-11-30T12:00:00Z");
const PY = ".github/scripts/fork-x.test.py";
const listed = [
  { file: PY, format: "unittest" },
  { file: ".github/scripts/fork-ok.test.py", format: "ok lines" },
  { file: ".github/scripts/fork-y.test.cjs", format: null },
];
const entry = (extra = {}) => ({
  test: PY,
  name: "T.test_a",
  issue: 1390,
  since: "2026-11-30T10:00:00Z",
  until: "2026-12-01T10:00:00Z",
  ...extra,
});

function ledgerTree(files) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "fork-quarantine-"));
  const dir = path.join(root, QUARANTINE_DIR);
  fs.mkdirSync(dir, { recursive: true });
  for (const [name, body] of Object.entries(files))
    fs.writeFileSync(path.join(dir, name), typeof body === "string" ? body : JSON.stringify(body));
  return root;
}

test("no ledger folder: no entries and no problems", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "fork-quarantine-"));
  try {
    assert.deepEqual(readQuarantine(NOW, { root, listed }), {
      live: [],
      expired: [],
      problems: [],
    });
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("the ledger splits live and ended entries and skips its README", () => {
  const root = ledgerTree({
    "README.md": "# Quarantine\n",
    "1-live.json": entry(),
    "2-ended.json": entry({ since: "2026-11-28T00:00:00Z", until: "2026-11-29T00:00:00Z" }),
  });
  try {
    const got = readQuarantine(NOW, { root, listed });
    assert.deepEqual(got.problems, []);
    assert.deepEqual(
      got.live.map((e) => e.file),
      [`${QUARANTINE_DIR}/1-live.json`],
    );
    assert.deepEqual(
      got.expired.map((e) => e.file),
      [`${QUARANTINE_DIR}/2-ended.json`],
    );
    assert.equal(got.live[0].name, "T.test_a");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("an entry that cannot be read is a problem, never a live entry", () => {
  const cases = {
    "a.txt": "x",
    "b.json": "{not json",
    "c.json": [1],
    "d.json": { ...entry(), extra: 1 },
    "e.json": entry({ test: ".github/scripts/fork-gone.test.py" }),
    "f.json": entry({ test: ".github/scripts/fork-ok.test.py" }),
    "g.json": entry({ test: ".github/scripts/fork-y.test.cjs" }),
    "h.json": entry({ name: "T test" }),
    "i.json": entry({ issue: 0 }),
    "j.json": entry({ issue: "1390" }),
    "k.json": entry({ since: "yesterday" }),
    "l.json": entry({ until: "2026-12-01T10:00:00+01:00" }),
    "m.json": entry({ until: "2026-11-30T10:00:00Z" }),
    "n.json": entry({ until: "2026-12-02T10:00:01Z" }),
    "o.json": entry({ since: "2026-11-30T13:00:00Z", until: "2026-12-01T13:00:00Z" }),
  };
  const root = ledgerTree(cases);
  try {
    const got = readQuarantine(NOW, { root, listed });
    assert.deepEqual(got.live, []);
    assert.deepEqual(got.expired, []);
    assert.deepEqual(
      got.problems.map((p) => p.file),
      Object.keys(cases).map((name) => `${QUARANTINE_DIR}/${name}`),
    );
    const why = Object.fromEntries(got.problems.map((p) => [path.basename(p.file), p.why]));
    assert.match(why["d.json"], /exactly the keys/);
    assert.match(why["f.json"], /listed .* as "unittest"/);
    assert.match(why["n.json"], new RegExp(`at most ${QUARANTINE_HOURS} h`));
    assert.match(why["o.json"], /future/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("exactly 48 h is allowed, and a since a few minutes ahead (clock drift) too", () => {
  const root = ledgerTree({
    "a.json": entry({ since: "2026-11-30T10:00:00Z", until: "2026-12-02T10:00:00Z" }),
    "b.json": entry({ since: "2026-11-30T12:05:00Z", until: "2026-12-01T12:05:00Z" }),
  });
  try {
    const got = readQuarantine(NOW, { root, listed });
    assert.deepEqual(got.problems, []);
    assert.equal(got.live.length, 2);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

const live = [
  {
    file: `${QUARANTINE_DIR}/a.json`,
    test: PY,
    name: "T.test_a",
    issue: 7,
    until: "2026-12-01T10:00:00Z",
  },
  {
    file: `${QUARANTINE_DIR}/b.json`,
    test: PY,
    name: "T.test_b",
    issue: 8,
    until: "2026-11-30T20:00:00Z",
  },
];
const failed = { file: PY, status: 1, timed_out: null };
const old = () => true;

test("a passed test, or a failed one no entry names, gets no verdict", () => {
  assert.equal(quarantineVerdict({ ...failed, status: 0 }, null, live), null);
  assert.equal(
    quarantineVerdict({ ...failed, file: ".github/scripts/fork-z.test.py" }, null, live),
    null,
  );
});

test("excused only when every failed test of the file has a live entry", () => {
  const one = quarantineVerdict(
    failed,
    { failed: 2, failedNames: ["T.test_a", "T.test_a"] },
    live,
    { changes: [], oldEnough: old },
  );
  assert.equal(one.excused, true);
  assert.deepEqual(one.entries, [`${QUARANTINE_DIR}/a.json`]);
  assert.match(one.why, /until 2026-12-01T10:00:00Z \(#7\)/);
  const both = quarantineVerdict(
    failed,
    { failed: 2, failedNames: ["T.test_b", "T.test_a"] },
    live,
    { changes: [], oldEnough: old },
  );
  assert.equal(both.excused, true);
  assert.match(both.why, /until 2026-11-30T20:00:00Z \(#8, #7\)/);
  const open = quarantineVerdict(
    failed,
    { failed: 2, failedNames: ["T.test_a", "T.test_c"] },
    live,
    { oldEnough: old },
  );
  assert.equal(open.excused, false);
  assert.match(open.why, /not quarantined: T\.test_c/);
});

test("a time-out, a failure outside the tests or a fixture failure is never excused", () => {
  const cases = [
    [{ ...failed, timed_out: 240 }, { failed: 1, failedNames: ["T.test_a"] }, /timed out/],
    [failed, null, /outside its tests/],
    [failed, { failed: 0, failedNames: [] }, /outside its tests/],
    [failed, { failed: 1, failedNames: null }, /outside its tests/],
    [failed, { failed: null, failedNames: ["T.test_a"] }, /outside its tests/],
    [failed, { failed: 2, failedNames: ["T.test_a"] }, /fixture/],
    [failed, { failed: 2, failedNames: ["T.test_a", null] }, /fixture/],
  ];
  for (const [run, counts, why] of cases) {
    const got = quarantineVerdict(run, counts, live, { oldEnough: old });
    assert.equal(got.excused, false, JSON.stringify(counts));
    assert.match(got.why, why);
  }
});

test("never when the change is unknown, changes the test or the entry, or the test is under 7 days old", () => {
  const counts = { failed: 1, failedNames: ["T.test_a"] };
  const touched = quarantineVerdict(failed, counts, live, { changes: [PY], oldEnough: old });
  assert.equal(touched.excused, false);
  assert.match(touched.why, /changes the test/);
  const added = quarantineVerdict(failed, counts, live, {
    changes: [`${QUARANTINE_DIR}/a.json`],
    oldEnough: old,
  });
  assert.equal(added.excused, false);
  assert.match(added.why, /adds or changes \.github\/fork-quarantine\/a\.json/);
  // Another entry the pull request adds does not matter.
  const other = quarantineVerdict(failed, counts, live, {
    changes: [`${QUARANTINE_DIR}/b.json`],
    oldEnough: old,
  });
  assert.equal(other.excused, true);
  const asked = [];
  const young = quarantineVerdict(failed, counts, live, {
    changes: [],
    oldEnough: (file, name) => (asked.push([file, name]), false),
  });
  assert.equal(young.excused, false);
  assert.match(young.why, /not 7 days old .*T\.test_a/);
  assert.deepEqual(asked, [[PY, "T.test_a"]]);
  // The default age check is "no": an unknown age never excuses.
  assert.equal(quarantineVerdict(failed, counts, live, { changes: [] }).excused, false);
  // No readable change (not a pull_request run, or no merge parents) could be adding its own entry: still blocks.
  const unknown = quarantineVerdict(failed, counts, live, { changes: null, oldEnough: old });
  assert.equal(unknown.excused, false);
  assert.match(unknown.why, /cannot tell what this change touches/);
});

test("failedTestNames reads every run line's names, null when one has none", () => {
  assert.deepEqual(
    failedTestNames([
      { plan: 2 },
      { tests: 2, skipped: [], failed: 1, failed_names: ["T.test_a"] },
      { plan: 1 },
      { tests: 1, skipped: [], failed: 1, failed_names: [null] },
      { unloaded: [] },
    ]),
    ["T.test_a", null],
  );
  assert.equal(failedTestNames([{ tests: 1, skipped: [], failed: 0 }]), null);
  assert.equal(failedTestNames([{ unloaded: [] }]), null);
  assert.equal(failedTestNames([{ tests: 1, failed: 1, failed_names: [3] }]), null);
});

test("the age check reads the test as the base had it 7 days ago, and says no on any doubt", () => {
  const sha = "a".repeat(40);
  const calls = [];
  const fake =
    ({
      shallow = "false",
      rev = sha,
      text = "class T:\n    def test_a(self):\n        pass\n",
      fail = false,
    } = {}) =>
    (args) => {
      calls.push(args.join(" "));
      if (fail) throw new Error("git failed");
      if (args[0] === "rev-parse" && args[1] === "--is-shallow-repository") return shallow;
      if (args[0] === "rev-parse") return "b".repeat(40);
      if (args[0] === "fetch") return "";
      if (args[0] === "rev-list") return rev;
      if (args[0] === "show") return text;
      throw new Error(`unexpected ${args.join(" ")}`);
    };
  assert.equal(quarantineOldEnough(PY, "T.test_a", NOW, fake()), true);
  const before = Math.floor(NOW / 1000) - 7 * 24 * 3600;
  assert.ok(calls.includes(`rev-list -1 --first-parent --before=${before} HEAD`), calls.join("\n"));
  assert.ok(calls.includes(`show ${sha}:${PY}`));
  assert.ok(!calls.some((c) => c.startsWith("fetch")));
  calls.length = 0;
  assert.equal(quarantineOldEnough(PY, "mod.T.test_a", NOW, fake({ shallow: "true" })), true);
  assert.ok(
    calls.some((c) =>
      c.startsWith("fetch --quiet --no-tags --filter=blob:none --unshallow origin"),
    ),
  );
  assert.equal(quarantineOldEnough(PY, "T.test_b", NOW, fake()), false); // a newer test in an old file
  assert.equal(quarantineOldEnough(PY, "T.test_a", NOW, fake({ rev: "" })), false); // no commit that old
  assert.equal(quarantineOldEnough(PY, "T.test_a", NOW, fake({ fail: true })), false);
  assert.equal(
    quarantineOldEnough(PY, "T.test_a", NOW, fake({ text: "# def test_a(self): gone\n" })),
    false,
  );
  // Only a method in the entry's own class counts, not one of the same name in another class.
  const two =
    "class Old:\n    def test_a(self):\n        pass\n\nclass T:\n    def test_b(self):\n        pass\n";
  assert.equal(quarantineOldEnough(PY, "T.test_a", NOW, fake({ text: two })), false);
  assert.equal(quarantineOldEnough(PY, "Old.test_a", NOW, fake({ text: two })), true);
});

test("the shim names each failed test, a subtest's by its test, a fixture's as null", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-quarantine-shim-"));
  try {
    const file = path.join(dir, "fork-x.test.py");
    fs.writeFileSync(
      file,
      [
        "import unittest",
        "class T(unittest.TestCase):",
        "    def test_ok(self): pass",
        "    def test_a(self): self.fail('flaky')",
        "    def test_sub(self):",
        "        for i in range(2):",
        "            with self.subTest(i=i): self.fail(i)",
        "class Broken(unittest.TestCase):",
        "    @classmethod",
        "    def setUpClass(cls): raise RuntimeError('fixture')",
        "    def test_never(self): pass",
        "unittest.main()",
        "",
      ].join("\n"),
    );
    const counts = path.join(dir, "counts.jsonl");
    const shim = path.join(__dirname, "fork-ci-unittest.py");
    const out = childProcess.spawnSync("python3", ["-I", shim, file], {
      env: { ...process.env, FORK_CI_TEST_COUNTS: counts },
      encoding: "utf8",
    });
    assert.notEqual(out.status, 0, out.stderr);
    const lines = fs
      .readFileSync(counts, "utf8")
      .split("\n")
      .filter(Boolean)
      .map((line) => JSON.parse(line));
    const run = lines.find((u) => Number.isInteger(u.tests));
    assert.equal(run.failed, 4);
    assert.deepEqual(
      run.failed_names.toSorted(),
      ["T.test_a", "T.test_sub", "T.test_sub", null].toSorted(),
    );
    assert.deepEqual(failedTestNames(lines).length, 4);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// main() in a scratch tree with a fake runTest, recording; returns its records, output and exit code.
async function mainWith({ ledger = {}, runs, oldEnough = () => true, changes = () => [] }) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "fork-quarantine-main-"));
  const records = path.join(root, "records-out");
  const script = path.join(root, ".github/scripts/fork-ci-tests.cjs");
  fs.mkdirSync(path.dirname(script), { recursive: true });
  fs.copyFileSync(require.resolve("./fork-ci-tests.cjs"), script);
  const list = [
    ["fork-ci/a/x.test.py", "unittest"],
    ["fork-ci/a/y.test.py", "unittest"],
  ];
  fs.writeFileSync(path.join(root, ".github/fork-ci-tests.txt"), "");
  for (const [file, rest] of list) {
    fs.mkdirSync(path.join(root, path.dirname(file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), "import unittest\n");
    const entryPath = path.join(root, "docs/fork/ci-tests", `${file}.txt`);
    fs.mkdirSync(path.dirname(entryPath), { recursive: true });
    fs.writeFileSync(entryPath, `${rest}\n`);
  }
  if (Object.keys(ledger).length) {
    fs.mkdirSync(path.join(root, QUARANTINE_DIR), { recursive: true });
    for (const [name, body] of Object.entries(ledger))
      fs.writeFileSync(path.join(root, QUARANTINE_DIR, name), JSON.stringify(body));
  }
  const saved = { ...process.env };
  const exitCode = process.exitCode;
  const log = console.log;
  const out = [];
  Object.assign(process.env, {
    FORK_CI_TEST_JOBS: "1",
    FORK_CI_TEST_RECORDS: records,
    GITHUB_RUN_ID: "4242",
    GITHUB_RUN_ATTEMPT: "1",
    GITHUB_JOB: "action_tests",
  });
  delete process.env.FORK_CI_TEST_SHARD;
  delete process.env.FORK_CI_TEST_SELECT; // a pull request's own list must not narrow the made-up tree
  delete process.env.GITHUB_STEP_SUMMARY;
  console.log = (...args) => out.push(args.join(" "));
  try {
    process.exitCode = undefined;
    await require(script).main(["fork-ci/"], {
      runTest: async (file) => ({ file, ...runs[file] }),
      now: () => NOW,
      changes,
      oldEnough,
    });
    const [part] = fs
      .readdirSync(records)
      .map((name) => JSON.parse(fs.readFileSync(path.join(records, name), "utf8")));
    return { part, out: out.join("\n"), exitCode: process.exitCode };
  } finally {
    console.log = log;
    process.exitCode = exitCode;
    for (const key of Object.keys(process.env)) if (!(key in saved)) delete process.env[key];
    Object.assign(process.env, saved);
    fs.rmSync(root, { recursive: true, force: true });
  }
}

const unittestRun = (failedNames, status = failedNames.length ? 1 : 0) => ({
  status,
  timed_out: null,
  seconds: "1.0",
  stdout: "",
  stderr: "",
  unittest: [
    { plan: 2 },
    { tests: 2, skipped: [], failed: failedNames.length, failed_names: failedNames },
    { unloaded: [] },
  ],
});
const X = "fork-ci/a/x.test.py";
const Y = "fork-ci/a/y.test.py";
const xEntry = { ...entry(), test: X, name: "T.test_a" };

test("main, log only: an excused failure is reported and recorded, and the part still fails", async () => {
  const got = await mainWith({
    ledger: { "1-x.json": xEntry },
    runs: { [X]: unittestRun(["T.test_a"]), [Y]: unittestRun([]) },
  });
  assert.equal(got.exitCode, 1, got.out);
  assert.match(
    got.out,
    /::notice file=fork-ci\/a\/x\.test\.py::quarantine \(log only\): .* would not block/,
  );
  const byTest = Object.fromEntries(got.part.results.map((r) => [r.test, r]));
  assert.equal(byTest[X].status, 1);
  assert.equal(byTest[X].quarantine.excused, true);
  assert.deepEqual(byTest[X].quarantine.entries, [`${QUARANTINE_DIR}/1-x.json`]);
  assert.equal("quarantine" in byTest[Y], false);
});

test("main: a failure the ledger does not cover says why it still blocks; no ledger, no verdict", async () => {
  const young = await mainWith({
    ledger: { "1-x.json": xEntry },
    runs: { [X]: unittestRun(["T.test_a"]), [Y]: unittestRun([]) },
    oldEnough: () => false,
  });
  assert.equal(young.exitCode, 1);
  assert.match(young.out, /still blocks: not 7 days old/);
  const none = await mainWith({ runs: { [X]: unittestRun(["T.test_a"]), [Y]: unittestRun([]) } });
  assert.equal(none.exitCode, 1);
  assert.doesNotMatch(none.out, /quarantine/);
  assert.ok(none.part.results.every((r) => !("quarantine" in r)));
});

test("main: an unreadable entry fails the part even when every test passes; an ended one only warns", async () => {
  const bad = await mainWith({
    ledger: { "1-x.json": { ...xEntry, until: "2026-12-09T00:00:00Z" } },
    runs: { [X]: unittestRun([]), [Y]: unittestRun([]) },
  });
  assert.equal(bad.exitCode, 1);
  assert.match(bad.out, /::error file=\.github\/fork-quarantine\/1-x\.json::quarantine entry/);
  const ended = await mainWith({
    ledger: {
      "1-x.json": { ...xEntry, since: "2026-11-27T00:00:00Z", until: "2026-11-28T00:00:00Z" },
    },
    runs: { [X]: unittestRun([]), [Y]: unittestRun([]) },
  });
  assert.equal(ended.exitCode, undefined, ended.out);
  assert.match(
    ended.out,
    /::warning file=\.github\/fork-quarantine\/1-x\.json::.*ended at 2026-11-28T00:00:00Z: remove it/,
  );
});
