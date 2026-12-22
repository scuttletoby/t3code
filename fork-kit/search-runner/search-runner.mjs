#!/usr/bin/env node
// search-runner: a seeded search over a parameter space that keeps genuinely different finalists.
// The generator and the evaluators are project commands (adapters); the runner holds no project logic. Node's
// standard library only, reusing matched-views' PNG code, content hashes, atomic writes and view names. CPU only: the
// runner calls no model, GPU or paid provider.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng } from "../matched-views/lib/png.mjs";
import {
  InputError,
  NAME_RE,
  downscale,
  esc,
  fmt,
  readJson,
  sha256,
  thumbScale,
  writeAtomic,
} from "../matched-views/matched-views.mjs";

export { InputError };
export const SPEC_FORMAT = "t3-search/1";
export const REPORT_FORMAT = "t3-search-report/1";
// A record written by another layout of this runner is not trusted: it is made again.
const RECORD_VERSION = 1;
const ID_RE = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;
const KINDS = ["simulator", "product"];
const STAGES = ["all", "finalists"];
const OUTPUT_CAP = 4 * 1024 * 1024;
const TABLE_ROWS = 200;

const isText = (v) => typeof v === "string" && v.trim() !== "";
const isArgv = (v) => Array.isArray(v) && v.length > 0 && v.every((s) => isText(s));
const finite = (v) => typeof v === "number" && Number.isFinite(v);
const wholeIn = (v, lo, hi) => Number.isInteger(v) && v >= lo && v <= hi;
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const num = (v) => (Number.isInteger(v) ? String(v) : Number(v.toFixed(4)).toString());

function command(doc, where, bad) {
  if (!isObject(doc)) throw bad(`${where}: an object with "command" and "version"`);
  if (!isArgv(doc.command))
    throw bad(`${where}.command: a list of strings (the program and its arguments)`);
  if (!isText(doc.version)) {
    throw bad(
      `${where}.version: required text; change it whenever the command's results can change`,
    );
  }
  if (doc.timeoutSeconds !== undefined && !(finite(doc.timeoutSeconds) && doc.timeoutSeconds > 0)) {
    throw bad(`${where}.timeoutSeconds: a number above 0`);
  }
  return { command: doc.command, version: doc.version, timeoutSeconds: doc.timeoutSeconds ?? 0 };
}

