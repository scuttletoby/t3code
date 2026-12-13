// review-notes: one test per behaviour, on synthetic PNGs made here and compared with matched-views (no real captures).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";

import { encodePng } from "../../matched-views/lib/png.mjs";
import { compare } from "../../matched-views/matched-views.mjs";
import { add, review } from "../review-notes.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "review-notes.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "review-notes-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace() {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  for (const sub of ["v1", "v2"]) NodeFS.mkdirSync(NodePath.join(dir, sub), { recursive: true });
  const w = {
    dir,
    before: NodePath.join(dir, "v1"),
    after: NodePath.join(dir, "v2"),
    evidence: NodePath.join(dir, "sheet"),
    notes: NodePath.join(dir, "review-notes.json"),
  };
  w.compare = () => compare({ before: w.before, after: w.after, out: w.evidence });
  return w;
}

// A width x height gradient with optional solid rectangles [x, y, w, h, value] painted on top.
function image(width, height, rects = []) {
  const data = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) data.set([x % 256, y % 256, 128, 255], (y * width + x) * 4);
  }
  for (const [rx, ry, rw, rh, v] of rects) {
    for (let y = ry; y < ry + rh; y++) {
      for (let x = rx; x < rx + rw; x++) data.set([v, v, v, 255], (y * width + x) * 4);
    }
  }
  return { width, height, data };
}

// The SHA-256 of a region's raw RGBA pixels, as the review records each crop.
function regionHash(img, { x, y, w, h }) {
  const out = new Uint8Array(w * h * 4);
  for (let r = 0; r < h; r++) {
    const from = ((y + r) * img.width + x) * 4;
    out.set(img.data.subarray(from, from + w * 4), r * w * 4);
  }
  return NodeCrypto.createHash("sha256").update(out).digest("hex");
}

const put = (dir, name, img) =>
  NodeFS.writeFileSync(NodePath.join(dir, `${name}.png`), encodePng(img));
const region = { x: 10, y: 10, w: 8, h: 8 };
const note = (w, extra) => ({
  evidence: w.evidence,
  notes: w.notes,
  view: "card",
  side: "before",
  kind: "keep",
  text: "Keep the recommendation visible when typing",
  author: "reviewer",
  region,
  at: "2026-12-13T12:00:00.000Z",
  ...extra,
});
const runCli = (args) =>
  NodeChildProcess.spawnSync(process.execPath, [TOOL, ...args], { encoding: "utf8" });

NodeTest.test(
  "same name with different bytes keeps the note on the old hash and shows it carried over",
  () => {
    const w = workspace();
    const v1 = image(60, 40);
    const v2 = image(60, 40, [[10, 10, 8, 8, 0]]);
    put(w.before, "card", v1);
    put(w.after, "card", v2);
    const report = w.compare();
    const [before, after] = [report.views[0].before, report.views[0].after];

    const { note: made } = add(note(w));
    NodeAssert.equal(made.sha256, before.sha256);
    NodeAssert.equal(made.version, "v1");
    add(
      note(w, {
        side: "after",
        kind: "change",
        text: "Make the hint larger",
        region: { x: 0, y: 0, w: 5, h: 5 },
      }),
    );

    const { review: r, html } = review({ evidence: w.evidence, notes: w.notes });
    const [carried, current] = r.views[0].notes;
    NodeAssert.equal(carried.state, "carried");
    NodeAssert.equal(carried.sha256, before.sha256, "the note stays on the bytes it was made on");
    NodeAssert.deepEqual(carried.crops.previous, { ...region, pixels: regionHash(v1, region) });
    NodeAssert.deepEqual(carried.crops.current, { ...region, pixels: regionHash(v2, region) });
    NodeAssert.equal(current.state, "current");
    NodeAssert.equal(current.sha256, after.sha256);
    NodeAssert.match(html, /On the previous version: check/);
    // The notes file still binds the first note to the old hash.
    const stored = JSON.parse(NodeFS.readFileSync(w.notes, "utf8")).notes;
    NodeAssert.deepEqual(
      stored.map((s) => s.sha256),
      [before.sha256, after.sha256],
    );
  },
);

