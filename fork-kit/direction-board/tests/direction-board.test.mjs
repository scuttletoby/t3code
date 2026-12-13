// direction-board: one test per behaviour, on synthetic PNGs made here (no real references or art).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";

import { decodePng, encodePng } from "../../matched-views/lib/png.mjs";
import {
  GENERATED_LABEL,
  addEntry,
  loadBoard,
  newBoard,
  perceptualHash,
  receipt,
  render,
} from "../direction-board.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "direction-board.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "direction-board-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace(target = { width: 16, height: 16 }) {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  NodeFS.mkdirSync(dir, { recursive: true });
  const board = NodePath.join(dir, "board.json");
  newBoard({
    board,
    question: "Which way should the marker guide the eye?",
    ...target,
    distance: "3 m",
  });
  return { dir, board, out: NodePath.join(dir, "out"), share: NodePath.join(dir, "share") };
}

// A width x height image painted by fn(x, y) -> [r, g, b, a].
function image(width, height, fn) {
  const data = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++)
    for (let x = 0; x < width; x++) data.set(fn(x, y), (y * width + x) * 4);
  return { width, height, data };
}
const dark = [20, 20, 40, 255];
const light = [230, 220, 200, 255];
const leftDark = image(32, 32, (x) => (x < 16 ? dark : light));
const topDark = image(32, 32, (_x, y) => (y < 16 ? dark : light));
const r = (x, y) => Math.hypot(x - 15.5, y - 15.5);
// A dark outline around a light disc on a transparent ground, and a soft glow of the same size: both light in the
// middle, but different ways to catch the eye.
const ring = image(32, 32, (x, y) =>
  r(x, y) < 13 && r(x, y) > 10 ? dark : r(x, y) <= 10 ? light : [0, 0, 0, 0],
);
const glow = image(32, 32, (x, y) => [255, 200, 90, Math.max(0, Math.round(255 - r(x, y) * 18))]);
// leftDark, retinted a little and with a few stray pixels: the same layout.
const leftDarkAgain = image(32, 32, (x, y) =>
  (x + y) % 29 === 0 ? [128, 128, 128, 255] : x < 16 ? [30, 25, 35, 255] : [240, 225, 190, 255],
);

function file(dir, name, img) {
  const f = NodePath.join(dir, `${name}.png`);
  NodeFS.writeFileSync(f, encodePng(img));
  return f;
}
const add = (w, name, img, opts) =>
  addEntry({ board: w.board, image: file(w.dir, name, img), ...opts }).entry;
const entry = (report, id) => report.entries.find((e) => e.id === id);
const read = (f) => NodeFS.readFileSync(f, "utf8");

NodeTest.test(
  "a rejected reference without a reason is refused, from the command and in a board file",
  () => {
    const w = workspace();
    const img = file(w.dir, "ref", leftDark);
    const before = read(w.board);
    const run = NodeChildProcess.spawnSync(
      process.execPath,
      [TOOL, "add", w.board, img, "--role", "rejected"],
      {
        encoding: "utf8",
      },
    );
    NodeAssert.equal(run.status, 2, run.stderr);
    NodeAssert.match(run.stderr, /rejected reference needs a reason/);
    NodeAssert.equal(read(w.board), before, "the board is unchanged");
    NodeAssert.equal(
      NodeFS.existsSync(NodePath.join(w.dir, "images")),
      false,
      "no image was stored",
    );

    const doc = JSON.parse(before);
    doc.entries.push({ id: "r1", role: "rejected", sha256: "a".repeat(64), reason: "  " });
    NodeFS.writeFileSync(w.board, JSON.stringify(doc));
    NodeAssert.throws(
      () => render({ board: w.board, out: w.out }),
      /entry r1: a rejected reference needs a reason/,
    );
  },
);