export function validateSpec(doc, file) {
  const bad = (m) => new InputError(`spec ${file}: ${m}`);
  if (!isObject(doc)) throw bad("not a JSON object");
  if (doc.format !== SPEC_FORMAT) throw bad(`format must be "${SPEC_FORMAT}"`);
  if (!wholeIn(doc.seed, 0, 2 ** 32 - 1)) throw bad("seed: a whole number from 0 to 4294967295");
  if (!wholeIn(doc.count, 0, 100_000)) throw bad("count: a whole number from 0 to 100000");
  const params = doc.params ?? {};
  if (!isObject(params)) throw bad("params: an object of name -> range or values");
  const space = [];
  // Sorted by name, so reordering the spec's keys keeps every variant.
  for (const name of Object.keys(params).sort()) {
    const p = params[name];
    if (!ID_RE.test(name)) throw bad(`params: "${name}" is not a valid name`);
    if (isObject(p) && Array.isArray(p.values)) {
      if (!p.values.every((v) => isText(v) || typeof v === "boolean" || finite(v))) {
        throw bad(`params.${name}.values: text, numbers or true/false`);
      }
      space.push({ name, values: p.values });
    } else if (isObject(p) && finite(p.min) && finite(p.max)) {
      if (p.min > p.max) throw bad(`params.${name}: min is above max`);
      if (p.step !== undefined && !(finite(p.step) && p.step > 0))
        throw bad(`params.${name}.step: a number above 0`);
      space.push({ name, min: p.min, max: p.max, step: p.step });
    } else {
      throw bad(`params.${name}: {"values": [...]} or {"min": n, "max": n, "step": n (optional)}`);
    }
  }
  const generator = command(doc.generator, "generator", bad);
  if (!Array.isArray(doc.evaluators) || doc.evaluators.length === 0)
    throw bad("evaluators: a list of at least one");
  const evaluators = doc.evaluators.map((e, i) => {
    const where = `evaluators[${i}]`;
    const c = command(e, where, bad);
    if (!ID_RE.test(e.id ?? "")) throw bad(`${where}.id: a name (letters, digits, ._-)`);
    const kind = e.kind ?? "simulator";
    const stage = e.stage ?? "all";
    if (!KINDS.includes(kind)) throw bad(`${where}.kind: one of ${KINDS.join(", ")}`);
    if (!STAGES.includes(stage)) throw bad(`${where}.stage: one of ${STAGES.join(", ")}`);
    return { id: e.id, kind, stage, ...c };
  });
  if (new Set(evaluators.map((e) => e.id)).size !== evaluators.length)
    throw bad("evaluators: two have the same id");
  const rank = doc.rank ?? evaluators[0].id;
  if (evaluators.find((e) => e.id === rank)?.stage !== "all") {
    throw bad(
      `rank: "${rank}" must be the id of an evaluator that runs on every variant (stage "all")`,
    );
  }
  const features = doc.features;
  if (!Array.isArray(features) || features.length === 0 || !features.every((f) => ID_RE.test(f))) {
    throw bad(
      "features: a list of feature names the rank evaluator reports, used to tell variants apart",
    );
  }
  if (new Set(features).size !== features.length) throw bad("features: a name is listed twice");
  const fin = doc.finalists ?? {};
  const max = fin.max ?? 3;
  const distance = fin.distance ?? 0.15;
  if (!wholeIn(max, 1, 100)) throw bad("finalists.max: a whole number from 1 to 100");
  if (!(finite(distance) && distance >= 0 && distance <= 1))
    throw bad("finalists.distance: a number from 0 to 1");
  const run = doc.run ?? {};
  if (!wholeIn(run.jobs ?? 1, 1, 64)) throw bad("run.jobs: a whole number from 1 to 64");
  if (run.via !== undefined && !isArgv(run.via))
    throw bad("run.via: a list of strings put before every command");
  return {
    title: isText(doc.title) ? doc.title : "Search",
    seed: doc.seed,
    count: doc.count,
    space,
    generator,
    evaluators,
    rank,
    features,
    finalists: { max, distance },
    jobs: run.jobs ?? 1,
    via: run.via ?? [],
  };
}

// A number in [0, 1) from a text, the same on every machine: the first 48 bits of its SHA-256.
const draw = (text) => parseInt(sha256(Buffer.from(text)).slice(0, 12), 16) / 2 ** 48;

// The variants of a spec. Variant i depends only on the seed, i and each parameter's own range, so a larger count
// keeps the earlier variants and a new parameter leaves the others' draws alone.
export function variants(spec) {
  if (spec.space.length === 0) return { list: [], empty: "the parameter space has no parameters" };
  const none = spec.space.find((p) => p.values?.length === 0);
  if (none) return { list: [], empty: `parameter ${none.name} has no values` };
  if (spec.count === 0) return { list: [], empty: "count is 0" };
  const list = [];
  for (let index = 1; index <= spec.count; index++) {
    const params = {};
    for (const p of spec.space) {
      const u = draw(`${spec.seed}:${index}:${p.name}`);
      if (p.values) params[p.name] = p.values[Math.floor(u * p.values.length)];
      else if (p.step) {
        const steps = Math.floor((p.max - p.min) / p.step + 1e-9) + 1;
        params[p.name] = Number((p.min + Math.floor(u * steps) * p.step).toPrecision(12));
      } else params[p.name] = Number((p.min + u * (p.max - p.min)).toFixed(6));
    }
    const seed = parseInt(sha256(Buffer.from(`${spec.seed}:${index}`)).slice(0, 8), 16);
    const key = sha256(Buffer.from(JSON.stringify({ seed, params }))).slice(0, 16);
    list.push({ index, key, seed, params });
  }
  return { list, empty: null };
}

