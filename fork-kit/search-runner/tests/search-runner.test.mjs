// search-runner: one test per behaviour, with a synthetic generator and evaluators written here (no project data).
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";
import * as NodeURL from "node:url";

const HERE = NodePath.dirname(NodeURL.fileURLToPath(import.meta.url));
const TOOL = NodePath.join(HERE, "..", "search-runner.mjs");
const PNG = NodeURL.pathToFileURL(
  NodePath.join(HERE, "..", "..", "matched-views", "lib", "png.mjs"),
).href;
const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "search-runner-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

// The generator writes design.json from its parameters. With a file "stop-at-<n>" beside it, its n-th call kills the
// runner (a real stop half-way) and removes the file, so the next run goes through.
const GENERATOR = `
import * as fs from "node:fs";
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const here = new URL(".", import.meta.url).pathname;
fs.appendFileSync(here + "calls.log", "gen " + input.variant + "\\n");
const calls = fs.readFileSync(here + "calls.log", "utf8").split("\\n").filter((l) => l.startsWith("gen ")).length;
const stop = here + "stop-at-" + calls;
if (fs.existsSync(stop)) { fs.rmSync(stop); process.kill(process.ppid, "SIGKILL"); process.exit(1); }
fs.writeFileSync(input.dir + "/design.json", JSON.stringify({ params: input.params, seed: input.seed }));
`;

// The simulator: layouts "a" and "a2" are near twins that score best; "b" differs and scores lower. Each variant gets
// two approaches with a small PNG view each. OFFSET (from the spec's argument) shifts every score.
const SIMULATOR = `
import * as fs from "node:fs";
import { encodePng } from ${JSON.stringify(PNG)};
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const here = new URL(".", import.meta.url).pathname;
fs.appendFileSync(here + "calls.log", "sim " + input.variant + "\\n");
const design = JSON.parse(fs.readFileSync(input.dir + "/design.json", "utf8"));
const offset = Number(process.argv[2] ?? 0);
const table = { a: [0.95, 0.9, 0.1], a2: [0.94, 0.9, 0.11], b: [0.5, 0.1, 0.9] };
const [score, x, y] = table[design.params.layout];
const view = (name, v) => {
  const data = new Uint8Array(4 * 4 * 4).fill(v);
  fs.writeFileSync(input.evalDir + "/" + name + ".png", encodePng({ width: 4, height: 4, data }));
  return name + ".png";
};
console.log(JSON.stringify({
  score: score + offset,
  features: { openness: x, glare: y },
  approaches: [
    { name: "north", score: score, view: view("north", 200) },
    { name: "east", score: score / 2, view: view("east", 40) },
  ],
}));
`;

// The product check fails layout "a"/"a2" (a simulator-only win) and passes "b".
const PRODUCT = `
import * as fs from "node:fs";
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const here = new URL(".", import.meta.url).pathname;
fs.appendFileSync(here + "calls.log", "product " + input.variant + "\\n");
const design = JSON.parse(fs.readFileSync(input.dir + "/design.json", "utf8"));
console.log(JSON.stringify({ pass: design.params.layout === "b" }));
`;

let n = 0;
function workspace(overrides = {}) {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  NodeFS.mkdirSync(dir, { recursive: true });
  for (const [name, text] of Object.entries({
    "gen.mjs": GENERATOR,
    "sim.mjs": SIMULATOR,
    "product.mjs": PRODUCT,
  })) {
    NodeFS.writeFileSync(NodePath.join(dir, name), text);
  }
  const spec = {
    format: "t3-search/1",
    seed: 11,
    count: 12,
    params: {
      layout: { values: ["a", "a2", "b"] },
      width: { min: 1, max: 4, step: 1 },
      tilt: { min: 0, max: 1 },
    },
    generator: { command: [process.execPath, "gen.mjs"], version: "1" },
    evaluators: [{ id: "walk", command: [process.execPath, "sim.mjs", "0"], version: "1" }],
    features: ["openness", "glare"],
    finalists: { max: 3, distance: 0.1 },
    ...overrides,
  };
  const specFile = NodePath.join(dir, "search.json");
  const writeSpec = (s) => NodeFS.writeFileSync(specFile, JSON.stringify(s));
  writeSpec(spec);
  const out = NodePath.join(dir, "out");
  const run = (...extra) =>
    NodeChildProcess.spawnSync(
      process.execPath,
      [TOOL, "run", "--spec", specFile, "--out", out, ...extra],
      {
        encoding: "utf8",
      },
    );
  // How often each adapter ran since the last look: {gen, sim, product}.
  const calls = () => {
    const log = NodePath.join(dir, "calls.log");
    const lines = NodeFS.existsSync(log) ? NodeFS.readFileSync(log, "utf8").split("\n") : [];
    NodeFS.rmSync(log, { force: true });
    const count = (kind) => lines.filter((l) => l.startsWith(`${kind} `)).length;
    return { gen: count("gen"), sim: count("sim"), product: count("product") };
  };
  const report = () => JSON.parse(NodeFS.readFileSync(NodePath.join(out, "search.json"), "utf8"));
  return { dir, spec, writeSpec, out, run, calls, report };
}

function ok(r) {
  NodeAssert.equal(r.status, 0, `exit ${r.status}\n${r.stdout}\n${r.stderr}`);
  return r;
}

