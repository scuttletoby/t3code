const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const { units, plan, parseLog, tableFromLogs, PER_FILE } = require("./fork-web-shards.cjs");

const table = (files) => JSON.stringify({ unit: "seconds", runs: ["1"], files });

test("each file lands in exactly one shard, cut by measured seconds; a new file counts the median", () => {
  const files = [
    "src/a.browser.test.tsx",
    "src/b.test.ts",
    "src/c.test.ts",
    "src/d.test.ts",
    "src/new.test.ts",
  ];
  const shards = plan(
    files,
    table({
      "src/a.browser.test.tsx": 30,
      "src/b.test.ts": 1,
      "src/c.test.ts": 2,
      "src/d.test.ts": 3,
    }),
    2,
  );
  assert.deepEqual(shards.flatMap((shard) => shard.files).toSorted(), files.toSorted());
  // The browser file alone outweighs the rest: by count each shard would get two or three files.
  assert.deepEqual(shards[0].files, ["src/a.browser.test.tsx"]);
  // new.test.ts weighs the median of 1, 2, 3, 30: 2.5 s.
  assert.equal(shards[1].seconds, 1 + 2 + 3 + 2.5 + 4 * PER_FILE);
});

test("a file whose path is part of another's goes with it: vitest's filter would run both", () => {
  assert.deepEqual(units(["src/A.test.ts", "src/a.test.tsx", "src/b.test.ts"]), [
    ["src/A.test.ts", "src/a.test.tsx"],
    ["src/b.test.ts"],
  ]);
  const shards = plan(
    ["src/x.test.ts", "src/x.test.tsx", "src/y.test.ts"],
    table({ "src/y.test.ts": 1 }),
    3,
  );
  assert.ok(shards.some((shard) => shard.files.join() === "src/x.test.ts,src/x.test.tsx"));
});

test("no usable table: every file costs the same, and every file still lands somewhere", () => {
  for (const text of [
    undefined,
    "{",
    table({}),
    JSON.stringify({ unit: "ms", files: { "src/a.test.ts": 1 } }),
  ]) {
    const shards = plan(["src/a.test.ts", "src/b.test.ts"], text, 2);
    assert.deepEqual(
      shards.map((shard) => shard.files.length),
      [1, 1],
    );
  }
});

test("refresh reads each file's test time from vitest's lines, with or without a project label", () => {
  const log = [
    "2026-12-13T13:05:13.3126872Z  \x1b[32m✓\x1b[39m \x1b[30m\x1b[42m unit \x1b[49m\x1b[39m src/session-logic.test.ts \x1b[2m(\x1b[22m\x1b[2m34 tests\x1b[22m\x1b[2m)\x1b[22m\x1b[32m 96\x1b[2mms\x1b[22m\x1b[39m",
    "2026-12-13T13:09:50.3683013Z  ✓  browser (chromium)  src/components/T.browser.test.tsx (1 test) 769ms",
    "2026-12-13T13:09:51.0000000Z  ✓ src/plain.test.ts (2 tests) 1.5s",
    "2026-12-13T13:09:52.0000000Z  Test Files  658 passed (658)",
  ].join("\n");
  assert.deepEqual(parseLog(log), {
    "src/session-logic.test.ts": 0.096,
    "src/components/T.browser.test.tsx": 0.769,
    "src/plain.test.ts": 1.5,
  });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "web-shards-"));
  try {
    fs.writeFileSync(path.join(dir, "7-1.log"), " ✓ src/a.test.ts (1 test) 100ms\n");
    fs.writeFileSync(path.join(dir, "7-2.log"), " ✓ src/b.test.ts (1 test) 300ms\n");
    fs.writeFileSync(path.join(dir, "8-3.log"), " ✓ src/a.test.ts (1 test) 300ms\n");
    assert.deepEqual(tableFromLogs(dir), {
      unit: "seconds",
      runs: ["7", "8"],
      files: { "src/a.test.ts": 0.2, "src/b.test.ts": 0.3 },
    });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