function runCommand(argv, { via, cwd, input, env, timeoutSeconds }) {
  const full = [...via, ...argv];
  return new Promise((resolve) => {
    let done = false;
    const finish = (r) => {
      if (!done) resolve(r);
      done = true;
    };
    const child = NodeChildProcess.spawn(full[0], full.slice(1), {
      cwd,
      env: { ...process.env, ...env },
      stdio: ["pipe", "pipe", "pipe"],
      timeout: timeoutSeconds > 0 ? timeoutSeconds * 1000 : undefined,
    });
    const out = [];
    let size = 0;
    let err = "";
    child.stdout.on("data", (d) => {
      if (size < OUTPUT_CAP) out.push(d);
      size += d.length;
    });
    child.stderr.on("data", (d) => {
      err = (err + d).slice(-2000);
    });
    child.stdin.on("error", () => {});
    child.stdin.end(input);
    child.on("error", (e) => finish({ error: `cannot start ${full[0]}: ${e.code ?? e.message}` }));
    child.on("close", (code, signal) => {
      const tail = err.trim().split("\n").slice(-3).join(" | ").slice(-400);
      if (code === 0 && size > OUTPUT_CAP)
        finish({ error: `printed more than ${OUTPUT_CAP} bytes` });
      else if (code === 0) finish({ stdout: Buffer.concat(out).toString("utf8") });
      else
        finish({
          error: `${signal ? `stopped by ${signal}` : `exit ${code}`}${tail ? `: ${tail}` : ""}`,
        });
    });
  });
}

function readRecord(file) {
  try {
    const doc = JSON.parse(NodeFS.readFileSync(file, "utf8"));
    return doc?.record === RECORD_VERSION ? doc : null;
  } catch {
    return null;
  }
}

const saveRecord = (file, rec) => writeAtomic(file, `${JSON.stringify(rec, null, 2)}\n`);

function adapterInput(v, dir, extra = {}) {
  const input = { variant: v.key, index: v.index, seed: v.seed, params: v.params, dir, ...extra };
  const env = {
    SEARCH_VARIANT: v.key,
    SEARCH_SEED: String(v.seed),
    SEARCH_PARAMS: JSON.stringify(v.params),
    SEARCH_DIR: dir,
  };
  if (extra.evalDir) env.SEARCH_EVAL_DIR = extra.evalDir;
  return { input: JSON.stringify(input), env };
}

// variants/<key>/generated.json is written last, after the generator succeeded, so a stop half-way leaves no record
// and the variant runs again. A new generator version starts the variant's folder over, its scores included.
async function generate(v, ctx) {
  const dir = NodePath.join(ctx.out, "variants", v.key);
  const file = NodePath.join(dir, "generated.json");
  const rec = readRecord(file);
  if (rec && rec.generator === ctx.spec.generator.version && (rec.ok || !ctx.retryFailed)) {
    ctx.stats.generatedReused++;
    return rec;
  }
  NodeFS.rmSync(dir, { recursive: true, force: true });
  const outDir = NodePath.join(dir, "out");
  NodeFS.mkdirSync(outDir, { recursive: true });
  const { generator, via } = ctx.spec;
  const r = await runCommand(generator.command, {
    via,
    cwd: ctx.cwd,
    timeoutSeconds: generator.timeoutSeconds,
    ...adapterInput(v, outDir),
  });
  ctx.stats.generated++;
  const next = { record: RECORD_VERSION, key: v.key, generator: generator.version, ok: !r.error };
  if (r.error) next.error = `generator: ${r.error}`;
  saveRecord(file, next);
  return next;
}

function parseResult(stdout, ev, ctx, evalDir) {
  let doc;
  try {
    doc = JSON.parse(stdout);
  } catch {
    throw new Error("its output is not one JSON object");
  }
  if (!isObject(doc)) throw new Error("its output is not one JSON object");
  const res = {};
  if (doc.score !== undefined) {
    if (!finite(doc.score)) throw new Error("score: not a number");
    res.score = doc.score;
  }
  if (doc.pass !== undefined) {
    if (typeof doc.pass !== "boolean") throw new Error("pass: not true or false");
    res.pass = doc.pass;
  }
  if (ev.id === ctx.spec.rank) {
    if (res.score === undefined) throw new Error("score: required from the rank evaluator");
    const missing = ctx.spec.features.filter((f) => !finite(doc.features?.[f]));
    if (missing.length) throw new Error(`features: no number for ${missing.join(", ")}`);
    res.features = Object.fromEntries(ctx.spec.features.map((f) => [f, doc.features[f]]));
  } else if (res.score === undefined && res.pass === undefined)
    throw new Error("neither score nor pass");
  if (doc.approaches !== undefined) {
    if (!Array.isArray(doc.approaches)) throw new Error("approaches: not a list");
    res.approaches = doc.approaches.map((a, i) => {
      if (!isObject(a) || !NAME_RE.test(a.name ?? "") || !finite(a.score)) {
        throw new Error(
          `approaches[${i}]: {"name": view name, "score": number, "view": PNG path (optional)}`,
        );
      }
      const approach = { name: a.name, score: a.score };
      if (a.view !== undefined) {
        if (!isText(a.view)) throw new Error(`approaches[${i}].view: a path`);
        const path = NodePath.resolve(evalDir, a.view);
        approach.view = NodePath.relative(ctx.out, path);
        try {
          approach.sha256 = sha256(NodeFS.readFileSync(path));
        } catch {
          approach.sha256 = null;
        }
      }
      return approach;
    });
  }
  return res;
}

