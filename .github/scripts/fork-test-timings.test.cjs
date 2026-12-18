const assert = require("node:assert/strict");
const test = require("node:test");

const { merge, KEEP_RUNS } = require("./fork-test-timings.cjs");

const tracked = (file) => file !== "gone.test.ts";

test("a measured file moves half way to its new time; an unmeasured one keeps its old; a deleted one goes", () => {
  const used = {
    "//": "note",
    unit: "seconds",
    runs: ["1"],
    model: { slice: { perFile: 1 } },
    files: { "a.test.ts": 10, "b.test.ts": 4, "gone.test.ts": 9 },
  };
  const fresh = {
    unit: "seconds",
    runs: ["2"],
    model: {},
    files: { "a.test.ts": 20, "new.test.ts": 3 },
  };
  assert.deepEqual(merge(used, fresh, tracked), {
    "//": "note",
    unit: "seconds",
    runs: ["1", "2"],
    model: { slice: { perFile: 1 } },
    files: { "a.test.ts": 15, "b.test.ts": 4, "new.test.ts": 3 },
  });
});

test("a run again adds no run twice and keeps the newest few; a broken used table starts from the fresh one", () => {
  const runs = Array.from({ length: KEEP_RUNS }, (_, i) => String(i));
  const merged = merge(
    { unit: "seconds", runs, files: {} },
    { runs: ["4", "9"], files: { "a.test.ts": 1 } },
    tracked,
  );
  assert.deepEqual(merged.runs, ["1", "2", "3", "4", "9"]);
  for (const used of [undefined, null, {}, { files: "x" }])
    assert.deepEqual(merge(used, { runs: ["9"], files: { "a.test.ts": 1 } }, tracked).files, {
      "a.test.ts": 1,
    });
  assert.throws(() => merge({}, { files: null }, tracked), /no files/);
});
