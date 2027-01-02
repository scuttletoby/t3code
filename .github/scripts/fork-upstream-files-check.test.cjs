const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const {
  findUpstreamFileChanges,
  parseApprovals,
  parseList,
} = require("./fork-upstream-files-check.cjs");
const { CHECK_FILES } = require("./fork-schema-check.cjs");

const SCRIPT = path.join(__dirname, "fork-upstream-files-check.cjs");
const REPO_ROOT = path.join(__dirname, "..", "..");
const WORKFLOW = path.join(REPO_ROOT, ".github", "workflows", "fork-checks.yml");
const DAILY = path.join(REPO_ROOT, ".github", "workflows", "fork-tests-full.yml");
const AUDIT = path.join(REPO_ROOT, ".github", "nightly-audit.json");
const APPROVALS = ".github/fork-upstream-files-approvals.json";

// The list is one config line in the workflow; the tests read it there, so they follow it.
const CONFIG_LINE = /^ +UPSTREAM_FILES: (.+)$/m;
const configured = (workflow) => parseList([workflow.match(CONFIG_LINE)?.[1] ?? ""]);
const LISTED = configured(fs.readFileSync(WORKFLOW, "utf8"));
const OTHER = "apps/server/src/feature/Store.ts";

const entries = (files) => (file) => files[file];
const judge = (changed, base, head) =>
  findUpstreamFileChanges(["a.ts", "b.json"], changed, {
    atBase: entries(base),
    atHead: entries(head),
  });
const BASE = { "a.ts": "100644 blob 1", "b.json": "100644 blob 2" };

test("parseList splits the config line on any whitespace and drops repeats", () => {
  assert.deepEqual(parseList(["  a.ts\tb.json  a.ts\n"]), ["a.ts", "b.json"]);
  assert.deepEqual(parseList(["a.ts", "b.json"]), ["a.ts", "b.json"]);
  assert.deepEqual(parseList([""]), []);
});

test("an edit, a delete and a mode change of a listed file are refused, each named", () => {
  const reasons = judge(["a.ts", "b.json"], BASE, { "a.ts": "100755 blob 1" });
  assert.deepEqual(reasons, [
    "a.ts: this branch changes its file mode",
    "b.json: this branch deletes or renames it",
  ]);
  assert.deepEqual(judge(["a.ts"], BASE, { ...BASE, "a.ts": "100644 blob 9" }), [
    "a.ts: this branch changes it",
  ]);
  // An approval covers the content edit alone, not a mode or type change made with it.
  const approved = new Set(["a.ts"]);
  const judged = (entry) =>
    findUpstreamFileChanges(["a.ts"], ["a.ts"], {
      atBase: (file) => BASE[file],
      atHead: () => entry,
      approved,
    });
  assert.deepEqual(judged("100644 blob 9"), []);
  for (const entry of ["100755 blob 9", "120000 blob 9", "040000 tree 9"]) {
    assert.deepEqual(judged(entry), ["a.ts: this branch changes it and its file mode or type"]);
  }
});

test("a branch that carries main's copy of a listed file is not refused", () => {
  assert.deepEqual(judge(["a.ts"], BASE, BASE), []);
});

test("a listed directory fails closed: edits inside it are not one changed path", () => {
  const reasons = judge(["a.ts/x.ts"], { ...BASE, "a.ts": "040000 tree 1" }, BASE);
  assert.equal(reasons.length, 1);
  assert.match(reasons[0], /^a\.ts: listed, but on main it is not a file/);
});

test("a listed file main does not have fails closed, whatever the branch does", () => {
  const reasons = judge([], { "a.ts": BASE["a.ts"] }, BASE);
  assert.equal(reasons.length, 1);
  assert.match(reasons[0], /^b\.json: listed, but main does not have it/);
});

// Read from git, not the disk: CI's lint job checks out only some folders.
test("the config line lists files that this commit has", () => {
  assert.ok(LISTED.length > 0);
  for (const file of LISTED) {
    const entry = execFileSync("git", ["ls-tree", "--full-tree", "HEAD", "--", file], {
      cwd: REPO_ROOT,
      encoding: "utf8",
    });
    assert.match(entry, /^\d+ blob [0-9a-f]+\t/, file);
  }
});

