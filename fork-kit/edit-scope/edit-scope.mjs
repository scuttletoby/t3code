#!/usr/bin/env node
// edit-scope: check that an edit changed only what it was allowed to. Compares a neutral part list exported before
// and after an edit against the edit's constraints (protected parts, regions that must stay empty, locked values, the
// allowed change set) and writes a reversible preview: a diff list with what to restore, a top-down plan and, when
// captures are given, the matched-views before/after sheet. Node's standard library only, CPU only (README.md).
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import {
  InputError,
  compare as compareViews,
  esc,
  loadViews,
  readJson,
  sha256,
  writeAtomic,
} from "../matched-views/matched-views.mjs";

export { InputError };
export const PARTS_FORMAT = "edit-scope/parts@1";
export const CONSTRAINTS_FORMAT = "edit-scope/constraints@1";
// Bumped when the same inputs would give a different report: an older report.json is then not reused.
const REPORT_VERSION = 1;
export const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._@+/:-]{0,199}$/;
const SHAPE_FIELDS = ["bounds", "transform"];

// Key order never counts as a change: objects are compared and hashed with their keys sorted.
export function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    const keys = Object.keys(value).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonical(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}
const same = (a, b) => canonical(a) === canonical(b);
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

function checkBox(box, what, dims) {
  const ok = (p) => Array.isArray(p) && p.length >= 2 && p.length <= 3 && p.every(Number.isFinite);
  if (!isObject(box) || !ok(box.min) || !ok(box.max) || box.min.length !== box.max.length) {
    throw new InputError(
      `${what}: needs "min" and "max", each a list of 2 or 3 numbers of the same length`,
    );
  }
  if (box.min.some((v, i) => v > box.max[i])) throw new InputError(`${what}: "min" is above "max"`);
  if (dims.n === undefined) dims.n = box.min.length;
  if (box.min.length !== dims.n) {
    throw new InputError(`${what}: has ${box.min.length} axes, the others have ${dims.n}`);
  }
}

// A part list a project adapter exported: {"format": PARTS_FORMAT, "params": {...}, "parts": [{id, kind, bounds,
// hash, transform?, seed?, params?}]}. Anything unclear is refused, never guessed: a part without an ID, a repeated
// ID, a part without bounds or content hash.
export function loadParts(file, side, dims = {}) {
  const doc = readJson(file, `${side} part list`);
  const where = `${side} part list ${file}`;
  if (!isObject(doc) || doc.format !== PARTS_FORMAT) {
    throw new InputError(`${where}: "format" must be "${PARTS_FORMAT}"`);
  }
  if (!Array.isArray(doc.parts))
    throw new InputError(`${where}: needs a "parts" list (it may be empty)`);
  if (doc.params !== undefined && !isObject(doc.params)) {
    throw new InputError(`${where}: "params" must be an object`);
  }
  const byId = new Map();
  doc.parts.forEach((part, i) => {
    const at = `${where}: part ${i + 1}`;
    if (!isObject(part) || part.id === undefined || part.id === null || part.id === "") {
      throw new InputError(`${at} has no "id": every part needs a stable ID (it is never guessed)`);
    }
    if (typeof part.id !== "string" || !ID_RE.test(part.id)) {
      throw new InputError(
        `${at}: ID ${JSON.stringify(part.id)} is not valid (letters, digits and ._@+/:-)`,
      );
    }
    if (byId.has(part.id)) throw new InputError(`${at}: ID "${part.id}" is used twice`);
    if (typeof part.kind !== "string" || !part.kind)
      throw new InputError(`${at} ("${part.id}"): needs a "kind"`);
    if (typeof part.hash !== "string" || !part.hash) {
      throw new InputError(`${at} ("${part.id}"): needs a content "hash"`);
    }
    checkBox(part.bounds, `${at} ("${part.id}") bounds`, dims);
    if (part.params !== undefined && !isObject(part.params)) {
      throw new InputError(`${at} ("${part.id}"): "params" must be an object`);
    }
    byId.set(part.id, part);
  });
  return { params: doc.params ?? {}, parts: doc.parts, byId };
}

const idList = (v, what) => {
  if (v === undefined) return [];
  if (!Array.isArray(v) || v.some((x) => typeof x !== "string" || !x)) {
    throw new InputError(`constraints: "${what}" must be a list of names`);
  }
  return v;
};