// variants/<key>/eval-<id>.json holds one evaluator's result for the generated variant; it is trusted only for the
// same evaluator version, the same generator version and (rank evaluator) the features the spec names now.
async function evaluate(v, ev, ctx) {
  const dir = NodePath.join(ctx.out, "variants", v.key);
  const file = NodePath.join(dir, `eval-${ev.id}.json`);
  const rec = readRecord(file);
  const fresh =
    rec &&
    rec.version === ev.version &&
    rec.generator === ctx.spec.generator.version &&
    (!rec.ok ||
      ev.id !== ctx.spec.rank ||
      ctx.spec.features.every((f) => finite(rec.features?.[f])));
  if (fresh && (rec.ok || !ctx.retryFailed)) {
    ctx.stats.evaluatedReused++;
    return rec;
  }
  const evalDir = NodePath.join(dir, `eval-${ev.id}`);
  NodeFS.rmSync(evalDir, { recursive: true, force: true });
  NodeFS.mkdirSync(evalDir, { recursive: true });
  const r = await runCommand(ev.command, {
    via: ctx.spec.via,
    cwd: ctx.cwd,
    timeoutSeconds: ev.timeoutSeconds,
    ...adapterInput(v, NodePath.join(dir, "out"), { evaluator: ev.id, evalDir }),
  });
  ctx.stats.evaluated++;
  const next = {
    record: RECORD_VERSION,
    evaluator: ev.id,
    version: ev.version,
    generator: ctx.spec.generator.version,
  };
  if (r.error) Object.assign(next, { ok: false, error: `${ev.id}: ${r.error}` });
  else {
    try {
      Object.assign(next, { ok: true }, parseResult(r.stdout, ev, ctx, evalDir));
    } catch (e) {
      Object.assign(next, { ok: false, error: `${ev.id}: ${e.message}` });
    }
  }
  saveRecord(file, next);
  return next;
}

async function pool(items, jobs, fn) {
  let next = 0;
  const worker = async () => {
    while (next < items.length) await fn(items[next++]);
  };
  await Promise.all(Array.from({ length: Math.min(jobs, items.length) }, worker));
}

// Groups of similar variants, best first. Features are scaled to 0..1 over the scored variants; a variant joins the
// nearest group whose best member is within `distance` (as a share of the largest possible distance), else it starts
// a group. The best of each group is its candidate finalist, so near copies of one winner become one finalist.
export function groupVariants(scored, features, distance) {
  const lo = features.map((f) => scored.reduce((m, s) => Math.min(m, s.features[f]), Infinity));
  const hi = features.map((f) => scored.reduce((m, s) => Math.max(m, s.features[f]), -Infinity));
  const at = (s) =>
    features.map((f, i) => (hi[i] > lo[i] ? (s.features[f] - lo[i]) / (hi[i] - lo[i]) : 0));
  const order = scored
    .map((s) => ({ ...s, at: at(s) }))
    .sort((a, b) => b.score - a.score || a.index - b.index);
  const groups = [];
  for (const s of order) {
    let near = null;
    let nearD = Infinity;
    for (const g of groups) {
      const d = Math.hypot(...g.lead.at.map((x, i) => x - s.at[i])) / Math.sqrt(features.length);
      if (d < nearD) [near, nearD] = [g, d];
    }
    if (near && nearD <= distance) near.members.push(s);
    else groups.push({ lead: s, members: [s] });
  }
  return groups;
}

function approachesOf(evals, spec) {
  const order = [spec.rank, ...spec.evaluators.map((e) => e.id).filter((id) => id !== spec.rank)];
  const src = order.map((id) => evals[id]).find((r) => r?.ok && r.approaches?.length);
  if (!src) return {};
  const pick = (better) => src.approaches.reduce((a, b) => (better(b.score, a.score) ? b : a));
  return { best: pick((x, y) => x > y), worst: pick((x, y) => x < y) };
}