// Why the workflows do not run the check as intended; empty when it does. Since owner 12-18 the check job skips on
// the owner's own pull requests (another author's runs over its own commits) and Fork tests full calls the workflow
// on main, over the main commits since its last green run (fork-contracts.test.py, checks-daily and light-owner,
// evaluates the if: expressions; this pins the step and the call).
function workflowProblems(workflow, daily, audit = fs.readFileSync(AUDIT, "utf8")) {
  const problems = [];
  const expect = (ok, why) => ok || problems.push(why);
  const step = workflow.match(
    /^ {6}- name: Refuse changes to upstream files[^\n]*\n((?: {8}.*\n|\n)+)/m,
  );
  expect(step, "no step runs the upstream files check");
  const body = step?.[1] ?? "";
  expect(
    /^ {8}run: node \.github\/scripts\/fork-upstream-files-check\.cjs --config-ref "\$DEFAULT_SHA" "\$BASE_SHA" "\$HEAD_SHA" "\$UPSTREAM_FILES"$/m.test(
      body,
    ),
    "the step does not run the check on $BASE_SHA $HEAD_SHA with the list and main's approvals",
  );
  expect(
    /^ {10}DEFAULT_SHA: \$\{\{ github\.sha \}\}$/m.test(body),
    "the approvals are not read from the main commit the run checks",
  );
  expect(CONFIG_LINE.test(body), "the list is not the step's UPSTREAM_FILES line");
  expect(
    // Runs when the schema step refused too; only a missing range (the range step failed) or the owner's light lane
    // (fork-contracts.test.py, light-owner) skips it.
    /^ {8}if: \$\{\{ !cancelled\(\) && steps\.range\.outputs\.base != '' && steps\.light\.outputs\.light != 'true' \}\}$/m.test(
      body,
    ),
    "the step is skipped when the schema step refuses, or runs without a range",
  );
  expect(
    /^ {10}BASE_SHA: \$\{\{ steps\.range\.outputs\.base \}\}$/m.test(body) &&
      /^ {10}HEAD_SHA: \$\{\{ steps\.range\.outputs\.head \}\}$/m.test(body),
    "the step does not judge the range (the main commits since the last green daily run, or a pull request's)",
  );
  expect(
    /run: node --test .*fork-upstream-files-check\.test\.cjs/.test(workflow),
    "the workflow does not run these tests",
  );
  // The step must be in the guarded job, not a new job or workflow.
  const jobs = workflow.split(/^ {2}(?=\w+:\n)/m);
  const job = jobs.find((part) => part.includes('fork-upstream-files-check.cjs --config-ref "'));
  expect(job?.startsWith("no_schema_changes:"), "the step is not in the no_schema_changes job");
  expect(
    /^ {4}if: \$\{\{ .*&& \(github\.event_name != 'pull_request_target' \|\| !\(github\.event\.action == 'synchronize' && github\.event\.pull_request\.user\.id == github\.repository_owner_id && github\.event\.sender\.id == github\.repository_owner_id\)\) \}\}$/m.test(
      job ?? "",
    ),
    "the check job does not skip on the owner's own pushes to the owner's pull requests",
  );
  expect(/^ {2}workflow_call:$/m.test(workflow), "Fork tests full cannot call the workflow");
  // Fork tests full calls it on main.
  const dailyJobs = daily.split(/^ {2}(?=\w+:\n)/m);
  const caller = dailyJobs.find((part) =>
    /^ {4}uses: \.\/\.github\/workflows\/fork-checks\.yml$/m.test(part),
  );
  expect(caller, "Fork tests full does not call the workflow");
  const callerIf = caller?.match(/^ {4}if: (.*)$/m)?.[1];
  expect(
    callerIf === undefined ||
      /^\$\{\{ github\.repository_id == '\d+' && github\.ref == 'refs\/heads\/main' \}\}$/.test(
        callerIf,
      ),
    "Fork tests full's call does not run on main",
  );
  // The nightly audit runs Fork tests full, and queues a fix for a red run (a finding).
  const suites = JSON.parse(audit).suites ?? [];
  expect(
    suites.some((suite) => suite.workflow === path.basename(DAILY)),
    "the nightly audit does not run Fork tests full",
  );
  return problems;
}

const read = () => [fs.readFileSync(WORKFLOW, "utf8"), fs.readFileSync(DAILY, "utf8")];

