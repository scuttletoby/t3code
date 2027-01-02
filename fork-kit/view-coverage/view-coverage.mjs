#!/usr/bin/env node
// view-coverage: how much of each cue a person can see across screen sizes, text zoom and an open on-screen
// keyboard, and what covers the rest. CPU only: a headless browser's layout data and hit tests, no model.
// The captures are a matched-views folder (fork-kit/matched-views), so its sheet compares two runs.
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";

import { DEFAULT_APPEARANCE } from "../../packages/contracts/src/forkDefaultLook.ts";
import { BrowserError, openBrowser as openRealBrowser } from "./lib/browser.mjs";
import { badSelectors, markTargets, measureTargets, pageText, prepareState } from "./lib/probe.mjs";

// Part of every capture's key: a change to how states are prepared, measured or drawn makes old captures stale.
const TOOL_VERSION = 3;
// Written first into every output folder: a folder without it that holds anything is not this tool's to change.
const MARK = ".view-coverage";
// Each run's results: removed at its start, so a run that fails never leaves the last run's looking current.
const RESULTS = ["report.json", "coverage.html", "views.json"];
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,39}$/;
const GRID = 12;

export const DEFAULT_VIEWPORTS = [
  { name: "desktop", width: 1280, height: 800 },
  { name: "short", width: 1280, height: 600 },
  { name: "phone", width: 390, height: 844, mobile: true, keyboard: 336 },
];
export const DEFAULT_ZOOMS = [100, 200];

export class InputError extends Error {}

const sha256 = (data) => NodeCrypto.createHash("sha256").update(data).digest("hex");
const pct = (v) => `${Math.round(v * 100)}%`;

function readJson(file, what) {
  let text;
  try {
    text = NodeFS.readFileSync(file, "utf8");
  } catch (e) {
    throw new InputError(`${what} ${file}: cannot be read (${e.code ?? e.message})`);
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new InputError(`${what} ${file}: not JSON`);
  }
}

// Written under a temporary name and renamed: a run stopped half-way never leaves a half-written file.
function stage(file, data) {
  const tmp = `${file}.${process.pid}.tmp`;
  NodeFS.writeFileSync(tmp, data);
  return () => NodeFS.renameSync(tmp, file);
}

function metadata(record) {
  return `${JSON.stringify({ scale: 1, ...record.conditions }, null, 2)}\n`;
}

function writeAtomic(file, data) {
  const publish = stage(file, data);
  publish();
}

// Any error from the browser or the page that is not already an input or browser error is a browser failure (exit 3),
// never an unexpected crash (which Node would report as exit 1, the code for "a target is flagged").
async function inBrowser(what, fn) {
  try {
    return await fn();
  } catch (e) {
    if (e instanceof InputError || e instanceof BrowserError) throw e;
    throw new BrowserError(`${what}: ${String(e?.message ?? e).split("\n")[0]}`);
  }
}
const quietly = async (fn) => {
  try {
    await fn();
  } catch {}
};

// The output folder must be new, empty or one this tool wrote (it holds MARK): nothing else is changed or removed.
function claimOut(out) {
  let entries = [];
  try {
    entries = NodeFS.readdirSync(out);
  } catch (e) {
    if (e.code !== "ENOENT")
      throw new InputError(`--out ${out}: not a folder that can be read (${e.code})`);
  }
  if (entries.length > 0 && !entries.includes(MARK)) {
    throw new InputError(
      `--out ${out}: holds files view-coverage did not write; use a new or empty folder`,
    );
  }
  NodeFS.mkdirSync(out, { recursive: true });
  if (!entries.includes(MARK)) {
    NodeFS.writeFileSync(
      NodePath.join(out, MARK),
      "view-coverage output: each run rewrites and removes the files in this folder\n",
    );
  }
}

