// blind-review: one test per behaviour, on synthetic PNGs made here (no real captures).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";
import * as NodeZlib from "node:zlib";

import { encodePng } from "../../matched-views/lib/png.mjs";
import { build, loadCases, score } from "../blind-review.mjs";
import { openPage, Storage } from "./fake-page.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "blind-review.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "blind-review-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

const META = "META-SECRET-7731";

// A PNG of one colour with a stripe, carrying a tEXt chunk that names its source (what a capture tool might add).
function png(seed) {
  const width = 24;
  const height = 16;
  const data = new Uint8Array(width * height * 4);
  for (let i = 0; i < width * height; i++) {
    data.set([(seed * 37) % 256, (seed * 91) % 256, i % width < seed + 2 ? 255 : 40, 255], i * 4);
  }
  const plain = encodePng({ width, height, data });
  const body = Buffer.from(`Source\0${META} capture ${seed}`, "latin1");
  const type = Buffer.from("tEXt", "latin1");
  const len = Buffer.alloc(4);
  len.writeUInt32BE(body.length);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(NodeZlib.crc32(Buffer.concat([type, body])));
  const iend = plain.length - 12;
  return Buffer.concat([plain.subarray(0, iend), len, type, body, crc, plain.subarray(iend)]);
}

// Six source cases in a fixed order: two defects, a clean case, a clean control, and two held-back cases.
const SPEC = [
  { view: "origname-alpha-hover", truth: "defect" },
  { view: "origname-bravo-clipped", truth: "defect" },
  { view: "origname-charlie-clean", truth: "none" },
  { view: "origname-delta-control", truth: "none", control: true },
  { view: "origname-echo-heldback", truth: "defect", heldBack: true },
  { view: "origname-foxtrot-heldback", truth: "none", control: true, heldBack: true },
];

let n = 0;
function workspace(spec = SPEC) {
  const dir = NodePath.join(ROOT, `ws-${++n}`);
  const folder = NodePath.join(dir, "srcfolder-zulu");
  NodeFS.mkdirSync(folder, { recursive: true });
  spec.forEach((c, i) => NodeFS.writeFileSync(NodePath.join(folder, `${c.view}.png`), png(i + 1)));
  const cases = spec.map((c) => ({ folder: "srcfolder-zulu", ...c, note: `brief-note-${c.view}` }));
  const casesFile = NodePath.join(dir, "cases.json");
  NodeFS.writeFileSync(casesFile, JSON.stringify({ cases }));
  return {
    dir,
    casesFile,
    out: NodePath.join(dir, "packs"),
    key: NodePath.join(dir, "sealed", "key.json"),
  };
}

function tree(dir, prefix = "") {
  const out = new Map();
  for (const e of NodeFS.readdirSync(dir, { withFileTypes: true }).sort((a, b) =>
    a.name.localeCompare(b.name),
  )) {
    const rel = prefix ? `${prefix}/${e.name}` : e.name;
    if (e.isDirectory()) for (const [k, v] of tree(NodePath.join(dir, e.name), rel)) out.set(k, v);
    else out.set(rel, NodeFS.readFileSync(NodePath.join(dir, e.name)));
  }
  return out;
}

const run = (args) =>
  NodeChildProcess.spawnSync(process.execPath, [TOOL, ...args], { encoding: "utf8" });
const buildWs = (ws, seed = "seed-one") =>
  build({ cases: loadCases(ws.casesFile), seed, out: ws.out, key: ws.key });
const packOf = (ws, set) =>
  JSON.parse(NodeFS.readFileSync(NodePath.join(ws.out, set, "pack.json"), "utf8"));
const keyOf = (ws) => JSON.parse(NodeFS.readFileSync(ws.key, "utf8"));
function answers(ws, set, kind, verdictFor, file) {
  const key = keyOf(ws);
  const doc = {
    tool: "blind-review",
    kind: "answers",
    version: 1,
    pack: key.sets[set].pack,
    reviewer: { kind, label: `${kind}-${file}` },
    answers: key.sets[set].cases.map((c) => ({ case: c.id, verdict: verdictFor(c) })),
  };
  const f = NodePath.join(ws.dir, file);
  NodeFS.writeFileSync(f, JSON.stringify(doc));
  return f;
}

