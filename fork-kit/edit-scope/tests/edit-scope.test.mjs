// edit-scope: one test per behaviour, on synthetic part lists and PNGs made here (no project data).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";

import { encodePng } from "../../matched-views/lib/png.mjs";
import { CONSTRAINTS_FORMAT, PARTS_FORMAT, check } from "../edit-scope.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "edit-scope.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "edit-scope-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace() {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  NodeFS.mkdirSync(dir, { recursive: true });
  const file = (name, doc) => {
    const f = NodePath.join(dir, name);
    NodeFS.writeFileSync(f, typeof doc === "string" ? doc : JSON.stringify(doc));
    return f;
  };
  return { dir, file, out: NodePath.join(dir, "out") };
}

// A small synthetic structure: a trunk, three limbs with a tip each, and a seed per part.
function structure() {
  const parts = [
    { id: "trunk", kind: "stem", bounds: { min: [0, 0, 0], max: [1, 8, 1] }, transform: [0, 0, 0] },
  ];
  for (let i = 0; i < 3; i++) {
    const x = (i - 1) * 4;
    parts.push({
      id: `limb-${i}`,
      kind: "limb",
      bounds: { min: [x, 5, 0], max: [x + 1, 7, 1] },
      transform: [x, 5, 0],
    });
    parts.push({
      id: `limb-${i}/tip`,
      kind: "tip",
      bounds: { min: [x, 7, 0], max: [x + 1, 9, 1] },
      transform: [x, 7, 0],
    });
  }
  return {
    format: PARTS_FORMAT,
    params: { height: 9 },
    parts: parts.map((p, i) => ({ ...p, hash: `sha256:${i}`, seed: 100 + i })),
  };
}

const constraints = (more = {}) => ({ format: CONSTRAINTS_FORMAT, ...more });
const run = (...args) =>
  NodeChildProcess.spawnSync(process.execPath, [TOOL, ...args], { encoding: "utf8" });
const rules = (report) =>
  report.violations.map((v) => `${v.rule}:${v.part ?? v.param ?? v.view ?? v.target}`);

NodeTest.test("pruning one allowed part passes and leaves every other part unchanged", () => {
  const w = workspace();
  const before = structure();
  const after = { ...before, parts: before.parts.filter((p) => p.id !== "limb-2/tip") };
  const c = constraints({ protected: ["trunk", "limb-0"], allowed: { change: ["limb-2/tip"] } });
  const args = [
    w.file("before.json", before),
    w.file("after.json", after),
    "--constraints",
    w.file("c.json", c),
  ];
  const r = run("check", ...args, "--out", w.out);
  NodeAssert.equal(r.status, 0, r.stdout + r.stderr);
  const report = JSON.parse(NodeFS.readFileSync(NodePath.join(w.out, "report.json"), "utf8"));
  NodeAssert.equal(report.pass, true);
  NodeAssert.deepEqual(report.counts, { parts: 7, unchanged: 6, changed: 0, added: 0, removed: 1 });
  // The undo list restores exactly the pruned part's before entry.
  NodeAssert.deepEqual(report.revert, [
    { id: "limb-2/tip", action: "restore", part: before.parts[6] },
  ]);
  NodeAssert.match(
    NodeFS.readFileSync(NodePath.join(w.out, "preview.html"), "utf8"),
    /Pass: the edit stayed/,
  );
});

NodeTest.test(
  "a change outside the allowed set fails, also when the allowed change is made",
  () => {
    const w = workspace();
    const before = structure();
    const after = structure();
    after.parts = after.parts.filter((p) => p.id !== "limb-2/tip");
    after.parts.find((p) => p.id === "limb-1/tip").hash = "sha256:regrown";
    after.parts.push({
      id: "limb-1/new",
      kind: "tip",
      bounds: { min: [0, 9, 0], max: [1, 10, 1] },
      hash: "h",
    });
    const report = check({
      before: w.file("b.json", before),
      after: w.file("a.json", after),
      constraints: w.file("c.json", constraints({ allowed: { change: ["limb-2/*"] } })),
      out: w.out,
    });
    NodeAssert.equal(report.pass, false);
    NodeAssert.deepEqual(rules(report).sort(), [
      "outside-allowed:limb-1/new",
      "outside-allowed:limb-1/tip",
    ]);
  },
);

NodeTest.test("any move of a protected part fails, however small", () => {
  const w = workspace();
  const before = structure();
  const after = structure();
  after.parts[0].transform = [0, 0, 1e-9];
  const c = constraints({ protected: ["trunk"], allowed: { change: ["*"] } });
  NodeAssert.throws(
    () =>
      check({
        before: w.file("b.json", before),
        after: w.file("a.json", after),
        constraints: w.file("c.json", c),
        out: w.out,
      }),
    /both protected and in the allowed change set/,
  );
  const ok = w.file(
    "c2.json",
    constraints({ protected: ["trunk"], allowed: { change: ["limb-*"] } }),
  );
  const r = run(
    "check",
    NodePath.join(w.dir, "b.json"),
    NodePath.join(w.dir, "a.json"),
    "--constraints",
    ok,
    "--out",
    w.out,
  );
  NodeAssert.equal(r.status, 1, r.stdout + r.stderr);
  NodeAssert.match(r.stdout, /FAIL protected part trunk moved \(transform\)/);
});