// {"format": CONSTRAINTS_FORMAT, "protected": [ids], "emptyRegions": [{name, min, max}], "lockedParams":
// [{param, part?}], "allowed": {"change": [patterns], "add": [patterns]}, "protectedViews": [names],
// "protectedTargets": [names]}. A pattern is an ID or a prefix ending in "*". Nothing may change unless allowed.
export function loadConstraints(file, dims = {}) {
  const doc = readJson(file, "constraints");
  if (!isObject(doc) || doc.format !== CONSTRAINTS_FORMAT) {
    throw new InputError(`constraints ${file}: "format" must be "${CONSTRAINTS_FORMAT}"`);
  }
  const allowed = doc.allowed ?? {};
  if (!isObject(allowed)) throw new InputError(`constraints: "allowed" must be an object`);
  const c = {
    protected: idList(doc.protected, "protected"),
    change: idList(allowed.change, "allowed.change"),
    add: idList(allowed.add, "allowed.add"),
    protectedViews: idList(doc.protectedViews, "protectedViews"),
    protectedTargets: idList(doc.protectedTargets, "protectedTargets"),
    emptyRegions: doc.emptyRegions ?? [],
    lockedParams: doc.lockedParams ?? [],
  };
  if (!Array.isArray(c.emptyRegions))
    throw new InputError(`constraints: "emptyRegions" must be a list`);
  c.emptyRegions.forEach((r, i) => {
    if (!isObject(r) || typeof r.name !== "string" || !r.name) {
      throw new InputError(`constraints: empty region ${i + 1} needs a "name"`);
    }
    checkBox(r, `constraints: empty region "${r.name}"`, dims);
  });
  if (
    !Array.isArray(c.lockedParams) ||
    c.lockedParams.some((l) => !isObject(l) || typeof l.param !== "string")
  ) {
    throw new InputError(`constraints: "lockedParams" must be a list of {"param", "part"?}`);
  }
  for (const id of c.protected) {
    if (matches(c.change, id) || matches(c.add, id)) {
      throw new InputError(`constraints: "${id}" is both protected and in the allowed change set`);
    }
  }
  return c;
}

const matches = (patterns, id) =>
  patterns.some((p) => (p.endsWith("*") ? id.startsWith(p.slice(0, -1)) : p === id));

// Overlap with a positive size on every axis: a part that only touches a region's face does not fill it.
const overlaps = (a, r) => a.min.every((v, i) => v < r.max[i] && a.max[i] > r.min[i]);

function diffParts(before, after) {
  const ids = [
    ...before.byId.keys(),
    ...[...after.byId.keys()].filter((id) => !before.byId.has(id)),
  ];
  return ids.map((id) => {
    const a = before.byId.get(id);
    const b = after.byId.get(id);
    if (!a) return { id, kind: b.kind, status: "added", after: b };
    if (!b) return { id, kind: a.kind, status: "removed", before: a };
    const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
    const fields = keys.filter((k) => !same(a[k], b[k]));
    if (!fields.length) return { id, kind: a.kind, status: "unchanged", before: a };
    return { id, kind: b.kind, status: "changed", fields, before: a, after: b };
  });
}

function lockedValue(doc, lock) {
  if (lock.part === undefined)
    return { has: Object.hasOwn(doc.params, lock.param), value: doc.params[lock.param] };
  const part = doc.byId.get(lock.part);
  const params = part?.params ?? {};
  return { has: Boolean(part) && Object.hasOwn(params, lock.param), value: params[lock.param] };
}
const lockName = (l) => (l.part === undefined ? l.param : `${l.part}: ${l.param}`);
const show = (v) => (v === undefined ? "(absent)" : canonical(v));

// Names in the constraints that the inputs do not have are refused before any output is touched.
function validate({ before, constraints: c, coverage }) {
  for (const id of c.protected) {
    if (!before.byId.has(id))
      throw new InputError(`constraints: protected part "${id}" is not in the before list`);
  }
  for (const l of c.lockedParams) {
    if (!lockedValue(before, l).has) {
      throw new InputError(`constraints: locked value "${lockName(l)}" is not in the before list`);
    }
  }
  for (const name of coverage ? c.protectedTargets : []) {
    if (!coverage.targets.some((t) => t.name === name)) {
      throw new InputError(`view-coverage report: protected target "${name}" is not in it`);
    }
  }
}

