#!/usr/bin/env node
// source-trace: a provenance map of built outputs (archive entries too) back to the sources that produced them, from a
// project adapter's mapping plus generic hash and zip inspection; then which source won an output, what it shadowed,
// and what else an edit to it changes. Never guesses: no clear match is "unknown". Node's standard library only, with
// the matched-views kit's hashes, atomic writes, PNG reader and sheet style (README.md).
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng, readPngSize } from "../matched-views/lib/png.mjs";
import {
  InputError,
  downscale,
  esc,
  fmt,
  kb,
  readJson,
  sha256,
  writeAtomic,
} from "../matched-views/matched-views.mjs";
import { looksLikeZip, readZip } from "./lib/zip.mjs";

export { InputError };
export class NotFound extends Error {}

// Bumped when the map's meaning changes: an older map is then not compared against, the run starts a new baseline.
export const MAP_VERSION = 1;
// Joins an archive's path and an entry's name: "pack.zip!textures/a.png", nested "a.zip!b.zip!c.txt".
export const SEP = "!";
const MAX_DEPTH = 4;
const SECTION_ROWS = 100;
const THUMB_BOX = 96;
const REACH_ITEMS = 5;
const REACH_SOURCES = 3;
const ROLES = ["write", "input"];

// Paths are keys of plain objects in the map: an output named "constructor" or "__proto__" must not reach
// Object.prototype, so lookups are own-property only and the map's objects have no prototype.
const own = (obj, key) => (obj && Object.hasOwn(obj, key) ? obj[key] : undefined);
const shellQuote = (s) => (/^[\w./@+-]+$/.test(s) ? s : `'${s.replaceAll("'", `'\\''`)}'`);
const byText = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const short = (h) => (h ? h.slice(0, 10) : "-");
const list = (xs, n = 3) =>
  xs.slice(0, n).join(", ") + (xs.length > n ? ` and ${xs.length - n} more` : "");

const relOk = (p) =>
  typeof p === "string" &&
  p.length > 0 &&
  !p.startsWith("/") &&
  !p.includes("\\") &&
  !p.split(/[/!]/).some((part) => part === "" || part === "." || part === "..");

// The adapter's mapping: {"mapping": [{"output", "source", "role": "write"|"input", "priority", "copy"}]}.
// "write" (default): one of the sources that may write the output; the highest priority wins, the rest are shadowed.
// "input": a source the output is built from (all of them count). "copy": the winner's bytes are the output's bytes.
export function loadMapping(file) {
  const doc =
    file === "-" ? JSON.parse(NodeFS.readFileSync(0, "utf8")) : readJson(file, "mapping file");
  if (!doc || !Array.isArray(doc.mapping)) {
    throw new InputError(`mapping file ${file}: needs a "mapping" list`);
  }
  const seen = new Set();
  return doc.mapping.map((m, i) => {
    const where = `mapping file ${file}: entry ${i + 1}`;
    if (!m || !relOk(m.output) || !relOk(m.source)) {
      throw new InputError(
        `${where} needs "output" and "source" as relative paths without . or ..`,
      );
    }
    const role = m.role ?? "write";
    if (!ROLES.includes(role)) throw new InputError(`${where}: role must be write or input`);
    const priority = m.priority ?? 0;
    if (typeof priority !== "number" || !Number.isFinite(priority)) {
      throw new InputError(`${where}: priority must be a number`);
    }
    if (m.copy !== undefined && typeof m.copy !== "boolean") {
      throw new InputError(`${where}: copy must be true or false`);
    }
    const key = `${m.output}\n${m.source}`;
    if (seen.has(key)) throw new InputError(`${where}: ${m.source} -> ${m.output} is listed twice`);
    seen.add(key);
    return { output: m.output, source: m.source, role, priority, copy: m.copy === true };
  });
}

// Regular files under dir as sorted relative paths; symbolic links and the excluded folders are skipped.
function walk(dir, exclude) {
  const files = [];
  const visit = (abs, rel) => {
    let entries;
    try {
      entries = NodeFS.readdirSync(abs, { withFileTypes: true });
    } catch (e) {
      throw new InputError(`folder ${abs}: cannot be read (${e.code ?? e.message})`);
    }
    for (const e of entries) {
      const a = NodePath.join(abs, e.name);
      const r = rel ? `${rel}/${e.name}` : e.name;
      if (e.isDirectory() && !exclude.includes(a)) visit(a, r);
      else if (e.isFile()) files.push(r);
    }
  };
  visit(dir, "");
  return files.sort(byText);
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
}

function readMap(file) {
  if (!NodeFS.existsSync(file)) return { map: undefined, note: undefined };
  try {
    const map = JSON.parse(NodeFS.readFileSync(file, "utf8"));
    if (
      map?.version === MAP_VERSION &&
      map.outputs &&
      typeof map.outputs === "object" &&
      map.sources &&
      typeof map.sources === "object"
    )
      return { map, note: undefined };
  } catch {}
  return {
    map: undefined,
    note: "the previous map is unreadable or of another version: this run is a new baseline",
  };
}

// What the hand-edit check compares: the output's mapping entries and the hashes of their sources.
const linkKey = (links, pool) =>
  sha256(
    Buffer.from(
      JSON.stringify(
        links
          .map((l) => [l.source, l.role, l.priority, l.copy, pool.get(l.source)?.sha256 ?? null])
          .sort((a, b) => byText(a.join("\n"), b.join("\n"))),
      ),
    ),
  ).slice(0, 16);

function classify(id, found, links, pool, byHash) {
  const rec = { sha256: found.sha256, bytes: found.bytes };
  if (!links.length) {
    if (found.entries !== undefined) return { ...rec, status: "archive", entries: found.entries };
    // No mapping: only an exact, single content match counts; anything else is unknown, never a guess.
    const same = byHash.get(found.sha256) ?? [];
    if (same.length === 1)
      return { ...rec, status: "traced", via: "identical bytes", winner: { source: same[0] } };
    return {
      ...rec,
      status: "unknown",
      reason: same.length
        ? `no mapping, and ${same.length} sources hold these bytes (${list(same)})`
        : "no mapping, and no source holds these bytes",
    };
  }
  rec.via = "mapping";
  if (found.entries !== undefined) rec.entries = found.entries;
  const writers = links
    .filter((l) => l.role === "write")
    .sort((a, b) => b.priority - a.priority || byText(a.source, b.source));
  const inputs = links
    .filter((l) => l.role === "input")
    .map((l) => l.source)
    .sort(byText);
  const conflicts = [];
  if (writers.length) {
    const top = writers.filter((w) => w.priority === writers[0].priority);
    if (top.length > 1) {
      rec.tied = top.map((w) => w.source);
      conflicts.push(
        `${top.length} sources write it at the same priority ${top[0].priority} (${list(rec.tied)}): the mapping does not say which wins`,
      );
    } else {
      rec.winner = { source: top[0].source, priority: top[0].priority };
      if (top[0].copy) rec.winner.copy = true;
    }
    const shadowed = writers.slice(top.length > 1 ? top.length : 1);
    if (shadowed.length)
      rec.shadowed = shadowed.map((w) => ({ source: w.source, priority: w.priority }));
  }
  if (inputs.length) rec.inputs = inputs;
  const missing = links
    .map((l) => l.source)
    .filter((s) => !pool.has(s))
    .sort(byText);
  if (missing.length) rec.missing = missing;
  const winnerHash = rec.winner && pool.get(rec.winner.source)?.sha256;
  if (rec.winner?.copy && winnerHash && winnerHash !== rec.sha256) {
    const held = (rec.shadowed ?? []).find((s) => pool.get(s.source)?.sha256 === rec.sha256);
    conflicts.push(
      held
        ? `the built file holds the bytes of the shadowed ${held.source}, not of the mapped source ${rec.winner.source}`
        : `the built file differs from the mapped source ${rec.winner.source}, which it should be a copy of`,
    );
  }
  if (conflicts.length) rec.conflicts = conflicts;
  const needed = [...(rec.winner ? [rec.winner.source] : []), ...inputs].filter(
    (s) => !pool.has(s),
  );
  if (needed.length) {
    rec.status = "unknown";
    rec.reason = `the mapped source ${list(needed)} is missing: no other source is taken in its place`;
  } else rec.status = conflicts.length ? "conflict" : "traced";
  return rec;
}

// Reads the outputs (and the zip archives among them, nested too), maps them to their sources and writes
// DIR/provenance.json and DIR/trace.html. A file whose content would not change is not written again.
export function record({ sources, outputs, mapping, out }) {
  const started = performance.now();
  out = NodePath.resolve(out);
  const srcDir = NodePath.resolve(sources);
  const outDir = NodePath.resolve(outputs);
  if (srcDir === outDir || out === srcDir || out === outDir) {
    throw new InputError("--sources, --outputs and --out must be three different folders");
  }
  NodeFS.mkdirSync(out, { recursive: true });
  // A stopped run's temporary files (FILE.PID.tmp from writeAtomic) go once their process is gone.
  for (const name of NodeFS.readdirSync(out)) {
    const stale = /^(?:provenance\.json|trace\.html)\.(\d+)\.tmp$/.exec(name);
    if (stale && !alive(Number(stale[1]))) NodeFS.rmSync(NodePath.join(out, name), { force: true });
  }
  const stats = { files: 0, entries: 0, sourceFiles: 0, bytesRead: 0, ms: 0 };
  const mapFile = NodePath.join(out, "provenance.json");
  const previous = readMap(mapFile);
  const prev = previous.map;

  const pool = new Map();
  const byHash = new Map();
  // One folder inside the other: each walk leaves the other (and --out) out, so no file is both.
  for (const rel of walk(srcDir, [out, outDir])) {
    const buf = NodeFS.readFileSync(NodePath.join(srcDir, rel));
    stats.sourceFiles++;
    stats.bytesRead += buf.length;
    const h = sha256(buf);
    pool.set(rel, { sha256: h, bytes: buf.length });
    byHash.set(h, [...(byHash.get(h) ?? []), rel]);
  }

  const found = new Map();
  const problems = [];
  const add = (id, buf, depth) => {
    if (found.has(id)) {
      problems.push({
        output: id,
        detail: "the archive lists this entry twice: the last one is kept",
      });
    }
    const rec = { sha256: sha256(buf), bytes: buf.length };
    if (/\.png$/i.test(id)) Object.defineProperty(rec, "buf", { value: buf });
    found.set(id, rec);
    if (!looksLikeZip(buf)) return;
    if (depth >= MAX_DEPTH) {
      problems.push({
        output: id,
        detail: `archive nested deeper than ${MAX_DEPTH}: its entries are not read`,
      });
      return;
    }
    let entries;
    try {
      entries = readZip(buf);
    } catch (e) {
      problems.push({ output: id, detail: `unreadable archive: ${e.message}` });
      return;
    }
    rec.entries = entries.length;
    for (const e of entries) {
      let data;
      try {
        data = e.bytes();
      } catch (err) {
        problems.push({
          output: `${id}${SEP}${e.name}`,
          detail: `unreadable entry: ${err.message}`,
        });
        continue;
      }
      stats.entries++;
      add(`${id}${SEP}${e.name}`, data, depth + 1);
    }
  };
  for (const rel of walk(outDir, [out, srcDir])) {
    const buf = NodeFS.readFileSync(NodePath.join(outDir, rel));
    stats.files++;
    stats.bytesRead += buf.length;
    add(rel, buf, 0);
  }

  const byOutput = new Map();
  for (const m of mapping) byOutput.set(m.output, [...(byOutput.get(m.output) ?? []), m]);
  for (const [id, links] of byOutput) {
    if (!found.has(id)) {
      problems.push({
        output: id,
        detail: `the mapping names it (${list(links.map((l) => l.source))}), but no such output exists`,
      });
    }
  }

  const map = {
    version: MAP_VERSION,
    sources: Object.create(null),
    outputs: Object.create(null),
    problems: [],
  };
  const used = new Set(mapping.map((m) => m.source));
  const run = {
    added: 0,
    removed: 0,
    changed: 0,
    handEdits: [],
    overrides: { kept: [], changed: [], gone: [] },
  };
  for (const id of [...found.keys()].sort(byText)) {
    const links = byOutput.get(id) ?? [];
    const rec = classify(id, found.get(id), links, pool, byHash);
    if (rec.via === "identical bytes") used.add(rec.winner.source);
    const p = own(prev?.outputs, id);
    if (links.length) {
      rec.key = linkKey(links, pool);
      // builtKey: the key when the output's current bytes first appeared (a record between a source edit and its
      // rebuild keeps it). A byte change is flagged only while that key is still current: nothing explains it. The
      // flag (with the last built hash) stays while bytes and key stay.
      const pBuilt = p?.key === undefined ? undefined : (p.builtKey ?? p.key);
      if (p && p.sha256 === rec.sha256) {
        rec.builtKey = pBuilt ?? rec.key;
        if (p.changedWithoutSource && p.key === rec.key)
          rec.changedWithoutSource = p.changedWithoutSource;
      } else {
        rec.builtKey = rec.key;
        if (pBuilt === rec.key) {
          const built = p.changedWithoutSource?.was ?? p.sha256;
          if (built !== rec.sha256) {
            rec.changedWithoutSource = { was: built };
            run.handEdits.push(id);
          }
        }
      }
      if (rec.builtKey === rec.key) delete rec.builtKey;
    }
    if (!p) run.added++;
    else if (p.sha256 !== rec.sha256) run.changed++;
    if (p?.shadowed?.length) {
      const was = p.winner?.source ?? "unknown";
      const now = rec.winner?.source ?? "unknown";
      if (!rec.shadowed?.length) run.overrides.gone.push({ output: id, was });
      else if (was === now) run.overrides.kept.push({ output: id, winner: now });
      else run.overrides.changed.push({ output: id, was, winner: now });
    }
    map.outputs[id] = rec;
  }
  for (const id of Object.keys(prev?.outputs ?? {})) if (!found.has(id)) run.removed++;
  for (const s of [...used].sort(byText)) map.sources[s] = pool.get(s) ?? { missing: true };
  map.problems = problems.sort((a, b) => byText(a.output, b.output) || byText(a.detail, b.detail));

  const pngs = new Map([...found].filter(([, f]) => f.buf).map(([id, f]) => [id, f.buf]));
  const sheet = renderSheet(map, run, { srcDir, pngs, note: previous.note, first: !prev });
  const sheetFile = NodePath.join(out, "trace.html");
  const mapText = `${JSON.stringify(map, null, 2)}\n`;
  // The sheet first, the map last: a run stopped between the two leaves the old map, which the next run compares to.
  const writes = {
    sheet: writeIfChanged(sheetFile, sheet.html),
    map: writeIfChanged(mapFile, mapText),
  };
  stats.ms = Math.round(performance.now() - started);
  return {
    map,
    run,
    stats,
    writes,
    note: previous.note,
    first: !prev,
    files: { map: mapFile, sheet: sheetFile },
  };
}

function writeIfChanged(file, text) {
  try {
    if (NodeFS.readFileSync(file, "utf8") === text) return "unchanged";
  } catch {}
  writeAtomic(file, text);
  return "written";
}

const counts = (map) => {
  const c = { traced: 0, unknown: 0, conflict: 0, archive: 0 };
  for (const r of Object.values(map.outputs)) c[r.status]++;
  return c;
};

export function recordLines(result) {
  const { map, run, stats, writes, files } = result;
  const c = counts(map);
  const overrides = Object.values(map.outputs).filter((r) => r.shadowed?.length).length;
  const lines = [];
  if (result.note) lines.push(`note: ${result.note}`);
  lines.push(
    `outputs ${fmt(Object.keys(map.outputs).length)}: ${c.traced} traced, ${c.unknown} unknown, ${c.conflict} conflict, ${c.archive} archives`,
  );
  if (result.first) lines.push("first record: nothing to compare with yet");
  else {
    lines.push(
      `since the last record: ${run.added} new, ${run.removed} gone, ${run.changed} changed`,
    );
    const o = run.overrides;
    lines.push(
      `overrides ${overrides}: ${o.kept.length} kept, ${o.changed.length} changed winner, ${o.gone.length} gone`,
    );
    for (const x of o.changed)
      lines.push(`  override changed: ${x.output}: was ${x.was}, now ${x.winner}`);
    for (const x of o.gone) lines.push(`  override gone: ${x.output} (was ${x.was})`);
  }
  const edited = Object.entries(map.outputs).filter(([, r]) => r.changedWithoutSource);
  if (edited.length) {
    lines.push(
      `changed without a source change (hand edit or nondeterministic build): ${edited.length}`,
    );
    for (const [id, r] of edited)
      lines.push(`  ${id} (built ${short(r.changedWithoutSource.was)}, now ${short(r.sha256)})`);
  }
  for (const [id, r] of Object.entries(map.outputs)) {
    for (const m of r.conflicts ?? []) lines.push(`conflict: ${id}: ${m}`);
  }
  const unknown = Object.entries(map.outputs).filter(([, r]) => r.status === "unknown");
  for (const [id, r] of unknown.slice(0, 20)) lines.push(`unknown: ${id}: ${r.reason}`);
  if (unknown.length > 20) lines.push(`unknown: ${unknown.length - 20} more in provenance.json`);
  for (const p of map.problems) lines.push(`problem: ${p.output}: ${p.detail}`);
  lines.push(
    `read ${kb(stats.bytesRead)} (${stats.sourceFiles} sources, ${stats.files} outputs, ${stats.entries} archive entries); ${stats.ms} ms`,
  );
  lines.push(`map: ${files.map} (${writes.map})`);
  lines.push(`sheet: ${files.sheet} (${writes.sheet})`);
  return lines;
}

// What an edit to a source reaches: outputs it wins or feeds (they change), ties it is part of (they may change),
// and outputs where it is shadowed (no visible change while the winner stays).
export function impact(map, source) {
  const x = impactIndex(map).get(source);
  return {
    changes: [...(x?.changes ?? [])],
    mayChange: [...(x?.mayChange ?? [])],
    shadowedIn: [...(x?.shadowedIn ?? [])],
  };
}

// The same for every source in one pass over the outputs (the page needs it for each row).
function impactIndex(map) {
  const index = new Map();
  const at = (s) => {
    if (!index.has(s)) index.set(s, { changes: [], mayChange: [], shadowedIn: [] });
    return index.get(s);
  };
  for (const [id, r] of Object.entries(map.outputs)) {
    const changes = new Set([...(r.winner ? [r.winner.source] : []), ...(r.inputs ?? [])]);
    const tied = new Set(r.tied ?? []);
    for (const s of changes) at(s).changes.push(id);
    for (const s of tied) if (!changes.has(s)) at(s).mayChange.push(id);
    for (const { source: s } of r.shadowed ?? [])
      if (!changes.has(s) && !tied.has(s)) at(s).shadowedIn.push(id);
  }
  return index;
}

// An output path, a source path, or a hash (8 to 64 hex digits; every output and source with it answers).
export function query({ out, what }) {
  const mapFile = NodePath.join(NodePath.resolve(out), "provenance.json");
  const { map } = readMap(mapFile);
  if (!map) throw new InputError(`${mapFile}: no readable map: run record first`);
  const answers = [];
  const answerOutput = (id) => {
    const r = own(map.outputs, id);
    const reach = r.winner ? impact(map, r.winner.source) : undefined;
    if (reach) reach.changes = reach.changes.filter((x) => x !== id);
    answers.push({ kind: "output", id, ...r, alsoChanges: reach });
  };
  const answerSource = (s) =>
    answers.push({ kind: "source", path: s, ...own(map.sources, s), reach: impact(map, s) });
  if (own(map.outputs, what)) answerOutput(what);
  if (own(map.sources, what)) answerSource(what);
  if (!answers.length && /^[0-9a-f]{8,64}$/i.test(what)) {
    const h = what.toLowerCase();
    for (const id of Object.keys(map.outputs))
      if (map.outputs[id].sha256.startsWith(h)) answerOutput(id);
    for (const s of Object.keys(map.sources))
      if (map.sources[s].sha256?.startsWith(h)) answerSource(s);
  }
  if (!answers.length) throw new NotFound(`${what}: no output, source or hash in ${mapFile}`);
  return answers;
}

export function queryLines(answers) {
  const lines = [];
  const reachLines = (who, reach, also) => {
    if (!reach) return;
    lines.push(
      reach.changes.length
        ? `  an edit to ${who} ${also ? "also " : ""}changes: ${list(reach.changes, 20)}`
        : `  an edit to ${who} changes no ${also ? "other " : ""}output`,
    );
    if (reach.mayChange.length)
      lines.push(`  may change (a tie the mapping does not settle): ${list(reach.mayChange, 20)}`);
    if (reach.shadowedIn.length)
      lines.push(`  shadowed, so not visible, in: ${list(reach.shadowedIn, 20)}`);
  };
  for (const a of answers) {
    if (a.kind === "source") {
      lines.push(
        `source ${a.path}: ${a.missing ? "missing" : `sha256 ${short(a.sha256)}, ${kb(a.bytes)}`}`,
      );
      reachLines(a.path, a.reach, false);
      continue;
    }
    lines.push(
      `output ${a.id}: sha256 ${short(a.sha256)}, ${kb(a.bytes)}; ${a.status}${a.via ? ` (${a.via})` : ""}`,
    );
    if (a.status === "unknown") lines.push(`  source: unknown: ${a.reason}`);
    if (a.status === "archive")
      lines.push(`  an archive of ${a.entries} entries: query an entry as ${a.id}${SEP}NAME`);
    if (a.winner && a.status !== "unknown") {
      lines.push(
        `  won by: ${a.winner.source}${a.winner.priority !== undefined ? ` (priority ${a.winner.priority})` : ""}`,
      );
    }
    if (a.tied) lines.push(`  won by: unknown, a tie between ${a.tied.join(", ")}`);
    for (const s of a.shadowed ?? [])
      lines.push(`  shadowed: ${s.source} (priority ${s.priority})`);
    if (a.inputs) lines.push(`  built from: ${a.inputs.join(", ")}`);
    for (const m of a.conflicts ?? []) lines.push(`  conflict: ${m}`);
    if (a.changedWithoutSource) {
      lines.push(
        `  changed without a source change (built ${short(a.changedWithoutSource.was)}): hand edit or nondeterministic build`,
      );
    }
    if (a.status !== "unknown") reachLines(a.winner?.source, a.alsoChanges, true);
  }
  return lines;
}

// A small preview of a PNG: a small image is embedded as it is and drawn at a whole zoom (pixel art stays sharp),
// a bigger one is downscaled to fit the box. Anything that is not a readable PNG gets none.
function thumb(buf) {
  if (!buf) return undefined;
  try {
    const { width, height } = readPngSize(buf);
    const fit = Math.min(THUMB_BOX / width, THUMB_BOX / height);
    if (fit >= 1 && buf.length <= 64 * 1024) {
      const z = Math.max(1, Math.floor(fit));
      return { src: buf, width, height, w: width * z, h: height * z, pixel: true };
    }
    const w = Math.max(1, Math.round(width * Math.min(1, fit)));
    const h = Math.max(1, Math.round(height * Math.min(1, fit)));
    return { src: encodePng(downscale(decodePng(buf), w, h)), width, height, w, h };
  } catch {
    return undefined;
  }
}

function renderSheet(map, run, { srcDir, pngs, note, first }) {
  const sourceBuf = (s) => {
    if (!/\.png$/i.test(s) || own(map.sources, s)?.missing) return undefined;
    try {
      return NodeFS.readFileSync(NodePath.join(srcDir, s));
    } catch {
      return undefined;
    }
  };
  const tile = (label, name, hash, buf, cls = "") => {
    const t = thumb(buf);
    const img = t
      ? `<img src="data:image/png;base64,${Buffer.from(t.src).toString("base64")}" width="${t.w}" height="${t.h}"${t.pixel ? ' class="px"' : ""} alt="${esc(name)}">`
      : `<span class="noimg">${hash === undefined ? "missing" : "no preview"}</span>`;
    const dims = t ? `${t.width}×${t.height} · ` : "";
    return (
      `<figure class="tile ${cls}"><div class="lbl">${label}</div><div class="pic">${img}</div>` +
      `<figcaption><code>${esc(name)}</code><span class="meta">${dims}${hash ? short(hash) : "no file"}</span></figcaption></figure>`
    );
  };
  // The output's tile shows its last path part (the heading above holds the full path).
  const leaf = (id) => id.slice(Math.max(id.lastIndexOf("/"), id.lastIndexOf(SEP)) + 1);
  const strip = (id, r) => {
    const tiles = [tile("output", leaf(id), r.sha256, pngs.get(id), "out")];
    if (r.winner) {
      const s = r.winner.source;
      const missing = map.sources[s]?.missing;
      // "wins" only for a settled match: a copy whose bytes differ shows its mapped source as expected, not won.
      const [label, cls] = missing
        ? ["mapped, missing", "bad"]
        : r.status === "conflict"
          ? ["expected source", "exp"]
          : [r.via === "identical bytes" ? "same bytes" : "wins", "win"];
      tiles.push(tile(label, s, map.sources[s]?.sha256, sourceBuf(s), cls));
    }
    for (const s of r.tied ?? [])
      tiles.push(tile("tie", s, map.sources[s]?.sha256, sourceBuf(s), "bad"));
    for (const x of r.shadowed ?? [])
      tiles.push(
        tile("shadowed", x.source, map.sources[x.source]?.sha256, sourceBuf(x.source), "shd"),
      );
    return `<div class="strip">${tiles.join("")}</div>`;
  };
  const changedWinner = new Map(run.overrides.changed.map((x) => [x.output, x.was]));
  // What an edit to the winner or an input also reaches; possible changes (ties) and shadowed uses kept apart.
  // Long lists stop at REACH_ITEMS and name the query that lists them all.
  const index = impactIndex(map);
  const lookup = (what) => `<code>source-trace.mjs query --out DIR ${esc(shellQuote(what))}</code>`;
  const items = (ids, s) =>
    ids.length > REACH_ITEMS
      ? `${ids
          .slice(0, REACH_ITEMS)
          .map((x) => `<code>${esc(x)}</code>`)
          .join(", ")} and ${fmt(ids.length - REACH_ITEMS)} more: ${lookup(s)}`
      : ids.map((x) => `<code>${esc(x)}</code>`).join(", ");
  const reach = (id, r) => {
    const srcs = [...(r.winner ? [r.winner.source] : []), ...(r.inputs ?? [])].filter(
      (s) => !map.sources[s]?.missing,
    );
    const lines = srcs.slice(0, REACH_SOURCES).flatMap((s) => {
      const x = index.get(s);
      const others = x.changes.filter((o) => o !== id);
      const out = [
        others.length
          ? `An edit to <code>${esc(s)}</code> also changes: ${items(others, s)}`
          : `An edit to <code>${esc(s)}</code> changes no other output`,
      ];
      if (x.mayChange.length)
        out.push(`may change (a tie the mapping does not settle): ${items(x.mayChange, s)}`);
      if (x.shadowedIn.length) out.push(`shadowed, so not visible, in: ${items(x.shadowedIn, s)}`);
      return out;
    });
    if (srcs.length > REACH_SOURCES)
      lines.push(`and ${fmt(srcs.length - REACH_SOURCES)} more sources: ${lookup(id)}`);
    return lines.map((l) => `<p class="reach">${l}</p>`).join("");
  };
  const row = (id, r, msgs, withStrip) =>
    `<article class="row"><h3><code>${esc(id)}</code> <span class="chip ${r.status}">${r.status}</span></h3>` +
    msgs.map((m) => `<p class="msg">${esc(m)}</p>`).join("") +
    (r.status === "unknown" ? "" : reach(id, r)) +
    (withStrip ? strip(id, r) : "") +
    `</article>`;
  // Rows are rendered (and their previews decoded) only for the ones shown.
  const section = (title, hint, rows, open = true) => {
    if (!rows.length) return "";
    const more =
      rows.length > SECTION_ROWS
        ? `<p class="more">and ${fmt(rows.length - SECTION_ROWS)} more in provenance.json</p>`
        : "";
    const head = `<h2>${title} <span class="n">${fmt(rows.length)}</span></h2>`;
    const body = `<p class="hint">${hint}</p>${rows
      .slice(0, SECTION_ROWS)
      .map((f) => (typeof f === "function" ? f() : f))
      .join("")}${more}`;
    return open
      ? `<section>${head}${body}</section>`
      : `<section><details><summary>${head}</summary>${body}</details></section>`;
  };
  // Each output shows once, in the first section that fits it, with every message that applies to it.
  const all = Object.entries(map.outputs);
  const groups = {
    edited: [],
    conflicts: [],
    unknown: [],
    overrides: [],
    byBytes: [],
    routine: [],
  };
  for (const [id, r] of all) {
    const msgs = [];
    if (r.changedWithoutSource) {
      msgs.push(
        `built as ${short(r.changedWithoutSource.was)}, now ${short(r.sha256)}; its sources and mapping did not change`,
      );
    }
    if (r.reason) msgs.push(r.reason);
    msgs.push(...(r.conflicts ?? []));
    if (changedWinner.has(id))
      msgs.push(`the winner changed since the last record: was ${changedWinner.get(id)}`);
    const group = r.changedWithoutSource
      ? "edited"
      : r.conflicts
        ? "conflicts"
        : r.status === "unknown"
          ? "unknown"
          : r.shadowed?.length
            ? "overrides"
            : r.via === "identical bytes"
              ? "byBytes"
              : r.via === "mapping"
                ? "routine"
                : undefined;
    if (group) groups[group].push(() => row(id, r, msgs, r.via !== undefined));
  }
  const gone = run.overrides.gone.map(
    (x) =>
      `<p class="msg"><code>${esc(x.output)}</code>: no longer shadows anything (was won by ${esc(x.was)})</p>`,
  );
  const problems = map.problems.map(
    (p) => `<p class="msg"><code>${esc(p.output)}</code>: ${esc(p.detail)}</p>`,
  );
  const c = counts(map);
  const since = first
    ? "first record: nothing to compare with yet"
    : `since the last record: ${run.added} new, ${run.removed} gone, ${run.changed} changed`;
  const empty = all.length ? "" : `<p class="empty">No outputs: the outputs folder is empty.</p>`;
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Source trace</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--slot:#f0f0f0;--warn:#b45309;--bad:#b91c1c;--ok:#15803d;--win:#1d4ed8}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--slot:#222;--warn:#f59e0b;--bad:#f87171;--ok:#4ade80;--win:#93c5fd}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:20px 0 2px}h3{font-size:14px;font-weight:600;margin:0 0 4px;overflow-wrap:anywhere}
.sum,.hint,.meta,.lbl,.more,.n{color:var(--muted)}.sum{margin:0;font-size:13px}.hint{margin:0 0 8px;font-size:13px}
.row{border-top:1px solid var(--line);padding:10px 0}.msg{margin:2px 0;overflow-wrap:anywhere}
.chip{font-size:12px;font-weight:600;padding:1px 6px;border-radius:4px;border:1px solid currentColor}
.chip.unknown,.chip.conflict{color:var(--bad)}.chip.traced{color:var(--ok)}.chip.archive{color:var(--muted)}
.strip{display:flex;flex-wrap:wrap;gap:12px;margin-top:6px}
.tile{margin:0;width:150px}.lbl{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.03em}
.win .lbl{color:var(--win)}.bad .lbl{color:var(--bad)}.exp .lbl{color:var(--warn)}
.pic{width:${THUMB_BOX}px;height:${THUMB_BOX}px;display:flex;align-items:center;justify-content:center;border:1px solid var(--line);
background:repeating-conic-gradient(var(--slot) 0 25%,transparent 0 50%) 0 0/12px 12px}
.shd .pic{border-style:dashed}.px{image-rendering:pixelated}
.reach{margin:2px 0;font-size:13px;color:var(--muted);overflow-wrap:anywhere}
summary{cursor:pointer;margin-top:20px}summary h2{display:inline}
.noimg{font-size:12px;color:var(--muted)}
figcaption{display:flex;flex-direction:column;font-size:12px;margin-top:2px}figcaption code{overflow-wrap:anywhere}
code{font-size:12px}.empty{color:var(--muted);margin-top:16px}
</style></head><body>
<h1>Source trace</h1>
<p class="sum">${fmt(all.length)} outputs · ${c.traced} traced · ${c.unknown} unknown · ${c.conflict} conflict · ${c.archive} archives · ${esc(since)}${note ? ` · ${esc(note)}` : ""}</p>
<p class="sum">Look one up: <code>source-trace.mjs query --out DIR PATH-OR-HASH</code></p>
${empty}${section("Changed without a source change", "Hand edit or nondeterministic build: the output's bytes changed, its sources and mapping did not. A rebuild would replace this change.", groups.edited)}
${section("Conflicts", "The mapping does not settle the winner, or the output's bytes are not the winner's.", groups.conflicts)}
${section("Unknown", "No clear match: no source is guessed.", groups.unknown)}
${section("Overrides", "Several sources write the output; the highest priority wins. An edit to a shadowed source does not show.", groups.overrides)}
${section("Matched by identical bytes", "No mapping entry: exactly one source holds the same bytes. Add the pair to the mapping to confirm it.", groups.byBytes)}
${section("Traced by the mapping", "Settled matches: one winner (or every input) exists and nothing above applies.", groups.routine, false)}
${section("Overrides gone", "Outputs that had shadowed sources at the last record and have none now.", gone)}
${section("Problems", "Mapped outputs that do not exist, and archives or entries that could not be read.", problems)}
</body></html>
`;
  return { html };
}

