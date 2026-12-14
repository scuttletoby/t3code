// source-trace: one test per behaviour, on synthetic sources, outputs and zip archives made here (no project data).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";
import * as NodeZlib from "node:zlib";

import { encodePng } from "../../matched-views/lib/png.mjs";
import { loadMapping, query, queryLines, record } from "../source-trace.mjs";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "source-trace.mjs");
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "source-trace-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace() {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  for (const sub of ["src", "build", "out"])
    NodeFS.mkdirSync(NodePath.join(dir, sub), { recursive: true });
  const w = {
    dir,
    sources: NodePath.join(dir, "src"),
    outputs: NodePath.join(dir, "build"),
    out: NodePath.join(dir, "out"),
  };
  w.put = (root, rel, data) => {
    const file = NodePath.join(w[root], rel);
    NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
    NodeFS.writeFileSync(file, data);
  };
  w.map = (mapping) => {
    const file = NodePath.join(dir, "mapping.json");
    NodeFS.writeFileSync(file, JSON.stringify({ mapping }));
    return loadMapping(file);
  };
  w.mapText = () => NodeFS.readFileSync(NodePath.join(w.out, "provenance.json"), "utf8");
  return w;
}

// A zip of [name, bytes] entries; even entries are stored, odd ones deflated, so both ways are read.
function zip(entries) {
  const locals = [];
  const central = [];
  let offset = 0;
  entries.forEach(([name, raw], i) => {
    const data = Buffer.from(raw);
    const method = i % 2 ? 8 : 0;
    const packed = method ? NodeZlib.deflateRawSync(data) : data;
    const nameBuf = Buffer.from(name);
    const head = Buffer.alloc(30);
    head.writeUInt32LE(0x04034b50, 0);
    head.writeUInt16LE(20, 4);
    head.writeUInt16LE(method, 8);
    head.writeUInt32LE(NodeZlib.crc32(data), 14);
    head.writeUInt32LE(packed.length, 18);
    head.writeUInt32LE(data.length, 22);
    head.writeUInt16LE(nameBuf.length, 26);
    const dir = Buffer.alloc(46);
    dir.writeUInt32LE(0x02014b50, 0);
    dir.writeUInt16LE(20, 4);
    dir.writeUInt16LE(20, 6);
    dir.writeUInt16LE(method, 10);
    dir.writeUInt32LE(NodeZlib.crc32(data), 16);
    dir.writeUInt32LE(packed.length, 20);
    dir.writeUInt32LE(data.length, 24);
    dir.writeUInt16LE(nameBuf.length, 28);
    dir.writeUInt32LE(offset, 42);
    locals.push(head, nameBuf, packed);
    central.push(dir, nameBuf);
    offset += head.length + nameBuf.length + packed.length;
  });
  const cd = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(cd.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, end]);
}

const png = (v) => encodePng({ width: 4, height: 4, data: new Uint8Array(64).fill(v) });

// Two layers write the same packed texture: the higher priority wins, the base one is shadowed.
function layered(w) {
  w.put("sources", "base/tex/stone.png", png(10));
  w.put("sources", "top/tex/stone.png", png(200));
  w.put("sources", "top/tex/brick.png", png(90));
  w.put(
    "outputs",
    "pack.zip",
    zip([
      ["tex/stone.png", png(200)],
      ["tex/brick.png", png(90)],
    ]),
  );
  return w.map([
    { output: "pack.zip!tex/stone.png", source: "base/tex/stone.png", priority: 0, copy: true },
    { output: "pack.zip!tex/stone.png", source: "top/tex/stone.png", priority: 10, copy: true },
    { output: "pack.zip!tex/brick.png", source: "top/tex/brick.png", priority: 10, copy: true },
  ]);
}