function buildReport(spec, list, empty, results, groups) {
  const groupOf = new Map();
  groups.forEach((g, i) => g.members.forEach((m) => groupOf.set(m.key, i + 1)));
  const variantsOut = list.map((v) => {
    const { gen, evals = {} } = results.get(v.key) ?? {};
    const rank = evals[spec.rank];
    const row = { index: v.index, key: v.key, seed: v.seed, params: v.params };
    const error = gen?.error ?? Object.values(evals).find((r) => !r.ok)?.error;
    if (rank?.ok)
      Object.assign(row, {
        status: "scored",
        score: rank.score,
        features: rank.features,
        group: groupOf.get(v.key),
      });
    else row.status = "failed";
    if (error) row.error = error;
    row.checks = Object.fromEntries(
      Object.entries(evals).map(([id, r]) => [
        id,
        r.ok ? { score: r.score, pass: r.pass } : { error: r.error },
      ]),
    );
    return row;
  });
  const products = spec.evaluators.filter((e) => e.kind === "product");
  const finalists = groups.slice(0, spec.finalists.max).map((g, i) => {
    const v = g.lead;
    const evals = results.get(v.key).evals;
    const f = {
      id: `finalist-${i + 1}`,
      index: v.index,
      key: v.key,
      seed: v.seed,
      params: v.params,
      score: v.score,
    };
    Object.assign(f, {
      features: v.features,
      members: g.members.length,
      ...approachesOf(evals, spec),
    });
    f.product = products
      .filter((e) => evals[e.id])
      .map((e) => {
        const r = evals[e.id];
        return r.ok ? { id: e.id, score: r.score, pass: r.pass } : { id: e.id, error: r.error };
      });
    f.flags = [];
    for (const p of f.product) {
      if (p.error) f.flags.push(`product check ${p.error}`);
      else if (p.pass === false) f.flags.push(`wins only in the simulator: ${p.id} failed`);
    }
    return f;
  });
  // A product score that orders finalists the other way round than the simulator: one flag on the higher one.
  for (const [i, f] of finalists.entries()) {
    for (const p of f.product) {
      if (!finite(p.score)) continue;
      const above = finalists
        .slice(i + 1)
        .filter(
          (g) =>
            finite(g.product.find((x) => x.id === p.id)?.score) &&
            g.product.find((x) => x.id === p.id).score > p.score,
        )
        .map((g) => g.id.split("-")[1]);
      if (above.length) {
        const list =
          above.length === 1 ? above[0] : `${above.slice(0, -1).join(", ")} and ${above.at(-1)}`;
        f.flags.push(
          `${p.id} scores it ${num(p.score)}, below lower-ranked finalist${above.length > 1 ? "s" : ""} ${list}`,
        );
      }
    }
  }
  return {
    format: REPORT_FORMAT,
    title: spec.title,
    seed: spec.seed,
    count: spec.count,
    generator: spec.generator.version,
    evaluators: spec.evaluators.map((e) => ({
      id: e.id,
      kind: e.kind,
      stage: e.stage,
      version: e.version,
    })),
    rank: spec.rank,
    features: spec.features,
    empty,
    groups: groups.length,
    asked: spec.finalists.max,
    finalists,
    variants: variantsOut,
  };
}

// finalists/views/<finalist>@best.png and @worst.png: the views of each finalist's best and worst approach, in
// matched-views' naming, with finalists/views.json its list of expected views (compare against another folder).
function finalistViews(report, out) {
  const dir = NodePath.join(out, "finalists");
  NodeFS.rmSync(dir, { recursive: true, force: true });
  NodeFS.mkdirSync(NodePath.join(dir, "views"), { recursive: true });
  const views = [];
  for (const f of report.finalists) {
    for (const side of ["best", "worst"]) {
      const a = f[side];
      if (!a?.view) continue;
      const name = `${f.id}@${side}`;
      let buf = null;
      try {
        buf = NodeFS.readFileSync(NodePath.join(out, a.view));
      } catch {}
      if (!buf) a.viewState = "missing";
      else if (sha256(buf) !== a.sha256) a.viewState = "changed since it was scored";
      else {
        writeAtomic(NodePath.join(dir, "views", `${name}.png`), buf);
        a.copy = `finalists/views/${name}.png`;
        views.push({ name, note: `${a.name}, score ${num(a.score)}` });
      }
    }
  }
  writeAtomic(NodePath.join(dir, "views.json"), `${JSON.stringify({ views }, null, 2)}\n`);
}

