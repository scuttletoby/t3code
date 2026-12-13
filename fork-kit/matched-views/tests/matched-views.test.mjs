// matched-views: one test per behaviour, on synthetic PNGs made here (no real captures).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";

import { decodePng, encodePng } from "../lib/png.mjs";
import { compare, crop } from "../matched-views.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "matched-views.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "matched-views-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace() {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  for (const sub of ["before", "after", "out"])
    NodeFS.mkdirSync(NodePath.join(dir, sub), { recursive: true });
  return {
    dir,
    before: NodePath.join(dir, "before"),
    after: NodePath.join(dir, "after"),
    out: NodePath.join(dir, "out"),
  };
}

// A width x height image: a gradient (so crops are checkable) with optional solid rectangles painted on top.
function image(width, height, rects = []) {
  const data = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4;
      data[o] = x % 256;
      data[o + 1] = y % 256;
      data[o + 2] = 128;
      data[o + 3] = 255;
    }
  }
  for (const [rx, ry, rw, rh, v] of rects) {
    for (let y = ry; y < ry + rh; y++) {
      for (let x = rx; x < rx + rw; x++) data.set([v, v, v, 255], (y * width + x) * 4);
    }
  }
  return { width, height, data };
}

const put = (dir, name, img) =>
  NodeFS.writeFileSync(NodePath.join(dir, `${name}.png`), encodePng(img));
const view = (report, name) => report.views.find((v) => v.name === name);

NodeTest.test("a listed view without a file on one side is an empty slot", () => {
  const w = workspace();
  put(w.before, "menu", image(40, 30));
  put(w.after, "menu", image(40, 30));
  put(w.before, "menu-hover", image(40, 30, [[5, 5, 10, 10, 0]]));
  const report = compare({ ...w, views: [{ name: "menu" }, { name: "menu-hover" }] });
  const hover = view(report, "menu-hover");
  NodeAssert.equal(hover.status, "missing");
  NodeAssert.deepEqual(hover.after, { missing: true });
  NodeAssert.ok(hover.before.sha256);
  NodeAssert.equal(view(report, "menu").status, "identical");
  const sheet = NodeFS.readFileSync(NodePath.join(w.out, "sheet.html"), "utf8");
  NodeAssert.match(
    sheet,
    /<section class="view missing"><h2>menu-hover[\s\S]*?<div class="slot">missing<\/div>/,
  );
  NodeAssert.equal(report.stats.sheetImages, 3);
});

NodeTest.test(
  "crop, scale and size mismatches are flagged and not pixel-compared; aligned pairs are",
  () => {
    const w = workspace();
    put(w.before, "cropped", image(60, 40));
    put(w.after, "cropped", image(60, 30));
    put(w.before, "scaled", image(60, 40));
    put(w.after, "scaled", image(30, 20));
    put(w.before, "other", image(60, 40));
    put(w.after, "other", image(50, 45));
    put(w.before, "aligned", image(60, 40));
    put(w.after, "aligned", image(60, 40, [[10, 5, 4, 3, 255]]));
    const report = compare({ ...w });
    for (const [name, kind] of [
      ["cropped", "crop"],
      ["scaled", "scale"],
      ["other", "size"],
    ]) {
      const v = view(report, name);
      NodeAssert.equal(v.status, "mismatch", name);
      NodeAssert.deepEqual(v.mismatch, [kind], name);
      NodeAssert.equal(v.changedPixels, undefined, `${name} must not be pixel-compared`);
      NodeAssert.match(v.messages[0], /pixel comparison skipped/);
    }
    const aligned = view(report, "aligned");
    NodeAssert.equal(aligned.status, "compared");
    NodeAssert.equal(aligned.changedPixels, 12);
    NodeAssert.deepEqual(aligned.changedBox, { x: 10, y: 5, w: 4, h: 3 });
  },
);

NodeTest.test("unchanged files reuse the earlier run's work by hash", () => {
  const w = workspace();
  put(w.before, "a", image(80, 60));
  put(w.after, "a", image(80, 60, [[0, 0, 8, 8, 0]]));
  put(w.before, "b", image(80, 60, [[60, 50, 2, 2, 9]]));
  put(w.after, "b", image(80, 60, [[20, 20, 8, 8, 0]]));
  const first = compare({ ...w });
  NodeAssert.equal(first.stats.decoded, 4);
  NodeAssert.equal(first.stats.reused, 0);

  const second = compare({ ...w });
  NodeAssert.equal(second.stats.decoded, 0, "a second run over the same files decodes nothing");
  NodeAssert.equal(second.stats.reused, 4);
  NodeAssert.equal(view(second, "a").changedPixels, 64, "the cached comparison is reported again");

  put(w.after, "b", image(80, 60, [[40, 40, 4, 4, 0]]));
  const third = compare({ ...w });
  NodeAssert.equal(third.stats.reused, 3);
  NodeAssert.equal(third.stats.decoded, 2, "only the changed pair is decoded again");
  NodeAssert.equal(view(third, "b").changedPixels, 20);
});

NodeTest.test("a tall page captured shorter than its full height reports its unseen rows", () => {
  const w = workspace();
  put(w.before, "page", image(8, 5200));
  put(w.after, "page", image(8, 4000));
  NodeFS.writeFileSync(
    NodePath.join(w.dir, "views.json"),
    JSON.stringify({ views: [{ name: "page", fullHeight: 5200 }, { name: "page-hover" }] }),
  );
  const run = NodeChildProcess.spawnSync(
    process.execPath,
    [
      TOOL,
      "compare",
      w.before,
      w.after,
      "--out",
      w.out,
      "--views",
      NodePath.join(w.dir, "views.json"),
    ],
    { encoding: "utf8" },
  );
  NodeAssert.equal(run.status, 0, run.stderr);
  NodeAssert.match(
    run.stdout,
    /^page +mismatch +crop: .*after: 1,200 unseen rows \(captured 4,000 of 5,200\)$/m,
  );
  NodeAssert.match(run.stdout, /^page-hover +missing +before: no file, after: no file$/m);
  const report = JSON.parse(NodeFS.readFileSync(NodePath.join(w.out, "report.json"), "utf8"));
  NodeAssert.equal(view(report, "page").after.unseenRows, 1200);
  NodeAssert.equal(view(report, "page").before.unseenRows, 0);
  NodeAssert.match(
    NodeFS.readFileSync(NodePath.join(w.out, "sheet.html"), "utf8"),
    /1,200 rows never captured/,
  );
});

NodeTest.test(
  "crop returns native pixels of a region and says how much lies below the capture",
  () => {
    const w = workspace();
    const src = image(50, 40, [[12, 10, 6, 6, 7]]);
    put(w.before, "card", src);
    put(w.after, "card", image(50, 30));
    compare({ ...w });
    const [b, a] = crop({ out: w.out, view: "card", x: 10, y: 8, w: 10, h: 30 });
    NodeAssert.equal(b.rowsBelow, 0);
    const got = decodePng(NodeFS.readFileSync(b.file));
    NodeAssert.equal(got.width, 10);
    NodeAssert.equal(got.height, 30);
    for (let y = 0; y < 30; y++) {
      const from = ((8 + y) * 50 + 10) * 4;
      NodeAssert.deepEqual(
        got.data.subarray(y * 40, y * 40 + 40),
        src.data.subarray(from, from + 40),
        `row ${y}`,
      );
    }
    NodeAssert.equal(a.height, 22);
    NodeAssert.equal(a.rowsBelow, 8);
  },
);