NodeTest.test(
  "two sources write one output: the winner and the shadowed source are both reported",
  () => {
    const w = workspace();
    const { map } = record({ ...w, mapping: layered(w) });
    const stone = map.outputs["pack.zip!tex/stone.png"];
    NodeAssert.equal(stone.status, "traced");
    NodeAssert.deepEqual(stone.winner, { source: "top/tex/stone.png", priority: 10, copy: true });
    NodeAssert.deepEqual(stone.shadowed, [{ source: "base/tex/stone.png", priority: 0 }]);
    const text = queryLines(query({ out: w.out, what: "pack.zip!tex/stone.png" })).join("\n");
    NodeAssert.match(text, /won by: top\/tex\/stone\.png \(priority 10\)/);
    NodeAssert.match(text, /shadowed: base\/tex\/stone\.png \(priority 0\)/);
    NodeAssert.match(NodeFS.readFileSync(NodePath.join(w.out, "trace.html"), "utf8"), /Overrides/);
  },
);

NodeTest.test(
  "an output's query lists what else an edit to its source changes, and where it is only shadowed",
  () => {
    const w = workspace();
    w.put("sources", "shared/frame.png", png(5));
    w.put("sources", "special/frame.png", png(6));
    for (const o of ["ui/a.png", "ui/b.png", "ui/c.png"])
      w.put("outputs", o, png(o === "ui/c.png" ? 6 : 5));
    const mapping = w.map([
      { output: "ui/a.png", source: "shared/frame.png" },
      { output: "ui/b.png", source: "shared/frame.png" },
      { output: "ui/c.png", source: "shared/frame.png" },
      { output: "ui/c.png", source: "special/frame.png", priority: 1 },
    ]);
    record({ ...w, mapping });
    const [a] = query({ out: w.out, what: "ui/a.png" });
    NodeAssert.deepEqual(a.alsoChanges, {
      changes: ["ui/b.png"],
      mayChange: [],
      shadowedIn: ["ui/c.png"],
    });
    const text = queryLines(query({ out: w.out, what: "shared/frame.png" })).join("\n");
    NodeAssert.match(text, /an edit to shared\/frame\.png changes: ui\/a\.png, ui\/b\.png/);
    NodeAssert.match(text, /shadowed, so not visible, in: ui\/c\.png/);
  },
);

NodeTest.test("a rerun on unchanged inputs gives the identical map and writes nothing", () => {
  const w = workspace();
  const mapping = layered(w);
  const first = record({ ...w, mapping });
  NodeAssert.deepEqual(first.writes, { sheet: "written", map: "written" });
  const before = w.mapText();
  const mtime = NodeFS.statSync(NodePath.join(w.out, "provenance.json")).mtimeMs;
  const second = record({ ...w, mapping });
  NodeAssert.equal(second.writes.map, "unchanged");
  NodeAssert.equal(w.mapText(), before);
  NodeAssert.equal(NodeFS.statSync(NodePath.join(w.out, "provenance.json")).mtimeMs, mtime);
  NodeAssert.deepEqual(second.run.overrides.kept, [
    { output: "pack.zip!tex/stone.png", winner: "top/tex/stone.png" },
  ]);
  // The sheet's first run says "first record"; from then on an unchanged run rewrites nothing.
  NodeAssert.deepEqual(record({ ...w, mapping }).writes, { sheet: "unchanged", map: "unchanged" });
  NodeAssert.equal(NodeFS.readdirSync(w.out).filter((f) => f.endsWith(".tmp")).length, 0);
  // A temporary file left by a stopped run (its process gone) is removed by the next run.
  NodeFS.writeFileSync(NodePath.join(w.out, "provenance.json.999999999.tmp"), "{");
  record({ ...w, mapping });
  NodeAssert.equal(NodeFS.readdirSync(w.out).filter((f) => f.endsWith(".tmp")).length, 0);
});

NodeTest.test("outputs named like object keys are kept and looked up as paths", () => {
  const w = workspace();
  w.put("outputs", "constructor", "c");
  w.put("outputs", "__proto__", "p");
  const mapping = w.map([]);
  NodeAssert.equal(Object.keys(record({ ...w, mapping }).map.outputs).length, 2);
  NodeAssert.equal(record({ ...w, mapping }).run.changed, 0);
  NodeAssert.equal(query({ out: w.out, what: "constructor" })[0].status, "unknown");
  NodeAssert.throws(() => query({ out: w.out, what: "toString" }), /no output, source or hash/);
});