test("the check runs in the schema job over the main commits since the last green run of Fork tests full, and on other authors' pull requests", () => {
  assert.deepEqual(workflowProblems(...read()), []);
});

test("a workflow that drops, skips or mis-feeds the check fails the contract", () => {
  const [workflow, daily] = read();
  const mutants = {
    "no list": [workflow.replace(CONFIG_LINE, ""), daily],
    "no if": [
      workflow.replace(
        /^ {8}if: \$\{\{ !cancelled\(\) && steps\.range\.outputs\.base != '' && steps\.light\.outputs\.light != 'true' \}\}\n/m,
        "",
      ),
      daily,
    ],
    "skipped when the schema step refuses": [
      workflow.replace(
        /^( {6}- name: Refuse changes to upstream files[^\n]*\n {8}if: \$\{\{ )!cancelled\(\) && /m,
        "$1",
      ),
      daily,
    ],
    "approvals from the range's start": [
      workflow.replace(
        /(- name: Refuse changes to upstream files[^]*? {10}DEFAULT_SHA: )\$\{\{ github\.sha \}\}/,
        "$1${{ steps.range.outputs.base }}",
      ),
      daily,
    ],
    "no approvals ref": [
      workflow.replace('files-check.cjs --config-ref "$DEFAULT_SHA" ', "files-check.cjs "),
      daily,
    ],
    "base for head": [
      workflow.replace(
        /"\$BASE_SHA" "\$HEAD_SHA" "\$UPSTREAM_FILES"/,
        '"$HEAD_SHA" "$HEAD_SHA" "$UPSTREAM_FILES"',
      ),
      daily,
    ],
    "the pull request's base again": [
      workflow.replace(
        /(- name: Refuse changes to upstream files[^]*? {10}BASE_SHA: )\$\{\{ steps\.range\.outputs\.base \}\}/,
        "$1${{ github.event.pull_request.base.sha }}",
      ),
      daily,
    ],
    "no tests": [
      workflow.replace(" .github/scripts/fork-upstream-files-check.test.cjs", ""),
      daily,
    ],
    "no step": [
      workflow.replace(/^ {6}- name: Refuse changes to upstream files[^\n]*\n(?: {8}.*\n)+/m, ""),
      daily,
    ],
    "runs on the owner's pull requests": [
      workflow.replace(
        / && \(github\.event_name != 'pull_request_target' \|\| .*\)\) \}\}$/m,
        " }}",
      ),
      daily,
    ],
    "not callable": [workflow.replace(/^ {2}workflow_call:\n/m, ""), daily],
    "dropped from the night run": [
      workflow,
      daily.replace(/^ {4}uses: \.\/\.github\/workflows\/fork-checks\.yml\n/m, ""),
    ],
    "skipped in the night run": [
      workflow,
      daily.replace(/^( {2}fork_checks:\n(?: {4}.*\n|\s*#.*\n)*? {4}if: \$\{\{ )/m, "$1false && "),
    ],
    "the nightly audit does not run it": [
      workflow,
      daily,
      JSON.stringify({ suites: [{ workflow: "fork-tests-daily.yml" }] }),
    ],
  };
  for (const [label, [text, dailyText, auditText]] of Object.entries(mutants)) {
    assert.ok(text !== workflow || dailyText !== daily || auditText !== undefined, label);
    assert.notDeepEqual(workflowProblems(text, dailyText, auditText), [], label);
  }
});

test("the check's own files are guarded by the schema check (a PR cannot weaken it)", () => {
  for (const file of [SCRIPT, `${SCRIPT.replace(/\.cjs$/, "")}.test.cjs`, WORKFLOW]) {
    assert.ok(CHECK_FILES.includes(path.relative(REPO_ROOT, file)), file);
  }
  assert.ok(CHECK_FILES.includes(APPROVALS));
});

// Read from git, not the disk, as above. A broken file would fail every pull request.
test("this commit's approvals file parses and approves only listed files", () => {
  const text = execFileSync("git", ["show", `HEAD:${APPROVALS}`], {
    cwd: REPO_ROOT,
    encoding: "utf8",
  });
  for (const entry of parseApprovals(text)) {
    for (const file of entry.files) assert.ok(LISTED.includes(file), file);
  }
});

function scratchRepo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-upstream-files-check-"));
  const env = {
    ...process.env,
    GIT_CONFIG_GLOBAL: os.devNull,
    GIT_CONFIG_NOSYSTEM: "1",
    GIT_AUTHOR_NAME: "test",
    GIT_AUTHOR_EMAIL: "test@example.invalid",
    GIT_COMMITTER_NAME: "test",
    GIT_COMMITTER_EMAIL: "test@example.invalid",
  };
  const git = (...args) => execFileSync("git", args, { cwd: dir, env, encoding: "utf8" }).trim();
  const commit = (files, message = "change") => {
    for (const [file, text] of Object.entries(files)) {
      const target = path.join(dir, file);
      if (text === null) {
        fs.rmSync(target);
        continue;
      }
      fs.mkdirSync(path.dirname(target), { recursive: true });
      fs.writeFileSync(target, text);
    }
    git("add", "-A");
    git("commit", "-q", "--allow-empty", "-m", message);
    return git("rev-parse", "HEAD");
  };
  git("init", "-q", "-b", "main");
  const check = (base, head, list = LISTED.join(" "), { configRef, pr } = {}) => {
    const runEnv = { ...env };
    delete runEnv.GITHUB_EVENT_PATH;
    if (pr !== undefined) {
      runEnv.GITHUB_EVENT_PATH = path.join(dir, ".git", "event.json");
      fs.writeFileSync(runEnv.GITHUB_EVENT_PATH, JSON.stringify({ pull_request: { number: pr } }));
    }
    const args = configRef ? ["--config-ref", configRef] : [];
    const result = spawnSync(process.execPath, [SCRIPT, ...args, base, head, list], {
      cwd: dir,
      env: runEnv,
      encoding: "utf8",
    });
    return { code: result.status, output: result.stdout + result.stderr };
  };
  const done = () => fs.rmSync(dir, { recursive: true, force: true });
  return { dir, git, commit, check, done };
}

const UPSTREAM_TREE = {
  [LISTED[0]]: "export const orchestrator = 1;\n",
  [LISTED[1]]: '{ "budget": 1 }\n',
  [OTHER]: "export const x = 1;\n",
};

function prAgainstBase(files) {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    const head = repo.commit(files, "pr");
    return repo.check(base, head);
  } finally {
    repo.done();
  }
}