function evaluate({ before, after, constraints: c, views, coverage }) {
  const violations = [];
  const unchecked = [];
  const diff = diffParts(before, after);
  const protectedIds = new Set(c.protected);
  for (const d of diff) {
    if (d.status === "unchanged") continue;
    if (protectedIds.has(d.id)) {
      const moved = d.status === "changed" && d.fields.some((f) => SHAPE_FIELDS.includes(f));
      const what =
        d.status === "removed"
          ? "was removed"
          : `${moved ? "moved" : "changed"} (${d.fields.join(", ")})`;
      violations.push({ rule: "protected", part: d.id, message: `protected part ${d.id} ${what}` });
      continue;
    }
    const ok = d.status === "added" ? matches(c.add, d.id) : matches(c.change, d.id);
    if (!ok) {
      violations.push({
        rule: "outside-allowed",
        part: d.id,
        message: `${d.id} was ${d.status} but is not in the allowed ${d.status === "added" ? "add" : "change"} set`,
      });
    }
  }
  for (const r of c.emptyRegions) {
    for (const p of after.parts) {
      if (!overlaps(p.bounds, r)) continue;
      const was = before.byId.get(p.id);
      const already = Boolean(was && overlaps(was.bounds, r));
      violations.push({
        rule: "empty-region",
        part: p.id,
        region: r.name,
        message: `${p.id} is inside the region "${r.name}" that must stay empty${already ? " (already before the edit)" : ""}`,
      });
    }
  }
  for (const l of c.lockedParams) {
    const [a, b] = [lockedValue(before, l), lockedValue(after, l)];
    if (b.has && same(a.value, b.value)) continue;
    violations.push({
      rule: "locked-param",
      param: lockName(l),
      message: `locked value ${lockName(l)} changed: ${show(a.value)} → ${show(b.has ? b.value : undefined)}`,
    });
  }
  if (c.protectedViews.length && !views) unchecked.push("protected views (no captures given)");
  for (const name of views ? c.protectedViews : []) {
    const row = views.views.find((v) => v.name === name);
    const fine =
      row && (row.status === "identical" || (row.status === "compared" && row.changedPixels === 0));
    if (fine) continue;
    const how = !row
      ? "has no capture"
      : `is ${row.status}${row.messages?.length ? `: ${row.messages.join("; ")}` : ""}`;
    violations.push({
      rule: "protected-view",
      view: name,
      message: `protected view ${name} ${how}`,
    });
  }
  if (c.protectedTargets.length && !coverage)
    unchecked.push("protected targets (no view-coverage report given)");
  for (const name of coverage ? c.protectedTargets : []) {
    const t = coverage.targets.find((x) => x.name === name);
    if (t.flagged) {
      violations.push({
        rule: "protected-target",
        target: name,
        message: `protected target ${name}: ${t.why.join("; ")}`,
      });
    }
  }
  // What restores the before state, part by part: an adapter can apply it, and nothing here changes the work.
  const revert = [];
  for (const d of diff) {
    if (d.status === "added") revert.push({ id: d.id, action: "remove" });
    else if (d.status !== "unchanged") revert.push({ id: d.id, action: "restore", part: d.before });
  }
  for (const l of c.lockedParams) {
    const a = lockedValue(before, l);
    if (!same(a.value, lockedValue(after, l).value))
      revert.push({ param: lockName(l), action: "set", value: a.value });
  }
  return { diff, violations, unchecked, revert };
}

function hashFolder(dir) {
  let names;
  try {
    names = NodeFS.readdirSync(dir).sort();
  } catch (e) {
    throw new InputError(`captures folder ${dir}: cannot be read (${e.code ?? e.message})`);
  }
  return names
    .filter((n) => NodeFS.statSync(NodePath.join(dir, n)).isFile())
    .map((n) => `${n}:${sha256(NodeFS.readFileSync(NodePath.join(dir, n)))}`)
    .join("\n");
}

const readBytes = (file, what) => {
  try {
    return NodeFS.readFileSync(file);
  } catch (e) {
    throw new InputError(`${what} ${file}: cannot be read (${e.code ?? e.message})`);
  }
};