function thumb(out, a) {
  if (!a?.copy)
    return `<div class="slot">${a?.view ? `view ${esc(a.viewState)}` : "no view"}</div>`;
  try {
    const img = decodePng(NodeFS.readFileSync(NodePath.join(out, a.copy)));
    const k = thumbScale(img.width, img.height);
    const w = Math.max(1, Math.round(img.width * k));
    const h = Math.max(1, Math.round(img.height * k));
    const png = encodePng(k < 1 ? downscale(img, w, h) : img);
    const big = img.width < 96 ? ` style="width:${Math.min(160, img.width * 8)}px"` : "";
    return `<img class="px" alt="" src="data:image/png;base64,${Buffer.from(png).toString("base64")}"${big}>`;
  } catch {
    return `<div class="slot">view unreadable</div>`;
  }
}

const paramsText = (p) =>
  Object.entries(p)
    .map(([k, v]) => `${k} ${typeof v === "number" ? num(v) : v}`)
    .join(", ");

function renderPage(report, out) {
  const scored = report.variants.filter((v) => v.status === "scored");
  const failed = report.variants.filter((v) => v.status === "failed");
  const evs = report.evaluators
    .map(
      (e) =>
        `${e.id} v${e.version} (${e.kind}${e.stage === "finalists" ? ", finalists only" : ""})`,
    )
    .join(", ");
  const todo = [];
  if (failed.length) todo.push(`${failed.length} variant(s) failed, first: ${failed[0].error}`);
  if (report.groups < report.asked && scored.length > report.groups) {
    todo.push(
      `only ${report.groups} group(s) of different variants among ${scored.length} scored: fewer finalists than the ${report.asked} asked for`,
    );
  }
  const flagged = report.finalists.filter((f) => f.flags.length).length;
  if (flagged) todo.push(`${flagged} finalist(s) flagged: see their cards`);
  const approach = (f, side) =>
    `<figure class="shot">${thumb(out, f[side])}<figcaption><b>${side}</b> ${f[side] ? `${esc(f[side].name)} · ${num(f[side].score)}` : "—"}</figcaption></figure>`;
  const card = (f, i) =>
    `<article class="card${f.flags.length ? " flagged" : ""}"><h2>Finalist ${i + 1} <span class="score">${num(f.score)}</span></h2>` +
    `<p class="meta">variant ${f.index} · seed ${f.seed} · ${f.members === 1 ? "no similar variant" : `best of ${f.members} similar variants`}</p>` +
    `<p>${esc(paramsText(f.params))}</p>` +
    `<p class="meta">${esc(paramsText(f.features))}</p>` +
    (f.best
      ? `<div class="row">${approach(f, "best")}${approach(f, "worst")}</div>`
      : `<p class="meta">No approaches reported.</p>`) +
    (f.product.length
      ? `<ul class="checks">${f.product
          .map((p) =>
            p.error
              ? `<li class="bad">${esc(p.id)}: no result</li>`
              : `<li class="${p.pass === false ? "bad" : "ok"}">${esc(p.id)}: ${p.pass === undefined ? "" : p.pass ? "pass " : "fail "}${finite(p.score) ? num(p.score) : ""}</li>`,
          )
          .join("")}</ul>`
      : `<p class="meta">No real-product check.</p>`) +
    f.flags.map((t) => `<p class="flag">${esc(t)}</p>`).join("") +
    `</article>`;
  const rows = [...scored].sort((a, b) => b.score - a.score || a.index - b.index).concat(failed);
  const finalistOf = new Map(report.finalists.map((f, i) => [f.key, i + 1]));
  const table = rows
    .slice(0, TABLE_ROWS)
    .map(
      (v) =>
        `<tr class="${v.status === "failed" ? "bad" : finalistOf.has(v.key) ? "fin" : ""}"><td data-label="variant">${v.index}</td>` +
        `<td data-label="score">${v.status === "scored" ? num(v.score) : "failed"}</td>` +
        `<td data-label="group">${v.group ?? ""}${finalistOf.has(v.key) ? ` · finalist ${finalistOf.get(v.key)}` : ""}</td>` +
        `<td data-label="parameters">${esc(paramsText(v.params))}${v.error ? `<br>${esc(v.error)}` : ""}</td></tr>`,
    )
    .join("");
  const body = report.empty
    ? `<p class="empty">Nothing to search: ${esc(report.empty)}.</p>`
    : `<section><div class="grid">${report.finalists.map(card).join("") || `<p class="empty">No variant was scored.</p>`}</div></section>` +
      `<section><h2>All variants <span class="meta">(${fmt(report.variants.length)}${rows.length > TABLE_ROWS ? `, first ${TABLE_ROWS} shown` : ""})</span></h2>` +
      `<div class="scroll"><table><thead><tr><th>variant</th><th>score</th><th>group</th><th>parameters</th></tr></thead><tbody>${table}</tbody></table></div></section>`;
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(report.title)}</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--slot:#f0f0f0;--card:#fff;--warn:#b45309;--bad:#b91c1c;--ok:#15803d}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--slot:#222;--card:#1e1e1e;--warn:#f59e0b;--bad:#f87171;--ok:#4ade80}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:0 0 6px}.score{color:var(--muted);font-weight:400}
.sum,.meta,.empty{color:var(--muted)}.sum{margin:0 0 8px;font-size:13px}.meta{font-size:12px}
.todo{margin:0 0 8px;padding-left:20px;color:var(--warn)}section{border-top:1px solid var(--line);padding:12px 0}
.grid{display:flex;flex-wrap:wrap;gap:12px}.card{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px;width:340px;max-width:100%;overflow-wrap:anywhere}
.card.flagged{border-top:3px solid var(--warn)}.card p{margin:4px 0}.row{display:flex;flex-wrap:wrap;gap:12px}
.shot{margin:4px 0}.shot img{display:block;max-width:100%;height:auto}.shot figcaption{font-size:12px}
.px{image-rendering:pixelated;image-rendering:crisp-edges}
.slot{width:160px;height:96px;border:2px dashed var(--line);display:flex;align-items:center;justify-content:center;text-align:center;color:var(--muted);font-size:12px}
.checks{margin:4px 0;padding-left:18px}.ok{color:var(--ok)}.bad,tr.bad td{color:var(--bad)}.flag{color:var(--warn);font-weight:600}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--line);padding:4px 8px;text-align:left;vertical-align:top}
tr.fin td{font-weight:600}
@media (max-width:640px){table,tbody,tr,td{display:block}thead{display:none}tr{border-bottom:1px solid var(--line);padding:4px 0}td{border:0;padding:2px 0}td::before{content:attr(data-label) ": ";color:var(--muted)}}
</style></head><body>
<header><h1>${esc(report.title)}</h1>
<p class="sum">${fmt(report.variants.length)} variants · ${fmt(scored.length)} scored · ${fmt(failed.length)} failed · ${fmt(report.groups)} groups · ${report.finalists.length} finalists · seed ${report.seed} · generator v${esc(report.generator)} · ${esc(evs)} · ranked by ${esc(report.rank)}</p>
${todo.length ? `<ul class="todo">${todo.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}</header>
${body}
</body></html>
`;
}