for (const file of LISTED) {
  test(`e2e: a pull request that edits ${path.basename(file)} is refused, naming it`, () => {
    const result = prAgainstBase({ [file]: `${UPSTREAM_TREE[file]}// fork\n` });
    assert.equal(result.code, 1, result.output);
    assert.ok(result.output.includes(`- ${file}: this branch changes it`), result.output);
    assert.match(
      result.output,
      /first take it off the list in \.github\/workflows\/fork-checks\.yml/,
    );
    assert.doesNotMatch(result.output, /owner/);
  });

  test(`e2e: deleting or renaming ${path.basename(file)} is refused`, () => {
    const deleted = prAgainstBase({ [file]: null });
    assert.equal(deleted.code, 1, deleted.output);
    assert.ok(
      deleted.output.includes(`- ${file}: this branch deletes or renames it`),
      deleted.output,
    );
    const repo = scratchRepo();
    try {
      const base = repo.commit(UPSTREAM_TREE, "upstream");
      repo.git("mv", file, `${file}.moved`);
      const renamed = repo.check(base, repo.commit({}, "rename"));
      assert.equal(renamed.code, 1, renamed.output);
      assert.ok(
        renamed.output.includes(`- ${file}: this branch deletes or renames it`),
        renamed.output,
      );
    } finally {
      repo.done();
    }
  });
}