// Runs the guard. Exit status of the command: 0 pass, 1 violations, 2 bad input. The previous report.json is
// removed before anything is written and the new one is written last, so a run stopped half-way never leaves a
// report that a later reader would trust; an unchanged rerun reuses the report and writes nothing.
export function check(opts) {
  const { out, tolerance = 8 } = opts;
  const started = performance.now();
  if ((opts.viewsBefore === undefined) !== (opts.viewsAfter === undefined)) {
    throw new InputError("--views-before and --views-after go together");
  }
  const keyParts = [
    `v${REPORT_VERSION}`,
    sha256(readBytes(opts.before, "before part list")),
    sha256(readBytes(opts.after, "after part list")),
    sha256(readBytes(opts.constraints, "constraints")),
    opts.coverage ? sha256(readBytes(opts.coverage, "view-coverage report")) : "-",
    opts.views ? sha256(readBytes(opts.views, "views file")) : "-",
    opts.viewsBefore ? sha256(hashFolder(opts.viewsBefore)) : "-",
    opts.viewsAfter ? sha256(hashFolder(opts.viewsAfter)) : "-",
    `tolerance ${tolerance}`,
    `plan ${opts.planAxes ?? "-"}`,
  ];
  const key = sha256(keyParts.join("\n"));
  const reportFile = NodePath.join(out, "report.json");
  if (NodeFS.existsSync(reportFile) && NodeFS.existsSync(NodePath.join(out, "preview.html"))) {
    try {
      const old = JSON.parse(NodeFS.readFileSync(reportFile, "utf8"));
      if (old.key === key) return { ...old, reused: true };
    } catch {
      // An unreadable report is redone.
    }
  }

  const dims = {};
  const before = loadParts(opts.before, "before", dims);
  const after = loadParts(opts.after, "after", dims);
  const constraints = loadConstraints(opts.constraints, dims);
  let coverage;
  if (opts.coverage) {
    coverage = readJson(opts.coverage, "view-coverage report");
    if (!isObject(coverage) || !Array.isArray(coverage.targets)) {
      throw new InputError(`view-coverage report ${opts.coverage}: needs a "targets" list`);
    }
  }
  const viewList = opts.views ? loadViews(opts.views) : undefined;
  validate({ before, constraints, coverage });
  if (opts.planAxes?.some((x) => dims.n !== undefined && x >= dims.n)) {
    throw new InputError(`--plan-axes ${opts.planAxes}: the bounds have ${dims.n} axes`);
  }

  NodeFS.mkdirSync(out, { recursive: true });
  NodeFS.rmSync(reportFile, { force: true });
  let views;
  if (opts.viewsBefore) {
    views = compareViews({
      before: opts.viewsBefore,
      after: opts.viewsAfter,
      out: NodePath.join(out, "views"),
      views: viewList,
      tolerance,
    });
  }
  const result = evaluate({ before, after, constraints, views, coverage });
  const count = (s) => result.diff.filter((d) => d.status === s).length;
  const report = {
    version: REPORT_VERSION,
    key,
    pass: result.violations.length === 0,
    counts: {
      parts: result.diff.length,
      unchanged: count("unchanged"),
      changed: count("changed"),
      added: count("added"),
      removed: count("removed"),
    },
    violations: result.violations,
    unchecked: result.unchecked,
    diff: result.diff.map(({ before: _b, after: _a, ...d }) => d),
    revert: result.revert,
    views: views
      ? {
          sheet: "views/sheet.html",
          views: views.views.map((v) => ({ name: v.name, status: v.status })),
        }
      : null,
  };
  writeAtomic(
    NodePath.join(out, "preview.html"),
    renderPreview(report, result.diff, constraints, opts.planAxes),
  );
  report.ms = Math.round(performance.now() - started);
  writeAtomic(reportFile, `${JSON.stringify(report, null, 2)}\n`);
  return report;
}

export function summaryLines(report, out) {
  const c = report.counts;
  const lines = report.violations.map((v) => `FAIL ${v.message}`);
  for (const u of report.unchecked) lines.push(`not checked: ${u}`);
  lines.push(
    `edit-scope: ${report.pass ? "pass" : `${report.violations.length} violation(s)`}; ` +
      `${c.parts} parts: ${c.unchanged} unchanged, ${c.changed} changed, ${c.added} added, ${c.removed} removed` +
      (report.reused ? "; reused (inputs unchanged)" : `; ${report.ms} ms`),
  );
  lines.push(`preview: ${NodePath.join(NodePath.resolve(out), "preview.html")}`);
  return lines;
}