NodeTest.test("a size or crop mismatch flags the carried note and never moves its region", () => {
  const w = workspace();
  put(w.before, "card", image(60, 40));
  put(w.after, "card", image(60, 30));
  NodeAssert.deepEqual(w.compare().views[0].mismatch, ["crop"]);
  add(note(w, { region: { x: 10, y: 28, w: 8, h: 8 } }));

  const { review: r, html } = review({ evidence: w.evidence, notes: w.notes });
  const [flagged] = r.views[0].notes;
  NodeAssert.equal(flagged.state, "carried-flagged");
  NodeAssert.deepEqual(flagged.region, { x: 10, y: 28, w: 8, h: 8 });
  NodeAssert.ok(flagged.crops.previous, "the old spot is still shown");
  NodeAssert.equal(
    flagged.crops.current,
    undefined,
    "no crop of the new version at a guessed spot",
  );
  NodeAssert.match(flagged.flag, /crop/);
  NodeAssert.match(html, /not moved/);
});

NodeTest.test("new bytes under the same file name never take over a note", () => {
  const w = workspace();
  put(w.before, "card", image(60, 40));
  put(w.after, "card", image(60, 40, [[0, 0, 4, 4, 0]]));
  w.compare();
  const { note: made } = add(note(w, { side: "after" }));
  put(w.after, "card", image(60, 40, [[30, 30, 4, 4, 255]]));

  const stale = review({ evidence: w.evidence, notes: w.notes }).review.views[0].notes[0];
  NodeAssert.equal(stale.state, "file-changed");
  NodeAssert.equal(stale.crops, undefined, "no crop from the bytes now under that name");

  w.compare();
  const other = review({ evidence: w.evidence, notes: w.notes }).review.views[0].notes[0];
  NodeAssert.equal(other.state, "other-version");
  NodeAssert.equal(other.sha256, made.sha256);
  NodeAssert.equal(other.crops, undefined);
});

NodeTest.test("running again adds no duplicate note and rewrites nothing", () => {
  const w = workspace();
  put(w.before, "card", image(60, 40));
  put(w.after, "card", image(60, 40, [[10, 10, 8, 8, 0]]));
  w.compare();
  NodeAssert.equal(add(note(w)).added, true);
  const first = NodeFS.readFileSync(w.notes, "utf8");
  const again = add(note(w, { at: "2026-12-14T08:00:00.000Z" }));
  NodeAssert.equal(again.added, false);
  NodeAssert.equal(NodeFS.readFileSync(w.notes, "utf8"), first);
  NodeAssert.equal(JSON.parse(first).notes.length, 1);

  const one = review({ evidence: w.evidence, notes: w.notes });
  const two = review({ evidence: w.evidence, notes: w.notes });
  NodeAssert.equal(two.html, one.html);
  NodeAssert.equal(NodeFS.readFileSync(NodePath.join(w.evidence, "review.html"), "utf8"), one.html);
});

NodeTest.test("a missing or empty notes file gives an honest empty review", () => {
  const w = workspace();
  put(w.before, "card", image(20, 20));
  put(w.after, "card", image(20, 20));
  w.compare();
  for (const content of [undefined, "", "  \n"]) {
    if (content === undefined) NodeFS.rmSync(w.notes, { force: true });
    else NodeFS.writeFileSync(w.notes, content);
    const res = runCli(["review", "--evidence", w.evidence, "--notes", w.notes]);
    NodeAssert.equal(res.status, 0, res.stderr);
    NodeAssert.match(res.stdout, /0 notes/);
    const r = JSON.parse(NodeFS.readFileSync(NodePath.join(w.evidence, "review.json"), "utf8"));
    NodeAssert.deepEqual(r.views[0].notes, []);
    NodeAssert.match(
      NodeFS.readFileSync(NodePath.join(w.evidence, "review.html"), "utf8"),
      /No notes yet/,
    );
  }
});