test("e2e: an approval on main lets only its pull request edit the file; others stay refused", () => {
  const repo = scratchRepo();
  try {
    const file = LISTED[0];
    const approval = (pr, files = [file]) =>
      JSON.stringify({ approvals: [{ pr, files, decision: "https://example.invalid/decision" }] });
    const workflow = ".github/workflows/fork-checks.yml";
    const base = repo.commit(
      { ...UPSTREAM_TREE, [workflow]: fs.readFileSync(WORKFLOW, "utf8") },
      "upstream",
    );
    repo.git("checkout", "-q", "-b", "pr", base);
    const head = repo.commit({ [file]: `${UPSTREAM_TREE[file]}// fork\n` }, "pr");
    // The pull request's own approval does not count: the file is read at the config ref only.
    const selfApproved = repo.commit({ [APPROVALS]: approval(7) }, "self-approve");
    assert.equal(repo.check(base, selfApproved, undefined, { configRef: base, pr: 7 }).code, 1);
    repo.git("checkout", "-q", "main");
    // No approvals file on main: nothing is approved.
    assert.equal(repo.check(base, head, undefined, { configRef: base, pr: 7 }).code, 1);
    const main = repo.commit({ [APPROVALS]: approval(7) }, "approve");
    const approved = repo.check(base, head, undefined, { configRef: main, pr: 7 });
    assert.equal(approved.code, 0, approved.output);
    assert.ok(
      approved.output.includes(`${file}: changed, approved for this pull request by https://`),
      approved.output,
    );
    // A light head run has no PR event. Only main can grant the edit, even when the branch
    // supplies its own approval, changes the guarded paths and names an approved PR in its subject.
    repo.git("checkout", "-q", "-b", "light", base);
    repo.commit(
      { [file]: "// fork\n", [APPROVALS]: approval(7), [workflow]: "  UPSTREAM_FILES: " + OTHER },
      "edit (#7)",
    );
    const light = (number, ref) =>
      spawnSync(process.execPath, [SCRIPT, "--light-pr", number, ref], {
        cwd: repo.dir,
        encoding: "utf8",
      });
    for (const [number, ref] of [
      ["7", base],
      ["8", main],
    ]) {
      const result = light(number, ref);
      assert.equal(result.status, 1, result.stderr);
      assert.ok(result.stderr.includes(`- ${file}: this branch changes it`), result.stderr);
    }
    assert.equal(light("", main).status, 2);
    const allowed = light("7", main);
    assert.equal(allowed.status, 0, allowed.stderr);
    assert.match(allowed.stdout, /approved for this pull request/);
    repo.git("checkout", "-q", "main");
    // Another pull request, a run without an event (its commit "pr" names no pull request), and no
    // config ref stay refused.
    assert.equal(repo.check(base, head, undefined, { configRef: main, pr: 8 }).code, 1);
    assert.equal(repo.check(base, head, undefined, { configRef: main }).code, 1);
    assert.equal(repo.check(base, head, undefined, { pr: 7 }).code, 1);
    // An approval covers a content edit only, never a delete.
    repo.git("checkout", "-q", "pr");
    const deleted = repo.commit({ [file]: null }, "delete");
    const refused = repo.check(base, deleted, undefined, { configRef: main, pr: 7 });
    assert.equal(refused.code, 1, refused.output);
    assert.ok(refused.output.includes(`- ${file}: this branch deletes or renames it`));
    // Nor an edit made executable at the same time.
    repo.git("checkout", "-q", "pr");
    fs.writeFileSync(path.join(repo.dir, file), `${UPSTREAM_TREE[file]}// fork 2\n`, {
      mode: 0o755,
    });
    fs.chmodSync(path.join(repo.dir, file), 0o755);
    const chmod = repo.check(base, repo.commit({}, "edit and chmod"), undefined, {
      configRef: main,
      pr: 7,
    });
    assert.equal(chmod.code, 1, chmod.output);
    assert.ok(chmod.output.includes(`- ${file}: this branch changes it and its file mode or type`));
    // A broken approvals file fails closed, naming it.
    repo.git("checkout", "-q", "main");
    const entry = (fields) =>
      JSON.stringify({ approvals: [{ pr: 7, files: [file], decision: "https://e", ...fields }] });
    for (const text of [
      "{",
      approval("7"),
      approval(0),
      approval(7, []),
      entry({ files: [""] }),
      entry({ decision: "see the issue" }),
      '{"approvals": {}}',
    ]) {
      const broken = repo.commit({ [APPROVALS]: text }, "broken");
      const result = repo.check(base, head, undefined, { configRef: broken, pr: 7 });
      assert.equal(result.code, 1, text);
      assert.match(
        result.output,
        /fork-upstream-files-approvals\.json at \w+ cannot be read/,
        text,
      );
    }
  } finally {
    repo.done();
  }
});