const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
};

// One run per output folder. A lock left by a run that was killed (its process is gone) is taken over.
function lock(out) {
  const file = NodePath.join(out, ".lock");
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      NodeFS.writeFileSync(file, String(process.pid), { flag: "wx" });
      return () => NodeFS.rmSync(file, { force: true });
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
      const pid = Number(NodeFS.readFileSync(file, "utf8"));
      if (Number.isInteger(pid) && pid > 0 && alive(pid)) {
        throw new InputError(`${out}: another run (pid ${pid}) is using this folder`);
      }
      NodeFS.rmSync(file, { force: true });
    }
  }
  throw new InputError(`${out}: could not take the folder's lock`);
}

export async function run({ spec: specFile, out, jobs, retryFailed = false }) {
  const started = Date.now();
  const spec = validateSpec(readJson(specFile, "spec"), specFile);
  if (jobs !== undefined && !wholeIn(jobs, 1, 64))
    throw new InputError("--jobs: a whole number from 1 to 64");
  out = NodePath.resolve(out);
  NodeFS.mkdirSync(out, { recursive: true });
  const release = lock(out);
  try {
    // The last report goes first: a run stopped half-way leaves no report that a reader would take for this run.
    for (const f of ["search.json", "search.html"])
      NodeFS.rmSync(NodePath.join(out, f), { force: true });
    const stats = { generated: 0, generatedReused: 0, evaluated: 0, evaluatedReused: 0 };
    const ctx = {
      spec,
      out,
      cwd: NodePath.dirname(NodePath.resolve(specFile)),
      retryFailed,
      stats,
    };
    const { list, empty } = variants(spec);
    const results = new Map();
    const width = jobs ?? spec.jobs;
    await pool(list, width, async (v) => {
      const gen = await generate(v, ctx);
      const evals = {};
      if (gen.ok)
        for (const ev of spec.evaluators.filter((e) => e.stage === "all"))
          evals[ev.id] = await evaluate(v, ev, ctx);
      results.set(v.key, { gen, evals });
    });
    const scored = list
      .filter((v) => results.get(v.key).evals[spec.rank]?.ok)
      .map((v) => ({
        ...v,
        score: results.get(v.key).evals[spec.rank].score,
        features: results.get(v.key).evals[spec.rank].features,
      }));
    const groups = groupVariants(scored, spec.features, spec.finalists.distance);
    const late = spec.evaluators.filter((e) => e.stage === "finalists");
    await pool(groups.slice(0, spec.finalists.max), width, async (g) => {
      for (const ev of late) results.get(g.lead.key).evals[ev.id] = await evaluate(g.lead, ev, ctx);
    });
    const report = buildReport(spec, list, empty, results, groups);
    finalistViews(report, out);
    writeAtomic(NodePath.join(out, "search.html"), renderPage(report, out));
    writeAtomic(NodePath.join(out, "search.json"), `${JSON.stringify(report, null, 2)}\n`);
    return { report, stats, ms: Date.now() - started, out };
  } finally {
    release();
  }
}