NodeTest.test("a notes file that is not JSON is refused, never replaced", () => {
  const w = workspace();
  put(w.before, "card", image(20, 20));
  put(w.after, "card", image(20, 20));
  w.compare();
  NodeFS.writeFileSync(w.notes, '{"notes": [ {"text": "half a note');
  const res = runCli([
    "add",
    "--evidence",
    w.evidence,
    "--notes",
    w.notes,
    "--view",
    "card",
    "--kind",
    "keep",
    "--text",
    "x",
    "--author",
    "a",
    "--x",
    "0",
    "--y",
    "0",
    "--w",
    "2",
    "--h",
    "2",
  ]);
  NodeAssert.equal(res.status, 2);
  NodeAssert.match(res.stderr, /not JSON/);
  NodeAssert.equal(NodeFS.readFileSync(w.notes, "utf8"), '{"notes": [ {"text": "half a note');
});

NodeTest.test("a private note never appears in a shareable export", () => {
  const w = workspace();
  put(w.before, "card", image(60, 40));
  put(w.after, "card", image(60, 40, [[10, 10, 8, 8, 0]]));
  w.compare();
  const secret = "PRIVATE-SKETCH-42 only for me";
  const { note: hidden } = add(note(w, { text: secret, destination: "private" }));
  add(
    note(w, {
      text: "Shared: keep the hint",
      destination: "shareable",
      region: { x: 0, y: 0, w: 4, h: 4 },
    }),
  );

  const all = review({ evidence: w.evidence, notes: w.notes });
  NodeAssert.match(all.html, /PRIVATE-SKETCH-42/);

  const shared = review({ evidence: w.evidence, notes: w.notes, shareable: true });
  const files = ["review-shareable.html", "review-shareable.json"].map((f) =>
    NodeFS.readFileSync(NodePath.join(w.evidence, f), "utf8"),
  );
  for (const text of [shared.html, ...files]) {
    NodeAssert.doesNotMatch(text, /PRIVATE-SKETCH-42/);
    NodeAssert.ok(!text.includes(hidden.id), "not even the private note's id");
    NodeAssert.match(text, /Shared: keep the hint/);
  }
  NodeAssert.deepEqual(
    shared.review.views[0].notes.map((x) => x.destination),
    ["shareable"],
  );
});

NodeTest.test(
  "a hand-edited note without its time, or a newer notes format, is refused and left as it is",
  () => {
    const w = workspace();
    put(w.before, "card", image(60, 40));
    put(w.after, "card", image(60, 40, [[10, 10, 8, 8, 0]]));
    w.compare();
    add(note(w));
    const doc = JSON.parse(NodeFS.readFileSync(w.notes, "utf8"));

    delete doc.notes[0].at;
    NodeFS.writeFileSync(w.notes, JSON.stringify(doc));
    const noTime = runCli(["review", "--evidence", w.evidence, "--notes", w.notes]);
    NodeAssert.equal(noTime.status, 2, "exit 2, not a crash");
    NodeAssert.match(noTime.stderr, /note 1: needs an at/);

    const newer = JSON.stringify({ ...doc, version: 2, notes: [] });
    NodeFS.writeFileSync(w.notes, newer);
    NodeAssert.throws(() => add(note(w)), /format version 2 is newer/);
    NodeAssert.equal(NodeFS.readFileSync(w.notes, "utf8"), newer, "never rewritten as version 1");
  },
);

NodeTest.test("an add keeps the notes file's other fields", () => {
  const w = workspace();
  put(w.before, "card", image(60, 40));
  put(w.after, "card", image(60, 40));
  w.compare();
  NodeFS.writeFileSync(
    w.notes,
    JSON.stringify({ tool: "review-notes", version: 1, project: "demo", notes: [] }),
  );
  add(note(w));
  const doc = JSON.parse(NodeFS.readFileSync(w.notes, "utf8"));
  NodeAssert.equal(doc.project, "demo");
  NodeAssert.equal(doc.notes.length, 1);
});