NodeTest.test("options with the same layout are flagged similar; different layouts are not", () => {
  const w = workspace();
  add(w, "a", leftDark, { role: "option", id: "a" });
  add(w, "a2", leftDarkAgain, { role: "option", id: "a2" });
  add(w, "b", topDark, { role: "option", id: "b" });
  add(w, "c", ring, { role: "option", id: "c" });
  add(w, "d", glow, { role: "option", id: "d" });
  const { report } = render({ board: w.board, out: w.out });
  NodeAssert.deepEqual(
    report.notDifferent.map((p) => [p.a, p.b]),
    [["a", "a2"]],
  );
  NodeAssert.deepEqual(entry(report, "b").flags, []);
  NodeAssert.deepEqual(entry(report, "c").flags, []);
  NodeAssert.deepEqual(entry(report, "d").flags, []);
  const html = read(NodePath.join(w.out, "board.html"));
  NodeAssert.match(html, /Similar layout to <a href="#e-a2">a2<\/a>/);
  NodeAssert.match(html, /Similar layout to <a href="#e-a">a<\/a>/);
  NodeAssert.match(
    html,
    /<div class="pair"><a class="pv" href="#e-a">.*<a class="pv" href="#e-a2">/,
  );

  // The colour under a fully transparent pixel does not count: the same sprite over transparent black or white.
  const sprite = (hidden) =>
    image(32, 32, (x, y) => (r(x, y) < 9 ? dark : r(x, y) < 12 ? [255, 255, 255, 128] : hidden));
  NodeAssert.equal(
    perceptualHash(sprite([0, 0, 0, 0])),
    perceptualHash(sprite([255, 255, 255, 0])),
  );
});

NodeTest.test(
  "a receipt whose results do not match the declared count is flagged; the count cannot change later",
  () => {
    const w = workspace();
    receipt({ board: w.board, id: "batch", provider: "image-service", count: 3 });
    receipt({ board: w.board, id: "single", provider: "image-service", count: 1 });
    // Entries and receipts share one id space: a receipt named like an automatic entry id is skipped over.
    receipt({ board: w.board, id: "option-1", provider: "image-service", count: 1 });
    add(w, "g1", leftDark, { role: "option", receipt: "batch" });
    add(w, "g2", topDark, { role: "option", receipt: "batch" });
    add(w, "g3", ring, { role: "option", receipt: "single" });
    receipt({ board: w.board, id: "batch", requestId: "req-1", cost: 0.12, currency: "USD" });
    NodeAssert.throws(() => receipt({ board: w.board, id: "batch", count: 2 }), /cannot change/);
    NodeAssert.throws(
      () => add(w, "g4", ring, { role: "final", receipt: "later" }),
      /declare it before generating/,
    );

    const { report } = render({ board: w.board, out: w.out });
    NodeAssert.deepEqual(
      report.entries.map((e) => e.id),
      ["option-2", "option-3", "option-4"],
    );
    const [batch, single] = report.receipts;
    NodeAssert.equal(batch.countMismatch, true);
    NodeAssert.equal(single.countMismatch, false);
    NodeAssert.ok(report.attention.includes("receipt batch: declared 3, got 2"));
    NodeAssert.ok(!report.attention.some((l) => l.startsWith("receipt single")));
    NodeAssert.deepEqual(batch.cost, { amount: 0.12, currency: "USD" });
    NodeAssert.match(
      read(NodePath.join(w.out, "board.html")),
      /<tr class="bad"><td data-label="receipt">batch<\/td><td data-label="received">2 of 3<\/td>/,
    );
  },
);

NodeTest.test(
  "a generated image is labelled as unproven until a redraw entry for it exists",
  () => {
    const w = workspace();
    receipt({ board: w.board, id: "r", provider: "image-service", count: 1 });
    const gen = add(w, "gen", leftDark, { role: "option", receipt: "r" });
    let { report } = render({ board: w.board, out: w.out });
    NodeAssert.equal(entry(report, gen.id).generated, GENERATED_LABEL);
    NodeAssert.match(read(NodePath.join(w.out, "board.html")), new RegExp(GENERATED_LABEL));

    add(w, "redraw", leftDarkAgain, { role: "option", id: "redraw", redrawOf: gen.id });
    ({ report } = render({ board: w.board, out: w.out }));
    NodeAssert.equal(entry(report, gen.id).generated, "generated: redrawn as redraw");
    NodeAssert.doesNotMatch(read(NodePath.join(w.out, "board.html")), new RegExp(GENERATED_LABEL));
  },
);