NodeTest.test("the same seed gives the same variants; another seed gives others", () => {
  const one = workspace();
  const two = workspace();
  ok(one.run());
  ok(two.run());
  const pick = (w) =>
    w.report().variants.map((v) => ({ key: v.key, seed: v.seed, params: v.params }));
  NodeAssert.equal(pick(one).length, 12);
  NodeAssert.deepEqual(pick(one), pick(two));
  const other = workspace({ seed: 12 });
  ok(other.run());
  NodeAssert.notDeepEqual(pick(other), pick(one));
});

NodeTest.test(
  "a run stopped half-way resumes only the missing variants; a rerun does no work",
  () => {
    const w = workspace();
    ok(w.run());
    w.calls();
    // A new generator version: every variant is made again, and this run is stopped at its 5th generator call.
    w.writeSpec({ ...w.spec, generator: { ...w.spec.generator, version: "2" } });
    NodeFS.writeFileSync(NodePath.join(w.dir, "stop-at-5"), "");
    const stopped = w.run();
    NodeAssert.notEqual(stopped.status, 0);
    NodeAssert.equal(
      NodeFS.existsSync(NodePath.join(w.out, "search.json")),
      false,
      "the old report is not left behind",
    );
    NodeAssert.deepEqual(w.calls(), { gen: 5, sim: 4, product: 0 });
    ok(w.run());
    // Variants 1-4 were generated and scored before the stop; the 5th never wrote its record, so it runs again.
    NodeAssert.deepEqual(w.calls(), { gen: 8, sim: 8, product: 0 });
    const first = NodeFS.readFileSync(NodePath.join(w.out, "search.json"));
    NodeAssert.equal(w.report().variants.filter((v) => v.status === "scored").length, 12);
    ok(w.run());
    NodeAssert.deepEqual(w.calls(), { gen: 0, sim: 0, product: 0 });
    NodeAssert.deepEqual(NodeFS.readFileSync(NodePath.join(w.out, "search.json")), first);
  },
);

NodeTest.test(
  "near-identical winners collapse to one finalist, with its best and worst approach",
  () => {
    const w = workspace();
    const r = ok(w.run());
    const report = w.report();
    const layouts = new Set(report.variants.map((v) => v.params.layout));
    NodeAssert.deepEqual([...layouts].sort(), ["a", "a2", "b"], "the fixture needs every layout");
    NodeAssert.deepEqual(
      report.finalists.map((f) => f.params.layout),
      ["a", "b"],
      "a top 3 would be three copies of layout a",
    );
    const twins = report.variants.filter((v) => v.params.layout !== "b").length;
    NodeAssert.equal(report.finalists[0].members, twins);
    NodeAssert.equal(report.finalists[0].best.name, "north");
    NodeAssert.equal(report.finalists[0].worst.name, "east");
    NodeAssert.ok(
      NodeFS.existsSync(NodePath.join(w.out, "finalists", "views", "finalist-1@best.png")),
    );
    NodeAssert.match(
      NodeFS.readFileSync(NodePath.join(w.out, "search.html"), "utf8"),
      /data:image\/png;base64,/,
    );
    NodeAssert.match(r.stdout, /2 groups, 2 finalists/);
  },
);

NodeTest.test("a new evaluator version re-scores every variant without generating again", () => {
  const w = workspace();
  ok(w.run());
  w.calls();
  const before = w.report().finalists[0].score;
  w.writeSpec({
    ...w.spec,
    evaluators: [{ id: "walk", command: [process.execPath, "sim.mjs", "1"], version: "2" }],
  });
  ok(w.run());
  NodeAssert.deepEqual(w.calls(), { gen: 0, sim: 12, product: 0 });
  NodeAssert.equal(w.report().finalists[0].score, before + 1);
});

NodeTest.test(
  "a product check that fails a finalist marks it as winning only in the simulator",
  () => {
    const w = workspace({
      evaluators: [
        { id: "walk", command: [process.execPath, "sim.mjs", "0"], version: "1" },
        {
          id: "real",
          kind: "product",
          stage: "finalists",
          command: [process.execPath, "product.mjs"],
          version: "1",
        },
      ],
    });
    const r = ok(w.run());
    NodeAssert.equal(w.calls().product, 2, "the product check runs on the finalists only");
    const [top, second] = w.report().finalists;
    NodeAssert.deepEqual(top.product, [{ id: "real", pass: false }]);
    NodeAssert.match(top.flags.join("\n"), /wins only in the simulator: real failed/);
    NodeAssert.deepEqual(second.flags, []);
    NodeAssert.match(r.stdout, /FLAG finalist 1: wins only in the simulator/);
  },
);

NodeTest.test("an empty parameter space is an honest empty result", () => {
  const w = workspace({ params: {} });
  const r = ok(w.run());
  const report = w.report();
  NodeAssert.deepEqual([report.variants, report.finalists], [[], []]);
  NodeAssert.match(report.empty, /no parameters/);
  NodeAssert.equal(w.calls().gen, 0);
  NodeAssert.match(r.stdout, /nothing to search/);
  NodeAssert.match(
    NodeFS.readFileSync(NodePath.join(w.out, "search.html"), "utf8"),
    /Nothing to search/,
  );
});