NodeTest.test("pack files and the form hold no source name, note, metadata or order", () => {
  const ws = workspace();
  buildWs(ws);
  const key = keyOf(ws);
  const forbidden = [
    META,
    "srcfolder-zulu",
    "origname",
    "brief-note",
    "seed-one",
    ...SPEC.map((c) => c.view),
    ...Object.values(key.sets).flatMap((s) => s.cases.map((c) => c.source.sha256)),
  ];
  const files = tree(ws.out);
  NodeAssert.ok(files.size > 0);
  for (const [rel, bytes] of files) {
    // The bytes as text, plus every image embedded in the form decoded back to bytes.
    const texts = [rel, bytes.toString("latin1")];
    for (const m of bytes
      .toString("latin1")
      .matchAll(/data:image\/png;base64,([A-Za-z0-9+/=]+)/g)) {
      texts.push(Buffer.from(m[1], "base64").toString("latin1"));
    }
    for (const t of texts)
      for (const f of forbidden) NodeAssert.ok(!t.includes(f), `${rel} contains ${f}`);
  }
  // Order: the pack lists cases only by opaque fields, and not in the source order.
  const pack = packOf(ws, "calibration");
  for (const c of pack.cases)
    NodeAssert.deepEqual(Object.keys(c).sort(), ["height", "id", "image", "sha256", "width"]);
  const sourceOrder = SPEC.filter((c) => !c.heldBack).map((c) => c.view);
  const shown = key.sets.calibration.cases.map((c) => c.source.view);
  NodeAssert.notDeepEqual(shown, sourceOrder);
});

NodeTest.test(
  "same seed gives the same pack bytes and a rerun changes nothing; another seed another order",
  () => {
    const a = workspace();
    const b = workspace();
    buildWs(a);
    buildWs(b);
    NodeAssert.deepEqual(tree(b.out), tree(a.out));
    NodeAssert.equal(NodeFS.readFileSync(b.key, "utf8"), NodeFS.readFileSync(a.key, "utf8"));
    const again = run([
      "build",
      "--cases",
      a.casesFile,
      "--seed",
      "seed-one",
      "--out",
      a.out,
      "--key",
      a.key,
    ]);
    NodeAssert.equal(again.status, 0, again.stderr);
    NodeAssert.match(again.stdout, /unchanged/);

    const c = workspace();
    buildWs(c, "seed-two");
    const order = (ws) => keyOf(ws).sets.calibration.cases.map((x) => x.source.view);
    NodeAssert.notDeepEqual(order(c), order(a));
    NodeAssert.notEqual(packOf(c, "calibration").cases[0].id, packOf(a, "calibration").cases[0].id);
  },
);

NodeTest.test("a pack already handed out is never replaced by a different one", () => {
  const ws = workspace();
  buildWs(ws);
  const before = tree(ws.out);
  const key = NodeFS.readFileSync(ws.key, "utf8");
  const otherKey = NodePath.join(ws.dir, "sealed", "other-key.json");
  const r = run([
    "build",
    "--cases",
    ws.casesFile,
    "--seed",
    "seed-two",
    "--out",
    ws.out,
    "--key",
    otherKey,
  ]);
  NodeAssert.equal(r.status, 2);
  NodeAssert.match(r.stderr, /already holds other files or another pack/);
  NodeAssert.deepEqual(tree(ws.out), before);
  NodeAssert.equal(NodeFS.existsSync(otherKey), false);
  // Nor is its sealed key replaced by another one.
  const otherOut = NodePath.join(ws.dir, "other-packs");
  const k = run([
    "build",
    "--cases",
    ws.casesFile,
    "--seed",
    "seed-two",
    "--out",
    otherOut,
    "--key",
    ws.key,
  ]);
  NodeAssert.equal(k.status, 2);
  NodeAssert.match(k.stderr, /already holds another key/);
  NodeAssert.equal(NodeFS.readFileSync(ws.key, "utf8"), key);
  NodeAssert.equal(NodeFS.existsSync(otherOut), false);
});