NodeTest.test(
  "the shareable copy leaves out every entry not cleared, with its hash, text and pictures",
  () => {
    const w = workspace();
    add(w, "liked", ring, { role: "liked", cleared: "yes", note: "clear outline" });
    const secret = add(w, "rej", topDark, {
      role: "rejected",
      reason: "WITHHELD-REASON",
      source: "WITHHELD-SOURCE",
    });
    add(w, "opt", leftDark, { role: "option", cleared: "yes" });
    add(
      w,
      "n1",
      image(16, 16, () => light),
      { role: "neighbour", cleared: "yes" },
    );
    receipt({ board: w.board, id: "gen", provider: "image-service", count: 1 });
    const hidden = add(
      w,
      "n2",
      image(16, 16, () => dark),
      { role: "neighbour", cleared: "no", receipt: "gen" },
    );
    const { report, shared } = render({ board: w.board, out: w.out, share: w.share });

    const priv = read(NodePath.join(w.out, "board.html"));
    NodeAssert.match(priv, /WITHHELD-REASON/);
    NodeAssert.match(priv, /beside 2 neighbours/);
    NodeAssert.equal(shared.withheld, 2);
    NodeAssert.deepEqual(NodeFS.readdirSync(w.share).sort(), ["board.html", "board.json"]);
    const thumb = (e) =>
      NodeFS.readFileSync(NodePath.join(w.out, entry(report, e.id).image.thumb)).toString("base64");
    for (const f of ["board.html", "board.json"]) {
      const text = read(NodePath.join(w.share, f));
      for (const e of [secret, hidden]) {
        NodeAssert.ok(!text.includes(e.sha256), `${f} holds no hash of ${e.id}`);
        NodeAssert.ok(!text.includes(e.id), `${f} does not name ${e.id}`);
        NodeAssert.ok(!text.includes(thumb(e)), `${f} holds no picture of ${e.id}`);
      }
      NodeAssert.doesNotMatch(text, /WITHHELD-/);
    }
    const html = read(NodePath.join(w.share, "board.html"));
    NodeAssert.match(html, /beside 1 neighbour,/);
    NodeAssert.match(html, /<td data-label="results">1 withheld<\/td>/);
    NodeAssert.match(html, /2 entries not cleared were left out/);
    NodeAssert.match(
      html,
      /Rejected <span class="count">0<\/span><\/h2><p class="empty">1 more not cleared for sharing/,
    );
    NodeAssert.deepEqual(
      JSON.parse(read(NodePath.join(w.share, "board.json"))).entries.map((e) => e.role),
      ["liked", "option", "neighbour"],
    );

    // The board's own folder (where share/board.json would be the board itself) and another private board's folder are
    // refused before anything is written: the board keeps every entry.
    const boardBefore = read(w.board);
    const other = workspace();
    for (const dir of [w.dir, other.dir]) {
      NodeAssert.throws(
        () => render({ board: w.board, out: w.out, share: dir }),
        /shareable copy/,
        dir,
      );
    }
    NodeAssert.equal(read(w.board), boardBefore);
    NodeAssert.equal(loadBoard(other.board).entries.length, 0);
    NodeAssert.equal(NodeFS.existsSync(NodePath.join(w.dir, "board.html")), false);
  },
);

