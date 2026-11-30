// Tests for fork-follow-config.cjs, the follow config's checker: check() on its own, and the
// script run as fork-follow-config.sh runs it (the config on stdin). Run:
//   node --test .github/scripts/fork-follow-config.test.cjs
// The shell side (which value wins, a refused file) is in fork-follow-config.test.sh.
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const test = require("node:test");
const { check } = require("./fork-follow-config.cjs");

const SCRIPT = path.join(__dirname, "fork-follow-config.cjs");
const json = (value) => JSON.stringify(value);

test("a full config prints one line per key, in a fixed order", () => {
  const result = check(
    json({ channel: "stable", seriesBranch: "release/v2", upstream: "owner/name", version: 1 }),
  );
  assert.deepEqual(result, {
    lines: ["upstream=owner/name", "seriesBranch=release/v2", "channel=stable"],
  });
});

test("a config with only a version prints nothing", () => {
  assert.deepEqual(check(json({ version: 1 })), { lines: [] });
});

test("a file it cannot read whole is refused", () => {
  assert.match(check("{").problem, /^is not valid JSON/);
  assert.equal(check("[]").problem, "must be one JSON object");
  assert.equal(check("null").problem, "must be one JSON object");
  assert.equal(check(json({ upstream: "owner/name" })).problem, 'must say "version": 1');
  assert.equal(check(json({ version: 2 })).problem, 'must say "version": 1');
  assert.match(
    check(json({ version: 1, upstrem: "owner/name" })).problem,
    /keys it does not know: upstrem/,
  );
});

test("an upstream GitHub would not accept is refused", () => {
  for (const upstream of [
    7,
    "owner",
    "a/b/c",
    "-owner/name",
    "own--er/name",
    "owner/..",
    "owner/a b",
  ]) {
    assert.match(check(json({ version: 1, upstream })).problem, /^"upstream" /, String(upstream));
  }
  assert.deepEqual(check(json({ version: 1, upstream: "o-wn3r/na.me_x-1" })), {
    lines: ["upstream=o-wn3r/na.me_x-1"],
  });
});

test("a series branch that is a pattern or not a git branch name is refused", () => {
  for (const seriesBranch of ["", "rel*", "-main", "a//b", "a/.b", "a..b", "main.", "x.lock", 3]) {
    assert.match(
      check(json({ version: 1, seriesBranch })).problem,
      /^"seriesBranch" /,
      String(seriesBranch),
    );
  }
});

test("a series branch git check-ref-format --branch refuses, or a full ref name, is refused", () => {
  for (const seriesBranch of ["HEAD", "refs/heads/main", "refs/main", "origin/main"]) {
    assert.match(
      check(json({ version: 1, seriesBranch })).problem,
      /^"seriesBranch" /,
      String(seriesBranch),
    );
  }
  assert.deepEqual(check(json({ version: 1, seriesBranch: "HEADS" })), {
    lines: ["seriesBranch=HEADS"],
  });
});

test("every series branch it accepts, git check-ref-format --branch accepts too", () => {
  for (const seriesBranch of [
    "HEAD",
    "main",
    "release/v2",
    "a.b",
    "refs/heads/main",
    "x.lock",
    "a/.b",
    "@",
    "-x",
  ]) {
    if (check(json({ version: 1, seriesBranch })).problem) continue;
    const git = spawnSync("git", ["check-ref-format", "--branch", seriesBranch], {
      encoding: "utf8",
      cwd: __dirname,
    });
    assert.equal(git.status, 0, `${seriesBranch}: ${git.stderr}`);
  }
});

test("a key given twice is refused, not read last-wins", () => {
  assert.equal(
    check('{"version": 1, "upstream": "a/b", "upstream": "c/d"}').problem,
    'has a key given twice: "upstream"',
  );
  assert.equal(
    check('{"version": 1, "chan\\u006eel": "stable", "channel": "nightly"}').problem,
    'has a key given twice: "channel"',
  );
  assert.deepEqual(check('{"version": 1, "upstream": "a/b", "channel": "stable"}'), {
    lines: ["upstream=a/b", "channel=stable"],
  });
  assert.equal(
    check('{"version": 1, "upstream": "o/\\"upstream\\":"}').problem,
    '"upstream" has a name GitHub would not accept',
  );
});

test("an upstream named with .git is refused", () => {
  for (const upstream of ["o/n.git", "o/n.GIT"]) {
    assert.equal(
      check(json({ version: 1, upstream })).problem,
      '"upstream" must name the repository without ".git"',
      upstream,
    );
  }
  assert.deepEqual(check(json({ version: 1, upstream: "o/n.gitx" })), {
    lines: ["upstream=o/n.gitx"],
  });
});

test("a channel other than nightly or stable is refused", () => {
  assert.equal(
    check(json({ version: 1, channel: "beta" })).problem,
    '"channel" must be nightly or stable',
  );
});

test("run by path, it reads stdin and exits 1 with the reason on a refused file", () => {
  const good = spawnSync(process.execPath, [SCRIPT], {
    input: json({ version: 1, upstream: "owner/name", channel: "nightly" }),
    encoding: "utf8",
  });
  assert.equal(good.status, 0, good.stderr);
  assert.equal(good.stdout, "upstream=owner/name\nchannel=nightly\n");
  assert.equal(good.stderr, "");

  const bad = spawnSync(process.execPath, [SCRIPT], {
    input: json({ version: 1, channel: "beta" }),
    encoding: "utf8",
  });
  assert.equal(bad.status, 1);
  assert.equal(bad.stdout, "");
  assert.equal(bad.stderr, '"channel" must be nightly or stable\n');
});

test("required as a module, it reads no stdin", () => {
  const run = spawnSync(
    process.execPath,
    ["-e", `require(${json(SCRIPT)}); console.log("loaded")`],
    { input: "", encoding: "utf8", timeout: 10_000 },
  );
  assert.equal(run.status, 0, run.stderr);
  assert.equal(run.stdout, "loaded\n");
});