NodeTest.test("held-back cases are never in the calibration pack and are scored apart", () => {
  const ws = workspace();
  buildWs(ws);
  const key = keyOf(ws);
  const held = new Set(key.sets.holdout.cases.map((c) => c.source.view));
  NodeAssert.deepEqual(
    [...held].sort(),
    SPEC.filter((c) => c.heldBack)
      .map((c) => c.view)
      .sort(),
  );
  NodeAssert.ok(key.sets.calibration.cases.every((c) => !held.has(c.source.view)));
  // No held-back image is in the calibration pack: not as a file, not embedded in its form.
  const images = (set) => {
    const t = tree(NodePath.join(ws.out, set));
    const list = [...t]
      .filter(([k]) => k.startsWith("images/"))
      .map(([, v]) => v.toString("base64"));
    return { list, form: t.get("form.html").toString("latin1") };
  };
  const hold = images("holdout");
  const calib = images("calibration");
  NodeAssert.equal(hold.list.length, 2);
  for (const img of hold.list) {
    NodeAssert.ok(!calib.list.includes(img), "a held-back image file is in calibration");
    NodeAssert.ok(
      !calib.form.includes(img),
      "a held-back image is embedded in the calibration form",
    );
    NodeAssert.ok(hold.form.includes(img));
  }
  const all = (set) => answers(ws, set, "model", (c) => c.truth, `${set}.json`);
  const result = score({ key, answerFiles: [all("calibration"), all("holdout")] });
  NodeAssert.equal(result.sets.calibration.byKind.model.hits, 2);
  NodeAssert.equal(result.sets.holdout.byKind.model.hits, 1);
  NodeAssert.equal(result.sets.holdout.scoredApart, true);
});

NodeTest.test(
  "a flagged clean control is a false alarm; cannot tell, neither and ties are kept per reviewer kind",
  () => {
    const ws = workspace();
    buildWs(ws);
    const key = keyOf(ws);
    const person = answers(
      ws,
      "calibration",
      "person",
      (c) => (c.control ? "defect" : c.truth),
      "p.json",
    );
    const model = answers(
      ws,
      "calibration",
      "model",
      (c) => (c.truth === "defect" ? "cannot-tell" : "neither"),
      "m.json",
    );
    const person2 = answers(
      ws,
      "calibration",
      "person",
      (c) => (c.control ? "none" : c.truth),
      "p2.json",
    );
    const r = score({ key, answerFiles: [person, model, person2] });
    const p = r.sets.calibration.byKind.person;
    NodeAssert.deepEqual(
      [p.reviewers, p.hits, p.misses, p.falseAlarms, p.correctRejections, p.ties],
      [2, 4, 0, 1, 3, 1],
    );
    const m = r.sets.calibration.byKind.model;
    NodeAssert.deepEqual(
      [m.hits, m.misses, m.falseAlarms, m.cannotTell, m.neither],
      [0, 0, 0, 2, 2],
    );
    const control = r.sets.calibration.cases.find((c) => c.control);
    NodeAssert.equal(control.consensus.person, "tie");
    NodeAssert.ok(control.answers.some((a) => a.kind === "person" && a.outcome === "falseAlarm"));
  },
);

NodeTest.test(
  "re-scoring is idempotent: same output bytes, the same file twice counts once",
  () => {
    const ws = workspace();
    buildWs(ws);
    const f = answers(ws, "calibration", "person", (c) => c.truth, "a.json");
    const out = NodePath.join(ws.dir, "score.json");
    const first = run(["score", "--key", ws.key, "--out", out, f]);
    NodeAssert.equal(first.status, 0, first.stderr);
    const bytes = NodeFS.readFileSync(out);
    const second = run(["score", "--key", ws.key, "--out", out, f, f]);
    NodeAssert.equal(second.status, 0, second.stderr);
    NodeAssert.match(second.stdout, /unchanged/);
    NodeAssert.deepEqual(NodeFS.readFileSync(out), bytes);
    NodeAssert.equal(JSON.parse(bytes).sets.calibration.byKind.person.reviewers, 1);
  },
);