// A top-down plan of every part's bounds on two axes (y grows downward): unchanged parts faint, before dashed, after
// solid, parts in a violation red, regions that must stay empty filled.
function planSvg(diff, regions, axes, violating) {
  const [ax, ay] = axes;
  const items = regions.map((g) => ({ b: g, cls: "region", title: `must stay empty: ${g.name}` }));
  for (const d of diff) {
    const bad = violating.has(d.id) ? " bad" : "";
    if (d.status === "unchanged")
      items.push({ b: d.before.bounds, cls: `still${bad}`, title: `${d.id}: unchanged` });
    for (const side of d.status === "unchanged" ? [] : ["before", "after"]) {
      if (d[side])
        items.push({
          b: d[side].bounds,
          cls: `${side}${bad}`,
          title: `${d.id}: ${d.status} (${side})`,
        });
    }
  }
  if (!items.length) return "";
  const rect = (b) => ({
    x: b.min[ax],
    y: b.min[ay],
    w: b.max[ax] - b.min[ax],
    h: b.max[ay] - b.min[ay],
  });
  const all = items.map((i) => rect(i.b));
  const minX = Math.min(...all.map((r) => r.x));
  const minY = Math.min(...all.map((r) => r.y));
  const w = Math.max(...all.map((r) => r.x + r.w)) - minX;
  const h = Math.max(...all.map((r) => r.y + r.h)) - minY;
  const pad = Math.max(w, h, 1e-6) * 0.04;
  const thin = Math.max(w, h, 1e-6) / 300;
  const body = items
    .map(({ b, cls, title }) => {
      const q = rect(b);
      return `<rect class="${cls}" x="${q.x}" y="${q.y}" width="${Math.max(q.w, thin)}" height="${Math.max(q.h, thin)}"><title>${esc(title)}</title></rect>`;
    })
    .join("");
  return `<svg class="plan" viewBox="${minX - pad} ${minY - pad} ${w + 2 * pad} ${h + 2 * pad}" role="img" aria-label="Top-down plan of part bounds">${body}</svg>`;
}