NodeTest.test("an outputs folder inside the sources folder is not read as sources", () => {
  const w = workspace();
  w.put("sources", "a.txt", "one");
  w.outputs = NodePath.join(w.sources, "build");
  w.put("outputs", "a.txt", "one");
  w.put("outputs", "b.txt", "two");
  const { map } = record({ ...w, mapping: w.map([]) });
  NodeAssert.deepEqual(Object.keys(map.sources), ["a.txt"]);
  NodeAssert.equal(map.outputs["a.txt"].winner.source, "a.txt");
  NodeAssert.equal(map.outputs["b.txt"].status, "unknown");
});

NodeTest.test(
  "an output that changed while its sources did not is flagged until a rebuild explains it",
  () => {
    const w = workspace();
    const mapping = layered(w);
    record({ ...w, mapping });
    // A hand edit inside the archive: the entry's bytes change, no source does.
    w.put(
      "outputs",
      "pack.zip",
      zip([
        ["tex/stone.png", png(201)],
        ["tex/brick.png", png(90)],
      ]),
    );
    const edited = record({ ...w, mapping });
    const stone = edited.map.outputs["pack.zip!tex/stone.png"];
    NodeAssert.ok(stone.changedWithoutSource, "the hand edit is flagged");
    NodeAssert.deepEqual(edited.run.handEdits, ["pack.zip!tex/stone.png"]);
    NodeAssert.equal(edited.map.outputs["pack.zip!tex/brick.png"].changedWithoutSource, undefined);
    // Recording again keeps the flag (it is not lost because the map now holds the edited bytes).
    NodeAssert.ok(
      record({ ...w, mapping }).map.outputs["pack.zip!tex/stone.png"].changedWithoutSource,
    );
    // A source edit and its rebuild explain the change: the flag goes.
    w.put("sources", "top/tex/stone.png", png(201));
    NodeAssert.equal(
      record({ ...w, mapping }).map.outputs["pack.zip!tex/stone.png"].changedWithoutSource,
      undefined,
    );
  },
);

NodeTest.test(
  "a record between a source edit and its rebuild does not flag the rebuild as a hand edit",
  () => {
    const w = workspace();
    w.put("sources", "a.txt", "v1");
    w.put("outputs", "a.txt", "v1");
    const mapping = w.map([{ output: "a.txt", source: "a.txt", copy: true }]);
    record({ ...w, mapping });
    // The source is edited and recorded before the rebuild: the output still holds the old bytes.
    w.put("sources", "a.txt", "v2");
    record({ ...w, mapping });
    // The rebuild: the output now holds exactly its winner's bytes.
    w.put("outputs", "a.txt", "v2");
    const rebuilt = record({ ...w, mapping });
    NodeAssert.equal(rebuilt.map.outputs["a.txt"].changedWithoutSource, undefined);
    NodeAssert.deepEqual(rebuilt.run.handEdits, []);
    NodeAssert.equal(
      record({ ...w, mapping }).map.outputs["a.txt"].changedWithoutSource,
      undefined,
    );
    // A hand edit after that is still caught.
    w.put("outputs", "a.txt", "v2 by hand");
    NodeAssert.deepEqual(record({ ...w, mapping }).map.outputs["a.txt"].changedWithoutSource, {
      was: NodeCrypto.createHash("sha256").update("v2").digest("hex"),
    });
  },
);

NodeTest.test(
  "the page lists settled matches with what an edit also changes, and qualifies a conflict's source",
  () => {
    const w = workspace();
    w.put("sources", "shared.png", png(5));
    w.put("sources", "top.png", png(7));
    for (const o of ["a.png", "b.png"]) w.put("outputs", o, png(5));
    w.put("outputs", "c.png", png(8));
    record({
      ...w,
      mapping: w.map([
        { output: "a.png", source: "shared.png" },
        { output: "b.png", source: "shared.png" },
        { output: "c.png", source: "top.png", copy: true },
      ]),
    });
    const html = NodeFS.readFileSync(NodePath.join(w.out, "trace.html"), "utf8");
    NodeAssert.match(html, /<details><summary><h2>Traced by the mapping <span class="n">2<\/span>/);
    NodeAssert.match(
      html,
      /An edit to <code>shared\.png<\/code> also changes: <code>b\.png<\/code>/,
    );
    const conflict = html.match(/<article class="row"><h3><code>c\.png<\/code>.*?<\/article>/)[0];
    NodeAssert.match(conflict, /the built file differs from the mapped source top\.png/);
    NodeAssert.match(conflict, />expected source</);
    NodeAssert.doesNotMatch(conflict, />wins</, "no unqualified winner beside a conflict");
    NodeAssert.doesNotMatch(html, /opacity/);
  },
);