NodeTest.test("an answer for an unknown case id is refused and nothing is written", () => {
  const ws = workspace();
  buildWs(ws);
  const f = answers(ws, "calibration", "person", (c) => c.truth, "a.json");
  const doc = JSON.parse(NodeFS.readFileSync(f, "utf8"));
  // A held-back case id given in a calibration answer file is unknown in that pack too.
  doc.answers.push({ case: keyOf(ws).sets.holdout.cases[0].id, verdict: "none" });
  NodeFS.writeFileSync(f, JSON.stringify(doc));
  const out = NodePath.join(ws.dir, "score.json");
  const r = run(["score", "--key", ws.key, "--out", out, f]);
  NodeAssert.equal(r.status, 2);
  NodeAssert.match(r.stderr, /is not in pack/);
  NodeAssert.equal(NodeFS.existsSync(out), false);
});

NodeTest.test("no answers gives an honest empty score; no cases is refused, not a crash", () => {
  const ws = workspace();
  buildWs(ws);
  const r = run(["score", "--key", ws.key, "--out", NodePath.join(ws.dir, "s.json")]);
  NodeAssert.equal(r.status, 0, r.stderr);
  NodeAssert.match(r.stdout, /calibration .*: no answers/);
  const empty = workspace([]);
  const b = run([
    "build",
    "--cases",
    empty.casesFile,
    "--seed",
    "s",
    "--out",
    empty.out,
    "--key",
    empty.key,
  ]);
  NodeAssert.equal(b.status, 2);
  NodeAssert.match(b.stderr, /no cases/);
  NodeAssert.equal(NodeFS.existsSync(empty.out), false);
});

// The form, run under fake-page.mjs: what a reviewer sees when the page opens in a browser another reviewer used.
const formOf = (ws, set = "calibration") =>
  NodeFS.readFileSync(NodePath.join(ws.out, set, "form.html"), "utf8");
function startAs(page, kind, label) {
  const k = page.all("input[name=kind]").find((r) => r.value === kind);
  k.checked = true;
  k.dispatch("change");
  const l = page.byId("label");
  l.value = label;
  l.dispatch("input");
  page.byId("start")?.dispatch("click");
}
const caseTexts = (page) => page.all("textarea").filter((t) => t.id !== "json");
function answerFirst(page, verdict, text) {
  const radios = page.all("input").filter((r) => r.attrs.name?.startsWith("v-"));
  const r = radios.find((x) => x.value === verdict);
  r.checked = true;
  r.dispatch("change");
  const t = caseTexts(page)[0];
  t.value = text;
  t.dispatch("input");
}
const shown = (page) => ({
  kind: page.all("input[name=kind]").find((r) => r.checked)?.value ?? null,
  label: page.byId("label").value,
  verdicts: page.all("input").filter((r) => r.attrs.name?.startsWith("v-") && r.checked).length,
  texts: caseTexts(page)
    .map((t) => t.value)
    .filter(Boolean),
});
const EMPTY = { kind: null, label: "", verdicts: 0, texts: [] };

NodeTest.test(
  "the form's draft is one reviewer's: a reload keeps it, the next reviewer starts empty",
  () => {
    const ws = workspace();
    buildWs(ws);
    const html = formOf(ws);
    const localStorage = new Storage(); // one browser
    const tabA = new Storage();
    const a = openPage(html, { localStorage, sessionStorage: tabA });
    startAs(a, "model", "A");
    answerFirst(a, "defect", "a-secret-note");
    const mine = { kind: "model", label: "A", verdicts: 1, texts: ["a-secret-note"] };
    // Reload of the same tab: the same reviewer's draft is back.
    NodeAssert.deepEqual(shown(openPage(html, { localStorage, sessionStorage: tabA })), mine);

    // The next reviewer opens the same file in the same browser: nothing of A's is filled in or saved.
    const b = openPage(html, { localStorage, sessionStorage: new Storage() });
    NodeAssert.deepEqual(shown(b), EMPTY);
    startAs(b, "person", "B");
    NodeAssert.deepEqual(shown(b), { ...EMPTY, kind: "person", label: "B" });
    b.byId("save").dispatch("click");
    const [saved] = b.saved();
    NodeAssert.ok(!saved.text.includes("a-secret-note"));
    const doc = JSON.parse(saved.text);
    NodeAssert.deepEqual(doc.reviewer, { kind: "person", label: "B" });
    NodeAssert.ok(doc.answers.every((x) => x.verdict === null));

    // A, back in a new tab, resumes by giving the same reviewer kind and label.
    const a2 = openPage(html, { localStorage, sessionStorage: new Storage() });
    NodeAssert.deepEqual(shown(a2), EMPTY);
    startAs(a2, "model", "A");
    NodeAssert.deepEqual(shown(a2), mine);
    // "Start a new review" clears it: from then on nobody gets A's answers, not even under A's label.
    a2.byId("new").dispatch("click");
    NodeAssert.equal(a2.confirms.length, 1);
    NodeAssert.deepEqual(shown(a2), EMPTY);
    const a3 = openPage(html, { localStorage, sessionStorage: new Storage() });
    startAs(a3, "model", "A");
    NodeAssert.deepEqual(shown(a3), { ...mine, verdicts: 0, texts: [] });
    NodeAssert.ok([...localStorage.map.values()].every((v) => !v.includes("a-secret-note")));
  },
);