NodeTest.test(
  "an unchanged rerun reuses thumbnails by hash and rewrites nothing; a broken cache record is redone",
  () => {
    const w = workspace();
    add(w, "a", leftDark, { role: "option" });
    add(w, "b", topDark, { role: "option" });
    add(w, "n", ring, { role: "neighbour" });
    const first = render({ board: w.board, out: w.out });
    NodeAssert.equal(first.stats.decoded, 3);
    const files = [
      "board.html",
      "report.json",
      ...first.report.entries.map((e) => e.image.thumb),
    ].map((f) => NodePath.join(w.out, f));
    const stamp = () => files.map((f) => [NodeFS.statSync(f).mtimeMs, read(f)]);
    const before = stamp();

    const second = render({ board: w.board, out: w.out });
    NodeAssert.equal(second.stats.decoded, 0);
    NodeAssert.equal(second.stats.reused, 3);
    NodeAssert.equal(second.stats.bytesWritten, 0);
    NodeAssert.deepEqual(stamp(), before);

    // A run stopped while writing a record leaves it unreadable: the next run decodes that image again.
    const sha = first.report.entries[0].sha256;
    NodeFS.writeFileSync(NodePath.join(w.out, ".cache", `image-${sha}.json`), '{"cacheVers');
    const third = render({ board: w.board, out: w.out });
    NodeAssert.equal(third.stats.decoded, 1);
    NodeAssert.deepEqual(third.report, first.report);

    // A record of the right version but without its image (written by hand or another tool) is redone too.
    const recordFile = NodePath.join(w.out, ".cache", `image-${sha}.json`);
    const { image: _dropped, ...bare } = JSON.parse(read(recordFile));
    NodeFS.writeFileSync(recordFile, JSON.stringify(bare));
    const fourth = render({ board: w.board, out: w.out });
    NodeAssert.equal(fourth.stats.decoded, 1);
    NodeAssert.deepEqual(fourth.report, first.report);
  },
);

NodeTest.test(
  "a missing image is an empty slot, and an empty board is an honest empty page",
  () => {
    const w = workspace();
    const empty = render({ board: w.board, out: w.out });
    NodeAssert.deepEqual(empty.report.entries, []);
    NodeAssert.deepEqual(empty.report.attention, []);
    const page = read(NodePath.join(w.out, "board.html"));
    NodeAssert.match(page, /No options yet\./);
    NodeAssert.match(page, /No liked reference yet\./);
    // A board in a folder that does not exist yet: the folder is made.
    const deeper = NodePath.join(w.dir, "not", "yet", "board.json");
    newBoard({ board: deeper, question: "Q", width: 8, height: 8 });
    NodeAssert.equal(loadBoard(deeper).entries.length, 0);

    const gone = add(w, "gone", leftDark, { role: "liked", cleared: "yes" });
    add(w, "kept", topDark, { role: "option" });
    NodeFS.rmSync(NodePath.join(w.dir, "images", `${gone.sha256}.png`));
    const { report } = render({ board: w.board, out: w.out });
    NodeAssert.deepEqual(entry(report, gone.id).image, { status: "missing" });
    NodeAssert.equal(entry(report, "option-1").image.status, "ok");
    NodeAssert.ok(report.attention.includes(`${gone.id}: image missing`));
    NodeAssert.match(
      read(NodePath.join(w.out, "board.html")),
      /missing: no image [0-9a-f]{10} in images\//,
    );

    // A stored file that no longer matches its hash is shown as unreadable, and adding the right file again repairs it.
    const kept = entry(report, "option-1");
    NodeFS.writeFileSync(NodePath.join(w.dir, "images", `${kept.sha256}.png`), "not the image");
    NodeAssert.equal(
      entry(render({ board: w.board, out: w.out }).report, "option-1").image.status,
      "unreadable",
    );
    add(w, "kept", topDark, { role: "option" });
    NodeAssert.equal(
      entry(render({ board: w.board, out: w.out }).report, "option-1").image.status,
      "ok",
    );
  },
);