// Announce this run before checking for others. A unique name lets us remove a dead writer's
// claim without ever unlinking a new writer's lock. Only local processes share an output folder.
export async function run(options) {
  const { out } = options;
  claimOut(out);
  const name = `.view-coverage.${process.pid}.${NodeCrypto.randomUUID()}.lock`;
  const lock = NodePath.join(out, name);
  NodeFS.writeFileSync(lock, "", { flag: "wx" });
  try {
    for (const file of NodeFS.readdirSync(out)) {
      const match = /^\.view-coverage\.(\d+)\.[a-f0-9-]+\.lock$/.exec(file);
      if (!match || file === name) continue;
      try {
        process.kill(Number(match[1]), 0);
      } catch (e) {
        if (e.code === "ESRCH") {
          NodeFS.rmSync(NodePath.join(out, file), { force: true });
          continue;
        }
      }
      throw new InputError(`--out ${out}: another run is using this folder`);
    }
    return await capturePlan(options);
  } finally {
    NodeFS.rmSync(lock, { force: true });
  }
}

// A state's name as planStates makes it: only files named so are ever removed from views/ and states/.
const STATE_FILE_RE =
  /^([A-Za-z0-9][A-Za-z0-9._+-]{0,39}@z\d+(?:@focus-[A-Za-z0-9][A-Za-z0-9._+-]{0,39})?)\.(png|json)$/;
const TMP_RE = /\.\d+\.tmp$/;

function named(list, what, check) {
  if (!Array.isArray(list) || list.length === 0)
    throw new InputError(`plan: needs a non-empty "${what}" list`);
  const seen = new Set();
  return list.map((item, i) => {
    if (!item || typeof item.name !== "string" || !NAME_RE.test(item.name)) {
      throw new InputError(
        `plan: ${what} ${i + 1} needs a name of letters, digits and ._+- (at most 40)`,
      );
    }
    if (seen.has(item.name)) throw new InputError(`plan: ${what} ${item.name} is listed twice`);
    seen.add(item.name);
    return check(item);
  });
}

const selectorOf = (item, what) => {
  if (typeof item.selector !== "string" || item.selector.trim() === "") {
    throw new InputError(`plan: ${what} ${item.name} needs a CSS selector`);
  }
  return item.selector;
};

// The plan a project writes: the page, its targets, and optionally the states to try.
export function loadPlan(doc, { url } = {}) {
  if (!doc || typeof doc !== "object") throw new InputError("plan: not a JSON object");
  const plan = { url: url ?? doc.url };
  if (typeof plan.url !== "string" || !/^(https?|file):\/\//.test(plan.url)) {
    throw new InputError('plan: needs a "url" (http, https or file), or --url');
  }
  plan.targets = named(doc.targets, "targets", (t) => {
    const minVisible = t.minVisible ?? 1;
    if (typeof minVisible !== "number" || minVisible < 0 || minVisible > 1) {
      throw new InputError(`plan: target ${t.name}: minVisible must be between 0 and 1`);
    }
    return {
      name: t.name,
      selector: selectorOf(t, "target"),
      minVisible,
      required: t.required !== false,
    };
  });
  plan.viewports = named(doc.viewports ?? DEFAULT_VIEWPORTS, "viewports", (v) => {
    const ok = (n, max) => Number.isInteger(n) && n >= 200 && n <= max;
    if (!ok(v.width, 4000) || !ok(v.height, 4000)) {
      throw new InputError(
        `plan: viewport ${v.name}: width and height must be whole numbers from 200 to 4000`,
      );
    }
    const keyboard = v.keyboard ?? 0;
    if (!Number.isInteger(keyboard) || keyboard < 0 || keyboard >= v.height) {
      throw new InputError(
        `plan: viewport ${v.name}: keyboard must be a whole number of pixels below its height`,
      );
    }
    return { name: v.name, width: v.width, height: v.height, mobile: Boolean(v.mobile), keyboard };
  });
  plan.zooms = doc.zooms ?? DEFAULT_ZOOMS;
  if (
    !Array.isArray(plan.zooms) ||
    plan.zooms.length === 0 ||
    plan.zooms.some((z) => !Number.isInteger(z) || z < 50 || z > 400)
  ) {
    throw new InputError("plan: zooms must be a list of whole percentages from 50 to 400");
  }
  plan.focus =
    doc.focus === undefined
      ? []
      : named(doc.focus, "focus", (f) => ({ name: f.name, selector: selectorOf(f, "focus") }));
  plan.scroll = doc.scroll ?? "top";
  if (typeof plan.scroll !== "string" || plan.scroll === "") {
    throw new InputError('plan: scroll must be "top", "end" or a CSS selector to scroll into view');
  }
  plan.settleMs = doc.settleMs ?? 250;
  if (!Number.isInteger(plan.settleMs) || plan.settleMs < 0 || plan.settleMs > 10000) {
    throw new InputError("plan: settleMs must be a whole number from 0 to 10000");
  }
  plan.appearance = doc.appearance ?? DEFAULT_APPEARANCE;
  if (plan.appearance !== "dark" && plan.appearance !== "light") {
    throw new InputError('plan: appearance must be "dark" or "light"');
  }
  return plan;
}