function renderPreview(report, diff, constraints, planAxes) {
  const first = diff.find((d) => d.before ?? d.after);
  const dimsN =
    (first?.before ?? first?.after)?.bounds.min.length ?? constraints.emptyRegions[0]?.min.length;
  const axes = planAxes ?? (dimsN === 3 ? [0, 2] : [0, 1]);
  const violating = new Set(report.violations.map((v) => v.part).filter(Boolean));
  const protectedIds = new Set(constraints.protected);
  const verdict = report.pass
    ? `<p class="verdict ok">Pass: the edit stayed inside its allowed set</p>`
    : `<p class="verdict bad">${report.violations.length} violation${report.violations.length === 1 ? "" : "s"}: the edit reached outside its allowed set</p>`;
  const c = report.counts;
  const sum = `${c.parts} parts · ${c.unchanged} unchanged · ${c.changed} changed · ${c.added} added · ${c.removed} removed`;
  const vlist = report.violations.length
    ? `<h2>Violations</h2><ul class="violations">${report.violations.map((v) => `<li><span class="rule">${esc(v.rule)}</span> ${esc(v.message)}</li>`).join("")}</ul>`
    : "";
  const unchecked = report.unchecked.length
    ? `<p class="unchecked">Not checked: ${report.unchecked.map(esc).join("; ")}</p>`
    : "";
  const box = (p) =>
    p ? `<code>${esc(canonical(p.bounds.min))}–${esc(canonical(p.bounds.max))}</code>` : "—";
  const changed = diff.filter((d) => d.status !== "unchanged");
  const rows = changed.map((d) => {
    const flags = [
      protectedIds.has(d.id) ? "protected" : "",
      violating.has(d.id) ? "bad" : "",
    ].join(" ");
    const undo = d.status === "added" ? "remove it" : "restore the before entry";
    return `<tr class="${flags}"><th scope="row"><code>${esc(d.id)}</code>${protectedIds.has(d.id) ? ' <span class="tag">protected</span>' : ""}</th><td>${esc(d.kind)}</td><td>${esc(d.status)}</td><td>${esc((d.fields ?? []).join(", "))}</td><td>${box(d.before)}</td><td>${box(d.after)}</td><td>${undo}</td></tr>`;
  });
  const table = changed.length
    ? `<h2>Changes and how to undo them</h2><div class="scroll"><table><thead><tr><th scope="col">Part</th><th scope="col">Kind</th><th scope="col">Change</th><th scope="col">Fields</th><th scope="col">Bounds before</th><th scope="col">Bounds after</th><th scope="col">Undo</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`
    : `<p class="none">No part changed.</p>`;
  const svg = planSvg(diff, constraints.emptyRegions, axes, violating);
  const legend = svg
    ? `<p class="legend"><span class="k still"></span>unchanged <span class="k before"></span>before <span class="k after"></span>after <span class="k bad"></span>in a violation <span class="k region"></span>must stay empty · axes ${axes.join(" and ")}, top-down</p>`
    : "";
  const sheet = report.views
    ? `<p><a href="views/sheet.html">Before and after captures (${report.views.views.length} views)</a></p>`
    : "";
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>edit-scope</title><style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--bad:#b91c1c;--ok:#15803d;--before:#6b7280;--after:#2563eb;--region:#f59e0b}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--bad:#f87171;--ok:#4ade80;--before:#9ca3af;--after:#60a5fa;--region:#fbbf24}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif;max-width:1100px}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:20px 0 6px}
.sum,.legend,.none,.unchecked{color:var(--muted);font-size:13px}.unchecked{color:var(--region)}
.verdict{font-weight:600;margin:8px 0}.verdict.ok{color:var(--ok)}.verdict.bad{color:var(--bad)}
.violations{padding-left:18px;margin:0}.violations li{margin:2px 0;overflow-wrap:anywhere}
.rule{font-size:12px;font-weight:600;padding:0 5px;border:1px solid var(--bad);color:var(--bad);border-radius:4px}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--line);padding:4px 8px;text-align:left;vertical-align:top}
tr.bad th{color:var(--bad)}.tag{font-size:11px;color:var(--muted)}code{font-size:12px}
.plan{width:100%;max-width:640px;max-height:480px;border:1px solid var(--line);background:var(--bg)}
.plan rect{fill:none;vector-effect:non-scaling-stroke;stroke-width:1.5}.plan .still{stroke:var(--line)}.plan .before{stroke:var(--before);stroke-dasharray:4 3;vector-effect:non-scaling-stroke}
.plan .after{stroke:var(--after);vector-effect:non-scaling-stroke}.plan .bad{stroke:var(--bad)}
.plan .region{fill:var(--region);fill-opacity:.18;stroke:var(--region);vector-effect:non-scaling-stroke}
.k{display:inline-block;width:18px;height:10px;border:2px solid;margin:0 4px 0 10px;vertical-align:-1px}.k.still{border-color:var(--line)}.k.before{border-color:var(--before);border-style:dashed}
.k.after{border-color:var(--after)}.k.bad{border-color:var(--bad)}.k.region{border-color:var(--region);background:color-mix(in srgb,var(--region) 25%,transparent)}
</style></head><body>
<h1>Edit scope</h1><p class="sum">${sum}</p>${verdict}${unchecked}${vlist}${table}
${svg ? `<h2>Plan</h2>${svg}${legend}` : ""}${sheet}
</body></html>
`;
}

const USAGE = `usage:
  edit-scope.mjs check BEFORE.json AFTER.json --constraints FILE --out DIR
      [--views-before DIR --views-after DIR [--views FILE] [--tolerance N]] [--coverage REPORT] [--plan-axes A,B]`;

export function main(argv) {
  const [command, ...rest] = argv;
  if (command !== "check") throw new InputError(USAGE);
  const { values, positionals } = NodeUtil.parseArgs({
    args: rest,
    allowPositionals: true,
    options: Object.fromEntries(
      [
        "constraints",
        "out",
        "views-before",
        "views-after",
        "views",
        "tolerance",
        "coverage",
        "plan-axes",
      ].map((k) => [k, { type: "string" }]),
    ),
  });
  if (positionals.length !== 2 || !values.out || !values.constraints) throw new InputError(USAGE);
  let planAxes;
  if (values["plan-axes"] !== undefined) {
    planAxes = values["plan-axes"].split(",").map(Number);
    if (
      planAxes.length !== 2 ||
      planAxes.some((a) => ![0, 1, 2].includes(a)) ||
      planAxes[0] === planAxes[1]
    ) {
      throw new InputError("--plan-axes takes two different axes from 0, 1 and 2, such as 0,2");
    }
  }
  const out = NodePath.resolve(values.out);
  const report = check({
    before: positionals[0],
    after: positionals[1],
    constraints: values.constraints,
    out,
    viewsBefore: values["views-before"],
    viewsAfter: values["views-after"],
    views: values.views,
    coverage: values.coverage,
    tolerance: values.tolerance === undefined ? 8 : Number(values.tolerance),
    planAxes,
  });
  return { lines: summaryLines(report, out), pass: report.pass };
}

if (
  process.argv[1] &&
  NodePath.resolve(process.argv[1]) === NodeURL.fileURLToPath(import.meta.url)
) {
  try {
    const { lines, pass } = main(process.argv.slice(2));
    for (const line of lines) console.log(line);
    process.exitCode = pass ? 0 : 1;
  } catch (e) {
    if (e instanceof InputError || e?.code?.startsWith?.("ERR_PARSE_ARGS")) {
      console.error(`edit-scope: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