NodeTest.test(
  "the form: a label is required, saving again is the same review, an old or broken draft starts empty",
  () => {
    const ws = workspace();
    buildWs(ws);
    const html = formOf(ws);
    const pack = packOf(ws, "calibration");
    const localStorage = new Storage();
    // A draft from the first version of the form, shared by everyone who used this browser, is dropped unread.
    const old = {
      kind: "model",
      label: "X",
      answers: { [pack.cases[0].id]: { verdict: "defect", standsOut: "old-x" } },
    };
    localStorage.setItem(`blind-review:${pack.pack}`, JSON.stringify(old));
    const p = openPage(html, { localStorage, sessionStorage: new Storage() });
    NodeAssert.deepEqual(shown(p), EMPTY);
    NodeAssert.equal(localStorage.getItem(`blind-review:${pack.pack}`), null);
    // No label: not started, nothing saved.
    startAs(p, "person", "  ");
    p.byId("save").dispatch("click");
    NodeAssert.equal(p.saved().length, 0);
    NodeAssert.equal(caseTexts(p).length, 0);
    // A broken draft under this reviewer's own name (another format, values out of range) starts clean, no crash.
    localStorage.map.clear();
    const q = openPage(html, { localStorage, sessionStorage: new Storage() });
    startAs(q, "person", "R1");
    answerFirst(q, "none", "first");
    const draftKey = [...localStorage.map.keys()].find((k) => k.includes(":draft:"));
    const broken = JSON.parse(localStorage.getItem(draftKey));
    broken.answers[pack.cases[0].id] = {
      verdict: "bogus",
      standsOut: 7,
      box: { x: -1, y: 0, w: 999, h: 1 },
    };
    localStorage.setItem(draftKey, JSON.stringify(broken));
    const r = openPage(html, { localStorage, sessionStorage: new Storage() });
    startAs(r, "person", "R1");
    NodeAssert.deepEqual(shown(r), { ...EMPTY, kind: "person", label: "R1" });
    r.byId("save").dispatch("click");
    const first = JSON.parse(r.saved()[0].text);
    NodeAssert.deepEqual(first.answers[0], {
      case: pack.cases[0].id,
      verdict: null,
      standsOut: "",
      next: "",
      detail: "",
      box: null,
    });
    // Saving again is the same review (same session), one save later.
    answerFirst(r, "defect", "second");
    r.byId("save").dispatch("click");
    const second = JSON.parse(r.saved()[1].text);
    NodeAssert.equal(second.session, first.session);
    NodeAssert.deepEqual([first.saved, second.saved], [1, 2]);
    NodeAssert.equal(r.saved()[1].name, r.saved()[0].name);
    localStorage.setItem(draftKey, "{not json");
    const s = openPage(html, { localStorage, sessionStorage: new Storage() });
    startAs(s, "person", "R1");
    NodeAssert.deepEqual(shown(s), { ...EMPTY, kind: "person", label: "R1" });
  },
);