test("e2e: the daily run (no pull request) passes an approved edit merged in its range; an unapproved one fails it", () => {
  const { subjectPullRequest } = require(SCRIPT);
  assert.equal(subjectPullRequest("feat: a (#881) (#1993)"), 1993);
  assert.equal(subjectPullRequest("Merge pull request #12 from o/b"), 12);
  assert.equal(subjectPullRequest("fix: no number"), undefined);
  const repo = scratchRepo();
  try {
    const file = LISTED[0];
    const approval = JSON.stringify({
      approvals: [{ pr: 7, files: [file], decision: "https://example.invalid/decision" }],
    });
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    repo.commit({ [APPROVALS]: approval }, "approve the edit (#6)");
    const approvedEdit = repo.commit({ [file]: `${UPSTREAM_TREE[file]}// fork\n` }, "edit it (#7)");
    const green = repo.check(base, approvedEdit, undefined, { configRef: approvedEdit });
    assert.equal(green.code, 0, green.output);
    assert.ok(green.output.includes(`${file}: changed, approved for #7 by https://`), green.output);
    // Another pull request's edit of the same file in the range, or a commit without one, fails it.
    for (const subject of ["edit it again (#8)", "edit it directly"]) {
      repo.git("checkout", "-q", "--detach", approvedEdit);
      const red = repo.commit(
        { [file]: `${UPSTREAM_TREE[file]}// fork\n// ${subject}\n` },
        subject,
      );
      const result = repo.check(base, red, undefined, { configRef: red });
      assert.equal(result.code, 1, `${subject}: ${result.output}`);
      assert.ok(result.output.includes(`- ${file}: this branch changes it`), result.output);
    }
  } finally {
    repo.done();
  }
});

test("e2e: the test-name check still runs on the base and head after --config-ref", () => {
  const repo = scratchRepo();
  try {
    const names = JSON.stringify({ roots: [".github/scripts/"], allow: {} });
    const base = repo.commit({ ...UPSTREAM_TREE, ".github/fork-test-names.json": names }, "base");
    // Built from parts, so this file does not carry the flagged name itself.
    const test = `test("${["pr", "1234"].join(" ")} is fixed", () => {});\n`;
    const head = repo.commit({ ".github/scripts/x.test.cjs": test }, "pr");
    const result = repo.check(base, head, undefined, { configRef: base });
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /names a PR, issue or round/);
  } finally {
    repo.done();
  }
});

test("e2e: a mode change of a listed file is refused", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    repo.git("update-index", "--chmod=+x", LISTED[0]);
    repo.git("commit", "-q", "-m", "chmod");
    const result = repo.check(base, repo.git("rev-parse", "HEAD"));
    assert.equal(result.code, 1, result.output);
    assert.ok(
      result.output.includes(`- ${LISTED[0]}: this branch changes its file mode`),
      result.output,
    );
  } finally {
    repo.done();
  }
});

test("e2e: an unrelated pull request passes and says what it checked; a rerun says the same", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    const head = repo.commit({ [OTHER]: "export const x = 2;\n", "README.md": "fork\n" }, "pr");
    const first = repo.check(base, head);
    assert.equal(first.code, 0, first.output);
    assert.match(
      first.output,
      /No upstream file changes \(2 listed files, 2 changed files checked\)/,
    );
    assert.deepEqual(repo.check(base, head), first);
  } finally {
    repo.done();
  }
});

test("e2e: an empty pull request (head is the base) passes", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    const result = repo.check(base, base);
    assert.equal(result.code, 0, result.output);
    assert.match(result.output, /0 changed files checked/);
  } finally {
    repo.done();
  }
});

test("e2e: a branch that edits a listed file and then reverts the edit passes", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    repo.commit({ [LISTED[0]]: "// tried\n" }, "try");
    const head = repo.commit({ [LISTED[0]]: UPSTREAM_TREE[LISTED[0]] }, "revert");
    passes(repo.check(base, head));
  } finally {
    repo.done();
  }
});

test("e2e: the list is read from the arguments, so a new path is guarded once it is listed", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    const head = repo.commit({ [OTHER]: "export const x = 2;\n" }, "pr");
    passes(repo.check(base, head));
    const listed = repo.check(base, head, `${LISTED.join(" ")} ${OTHER}`);
    assert.equal(listed.code, 1, listed.output);
    assert.ok(listed.output.includes(`- ${OTHER}: this branch changes it`), listed.output);
    const none = repo.check(base, head, "  ");
    assert.equal(none.code, 2, none.output);
    assert.match(none.output, /Usage:/);
  } finally {
    repo.done();
  }
});