// Every state of the matrix, named for a matched-views folder: viewport@z<zoom>[@focus-<input>].
export function planStates(plan) {
  const states = [];
  for (const viewport of plan.viewports) {
    for (const zoom of plan.zooms) {
      for (const focus of [null, ...plan.focus]) {
        const name = `${viewport.name}@z${zoom}${focus ? `@focus-${focus.name}` : ""}`;
        states.push({ name, viewport, zoom, focus, keyboard: focus ? viewport.keyboard : 0 });
      }
    }
  }
  return states;
}

async function capture(browser, plan, state) {
  const page = await browser.newPage(state.viewport, state.zoom, plan.appearance);
  try {
    await page.goto(plan.url, plan.settleMs);
    const prepared = await page.evaluate(prepareState, {
      scroll: plan.scroll,
      focus: state.focus?.selector ?? null,
      keyboard: state.keyboard,
    });
    const measured = await page.evaluate(measureTargets, {
      targets: plan.targets.map(({ name, selector }) => ({ name, selector })),
      keyboard: state.keyboard,
      pan: prepared.pan ?? 0,
      grid: GRID,
    });
    await page.evaluate(markTargets, {
      targets: measured.targets,
      keyboard: state.keyboard,
      pan: prepared.pan ?? 0,
    });
    const png = await page.screenshot();
    return { prepared, measured, png };
  } finally {
    await quietly(() => page.close());
  }
}