NodeTest.test("entries of nested archives are traced by their full path", () => {
  const w = workspace();
  w.put("sources", "lang/en.txt", "hello");
  w.put(
    "outputs",
    "app.zip",
    zip([
      ["readme.txt", "x"],
      ["data/inner.zip", zip([["lang/en.txt", "hello"]])],
    ]),
  );
  const { map } = record({
    ...w,
    mapping: w.map([
      { output: "app.zip!data/inner.zip!lang/en.txt", source: "lang/en.txt", copy: true },
    ]),
  });
  NodeAssert.equal(map.outputs["app.zip"].status, "archive");
  NodeAssert.equal(map.outputs["app.zip!data/inner.zip"].status, "archive");
  NodeAssert.equal(map.outputs["app.zip!data/inner.zip!lang/en.txt"].status, "traced");
  NodeAssert.equal(map.outputs["app.zip!data/inner.zip!lang/en.txt"].winner.source, "lang/en.txt");
  NodeAssert.equal(map.outputs["app.zip!readme.txt"].status, "unknown");
});

NodeTest.test("a missing source or an unclear match is unknown, never a guess", () => {
  const w = workspace();
  w.put("sources", "base/a.png", png(1));
  w.put("sources", "one/b.png", png(2));
  w.put("sources", "two/b.png", png(2));
  w.put("outputs", "a.png", png(1));
  w.put("outputs", "b.png", png(2));
  const { map } = record({
    ...w,
    mapping: w.map([
      { output: "a.png", source: "base/a.png", priority: 0, copy: true },
      { output: "a.png", source: "gone/a.png", priority: 5, copy: true },
    ]),
  });
  const a = map.outputs["a.png"];
  NodeAssert.equal(a.status, "unknown");
  NodeAssert.match(a.reason, /gone\/a\.png is missing/);
  NodeAssert.deepEqual(map.sources["gone/a.png"], { missing: true });
  const text = queryLines(query({ out: w.out, what: "a.png" })).join("\n");
  NodeAssert.doesNotMatch(
    text,
    /won by/,
    "the shadowed source that exists is not taken in its place",
  );
  // No mapping and two sources with the same bytes: no pick.
  NodeAssert.equal(map.outputs["b.png"].status, "unknown");
  NodeAssert.equal(map.outputs["b.png"].winner, undefined);
});

NodeTest.test("empty outputs give an empty map, and a half-written old map is not trusted", () => {
  const w = workspace();
  NodeFS.writeFileSync(
    NodePath.join(w.out, "provenance.json"),
    '{"version": 1, "outputs": {"a.png": {',
  );
  const r = NodeChildProcess.spawnSync(
    process.execPath,
    [
      TOOL,
      "record",
      "--sources",
      w.sources,
      "--outputs",
      w.outputs,
      "--map",
      w.map([]) && NodePath.join(w.dir, "mapping.json"),
      "--out",
      w.out,
    ],
    { encoding: "utf8" },
  );
  NodeAssert.equal(r.status, 0, r.stderr);
  NodeAssert.match(r.stdout, /previous map is unreadable/);
  NodeAssert.match(r.stdout, /outputs 0: 0 traced, 0 unknown, 0 conflict, 0 archives/);
  NodeAssert.deepEqual(JSON.parse(w.mapText()), {
    version: 1,
    sources: {},
    outputs: {},
    problems: [],
  });
  const q = NodeChildProcess.spawnSync(process.execPath, [TOOL, "query", "--out", w.out, "a.png"], {
    encoding: "utf8",
  });
  NodeAssert.equal(q.status, 1);
  NodeAssert.match(q.stderr, /no output, source or hash/);
});