NodeTest.test(
  "adding an image again updates the fields given; the private heading warns only while an entry is not cleared",
  () => {
    const w = workspace();
    const first = add(w, "opt", leftDark, { role: "option", note: "first try" });
    const heading = () =>
      read(NodePath.join(w.out, "board.html")).match(/<p class="sum">.*?<\/p>/)[0];
    render({ board: w.board, out: w.out });
    NodeAssert.match(heading(), /Private board: 1 entry not cleared for sharing\./);

    const before = read(w.board);
    const again = addEntry({
      board: w.board,
      image: NodePath.join(w.dir, "opt.png"),
      role: "option",
    });
    NodeAssert.deepEqual([again.added, again.updated], [false, false]);
    NodeAssert.equal(read(w.board), before, "nothing new: the board is not rewritten");

    const run = NodeChildProcess.spawnSync(
      process.execPath,
      [
        TOOL,
        "add",
        w.board,
        NodePath.join(w.dir, "opt.png"),
        "--role",
        "option",
        "--cleared",
        "yes",
      ],
      { encoding: "utf8" },
    );
    NodeAssert.equal(run.status, 0, run.stderr);
    NodeAssert.match(run.stdout, new RegExp(`^updated ${first.id} `));
    NodeAssert.deepEqual(loadBoard(w.board).entries, [{ ...first, cleared: "yes" }]);
    render({ board: w.board, out: w.out });
    NodeAssert.match(heading(), /Private board\.<\/p>/);
    NodeAssert.doesNotMatch(heading(), /not cleared/);
  },
);

NodeTest.test(
  "each option is shown at the target size by nearest neighbour, between its neighbours",
  () => {
    const w = workspace({ width: 4, height: 4 });
    // 8x8 of 2x2 cells, each a distinct colour at the cell's centre pixel (bottom right) and black elsewhere: at 4x4
    // every pixel must be that exact colour, never a blend of its cell.
    const colour = (bx, by) => [bx * 60, by * 60, 255 - bx * 30, 255];
    const cell = (x, y) => (x % 2 && y % 2 ? colour(x >> 1, y >> 1) : [0, 0, 0, 255]);
    const opt = add(w, "opt", image(8, 8, cell), { role: "option" });
    add(
      w,
      "n1",
      image(4, 4, () => dark),
      { role: "neighbour" },
    );
    add(
      w,
      "n2",
      image(4, 4, () => light),
      { role: "neighbour" },
    );
    const { report } = render({ board: w.board, out: w.out });

    const target = decodePng(
      NodeFS.readFileSync(NodePath.join(w.out, entry(report, opt.id).image.target)),
    );
    NodeAssert.equal(target.width, 4);
    for (let y = 0; y < 4; y++) {
      for (let x = 0; x < 4; x++) {
        NodeAssert.deepEqual(
          [...target.data.subarray((y * 4 + x) * 4, (y * 4 + x) * 4 + 4)],
          colour(x, y),
        );
      }
    }
    const html = read(NodePath.join(w.out, "board.html"));
    const strips = NodeFS.readdirSync(NodePath.join(w.out, "strips"));
    NodeAssert.equal(strips.length, 1);
    const strip = decodePng(NodeFS.readFileSync(NodePath.join(w.out, "strips", strips[0])));
    NodeAssert.deepEqual([strip.width, strip.height], [12, 4]);
    NodeAssert.deepEqual([...strip.data.subarray(0, 4)], dark, "first neighbour on the left");
    NodeAssert.deepEqual(
      [...strip.data.subarray(4 * 4, 4 * 4 + 4)],
      colour(0, 0),
      "the option in the middle",
    );
    NodeAssert.deepEqual(
      [...strip.data.subarray(8 * 4, 8 * 4 + 4)],
      light,
      "second neighbour on the right",
    );
    NodeAssert.match(html, /at the target size, 4×4 px/);
    NodeAssert.match(html, /beside 2 neighbours, ×16/);
    NodeAssert.deepEqual(
      loadBoard(w.board).entries.map((e) => e.cleared),
      ["unknown", "unknown", "unknown"],
    );
  },
);