// Captures every state of the plan into OUT, reusing a state whose inputs and page are unchanged and whose capture
// is still the one it recorded. A state is done only once its record (written last) names its capture's hash.
async function capturePlan({
  plan,
  out,
  fresh = false,
  openBrowser = openRealBrowser,
  log = () => {},
}) {
  const started = Date.now();
  const views = NodePath.join(out, "views");
  const records = NodePath.join(out, "states");
  for (const f of RESULTS) NodeFS.rmSync(NodePath.join(out, f), { force: true });
  NodeFS.mkdirSync(views, { recursive: true });
  NodeFS.mkdirSync(records, { recursive: true });
  // Leftovers of a run killed while writing a file.
  for (const dir of [out, views, records]) {
    for (const f of NodeFS.readdirSync(dir)) {
      if (TMP_RE.test(f)) NodeFS.rmSync(NodePath.join(dir, f), { force: true });
    }
  }
  const states = planStates(plan);
  const stats = { states: states.length, captured: 0, reused: 0, pageLoads: 0, removed: 0 };
  const browser = await inBrowser("the browser", () => openBrowser());
  const results = [];
  try {
    // One load tells whether the page changed (its markup and readable style rules, hashed) and whether the page's
    // browser can read every selector of the plan.
    const first = await inBrowser("the page", () =>
      browser.newPage(states[0].viewport, 100, plan.appearance),
    );
    let pageHash;
    try {
      const bad = await inBrowser("the page", async () => {
        await first.goto(plan.url, plan.settleMs);
        pageHash = sha256(await first.evaluate(pageText));
        return first.evaluate(badSelectors, [
          ...plan.targets.map((t) => t.selector),
          ...plan.focus.map((f) => f.selector),
          ...(["top", "end"].includes(plan.scroll) ? [] : [plan.scroll]),
        ]);
      });
      if (bad.length > 0) {
        throw new InputError(
          `plan: not a valid CSS selector: ${bad.map((b) => JSON.stringify(b)).join(", ")}`,
        );
      }
    } finally {
      await quietly(() => first.close());
    }
    stats.pageLoads++;
    const inputs = {
      tool: TOOL_VERSION,
      url: plan.url,
      // Only what changes a capture: minVisible and required change the report alone.
      targets: plan.targets.map(({ name, selector }) => ({ name, selector })),
      scroll: plan.scroll,
      settleMs: plan.settleMs,
      appearance: plan.appearance,
      pageHash,
    };
    for (const state of states) {
      const key = sha256(JSON.stringify({ ...inputs, state }));
      const recordFile = NodePath.join(records, `${state.name}.json`);
      const pngFile = NodePath.join(views, `${state.name}.png`);
      const sidecar = NodePath.join(views, `${state.name}.json`);
      if (!fresh && NodeFS.existsSync(recordFile) && NodeFS.existsSync(pngFile)) {
        let old = null;
        try {
          old = JSON.parse(NodeFS.readFileSync(recordFile, "utf8"));
        } catch {}
        if (old?.key === key && old.png?.sha256 === sha256(NodeFS.readFileSync(pngFile))) {
          const expected = metadata(old);
          if (!NodeFS.existsSync(sidecar) || NodeFS.readFileSync(sidecar, "utf8") !== expected) {
            writeAtomic(sidecar, expected);
          }
          results.push(old);
          stats.reused++;
          continue;
        }
      }
      const { prepared, measured, png } = await inBrowser(`state ${state.name}`, () =>
        capture(browser, plan, state),
      );
      stats.pageLoads++;
      stats.captured++;
      const { viewport, zoom, focus, keyboard } = state;
      const record = {
        key,
        state: state.name,
        conditions: {
          viewport,
          zoom,
          focus: focus?.name ?? null,
          keyboard,
          scroll: plan.scroll,
          appearance: plan.appearance,
          url: plan.url,
        },
        prepared,
        png: { sha256: sha256(png), bytes: png.length },
        targets: measured.targets,
      };
      writeAtomic(pngFile, png);
      writeAtomic(sidecar, metadata(record));
      writeAtomic(recordFile, `${JSON.stringify(record, null, 2)}\n`);
      results.push(record);
      log(`captured ${state.name}`);
    }
  } finally {
    await quietly(() => browser.close());
  }
  // States the plan no longer has leave the folder (also a capture whose run stopped before its record), so a
  // comparison never shows a stale view. Only files named as states are touched.
  const keep = new Set(states.map((s) => s.name));
  const removed = new Set();
  for (const dir of [records, views]) {
    for (const f of NodeFS.readdirSync(dir)) {
      const m = STATE_FILE_RE.exec(f);
      if (!m || keep.has(m[1])) continue;
      NodeFS.rmSync(NodePath.join(dir, f), { force: true });
      removed.add(m[1]);
    }
  }
  stats.removed = removed.size;
  const report = buildReport(plan, results);
  stats.ms = Date.now() - started;
  report.stats = stats;
  const viewList = {
    views: states.map((s) => ({
      name: s.name,
      note: `${s.viewport.width}x${s.viewport.height}, text ${s.zoom}%${s.focus ? `, ${s.focus.name} focused${s.keyboard ? `, keyboard ${s.keyboard}px` : ""}` : ""}`,
    })),
  };
  writeAtomic(NodePath.join(out, "views.json"), `${JSON.stringify(viewList, null, 2)}\n`);
  const publishReport = stage(
    NodePath.join(out, "report.json"),
    `${JSON.stringify(report, null, 2)}\n`,
  );
  const publishPage = stage(NodePath.join(out, "coverage.html"), renderPage(report, views));
  publishPage();
  publishReport();
  return report;
}