test("e2e: a listed file main no longer has fails every pull request, naming the list", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "upstream");
    const head = repo.commit({ [OTHER]: "export const x = 2;\n" }, "pr");
    const result = repo.check(base, head, `${LISTED.join(" ")} apps/server/src/Gone.ts`);
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /Gone\.ts: listed, but main does not have it/);
    assert.match(result.output, /fork-checks\.yml/);
  } finally {
    repo.done();
  }
});

// Upstream changes a listed file; fork-follow rebases the fork's series onto it and moves main.
function upstreamSync() {
  const repo = scratchRepo();
  repo.commit({ ...UPSTREAM_TREE, [LISTED[0]]: "export const orchestrator = 0;\n" }, "upstream v0");
  const upstreamOld = repo.commit(UPSTREAM_TREE, "upstream v1");
  const series = repo.commit({ "fork/feature.ts": "export {};\n" }, "fork: feature");
  repo.git("branch", "old-main", series);
  repo.git("checkout", "-q", "-b", "upstream", upstreamOld);
  const upstreamNew = repo.commit(
    { [LISTED[0]]: "export const orchestrator = 2;\n", [LISTED[1]]: '{ "budget": 2 }\n' },
    "upstream v2",
  );
  repo.git("checkout", "-q", "-b", "new-main", upstreamNew);
  repo.git("cherry-pick", series);
  const newMain = repo.git("rev-parse", "HEAD");
  return { repo, upstreamOld, upstreamNew, series, newMain };
}
const PASSED = /No upstream file changes \(2 listed files, \d+ changed files checked\)/;
function passes(result) {
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, PASSED);
}

test("e2e: an upstream sync stays green: fork-follow's series and a PR on the new main", () => {
  const { repo, upstreamNew, newMain } = upstreamSync();
  try {
    // fork-follow judges the series against the upstream release it sits on.
    passes(repo.check(upstreamNew, newMain));
    // A new pull request on the moved main.
    repo.git("checkout", "-q", "-b", "pr", newMain);
    const pr = repo.commit({ [OTHER]: "export const x = 2;\n" }, "pr");
    passes(repo.check(newMain, pr));
  } finally {
    repo.done();
  }
});

test("e2e: a PR whose base moved (main rebased onto a newer upstream) is not blamed for upstream", () => {
  const { repo, upstreamNew, series, newMain } = upstreamSync();
  try {
    // A pull request opened from the old main, before the sync.
    repo.git("checkout", "-q", "-b", "pr", series);
    const old = repo.commit({ [OTHER]: "export const x = 2;\n" }, "pr");
    passes(repo.check(newMain, old));
    // The same branch takes upstream's change another way (a cherry-pick, not a rebase onto main):
    // its merge-base with main stays old, but it carries main's copies, so it changes nothing.
    repo.git("cherry-pick", upstreamNew);
    passes(repo.check(newMain, repo.git("rev-parse", "HEAD")));
    // A real edit is still refused against the moved base.
    const edit = repo.commit({ [LISTED[1]]: '{ "budget": 3 }\n' }, "edit budget");
    const refused = repo.check(newMain, edit);
    assert.equal(refused.code, 1, refused.output);
    assert.ok(refused.output.includes(`- ${LISTED[1]}: this branch changes it`), refused.output);
  } finally {
    repo.done();
  }
});

test("e2e: a branch behind a main that moved forward normally is judged on its own edits", () => {
  const repo = scratchRepo();
  try {
    const base = repo.commit(UPSTREAM_TREE, "fork main");
    repo.git("checkout", "-q", "-b", "pr");
    const unrelated = repo.commit({ "README.md": "notes\n" }, "docs");
    repo.git("checkout", "-q", "main");
    const moved = repo.commit({ [OTHER]: "export const x = 9;\n" }, "fork: more");
    passes(repo.check(moved, unrelated));
    repo.git("checkout", "-q", "pr");
    const edit = repo.commit({ [LISTED[0]]: "// fork\n" }, "edit");
    assert.equal(repo.check(moved, edit).code, 1);
    assert.equal(repo.check(base, edit).code, 1);
  } finally {
    repo.done();
  }
});