export function summaryLines({ report, stats, ms, out }) {
  const lines = [];
  if (report.empty) lines.push(`search-runner: ${report.empty}: nothing to search`);
  for (const [i, f] of report.finalists.entries()) {
    const ways = f.best
      ? `; best ${f.best.name} ${num(f.best.score)}, worst ${f.worst.name} ${num(f.worst.score)}`
      : "";
    lines.push(
      `finalist ${i + 1}: variant ${f.index} score ${num(f.score)} (best of ${f.members})${ways}`,
    );
    for (const flag of f.flags) lines.push(`FLAG finalist ${i + 1}: ${flag}`);
  }
  const failed = report.variants.filter((v) => v.status === "failed").length;
  lines.push(
    `search-runner: ${fmt(report.variants.length)} variants (${failed} failed); generated ${stats.generated}, ` +
      `reused ${stats.generatedReused}; evaluated ${stats.evaluated}, reused ${stats.evaluatedReused}; ` +
      `${report.groups} groups, ${report.finalists.length} finalists; ${ms} ms`,
  );
  lines.push(`page: ${NodePath.join(out, "search.html")}`);
  return lines;
}

const USAGE = `usage:
  search-runner.mjs run --spec FILE --out DIR [--jobs N] [--retry-failed]`;

export async function main(argv) {
  const [cmd, ...rest] = argv;
  if (cmd !== "run") throw new InputError(USAGE);
  const { values: v, positionals } = NodeUtil.parseArgs({
    args: rest,
    allowPositionals: true,
    options: {
      spec: { type: "string" },
      out: { type: "string" },
      jobs: { type: "string" },
      "retry-failed": { type: "boolean" },
    },
  });
  if (positionals.length || !v.spec || !v.out) throw new InputError(USAGE);
  const jobs = v.jobs === undefined ? undefined : Number(v.jobs);
  return summaryLines(
    await run({ spec: v.spec, out: v.out, jobs, retryFailed: v["retry-failed"] ?? false }),
  );
}

if (
  process.argv[1] &&
  NodePath.resolve(process.argv[1]) === NodeURL.fileURLToPath(import.meta.url)
) {
  main(process.argv.slice(2)).then(
    (lines) => console.log(lines.join("\n")),
    (e) => {
      if (e instanceof InputError || e?.code === "ERR_PARSE_ARGS_UNKNOWN_OPTION") {
        console.error(`search-runner: ${e.message}`);
        process.exitCode = 2;
      } else {
        console.error(e?.stack ?? String(e));
        process.exitCode = 4;
      }
    },
  );
}