// Per target: its share seen in every state, the worst state (the lowest share among states where it exists) and
// whether it is flagged: under its minimum somewhere, or missing where it is required.
export function buildReport(plan, results) {
  const targets = plan.targets.map((t) => {
    const states = results.map((r) => ({
      state: r.state,
      ...r.targets.find((m) => m.name === t.name),
    }));
    const present = states.filter((s) => s.status !== "missing");
    const missingIn = states.filter((s) => s.status === "missing").map((s) => s.state);
    const worst = present.reduce((w, s) => (w === null || s.visible < w.visible ? s : w), null);
    const why = [];
    if (worst && worst.visible < t.minVisible) {
      // A named element covers it; anything else (off-screen, the keyboard, a clipping box) is said as it is.
      const c = worst.covers[0];
      const by = c ? `: ${c.rect ? "covered by " : ""}${c.by} (${pct(c.share)})` : "";
      why.push(`${pct(worst.visible)} visible at ${worst.state}${by}`);
    }
    if (t.required && missingIn.length > 0)
      why.push(`missing in ${missingIn.length} of ${states.length} states`);
    return {
      name: t.name,
      selector: t.selector,
      minVisible: t.minVisible,
      required: t.required,
      status: worst ? worst.status : "missing",
      worst: worst && {
        state: worst.state,
        visible: worst.visible,
        status: worst.status,
        covers: worst.covers,
      },
      missingIn,
      flagged: why.length > 0,
      why,
      states: Object.fromEntries(
        states.map((s) => [s.state, { status: s.status, visible: s.visible, covers: s.covers }]),
      ),
    };
  });
  return {
    url: plan.url,
    states: results.map((r) => r.state),
    targets,
    flagged: targets.filter((t) => t.flagged).length,
  };
}

