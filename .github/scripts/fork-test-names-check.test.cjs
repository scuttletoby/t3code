const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const SCRIPT = path.join(__dirname, "fork-test-names-check.cjs");
const { definedNames, judge, marker } = require(SCRIPT);

test("marker: which names carry a PR, issue or round", () => {
  // [name, whole (a file or class name), flagged]
  const rows = [
    ["Pr1477FixRoundTest", true, true],
    ["repro_1387_r2.py", true, true],
    ["repro-1387-r2.sh", true, true],
    ["Issue1208PipeIntoShellTest", true, true],
    ["test_issue_1436_cases_name_what_was_read", false, true],
    ["test_pr_43_shape_fork_point", false, true],
    ["Round3Test", true, true],
    ["RoundTwoPostTest", true, true],
    ["Sec1R2", true, true],
    ["FixRoundTest", true, true],
    ["switch.test.py", true, false],
    ["RoundTrip", true, false],
    ["FindingsAndRounds", true, false],
    ["FixRoundBriefTest", true, false],
    ["R2UploadTest", true, false],
    ["test_prune_keeps_12_entries", false, false],
    // A round in a function or title is the tooling's own subject (lens rounds), not the test's origin.
    ["test_the_approach_lens_is_required_from_round_three", false, false],
    ["test_a_fix_round_brief_lists_at_most_forty_findings", false, false],
    ["blocked_in_r5", false, false],
  ];
  for (const [name, whole, flagged] of rows) {
    assert.equal(marker(name, whole) !== undefined, flagged, name);
  }
});

test("definedNames: classes, functions and test titles per language", () => {
  const rows = [
    [
      "a.test.py",
      "class Pr1Test(Base):\n    def test_x(self):\n    async def helper():\n",
      ["Pr1Test", "test_x", "helper"],
    ],
    ["a.test.sh", "check_one() {\nfunction check_two() {\n", ["check_one", "check_two"]],
    [
      "a.test.cjs",
      'function setup() {}\ntest("refuses a PR 12 name", () => {});\ndescribe(`b`, () => {});\n  class Round2 {}\nx = class Pr3 {}\n',
      ["Round2", "setup", "refuses a PR 12 name", "b"],
    ],
    ["data.json", "class Pr1Test", []],
  ];
  for (const [file, text, names] of rows) {
    assert.deepEqual(
      definedNames(file, text).map(({ name }) => name),
      names,
      file,
    );
  }
});

test("judge: new names refused, allowed ones kept, the allow list only shrinks", () => {
  const file = "kit/tests/a.test.py";
  const text = "class Pr1Test:\n    def test_ok(self):\n";
  // [case, changed, baseAllow, headAllow, reasons (substrings, in order), [baseRoots, headRoots]]
  const rows = [
    ["a new PR-named class", [{ path: file, text }], {}, {}, ['"Pr1Test" names a PR']],
    [
      "an allowed name",
      [{ path: file, text }],
      { [file]: ["Pr1Test"] },
      { [file]: ["Pr1Test"] },
      [],
    ],
    [
      "an entry added to the allow list",
      [{ path: file, text }],
      {},
      { [file]: ["Pr1Test"] },
      ['"Pr1Test" is added to the allow list'],
    ],
    [
      "a renamed class leaves its entry",
      [{ path: file, text: "class LockTest:\n" }],
      { [file]: ["Pr1Test"] },
      { [file]: ["Pr1Test"] },
      ['"Pr1Test" is gone'],
    ],
    [
      "a deleted file leaves its entry",
      [{ path: file, text: undefined }],
      { [file]: ["Pr1Test"] },
      { [file]: ["Pr1Test"] },
      ['"Pr1Test" is gone'],
    ],
    [
      "the cleanup: name and entry gone",
      [{ path: file, text: "class LockTest:\n" }],
      { [file]: ["Pr1Test"] },
      {},
      [],
    ],
    ["a branch that drops a root", [], {}, {}, ['leaves out "kit/"'], [["kit/", "b/"], ["b/"]]],
    [
      "an entry removed for a file the branch leaves alone",
      [],
      { [file]: ["Pr1Test"] },
      {},
      ['"Pr1Test" is removed from the allow list, but this branch does not change the file'],
    ],
  ];
  for (const [name, changed, baseAllow, headAllow, want, roots = [[], []]] of rows) {
    const reasons = judge(changed, baseAllow, headAllow, ...roots);
    assert.equal(reasons.length, want.length, `${name}: ${reasons.join("; ")}`);
    want.forEach((part, i) =>
      assert.match(reasons[i], new RegExp(part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), name),
    );
  }
});

test("main: reads only the branch's changed test files under the base's roots", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-test-names-"));
  try {
    const run = (...args) =>
      execFileSync("git", args, { cwd: dir, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    const check = (...args) => {
      try {
        execFileSync("node", [SCRIPT, ...args], { cwd: dir, encoding: "utf8", stdio: "pipe" });
        return { code: 0, err: "" };
      } catch (error) {
        return { code: error.status, err: error.stderr };
      }
    };
    const write = (file, text) => {
      fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
      fs.writeFileSync(path.join(dir, file), text);
    };
    const commit = () => {
      run("add", "-A");
      run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c");
      return run("rev-parse", "HEAD").trim();
    };
    run("init", "-q");
    write("kit/tests/old.test.py", "class Pr1Test:\n");
    write("other/tests/x.test.py", "class Pr2Test:\n");
    const noConfig = commit();
    write(
      ".github/fork-test-names.json",
      JSON.stringify({ roots: ["kit/"], allow: { "kit/tests/old.test.py": ["Pr1Test"] } }),
    );
    const base = commit();
    assert.equal(check(noConfig, base).code, 0, "a base without the config checks nothing");

    // A branch behind main, which changed no test: main's cleanup since removed an entry the branch still has.
    const line = run("rev-parse", "--abbrev-ref", "HEAD").trim();
    run("checkout", "-q", "-b", "behind");
    write("notes.txt", "x\n");
    const behind = commit();
    run("checkout", "-q", line);
    write("kit/tests/old.test.py", "class LockTest:\n");
    write(".github/fork-test-names.json", JSON.stringify({ roots: ["kit/"], allow: {} }));
    const cleaned = commit();
    assert.equal(check(cleaned, behind).code, 0, "a branch behind a cleanup on main");

    // Outside the roots, and an allowed file the branch leaves alone: not read.
    write("other/tests/y.test.py", "class Pr3Test:\n");
    write("kit/tests/new.test.py", "class LockTest:\n");
    assert.equal(check(cleaned, commit()).code, 0);

    write("kit/tests/repro_9.py", "x = 1\n");
    const refused = check(cleaned, commit());
    assert.equal(refused.code, 1);
    assert.match(refused.err, /kit\/tests\/repro_9\.py: "repro_9\.py" names a PR, issue or round/);

    fs.rmSync(path.join(dir, ".github/fork-test-names.json"));
    assert.equal(check(cleaned, commit()).code, 1, "a branch that deletes the config");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("the fork's allow list is exactly today's flagged names", () => {
  const root = path.join(__dirname, "../..");
  const listed = JSON.parse(
    execFileSync("node", [SCRIPT, "--list"], { cwd: root, encoding: "utf8" }),
  );
  const config = JSON.parse(
    fs.readFileSync(path.join(root, ".github/fork-test-names.json"), "utf8"),
  );
  assert.deepEqual(listed, config.allow);
});