NodeTest.test(
  "the same note asked for with another destination is refused, not silently kept",
  () => {
    const w = workspace();
    put(w.before, "card", image(60, 40));
    put(w.after, "card", image(60, 40));
    w.compare();
    const { note: made } = add(note(w));
    const first = NodeFS.readFileSync(w.notes, "utf8");
    NodeAssert.throws(
      () => add(note(w, { destination: "shareable" })),
      new RegExp(`already noted ${made.id} as private; add does not change a note's destination`),
    );
    NodeAssert.equal(NodeFS.readFileSync(w.notes, "utf8"), first);
    // Run again as it was first run (no --destination): still a no-op.
    NodeAssert.equal(add(note(w, { destination: undefined })).added, false);
    NodeAssert.equal(add(note(w, { destination: "private" })).added, false);
  },
);

NodeTest.test(
  "compared bytes that do not decode keep the note's place without a rerun hint",
  () => {
    const w = workspace();
    put(w.before, "card", image(60, 40));
    put(w.after, "card", image(60, 40, [[10, 10, 8, 8, 0]]));
    w.compare();
    add(note(w));
    // The compared bytes themselves do not decode (as a capture over the pixel limit would not).
    const junk = Buffer.from("not a png at all");
    const hash = NodeCrypto.createHash("sha256").update(junk).digest("hex");
    NodeFS.writeFileSync(NodePath.join(w.before, "card.png"), junk);
    const reportFile = NodePath.join(w.evidence, "report.json");
    const report = JSON.parse(NodeFS.readFileSync(reportFile, "utf8"));
    report.views[0].before.sha256 = hash;
    NodeFS.writeFileSync(reportFile, JSON.stringify(report));
    const doc = JSON.parse(NodeFS.readFileSync(w.notes, "utf8"));
    doc.notes[0].sha256 = hash;
    NodeFS.writeFileSync(w.notes, JSON.stringify(doc));

    const [placed] = review({ evidence: w.evidence, notes: w.notes }).review.views[0].notes;
    NodeAssert.equal(placed.state, "carried");
    NodeAssert.equal(placed.crops, undefined);
    NodeAssert.match(placed.flag, /cannot be decoded/);
    NodeAssert.doesNotMatch(placed.flag, /run compare again/);
  },
);

NodeTest.test(
  "the page: one badge per spot, long text wraps, captions and an empty export say what they show",
  () => {
    const w = workspace();
    put(w.before, "card", image(60, 40));
    put(w.after, "card", image(60, 40, [[10, 10, 8, 8, 0]]));
    w.compare();
    const long = "x".repeat(70);
    for (const text of ["one", "two", long]) add(note(w, { side: "after", text }));
    add(note(w, { side: "before", text: "carried", region: { x: 30, y: 20, w: 6, h: 6 } }));

    const { html } = review({ evidence: w.evidence, notes: w.notes });
    NodeAssert.match(html, /<b>1, 2, 3<\/b>/, "three notes at one spot share a badge");
    NodeAssert.equal((html.match(/<b>/g) ?? []).length, 3, "one badge per spot on each version");
    NodeAssert.match(html, /Dashed box on this version/);
    NodeAssert.match(html, /grid-template-columns:minmax\(0,1fr\)/);
    NodeAssert.match(html, /overflow-wrap:anywhere/);
    NodeAssert.match(
      html,
      /This version · 8×8 px<span class="scale"> · shown at \d+%<\/span><span class="fit"> · fit to width/,
    );

    const shared = review({ evidence: w.evidence, notes: w.notes, shareable: true }).html;
    NodeAssert.match(shared, /No shareable notes in this export/);
    NodeAssert.doesNotMatch(shared, /No notes yet|review-notes\.mjs add|private note/);
  },
);