export function summaryLines(report) {
  const lines = report.targets.map((t) => {
    if (t.flagged) return `FLAG ${t.name}: ${t.why.join("; ")}`;
    if (!t.worst) return `ok   ${t.name}: not on the page (not required)`;
    return `ok   ${t.name}: ${t.worst.visible === 1 ? "fully visible in every state" : `at least ${pct(t.worst.visible)} visible`}`;
  });
  const s = report.stats;
  lines.push(
    `states ${s.states}: ${s.captured} captured, ${s.reused} reused; page loads ${s.pageLoads}; ${(s.ms / 1000).toFixed(1)} s`,
  );
  return lines;
}

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// One self-contained page (T3's HTML preview or any browser): each target's verdict and worst state with its
// capture (opens at full size), then every state's share; a tap on or focus of a cell shows that state's details.
// Captures of fine states stay in views/ (matched-views' sheet shows them all).
function renderPage(report, views) {
  const shareText = (t, s) =>
    s.status === "missing" ? (t.required ? "missing" : "absent") : pct(s.visible);
  const cellClass = (t, s) =>
    s.status === "missing"
      ? t.required
        ? "bad"
        : "miss"
      : s.visible === 1
        ? "ok"
        : s.visible < t.minVisible
          ? "bad"
          : "part";
  const need = (t) =>
    `Needs at least ${pct(t.minVisible)} visible${t.required ? "" : " when present (optional)"}`;
  const card = (t) => {
    const img = t.flagged && t.worst ? NodePath.join(views, `${t.worst.state}.png`) : null;
    const src =
      img && NodeFS.existsSync(img)
        ? `data:image/png;base64,${NodeFS.readFileSync(img).toString("base64")}`
        : null;
    const covers = (t.worst?.covers ?? [])
      .map((c) => `<li><code>${esc(c.by)}</code> <span>${pct(c.share)}</span></li>`)
      .join("");
    const kind = t.flagged ? "flag" : t.worst ? "fine" : "absent";
    const verdict = t.flagged ? "Needs a look" : t.worst ? "Fine" : "Optional · absent";
    return `<section class="card ${kind}">
<header><h2>${esc(t.name)}</h2><span class="badge">${verdict}</span></header>
<p class="sel"><code>${esc(t.selector)}</code></p>
<p class="min">${need(t)}</p>
${t.why.map((w) => `<p class="why">${esc(w)}</p>`).join("")}
${t.worst ? `<div class="meter"><div style="width:${Math.round(t.worst.visible * 100)}%"></div></div><p class="worst">Worst: <b>${esc(t.worst.state)}</b>, ${pct(t.worst.visible)} visible</p>` : ""}
${covers ? `<ul class="covers">${covers}</ul>` : ""}
${src ? `<button type="button" class="shot" aria-label="Open the capture of ${esc(t.worst.state)} at full size"><img alt="capture of ${esc(t.worst.state)}" src="${src}"></button>` : ""}
</section>`;
  };
  const head = report.states.map((s) => `<th scope="col">${esc(s)}</th>`).join("");
  const rows = report.targets
    .map(
      (t, ti) =>
        `<tr><th scope="row">${esc(t.name)}</th>${report.states
          .map((s, si) => {
            const st = t.states[s];
            const text = shareText(t, st);
            const covers = (st.covers ?? []).map((c) => `${c.by} ${pct(c.share)}`).join(", ");
            return `<td class="${cellClass(t, st)}"><button type="button" class="cell" data-t="${ti}" data-s="${si}" aria-pressed="false" aria-label="${esc(`${t.name} at ${s}: ${text}`)}" title="${esc(covers)}"><span>${text}</span></button></td>`;
          })
          .join("")}</tr>`,
    )
    .join("");
  // The details a cell shows, read by the page's script; "<" escaped so no text closes the script element.
  const data = JSON.stringify({
    states: report.states,
    targets: report.targets.map((t) => ({
      name: t.name,
      selector: t.selector,
      need: need(t),
      states: report.states.map((s) => ({
        text: shareText(t, t.states[s]),
        status: t.states[s].status,
        covers: (t.states[s].covers ?? []).map((c) => [c.by, pct(c.share)]),
      })),
    })),
  }).replace(/</g, "\\u003c");
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="generator" content="view-coverage">
<title>View coverage</title>
<style>
:root{--bg:#f6f7f9;--fg:#1c2128;--muted:#59636e;--card:#fff;--line:#d8dee4;--ok:#1a7f37;--okbg:#dafbe1;--part:#8a5c00;--partbg:#fff4d4;--bad:#c62828;--badbg:#ffe4e2;--missbg:#eaeef2}
@media (prefers-color-scheme:dark){:root{--bg:#0f1216;--fg:#e6e8eb;--muted:#9aa4af;--card:#181c21;--line:#2d333b;--ok:#4ac26b;--okbg:#12301c;--part:#d4a72c;--partbg:#3a2e0a;--bad:#ff7b72;--badbg:#3d1414;--missbg:#22272e}}
body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto}h1{font-size:20px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 20px;overflow-wrap:anywhere}
.cards{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(min(320px,100%),1fr));margin-bottom:28px}
.card{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--ok);border-radius:8px;padding:14px 16px;min-width:0}
.card.flag{border-left-color:var(--bad)}.card.absent{border-left-color:var(--line)}.card header{display:flex;justify-content:space-between;align-items:center;gap:8px}
h2{font-size:16px;margin:0;overflow-wrap:anywhere}.badge{flex:none;font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;background:var(--okbg);color:var(--ok)}
.flag .badge{background:var(--badbg);color:var(--bad)}.absent .badge{background:var(--missbg);color:var(--muted)}
.sel{margin:4px 0;color:var(--muted);overflow-wrap:anywhere}.min{margin:2px 0;color:var(--muted);font-size:13px}.why{margin:6px 0;font-weight:600;overflow-wrap:anywhere}
.meter{height:6px;background:var(--missbg);border-radius:3px;overflow:hidden;margin:8px 0 4px}.meter div{height:100%;background:var(--ok)}.flag .meter div{background:var(--bad)}
.worst{margin:0;color:var(--muted)}.covers{margin:6px 0;padding-left:18px;overflow-wrap:anywhere}.covers span{color:var(--muted)}
.shot{all:unset;display:block;cursor:zoom-in;margin-top:10px;border-radius:4px}.shot:focus-visible{outline:2px solid var(--fg);outline-offset:2px}
.shot img{display:block;max-width:100%;border:1px solid var(--line);border-radius:4px}
.hint{color:var(--muted);margin:0 0 8px}.tablewrap{position:relative}
.tablewrap.more::after{content:"";position:absolute;top:1px;right:1px;bottom:1px;width:32px;pointer-events:none;border-radius:0 8px 8px 0;background:linear-gradient(to right,transparent,var(--card))}
.table{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}
table{border-collapse:separate;border-spacing:0;font-variant-numeric:tabular-nums;width:100%}th,td{border-bottom:1px solid var(--line);text-align:center;white-space:nowrap}
th{padding:6px 10px}td{padding:0}thead th{font-weight:600;color:var(--muted);font-size:12px}
thead th:first-child,tbody th{position:sticky;left:0;z-index:1;background:var(--card);text-align:left;white-space:normal;overflow-wrap:anywhere;min-width:6em;max-width:11em;box-shadow:1px 0 0 var(--line)}
.cell{all:unset;box-sizing:border-box;display:block;width:100%;padding:6px 10px;cursor:pointer}
.cell:focus-visible{outline:2px solid var(--fg);outline-offset:-3px}.cell[aria-pressed=true]{box-shadow:inset 0 0 0 2px var(--fg)}
td.ok{color:var(--ok)}td.part{background:var(--partbg);color:var(--part);font-weight:600}td.bad{background:var(--badbg);color:var(--bad);font-weight:600}td.miss{background:var(--missbg);color:var(--muted)}
.detail{margin-top:12px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 16px;overflow-wrap:anywhere}
.detail h3{font-size:15px;margin:0 0 4px}.detail p{margin:2px 0}.detail ul{margin:6px 0;padding-left:18px}.detail .muted{color:var(--muted)}
dialog{padding:0;max-width:96vw;max-height:92vh;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
dialog::backdrop{background:rgba(0,0,0,.6)}dialog form{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--line)}
dialog button{font:inherit;padding:4px 12px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);cursor:pointer}
.full{overflow:auto;max-height:calc(92vh - 52px)}.full img{display:block;max-width:none}
</style></head><body><main>
<h1>View coverage</h1>
<p class="sub">${esc(report.url)} · ${report.states.length} states · ${report.flagged} of ${report.targets.length} targets need a look</p>
<div class="cards">${report.targets.map(card).join("\n")}</div>
<p class="hint"><span id="scrollcue" hidden>${report.states.length} states: scroll sideways for the rest. </span>Tap or focus a cell to see what covers the target there.</p>
<div class="tablewrap"><div class="table"><table><thead><tr><th scope="col">target</th>${head}</tr></thead><tbody>${rows}</tbody></table></div></div>
<div class="detail" id="detail" aria-live="polite"><p class="muted">No cell chosen.</p></div>
</main>
<dialog id="full"><form method="dialog"><span id="fullname"></span><button>Close</button></form><div class="full"><img id="fullimg" alt=""></div></dialog>
<script type="application/json" id="vc-data">${data}</script>
<script>
(() => {
  const D = JSON.parse(document.getElementById("vc-data").textContent);
  const box = document.getElementById("detail");
  const el = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  };
  const wrap = document.querySelector(".tablewrap");
  const table = wrap.querySelector(".table");
  const pinned = table.querySelector("thead th");
  const show = (b) => {
    const rect = b.getBoundingClientRect();
    const left = pinned.getBoundingClientRect().right;
    const right = table.getBoundingClientRect().right - table.clientLeft;
    if (rect.left < left || rect.right > right) {
      table.scrollLeft += (rect.left + rect.right - left - right) / 2;
    }
    const t = D.targets[b.dataset.t];
    const s = t.states[b.dataset.s];
    for (const o of document.querySelectorAll(".cell[aria-pressed=true]")) o.setAttribute("aria-pressed", "false");
    b.setAttribute("aria-pressed", "true");
    const code = el("code", t.selector);
    const parts = [
      el("h3", t.name),
      el("p", D.states[b.dataset.s] + ": " + (s.status === "missing" ? s.text + " (no element matches)" : s.text + " visible, " + s.status)),
      el("p", t.need, "muted"),
      el("p", undefined, "muted"),
    ];
    parts[3].append(code);
    if (s.covers.length) {
      const ul = el("ul");
      for (const [by, share] of s.covers) {
        const li = el("li");
        li.append(el("code", by), " " + share);
        ul.append(li);
      }
      parts.push(el("p", "What hides the rest:"), ul);
    }
    box.replaceChildren(...parts);
  };
  for (const b of document.querySelectorAll(".cell")) {
    b.addEventListener("click", () => show(b));
    b.addEventListener("focus", () => show(b));
  }
  const cue = document.getElementById("scrollcue");
  const values = Array.from(table.querySelectorAll(".cell span"));
  const update = () => {
    const left = pinned.getBoundingClientRect().right + 1;
    const right = table.getBoundingClientRect().right - table.clientLeft;
    const clipped = values.map(value => {
      const rect = value.getBoundingClientRect();
      return rect.left < left || rect.right > right;
    });
    const limit = table.scrollWidth - table.clientWidth;
    const over = limit > 2;
    const more = limit - table.scrollLeft > 2;
    values.forEach((value, i) => {
      value.style.visibility = clipped[i] ? "hidden" : "";
    });
    cue.hidden = !over;
    wrap.classList.toggle("more", more);
  };
  table.addEventListener("scroll", update, { passive: true });
  addEventListener("resize", update);
  update();
  const dlg = document.getElementById("full");
  const big = document.getElementById("fullimg");
  for (const b of document.querySelectorAll(".shot")) {
    b.addEventListener("click", () => {
      const img = b.querySelector("img");
      big.src = img.src;
      big.alt = img.alt;
      document.getElementById("fullname").textContent = img.alt;
      if (dlg.showModal) dlg.showModal();
    });
  }
})();
</script>
</body></html>
`;
}

const USAGE = `usage: view-coverage.mjs run --plan FILE --out DIR [--url URL] [--fresh]`;

// Exit codes: 0 no target flagged, 1 a target flagged, 2 bad arguments, plan or --out, 3 the browser or the page
// failed, 4 anything else (a bug, the disk). A run that does not finish leaves no report, so 1 always has one.
export async function main(
  argv,
  { openBrowser = openRealBrowser, console = globalThis.console } = {},
) {
  const [command, ...rest] = argv;
  const opts = {};
  for (let i = 0; i < rest.length; i++) {
    const a = rest[i];
    if (a === "--fresh") opts.fresh = true;
    else if (["--plan", "--out", "--url"].includes(a) && rest[i + 1] !== undefined)
      opts[a.slice(2)] = rest[++i];
    else opts.bad = a;
  }
  if (command !== "run" || opts.bad || !opts.plan || !opts.out) {
    console.error(USAGE);
    return 2;
  }
  try {
    const plan = loadPlan(readJson(opts.plan, "plan"), { url: opts.url });
    const report = await run({
      plan,
      out: opts.out,
      fresh: opts.fresh,
      openBrowser,
      log: (l) => console.error(l),
    });
    for (const line of summaryLines(report)) console.log(line);
    console.log(`report: ${NodePath.join(opts.out, "coverage.html")}`);
    return report.flagged > 0 ? 1 : 0;
  } catch (e) {
    if (e instanceof InputError) {
      console.error(e.message);
      return 2;
    }
    if (e instanceof BrowserError) {
      console.error(e.message);
      return 3;
    }
    console.error(`view-coverage failed: ${e?.stack ?? e}`);
    return 4;
  }
}

if (process.argv[1] && NodeURL.pathToFileURL(process.argv[1]).href === import.meta.url) {
  process.exitCode = await main(process.argv.slice(2));
}