NodeTest.test(
  "one reviewer who saves twice counts once (the later save); two reviews under one label are refused",
  () => {
    const ws = workspace();
    buildWs(ws);
    const key = keyOf(ws);
    const write = (file, reviewer, extra, verdictFor) => {
      const doc = {
        tool: "blind-review",
        kind: "answers",
        version: 1,
        pack: key.sets.calibration.pack,
        reviewer,
        ...extra,
        answers: key.sets.calibration.cases.map((c) => ({ case: c.id, verdict: verdictFor(c) })),
      };
      const f = NodePath.join(ws.dir, file);
      NodeFS.writeFileSync(f, JSON.stringify(doc));
      return f;
    };
    const me = { kind: "model", label: "M1" };
    const partial = write("a.json", me, { session: "00112233aabbccdd", saved: 1 }, () => "defect");
    const final = write(
      "a (1).json",
      me,
      { session: "00112233aabbccdd", saved: 2 },
      (c) => c.truth,
    );
    for (const order of [
      [partial, final],
      [final, partial],
    ]) {
      const r = score({ key, answerFiles: order });
      const m = r.sets.calibration.byKind.model;
      NodeAssert.deepEqual([m.reviewers, m.hits, m.falseAlarms, m.ties], [1, 2, 0, 0]);
      NodeAssert.deepEqual(
        r.superseded.map((s) => s.file),
        ["a.json"],
      );
    }
    // The same label in another session (another reviewer, or a draft cleared in between): refused, not merged.
    const other = write(
      "b.json",
      { kind: "model", label: " m1 " },
      { session: "ffeeddccbbaa9988", saved: 1 },
      (c) => c.truth,
    );
    const out = NodePath.join(ws.dir, "score.json");
    const r = run(["score", "--key", ws.key, "--out", out, final, other]);
    NodeAssert.equal(r.status, 2);
    NodeAssert.match(r.stderr, /both from model "m1"/i);
    NodeAssert.equal(NodeFS.existsSync(out), false);
    // A file without a label cannot be told apart from another: refused.
    const nolabel = write("c.json", { kind: "person", label: "  " }, {}, (c) => c.truth);
    NodeAssert.throws(() => score({ key, answerFiles: [nolabel] }), /label must not be empty/);
  },
);

NodeTest.test(
  "later formats, missing files and a file in place of a folder give a short message",
  () => {
    const ws = workspace();
    buildWs(ws);
    const out = NodePath.join(ws.dir, "score.json");
    const f = answers(ws, "calibration", "person", (c) => c.truth, "a.json");
    const later = JSON.parse(NodeFS.readFileSync(f, "utf8"));
    later.version = 2;
    NodeFS.writeFileSync(f, JSON.stringify(later));
    const short = (r, re) => {
      NodeAssert.equal(r.status, 2, r.stderr);
      NodeAssert.match(r.stderr, re);
      NodeAssert.equal(r.stderr.trim().split("\n").length, 1, r.stderr);
    };
    short(run(["score", "--key", ws.key, "--out", out, f]), /version 2/);
    const laterKey = NodePath.join(ws.dir, "later-key.json");
    NodeFS.writeFileSync(laterKey, JSON.stringify({ ...keyOf(ws), version: 2 }));
    short(run(["score", "--key", laterKey, "--out", out]), /version 2/);
    short(
      run(["score", "--key", ws.key, "--out", out, NodePath.join(ws.dir, "nope.json")]),
      /nope\.json/,
    );
    const fileOut = NodePath.join(ws.dir, "a-file");
    NodeFS.writeFileSync(fileOut, "x");
    const other = workspace();
    short(
      run([
        "build",
        "--cases",
        other.casesFile,
        "--seed",
        "s",
        "--out",
        fileOut,
        "--key",
        other.key,
      ]),
      /not a folder/,
    );
    NodeAssert.equal(NodeFS.existsSync(out), false);
  },
);

NodeTest.test(
  "a build stopped half-way leaves no temporary pack behind after the next build",
  () => {
    const ws = workspace();
    // A temporary folder of a build that stopped (its process is gone), and one of a build still running.
    const gone = NodeChildProcess.spawnSync(
      process.execPath,
      ["-e", "process.stdout.write(String(process.pid))"],
      {
        encoding: "utf8",
      },
    ).stdout;
    const stale = `${ws.out}.${gone}.tmp`;
    const live = `${ws.out}.${process.ppid}.tmp`;
    for (const d of [stale, live])
      NodeFS.mkdirSync(NodePath.join(d, "calibration"), { recursive: true });
    buildWs(ws);
    NodeAssert.equal(NodeFS.existsSync(stale), false);
    NodeAssert.equal(NodeFS.existsSync(live), true);
    NodeAssert.ok(NodeFS.existsSync(NodePath.join(ws.out, "calibration", "form.html")));
  },
);