const USAGE = `usage:
  source-trace.mjs record --sources DIR --outputs DIR --map FILE|- --out DIR
  source-trace.mjs query --out DIR [--json] OUTPUT|SOURCE|HASH`;

export function main(argv) {
  const [command, ...rest] = argv;
  if (command === "record") {
    const { values, positionals } = NodeUtil.parseArgs({
      args: rest,
      allowPositionals: true,
      options: Object.fromEntries(
        ["sources", "outputs", "map", "out"].map((k) => [k, { type: "string" }]),
      ),
    });
    if (positionals.length || !values.sources || !values.outputs || !values.map || !values.out) {
      throw new InputError(USAGE);
    }
    const result = record({ ...values, mapping: loadMapping(values.map) });
    return recordLines(result);
  }
  if (command === "query") {
    const { values, positionals } = NodeUtil.parseArgs({
      args: rest,
      allowPositionals: true,
      options: { out: { type: "string" }, json: { type: "boolean" } },
    });
    if (positionals.length !== 1 || !values.out) throw new InputError(USAGE);
    const answers = query({ out: values.out, what: positionals[0] });
    return values.json ? [JSON.stringify(answers, null, 2)] : queryLines(answers);
  }
  throw new InputError(USAGE);
}

if (
  process.argv[1] &&
  NodePath.resolve(process.argv[1]) === NodeURL.fileURLToPath(import.meta.url)
) {
  try {
    for (const line of main(process.argv.slice(2))) console.log(line);
  } catch (e) {
    if (e instanceof NotFound) {
      console.error(`source-trace: ${e.message}`);
      process.exit(1);
    }
    if (
      e instanceof InputError ||
      e instanceof SyntaxError ||
      e?.code?.startsWith?.("ERR_PARSE_ARGS")
    ) {
      console.error(`source-trace: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
