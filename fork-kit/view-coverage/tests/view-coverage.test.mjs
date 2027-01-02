// view-coverage: one test per behaviour. The page is a small synthetic layout (boxes in page coordinates, a fixed
// footer) behind a stand-in browser that runs the real in-page probe against it; no real browser is needed here.
import * as NodeAssert from "node:assert/strict";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";

import { encodePng } from "../../matched-views/lib/png.mjs";
import { compare, loadViews } from "../../matched-views/matched-views.mjs";
import { loadPlan, main, run, summaryLines } from "../view-coverage.mjs";

const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "view-coverage-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));
let n = 0;
const outDir = () => NodePath.join(ROOT, `out-${++n}`);

// A thread page (1200px tall unless said): a title, a reply box at y 440..500 and a footer fixed to the viewport's bottom edge.
const page = (version = 1, height = 1200) => ({
  version,
  height,
  elements: [
    { tag: "header", id: "title", rect: (vp) => ({ x: 20, y: 20, w: vp.width - 40, h: 40 }) },
    { tag: "div", id: "reply", rect: (vp) => ({ x: 20, y: 440, w: vp.width - 40, h: 60 }) },
    {
      tag: "div",
      id: "actions",
      cls: "bar sticky-bar",
      fixed: true,
      z: 10,
      rect: (vp) => ({ x: 0, y: vp.height - 80, w: vp.width, h: 80 }),
    },
  ],
});

