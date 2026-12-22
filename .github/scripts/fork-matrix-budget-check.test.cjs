const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { main } = require("./fork-matrix-budget-check.cjs");

const REPO_ROOT = path.join(__dirname, "..", "..");
const BUDGET = ".github/fork-matrix-budget.json";
const CHECKS = path.join(REPO_ROOT, ".github", "workflows", "fork-checks.yml");

// A small fork-tests.yml: the shards are set where the real one sets them, the `changes` job's output.
const workflow = ({ split = "[1,2]", extra = "" } = {}) => `name: Fork tests
on: [pull_request]
jobs:
  changes:
    runs-on: ubuntu-24.04
    outputs:
      shards: \${{ steps.shards.outputs.shards || '{"test":[1]}' }}
    steps:
      - name: Split release shards
        id: shards
        run: echo 'shards={"test":${split}}' >> "$GITHUB_OUTPUT"
  test:
    needs: changes
    runs-on: ubuntu-24.04
    strategy:
      matrix:
        shard: \${{ fromJSON(needs.changes.outputs.shards).test }}
    steps:
      - run: echo
  gate:
    runs-on: ubuntu-24.04
    strategy:
      matrix:
        include: \${{ fromJSON(needs.changes.outputs.prs) }}
    steps:
      - run: echo
${extra}`;
const budget = (test = 2) =>
  JSON.stringify({
    jobs: {
      "fork-tests.yml#test": test,
      "fork-tests.yml#gate": "include: ${{ fromJSON(needs.changes.outputs.prs) }}",
    },
  });

function repo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-matrix-budget-"));
  const git = (...args) =>
    execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], {
      cwd: dir,
      encoding: "utf8",
    }).trim();
  git("init", "-q");
  const commit = (files) => {
    for (const [file, text] of Object.entries(files)) {
      fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
      fs.writeFileSync(path.join(dir, file), text);
    }
    git("add", "-A");
    git("commit", "-q", "--allow-empty", "-m", "c");
    return git("rev-parse", "HEAD");
  };
  return { dir, commit };
}

function check(dir, base, head) {
  const out = [];
  const cwd = process.cwd();
  process.chdir(dir);
  try {
    const code = main(
      [base, head],
      (l) => out.push(l),
      (l) => out.push(l),
    );
    return { code, text: out.join("\n") };
  } finally {
    process.chdir(cwd);
  }
}

test("more shards where they are set, a wider matrix or a new matrix job is refused; a cut passes", (t) => {
  const { dir, commit } = repo();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const base = commit({ ".github/workflows/fork-tests.yml": workflow(), [BUDGET]: budget(2) });
  assert.deepEqual(check(dir, base, base).code, 0);
  const cases = [
    [{ split: "[1,2,3]" }, "fork-tests.yml#test: 3 parallel jobs, the budget is 2"],
    [
      {
        extra:
          "  more:\n    runs-on: x\n    strategy:\n      matrix:\n        os: [a, b]\n    steps:\n      - run: echo\n",
      },
      "fork-tests.yml#more: a matrix job (2) that .github/fork-matrix-budget.json does not name",
    ],
  ];
  for (const [shape, line] of cases) {
    const head = commit({ ".github/workflows/fork-tests.yml": workflow(shape) });
    const { code, text } = check(dir, base, head);
    assert.equal(code, 1, text);
    assert.match(text, new RegExp(line.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.match(text, /never adds parallel shards/);
  }
  // A change cannot raise its own budget: the base's is read.
  const raised = commit({
    ".github/workflows/fork-tests.yml": workflow({ split: "[1,2,3]" }),
    [BUDGET]: budget(3),
  });
  assert.equal(check(dir, base, raised).code, 1);
  // A raise of its own (the owner's decision) passes, and the next change may then use it.
  const onlyBudget = commit({
    ".github/workflows/fork-tests.yml": workflow(),
    [BUDGET]: budget(3),
  });
  assert.equal(check(dir, base, onlyBudget).code, 0);
  const uses = commit({ ".github/workflows/fork-tests.yml": workflow({ split: "[1,2,3]" }) });
  assert.equal(check(dir, onlyBudget, uses).code, 0);
  const cut = commit({ ".github/workflows/fork-tests.yml": workflow({ split: "[1]" }) });
  assert.equal(check(dir, base, cut).code, 0);
  // A data matrix is named by its expression: another one is refused.
  const other = commit({
    ".github/workflows/fork-tests.yml": workflow().replace(
      "needs.changes.outputs.prs",
      "needs.changes.outputs.all",
    ),
  });
  assert.match(check(dir, base, other).text, /fork-tests\.yml#gate: its matrix is/);
});

test("the repository's fork workflows are within its budget, and fork-checks.yml runs the check", (t) => {
  const { dir, commit } = repo();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const files = { [BUDGET]: fs.readFileSync(path.join(REPO_ROOT, BUDGET), "utf8") };
  for (const name of fs.readdirSync(path.join(REPO_ROOT, ".github", "workflows"))) {
    if (/^fork-.*\.ya?ml$/.test(name)) {
      files[`.github/workflows/${name}`] = fs.readFileSync(
        path.join(REPO_ROOT, ".github", "workflows", name),
        "utf8",
      );
    }
  }
  const head = commit(files);
  const { code, text } = check(dir, head, head);
  assert.equal(code, 0, text);
  const step =
    /^ +run: node \.github\/scripts\/fork-matrix-budget-check\.cjs "\$BASE_SHA" "\$HEAD_SHA"$/m;
  assert.ok(
    step.test(fs.readFileSync(CHECKS, "utf8")),
    "fork-checks.yml runs the check on the range",
  );
});