NodeTest.test(
  "a part entering a region that must stay empty fails; touching its edge does not",
  () => {
    const w = workspace();
    const before = structure();
    const after = structure();
    // The opening above the trunk: x 0..1, y 9..12. limb-1/tip (x 0..1, y 7..9) touches its lower face.
    const c = constraints({
      emptyRegions: [{ name: "opening", min: [0, 9, 0], max: [1, 12, 1] }],
      allowed: { change: ["limb-1/tip"] },
    });
    const files = () => ({
      before: w.file("b.json", before),
      after: w.file("a.json", after),
      constraints: w.file("c.json", c),
      out: w.out,
    });
    NodeAssert.equal(check(files()).pass, true);
    after.parts.find((p) => p.id === "limb-1/tip").bounds = { min: [0, 7, 0], max: [1, 9.5, 1] };
    const report = check(files());
    NodeAssert.deepEqual(rules(report), ["empty-region:limb-1/tip"]);
  },
);

NodeTest.test("a locked value that changes fails, on the whole list or on one part", () => {
  const w = workspace();
  const before = structure();
  before.parts[1].params = { thickness: 2 };
  const after = structure();
  after.params.height = 10;
  after.parts[1].params = { thickness: 3 };
  const c = constraints({
    lockedParams: [{ param: "height" }, { part: "limb-0", param: "thickness" }],
    allowed: { change: ["limb-0"] },
  });
  const report = check({
    before: w.file("b.json", before),
    after: w.file("a.json", after),
    constraints: w.file("c.json", c),
    out: w.out,
  });
  NodeAssert.deepEqual(rules(report), ["locked-param:height", "locked-param:limb-0: thickness"]);
  NodeAssert.ok(report.revert.some((x) => x.param === "height" && x.value === 9));
});

NodeTest.test(
  "a protected view whose capture changed fails; a flagged protected target fails",
  () => {
    const w = workspace();
    const img = (v) => {
      const data = new Uint8Array(20 * 10 * 4).fill(v);
      return encodePng({ width: 20, height: 10, data });
    };
    for (const side of ["vb", "va"]) NodeFS.mkdirSync(NodePath.join(w.dir, side));
    NodeFS.writeFileSync(NodePath.join(w.dir, "vb", "front.png"), img(10));
    NodeFS.writeFileSync(NodePath.join(w.dir, "va", "front.png"), img(200));
    NodeFS.writeFileSync(NodePath.join(w.dir, "vb", "side.png"), img(10));
    NodeFS.writeFileSync(NodePath.join(w.dir, "va", "side.png"), img(10));
    const coverage = {
      targets: [
        { name: "heading", flagged: true, why: ["40% visible at phone@z200"] },
        { name: "button", flagged: false, why: [] },
      ],
    };
    const c = constraints({
      protectedViews: ["front", "side"],
      protectedTargets: ["heading", "button"],
    });
    const s = structure();
    const opts = {
      before: w.file("b.json", s),
      after: w.file("a.json", s),
      constraints: w.file("c.json", c),
      out: w.out,
    };
    NodeAssert.deepEqual(check(opts).unchecked, [
      "protected views (no captures given)",
      "protected targets (no view-coverage report given)",
    ]);
    const report = check({
      ...opts,
      viewsBefore: NodePath.join(w.dir, "vb"),
      viewsAfter: NodePath.join(w.dir, "va"),
      coverage: w.file("coverage.json", coverage),
    });
    NodeAssert.deepEqual(rules(report), ["protected-view:front", "protected-target:heading"]);
    NodeAssert.ok(NodeFS.existsSync(NodePath.join(w.out, "views", "sheet.html")));
  },
);

NodeTest.test("an unchanged rerun reuses the report and writes nothing", () => {
  const w = workspace();
  const s = structure();
  const opts = {
    before: w.file("b.json", s),
    after: w.file("a.json", s),
    constraints: w.file("c.json", constraints()),
    out: w.out,
  };
  const first = check(opts);
  const file = NodePath.join(w.out, "report.json");
  const mtime = NodeFS.statSync(file).mtimeMs;
  const again = check(opts);
  NodeAssert.equal(again.reused, true);
  NodeAssert.equal(again.key, first.key);
  NodeAssert.equal(NodeFS.statSync(file).mtimeMs, mtime);
  // A changed input is checked again, never served from the old report.
  w.file("a.json", { ...s, params: { height: 1 } });
  NodeAssert.equal(check(opts).reused, undefined);
});

NodeTest.test("a part list with a missing or repeated ID is refused, not guessed", () => {
  const w = workspace();
  const s = structure();
  const c = w.file("c.json", constraints());
  const noId = structure();
  delete noId.parts[3].id;
  const twice = structure();
  twice.parts[4].id = "limb-0";
  for (const [doc, msg] of [
    [noId, /part 4 has no "id"/],
    [twice, /part 5: ID "limb-0" is used twice/],
  ]) {
    const r = run(
      "check",
      w.file("b.json", s),
      w.file("a.json", doc),
      "--constraints",
      c,
      "--out",
      w.out,
    );
    NodeAssert.equal(r.status, 2, r.stdout + r.stderr);
    NodeAssert.match(r.stderr, msg);
    NodeAssert.equal(NodeFS.existsSync(NodePath.join(w.out, "report.json")), false);
  }
});

NodeTest.test("empty part lists give an honest empty pass", () => {
  const w = workspace();
  const empty = { format: PARTS_FORMAT, parts: [] };
  const report = check({
    before: w.file("b.json", empty),
    after: w.file("a.json", empty),
    constraints: w.file("c.json", constraints()),
    out: w.out,
  });
  NodeAssert.equal(report.pass, true);
  NodeAssert.deepEqual(report.counts, { parts: 0, unchanged: 0, changed: 0, added: 0, removed: 0 });
  NodeAssert.match(
    NodeFS.readFileSync(NodePath.join(w.out, "preview.html"), "utf8"),
    /No part changed/,
  );
});