class El {
  constructor(dom, tag, o = {}) {
    Object.assign(this, {
      dom,
      tagName: tag.toUpperCase(),
      id: o.id ?? "",
      className: o.cls ?? "",
    });
    Object.assign(this, { rectOf: o.rect, fixed: Boolean(o.fixed), z: o.z ?? 0, nodeType: 1 });
    Object.assign(this, {
      attrs: {},
      childNodes: [],
      parentElement: null,
      style: {},
      textContent: "",
    });
  }
  attachShadow() {
    return new El(this.dom, "shadow-root");
  }
  appendChild(c) {
    c.parentElement = this;
    this.childNodes.push(c);
    return c;
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  getAttribute(k) {
    return this.attrs[k] ?? null;
  }
  contains(o) {
    for (let e = o; e; e = e.parentElement) if (e === this) return true;
    return false;
  }
  getBoundingClientRect() {
    const { vp, height } = this.dom;
    const r = this.rectOf ? this.rectOf(vp) : { x: 0, y: 0, w: vp.width, h: height };
    const y = r.y - (this.fixed ? 0 : this.dom.scrollY);
    return { left: r.x, top: y, width: r.w, height: r.h, right: r.x + r.w, bottom: y + r.h };
  }
  focus() {
    this.dom.active = this;
  }
  scrollIntoView() {
    this.dom.window.scrollBy(0, this.getBoundingClientRect().bottom - this.dom.vp.height);
  }
}

function makeDom(spec, vp) {
  const dom = { vp, height: spec.height, scrollY: 0 };
  const html = new El(dom, "html");
  const body = html.appendChild(new El(dom, "body"));
  const els = spec.elements.map((e) => body.appendChild(new El(dom, e.tag, e)));
  html.scrollHeight = spec.height;
  html.outerHTML = JSON.stringify({ v: spec.version, ids: els.map((e) => e.id) });
  // As a browser does, a selector it cannot parse throws a SyntaxError (this stand-in knows *, #id and .class).
  const match = (sel) => {
    if (!/^(\*|[#.][\w-]+)$/.test(sel)) throw new SyntaxError(`'${sel}' is not a valid selector`);
    return els.filter((e) =>
      sel === "*"
        ? true
        : sel[0] === "#"
          ? e.id === sel.slice(1)
          : e.className.split(" ").includes(sel.slice(1)),
    );
  };
  dom.window = {
    innerWidth: vp.width,
    innerHeight: vp.height,
    get scrollY() {
      return dom.scrollY;
    },
    scrollTo: (_x, y) => (dom.scrollY = Math.max(0, Math.min(y, spec.height - vp.height))),
    scrollBy: (_x, dy) => dom.window.scrollTo(0, dom.scrollY + dy),
    getComputedStyle: () => ({
      overflowX: "visible",
      overflowY: "visible",
      visibility: "visible",
      opacity: "1",
    }),
  };
  dom.document = {
    documentElement: html,
    body,
    styleSheets: [],
    querySelectorAll: match,
    querySelector: (sel) => match(sel)[0] ?? null,
    createElement: (tag) => new El(dom, tag),
    // The topmost box under the point: higher z first, then the later one in the page.
    elementFromPoint: (x, y) =>
      els
        .map((e, i) => ({ e, i, r: e.getBoundingClientRect() }))
        .filter(({ r }) => x >= r.left && x < r.right && y >= r.top && y < r.bottom)
        .sort((a, b) => b.e.z - a.e.z || b.i - a.i)[0]?.e ?? body,
  };
  return dom;
}

// A stand-in for lib/browser.mjs: the probe's functions run for real against the synthetic page.
function fakeBrowser(spec, count, { stopAtShot = 0, dieAtShot = 0 } = {}) {
  return async () => ({
    async newPage(vp) {
      const dom = makeDom(spec, vp);
      return {
        goto: async () => void count.loads++,
        evaluate: async (fn, arg) => {
          const saved = [globalThis.window, globalThis.document];
          Object.assign(globalThis, { window: dom.window, document: dom.document });
          try {
            return JSON.parse(JSON.stringify(fn(arg)));
          } finally {
            [globalThis.window, globalThis.document] = saved;
          }
        },
        screenshot: async () => {
          count.shots++;
          if (count.shots === stopAtShot) throw new Error("stopped half-way");
          if (count.shots === dieAtShot)
            throw new Error("Target page, context or browser has been closed");
          const data = new Uint8Array(8 * 8 * 4).fill(vp.height % 256);
          return Buffer.from(encodePng({ width: 8, height: 8, data }));
        },
        close: async () => {},
      };
    },
    close: async () => {},
  });
}

const VIEWPORTS = [
  { name: "desktop", width: 1000, height: 800 },
  { name: "short", width: 1000, height: 560 },
];
const planOf = (doc) =>
  loadPlan({ url: "http://127.0.0.1:1/", viewports: VIEWPORTS, zooms: [100], ...doc });
const counter = () => ({ loads: 0, shots: 0 });

NodeTest.test(
  "a target under a sticky footer at short height is flagged with the covering element",
  async () => {
    const plan = planOf({
      targets: [{ name: "reply", selector: "#reply" }],
      viewports: [
        ...VIEWPORTS,
        { name: "phone", width: 400, height: 700, mobile: true, keyboard: 300 },
      ],
      focus: [{ name: "reply", selector: "#reply" }],
    });
    const report = await run({
      plan,
      out: outDir(),
      openBrowser: fakeBrowser(page(1, 700), counter()),
    });
    const reply = report.targets[0];
    NodeAssert.equal(reply.flagged, true);
    NodeAssert.equal(reply.worst.state, "short@z100");
    NodeAssert.equal(reply.worst.visible, 0.667);
    NodeAssert.equal(reply.worst.covers[0].by, "div#actions.bar.sticky-bar");
    NodeAssert.equal(reply.states["desktop@z100"].visible, 1);
    // The keyboard opens over it and the page cannot scroll: the visual viewport pans down to show it, as a phone does.
    NodeAssert.equal(reply.states["phone@z100@focus-reply"].visible, 1);
    NodeAssert.match(
      summaryLines(report)[0],
      /^FLAG reply: 67% visible at short@z100: covered by div#actions/,
    );
  },
);

NodeTest.test("a fully visible target gives no alarm", async () => {
  const plan = planOf({ targets: [{ name: "title", selector: "#title" }] });
  const report = await run({ plan, out: outDir(), openBrowser: fakeBrowser(page(), counter()) });
  NodeAssert.equal(report.flagged, 0);
  NodeAssert.deepEqual(
    Object.values(report.targets[0].states).map((s) => [s.status, s.visible, s.covers.length]),
    [
      ["visible", 1, 0],
      ["visible", 1, 0],
    ],
  );
  NodeAssert.equal(summaryLines(report)[0], "ok   title: fully visible in every state");
});

NodeTest.test("a target missing from the page is missing, not 0% visible", async () => {
  const plan = planOf({ targets: [{ name: "help", selector: "#help" }] });
  const report = await run({ plan, out: outDir(), openBrowser: fakeBrowser(page(), counter()) });
  const help = report.targets[0];
  NodeAssert.equal(help.status, "missing");
  NodeAssert.equal(help.worst, null);
  NodeAssert.deepEqual(help.missingIn, ["desktop@z100", "short@z100"]);
  NodeAssert.equal(summaryLines(report)[0], "FLAG help: missing in 2 of 2 states");
});

NodeTest.test("captures show the default look; a light plan never reuses them", async () => {
  const targets = [{ name: "reply", selector: "#reply" }];
  const out = outDir();
  const looks = [];
  for (const look of [{}, { appearance: "light" }]) {
    const plan = planOf({ targets, ...look });
    const report = await run({ plan, out, openBrowser: fakeBrowser(page(), counter()) });
    const sidecar = NodePath.join(out, "views", "short@z100.json");
    const { appearance } = JSON.parse(NodeFS.readFileSync(sidecar, "utf8"));
    looks.push([appearance, report.stats.captured]);
  }
  NodeAssert.deepEqual(looks, [
    ["dark", 2],
    ["light", 2],
  ]);
  NodeAssert.throws(() => planOf({ targets, appearance: "blue" }), /appearance must be/);
});

NodeTest.test(
  "an unchanged rerun reuses its captures; a changed page is captured again",
  async () => {
    const plan = planOf({ targets: [{ name: "reply", selector: "#reply" }] });
    const out = outDir();
    await run({ plan, out, openBrowser: fakeBrowser(page(), counter()) });
    const png = NodePath.join(out, "views", "short@z100.png");
    const before = NodeFS.statSync(png).mtimeMs;
    const sidecar = NodePath.join(out, "views", "short@z100.json");
    const conditions = NodeFS.readFileSync(sidecar, "utf8");
    NodeFS.unlinkSync(sidecar);
    const again = counter();
    const report = await run({ plan, out, openBrowser: fakeBrowser(page(), again) });
    NodeAssert.deepEqual(
      [report.stats.captured, report.stats.reused, again.loads, again.shots],
      [0, 2, 1, 0],
    );
    NodeAssert.equal(NodeFS.statSync(png).mtimeMs, before);
    NodeAssert.equal(NodeFS.readFileSync(sidecar, "utf8"), conditions);
    NodeAssert.equal(report.targets[0].worst.visible, 0.667);
    // The views folder is a matched-views folder: a second run of the same page compares as identical.
    const other = outDir();
    await run({ plan, out: other, openBrowser: fakeBrowser(page(), counter()) });
    const views = loadViews(NodePath.join(out, "views.json"));
    const cmp = compare({
      before: NodePath.join(out, "views"),
      after: NodePath.join(other, "views"),
      out: outDir(),
      views,
    });
    NodeAssert.deepEqual(
      cmp.views.map((v) => v.status),
      ["identical", "identical"],
    );
    const changed = await run({ plan, out, openBrowser: fakeBrowser(page(2), counter()) });
    NodeAssert.deepEqual([changed.stats.captured, changed.stats.reused], [2, 0]);
  },
);

NodeTest.test("a run stopped half-way resumes only the states it had not finished", async () => {
  const plan = planOf({ targets: [{ name: "reply", selector: "#reply" }], zooms: [100, 200] });
  const out = outDir();
  await NodeAssert.rejects(
    run({ plan, out, openBrowser: fakeBrowser(page(), counter(), { stopAtShot: 3 }) }),
    /stopped half-way/,
  );
  const left = (dir) => NodeFS.readdirSync(NodePath.join(out, dir)).sort();
  NodeAssert.deepEqual(left("states"), ["desktop@z100.json", "desktop@z200.json"]);
  NodeAssert.ok(!left("views").some((f) => f.includes(".tmp")));
  NodeAssert.ok(!NodeFS.existsSync(NodePath.join(out, "report.json")));
  const resumed = counter();
  const openBrowser = fakeBrowser(page(), resumed);
  const report = await run({
    plan,
    out,
    openBrowser: async () => {
      const pending = NodePath.join(out, `report.json.${process.pid}.tmp`);
      NodeFS.writeFileSync(pending, "in progress");
      await NodeAssert.rejects(run({ plan, out, openBrowser }), /another run/);
      NodeAssert.equal(NodeFS.readFileSync(pending, "utf8"), "in progress");
      return openBrowser();
    },
  });
  NodeAssert.deepEqual([report.stats.captured, report.stats.reused, resumed.shots], [2, 2, 2]);
  NodeAssert.equal(report.states.length, 4);
});

NodeTest.test(
  "a failed rerun exits 2 (bad selector) or 3 (browser died), never 1, and leaves no old report",
  async () => {
    const out = outDir();
    const planFile = (targets) => {
      const f = NodePath.join(ROOT, `plan-${++n}.json`);
      const doc = { url: "http://127.0.0.1:1/", viewports: VIEWPORTS, zooms: [100], targets };
      NodeFS.writeFileSync(f, JSON.stringify(doc));
      return f;
    };
    const good = planFile([{ name: "reply", selector: "#reply" }]);
    const quiet = { error: () => {}, log: () => {} };
    const cli = (plan, browser) =>
      main(["run", "--plan", plan, "--out", out], { openBrowser: browser, console: quiet });
    NodeAssert.equal(await cli(good, fakeBrowser(page(), counter())), 1);
    const left = () =>
      ["report.json", "coverage.html", "views.json"].filter((f) =>
        NodeFS.existsSync(NodePath.join(out, f)),
      );
    NodeAssert.equal(left().length, 3);
    const bad = planFile([{ name: "x", selector: "div[" }]);
    NodeAssert.equal(await cli(bad, fakeBrowser(page(), counter())), 2);
    NodeAssert.deepEqual(left(), []);
    NodeAssert.equal(await cli(good, fakeBrowser(page(), counter())), 1);
    NodeAssert.equal(await cli(good, fakeBrowser(page(2), counter(), { dieAtShot: 1 })), 3);
    NodeAssert.deepEqual(left(), []);
    // A folder this tool did not write is refused before anything in it is touched.
    const foreign = outDir();
    NodeFS.mkdirSync(NodePath.join(foreign, "states"), { recursive: true });
    NodeFS.writeFileSync(NodePath.join(foreign, "states", "notes.json"), "{}");
    NodeAssert.equal(
      await main(["run", "--plan", good, "--out", foreign], {
        openBrowser: fakeBrowser(page(), counter()),
        console: quiet,
      }),
      2,
    );
    NodeAssert.ok(NodeFS.existsSync(NodePath.join(foreign, "states", "notes.json")));
  },
);
