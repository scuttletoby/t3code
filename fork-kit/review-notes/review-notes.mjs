#!/usr/bin/env node
// review-notes: keep and change requests bound to the exact bytes of a captured view, carried to its next version as
// "on the previous version: check". Reads a matched-views evidence folder (its report.json and thumbnails);
// notes live in a sidecar JSON file beside that folder. Node's standard library only, CPU only (README.md).
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng, readPngSize } from "../matched-views/lib/png.mjs";
import {
  InputError,
  SIDES,
  downscale,
  esc,
  readJson,
  sha256,
  writeAtomic,
} from "../matched-views/matched-views.mjs";

export const KINDS = ["keep", "change"];
export const DESTINATIONS = ["private", "shareable"];
const NOTES_VERSION = 1;
// A crop is shown at most this many CSS pixels on its longest side, and small regions are enlarged towards
// CROP_TARGET (whole steps, pixelated) so a few pixels stay visible.
const CROP_MAX = 480;
const CROP_TARGET = 240;
const HASH_RE = /^[0-9a-f]{64}$/;
const LOCK_STALE_MS = 30_000;
const LOCK_WAIT_MS = 5_000;

const nonEmpty = (v) => typeof v === "string" && v.trim() !== "";
const wholeFrom = (v, min) => Number.isInteger(v) && v >= min;
const short = (hash) => hash.slice(0, 10);
const fmtSeconds = (s) => `${Math.floor(s / 60)}:${(s % 60).toFixed(1).padStart(4, "0")}`;

// The notes file sits beside the evidence folder, so the compares of later versions (sibling folders) share it.
export const notesPathFor = (evidence) =>
  NodePath.join(NodePath.dirname(NodePath.resolve(evidence)), "review-notes.json");

function checkRegion(r, what) {
  if (!r || !wholeFrom(r.x, 0) || !wholeFrom(r.y, 0) || !wholeFrom(r.w, 1) || !wholeFrom(r.h, 1)) {
    throw new InputError(`${what}: region needs whole numbers x, y from 0 and w, h above 0`);
  }
}

function checkInterval(t, what) {
  const ok = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  if (!t || !ok(t.from) || !ok(t.to) || t.to <= t.from) {
    throw new InputError(`${what}: interval needs seconds from >= 0 and to above from`);
  }
}

function checkNote(n, what) {
  if (!n || typeof n !== "object") throw new InputError(`${what}: not an object`);
  if (!nonEmpty(n.id) || !nonEmpty(n.view)) throw new InputError(`${what}: needs an id and a view`);
  if (!HASH_RE.test(n.sha256 ?? "")) throw new InputError(`${what}: sha256 must be 64 hex digits`);
  if (!KINDS.includes(n.kind)) throw new InputError(`${what}: kind must be keep or change`);
  if (!DESTINATIONS.includes(n.destination)) {
    throw new InputError(`${what}: destination must be private or shareable`);
  }
  if (!nonEmpty(n.text) || !nonEmpty(n.author))
    throw new InputError(`${what}: needs a text and an author`);
  if (!nonEmpty(n.at) || !nonEmpty(n.version)) {
    throw new InputError(`${what}: needs an at (ISO time) and a version`);
  }
  if (n.parent !== undefined && !HASH_RE.test(n.parent)) {
    throw new InputError(`${what}: parent must be 64 hex digits`);
  }
  if ((n.region === undefined) === (n.interval === undefined)) {
    throw new InputError(`${what}: needs a region or an interval (one of them)`);
  }
  if (n.region !== undefined) checkRegion(n.region, what);
  if (n.interval !== undefined) checkInterval(n.interval, what);
}

// Missing or blank: no notes yet. Anything else that does not read as notes is refused and left as it is, so a
// half-edited file is never replaced by a shorter one. So is a file of a later format than this tool writes: an add
// would otherwise rewrite it as version 1 and drop what it does not know.
function loadDoc(file) {
  let text;
  try {
    text = NodeFS.readFileSync(file, "utf8");
  } catch (e) {
    if (e.code === "ENOENT") return { notes: [] };
    throw new InputError(`notes file ${file}: cannot be read (${e.code ?? e.message})`);
  }
  if (!text.trim()) return { notes: [] };
  let doc;
  try {
    doc = JSON.parse(text);
  } catch {
    throw new InputError(`notes file ${file}: not JSON (left as it is)`);
  }
  if (!doc || typeof doc !== "object" || !Array.isArray(doc.notes)) {
    throw new InputError(`notes file ${file}: needs a "notes" list (left as it is)`);
  }
  if (doc.version !== undefined && !(Number.isInteger(doc.version) && doc.version >= 1)) {
    throw new InputError(
      `notes file ${file}: version must be a whole number from 1 (left as it is)`,
    );
  }
  if ((doc.version ?? 1) > NOTES_VERSION) {
    throw new InputError(
      `notes file ${file}: format version ${doc.version} is newer than this tool reads (${NOTES_VERSION}); ` +
        "update the fork checkout (left as it is)",
    );
  }
  doc.notes.forEach((n, i) => checkNote(n, `notes file ${file}: note ${i + 1}`));
  return doc;
}

export const loadNotes = (file) => loadDoc(file).notes;

// One writer at a time: a lock file next to the notes; a lock older than LOCK_STALE_MS was left by a stopped run.
function withLock(file, fn) {
  const lock = `${file}.lock`;
  const deadline = Date.now() + LOCK_WAIT_MS;
  for (;;) {
    try {
      NodeFS.writeFileSync(lock, String(process.pid), { flag: "wx" });
      break;
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
      let age;
      try {
        age = Date.now() - NodeFS.statSync(lock).mtimeMs;
      } catch {
        continue;
      }
      if (age > LOCK_STALE_MS) NodeFS.rmSync(lock, { force: true });
      else if (Date.now() > deadline) {
        throw new InputError(`notes file ${file}: another run is writing it (${lock}); try again`);
      } else Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
    }
  }
  try {
    return fn();
  } finally {
    NodeFS.rmSync(lock, { force: true });
  }
}

function readReport(evidence) {
  const report = readJson(NodePath.join(evidence, "report.json"), "report");
  if (report?.tool !== "matched-views" || !Array.isArray(report.views)) {
    throw new InputError(`${evidence}: report.json is not a matched-views report`);
  }
  return report;
}

const versionOf = (file) => NodePath.basename(NodePath.dirname(file));

// The media a new note binds to: a view's side from the last compare (its bytes checked again), or any file.
function mediaFor(opts) {
  if (opts.file) {
    const file = NodePath.resolve(opts.file);
    let buf;
    try {
      buf = NodeFS.readFileSync(file);
    } catch (e) {
      throw new InputError(`file ${file}: cannot be read (${e.code ?? e.message})`);
    }
    const media = { sha256: sha256(buf), version: opts.version ?? versionOf(file) };
    if (opts.region) {
      try {
        Object.assign(media, readPngSize(buf));
      } catch {
        throw new InputError(`file ${file}: a region needs a PNG capture`);
      }
    }
    return media;
  }
  if (!opts.evidence) throw new InputError("a note needs --evidence DIR (or --file PATH)");
  const row = readReport(NodePath.resolve(opts.evidence)).views.find((v) => v.name === opts.view);
  if (!row) throw new InputError(`view ${opts.view} is not in the last compare`);
  const side = opts.side ?? "after";
  if (!SIDES.includes(side)) throw new InputError("side must be before or after");
  const info = row[side];
  if (!info || info.missing) throw new InputError(`view ${opts.view} has no ${side} file`);
  if (info.error) throw new InputError(`view ${opts.view} ${side}: ${info.error}`);
  let buf;
  try {
    buf = NodeFS.readFileSync(info.file);
  } catch (e) {
    throw new InputError(`${info.file}: cannot be read (${e.code ?? e.message})`);
  }
  if (sha256(buf) !== info.sha256) {
    throw new InputError(`${info.file} changed since the last compare: run compare again`);
  }
  const other = row[side === "after" ? "before" : "after"];
  const parent =
    side === "after" && other?.sha256 && other.sha256 !== info.sha256 ? other.sha256 : undefined;
  return {
    sha256: info.sha256,
    width: info.width,
    height: info.height,
    version: opts.version ?? versionOf(info.file),
    parent: opts.parent ?? parent,
  };
}

// Adds one note, bound to the content hash of the media it was made on. The same note again (same view, bytes,
// place, kind, text and author) is not added twice: { added: false } and the file is not rewritten.
export function add(opts) {
  const { view, kind, text, author, region, interval } = opts;
  const destination = opts.destination ?? "private";
  if (!nonEmpty(view)) throw new InputError("a note needs a view");
  if (!KINDS.includes(kind)) throw new InputError("kind must be keep or change");
  if (!DESTINATIONS.includes(destination)) {
    throw new InputError("destination must be private or shareable");
  }
  if (!nonEmpty(text) || !nonEmpty(author))
    throw new InputError("a note needs a text and an author");
  if ((region === undefined) === (interval === undefined)) {
    throw new InputError("a note needs a region (--x --y --w --h) or an interval (--from --to)");
  }
  if (region) checkRegion(region, "note");
  if (interval) checkInterval(interval, "note");
  if (opts.parent !== undefined && !HASH_RE.test(opts.parent)) {
    throw new InputError("parent must be a SHA-256 (64 hex digits)");
  }
  if (!opts.notes && !opts.evidence)
    throw new InputError("a note made on --file needs --notes FILE");
  const notesFile = NodePath.resolve(opts.notes ?? notesPathFor(opts.evidence));
  const media = mediaFor(opts);
  if (region && (region.x + region.w > media.width || region.y + region.h > media.height)) {
    throw new InputError(
      `region ${region.x},${region.y} ${region.w}x${region.h} is outside the capture (${media.width}x${media.height})`,
    );
  }
  const id = sha256(
    Buffer.from(
      JSON.stringify([view, media.sha256, region ?? null, interval ?? null, kind, text, author]),
    ),
  ).slice(0, 16);
  const note = {
    id,
    view,
    sha256: media.sha256,
    version: media.version,
    ...(media.parent ? { parent: media.parent } : {}),
    ...(region ? { region: { x: region.x, y: region.y, w: region.w, h: region.h } } : {}),
    ...(interval ? { interval: { from: interval.from, to: interval.to } } : {}),
    kind,
    text,
    author,
    at: opts.at ?? new Date().toISOString(),
    destination,
  };
  return withLock(notesFile, () => {
    const doc = loadDoc(notesFile);
    const notes = doc.notes;
    const existing = notes.find((n) => n.id === id);
    // The id leaves the destination out, so the same note asked for again with another --destination is that note:
    // refused, never changed by an add (and never silently kept as it was).
    if (existing && opts.destination !== undefined && existing.destination !== destination) {
      throw new InputError(
        `already noted ${existing.id} as ${existing.destination}; add does not change a note's destination: ` +
          `edit "destination" in ${notesFile}`,
      );
    }
    if (existing) return { note: existing, added: false, file: notesFile };
    notes.push(note);
    writeAtomic(
      notesFile,
      `${JSON.stringify({ ...doc, tool: "review-notes", version: NOTES_VERSION, notes }, null, 2)}\n`,
    );
    return { note, added: true, file: notesFile };
  });
}

// A region's native pixels: `pixels` (SHA-256 of the RGBA) in the JSON, the PNG for the page kept off the record.
function cropOf(img, { x, y, w, h }) {
  const data = new Uint8Array(w * h * 4);
  for (let r = 0; r < h; r++) {
    const from = ((y + r) * img.width + x) * 4;
    data.set(img.data.subarray(from, from + w * 4), r * w * 4);
  }
  const k = Math.min(
    CROP_MAX / Math.max(w, h),
    Math.max(1, Math.floor(CROP_TARGET / Math.max(w, h))),
  );
  const shown =
    k < 1
      ? downscale(
          { width: w, height: h, data },
          Math.max(1, Math.round(w * k)),
          Math.max(1, Math.round(h * k)),
        )
      : { width: w, height: h, data };
  const crop = { x, y, w, h, pixels: sha256(data) };
  Object.defineProperty(crop, "page", {
    value: {
      src: `data:image/png;base64,${encodePng(shown).toString("base64")}`,
      width: Math.round(w * k),
      height: Math.round(h * k),
      percent: Math.round(k * 100),
      native: `${w}×${h}`,
    },
    enumerable: false,
  });
  return crop;
}

const STATE_LABEL = {
  current: "On this version",
  carried: "On the previous version: check",
  "carried-flagged": "On the previous version: check (region not moved)",
  "carried-alone": "On the previous version: no new version to check",
  "file-changed": "File changed since the compare",
  "other-version": "On another version, not in this comparison",
};

// Where one note stands against the last compare of its view. It is matched by content hash only, never by name.
function place(note, row, image) {
  const [a, b] = [row.before ?? {}, row.after ?? {}];
  const out = { ...note };
  const usable = (s) => !s.missing && !s.error && s.sha256;
  const need = [];
  if (usable(a) && note.sha256 === a.sha256 && !(usable(b) && b.sha256 === a.sha256)) {
    need.push(["previous", a]);
    if (!usable(b)) {
      out.state = b.missing ? "carried-alone" : "carried-flagged";
      out.flag = b.missing
        ? "no new version of this view in this comparison"
        : `the new version cannot be read (${b.error}); the region is not moved`;
    } else if (row.status === "mismatch") {
      out.state = "carried-flagged";
      out.flag =
        `${(row.mismatch ?? []).join("+")}: previous ${a.width}x${a.height}, new ${b.width}x${b.height}; ` +
        "the region is not moved: find the spot by eye";
    } else {
      out.state = "carried";
      need.push(["current", b]);
    }
  } else if (usable(b) && note.sha256 === b.sha256) {
    out.state = "current";
    need.push(["current", b]);
  } else {
    out.state = "other-version";
    out.flag = `made on ${note.version} (${short(note.sha256)}), which is not in this comparison`;
    return out;
  }
  if (!note.region) return out;
  const crops = {};
  for (const [key, side] of need) {
    const img = image(side);
    if (img.changed) {
      out.state = "file-changed";
      out.flag = `${NodePath.basename(side.file)} (${versionOf(side.file)}) changed since the last compare: run compare again`;
      return out;
    }
    if (img.error) {
      // The compared bytes, but they cannot be decoded here (for example over the pixel limit): a rerun would not
      // help, so the note keeps its place and shows no crops.
      out.flag = `${NodePath.basename(side.file)} (${versionOf(side.file)}) cannot be decoded (${img.error}); no crops`;
      return out;
    }
    const r = note.region;
    if (r.x + r.w > img.width || r.y + r.h > img.height) continue;
    crops[key] = cropOf(img, r);
  }
  out.crops = crops;
  return out;
}

// Reads the last compare and the notes, places each note on its view by content hash and writes review.json and
// review.html into the evidence folder (review-shareable.* with only the shareable notes). The same inputs write the
// same bytes again.
export function review({ evidence, notes: notesFile, shareable = false }) {
  evidence = NodePath.resolve(evidence);
  notesFile = NodePath.resolve(notesFile ?? notesPathFor(evidence));
  const report = readReport(evidence);
  const allNotes = loadNotes(notesFile);
  const notes = shareable ? allNotes.filter((n) => n.destination === "shareable") : allNotes;

  // The bytes now under a compared path, decoded once: the image, { changed } when they are no longer the compared
  // ones (or gone), or { error } when they are the compared bytes but do not decode.
  const images = new Map();
  const image = (side) => {
    const key = `${side.file}\0${side.sha256}`;
    if (!images.has(key)) {
      let buf = null;
      try {
        buf = NodeFS.readFileSync(side.file);
      } catch {
        buf = null;
      }
      let img;
      if (!buf || sha256(buf) !== side.sha256) img = { changed: true };
      else {
        try {
          img = decodePng(buf);
        } catch (e) {
          img = { error: e.message };
        }
      }
      images.set(key, img);
    }
    return images.get(key);
  };

  const byView = new Map();
  for (const n of notes) byView.set(n.view, [...(byView.get(n.view) ?? []), n]);
  const sideSummary = (s) =>
    !s || s.missing
      ? null
      : s.error
        ? { version: versionOf(s.file), sha256: s.sha256, error: s.error }
        : { version: versionOf(s.file), sha256: s.sha256, width: s.width, height: s.height };
  const views = report.views.map((row) => ({
    name: row.name,
    status: row.status,
    ...(row.mismatch ? { mismatch: row.mismatch } : {}),
    previous: sideSummary(row.before),
    current: sideSummary(row.after),
    notes: (byView.get(row.name) ?? []).map((n) => place(n, row, image)),
  }));
  const compared = new Set(report.views.map((v) => v.name));
  const elsewhere = notes.filter((n) => !compared.has(n.view));
  const counts = {};
  for (const v of views) for (const n of v.notes) counts[n.state] = (counts[n.state] ?? 0) + 1;
  if (elsewhere.length) counts.elsewhere = elsewhere.length;

  const result = {
    tool: "review-notes",
    version: NOTES_VERSION,
    shareable,
    notes: notes.length,
    ...(shareable ? {} : { privateNotes: notes.filter((n) => n.destination === "private").length }),
    counts,
    views,
    elsewhere,
  };
  const html = renderPage(result, report, evidence);
  const base = shareable ? "review-shareable" : "review";
  const files = {
    html: NodePath.join(evidence, `${base}.html`),
    json: NodePath.join(evidence, `${base}.json`),
  };
  writeAtomic(files.json, `${JSON.stringify(result, null, 2)}\n`);
  writeAtomic(files.html, html);
  return {
    review: result,
    html,
    files,
    leftOut: allNotes.length - notes.length,
  };
}

const kindLabel = (k) => (k === "keep" ? "Keep" : "Change");
const where = (n) =>
  n.region
    ? `region ${n.region.x},${n.region.y} ${n.region.w}×${n.region.h}`
    : `${fmtSeconds(n.interval.from)}–${fmtSeconds(n.interval.to)}`;

function renderPage(result, report, evidence) {
  let flips = 0;
  // Two versions side by side; at phone width one at a time, full-width, switched at the same spot.
  const flip = (left, right, checked = "previous") => {
    const id = `f${++flips}`;
    const radio = (which, label) =>
      `<input type="radio" name="${id}" id="${id}-${which}" class="t-${which}"${checked === which ? " checked" : ""}>` +
      `<label for="${id}-${which}">${label}</label>`;
    return (
      `<div class="flip">${radio("previous", "Previous")}${radio("current", "This version")}` +
      `<div class="vers"><figure class="v-previous">${left}</figure><figure class="v-current">${right}</figure></div></div>`
    );
  };
  const thumb = (side, info, boxes, label) => {
    if (!side || side.missing)
      return `<figcaption>${label}</figcaption><div class="slot">no file</div>`;
    if (side.error || !side.thumb) {
      return `<figcaption>${label}</figcaption><div class="slot">unreadable</div>`;
    }
    let src;
    try {
      src = `data:image/png;base64,${NodeFS.readFileSync(NodePath.join(evidence, side.thumb.file)).toString("base64")}`;
    } catch {
      return `<figcaption>${label}</figcaption><div class="slot">thumbnail missing: run compare again</div>`;
    }
    const t = side.thumb;
    const k = t.width / side.width;
    // Boxes that start at the same spot share one badge listing every number, so no number hides another.
    const badges = new Map();
    for (const { n, r } of boxes) {
      const at = `${r.x},${r.y}`;
      badges.set(at, [...(badges.get(at) ?? []), n]);
    }
    const marks = boxes
      .map(({ n, r, dashed }) => {
        const nums = badges.get(`${r.x},${r.y}`);
        const badge = nums[0] === n ? `<b>${nums.join(", ")}</b>` : "";
        return (
          `<span class="pin${dashed ? " same" : ""}" style="left:${((r.x * k * 100) / t.width).toFixed(2)}%;top:${((r.y * k * 100) / t.height).toFixed(2)}%;` +
          `width:${((Math.max(2, r.w * k) * 100) / t.width).toFixed(2)}%;height:${((Math.max(2, r.h * k) * 100) / t.height).toFixed(2)}%">${badge}</span>`
        );
      })
      .join("");
    return (
      `<figcaption>${label} · ${esc(info.version)} · ${short(info.sha256)} · ${info.width}×${info.height}</figcaption>` +
      `<div class="frame"><img src="${src}" width="${t.width}" height="${t.height}" alt="">${marks}</div>`
    );
  };
  // The caption gives the crop's native size; the scale is only stated where the page keeps it (wide screens): at
  // phone width every crop is fitted to the width, and the caption says so instead.
  const cropFig = (crop, label) =>
    crop
      ? `<figcaption>${label} · ${crop.page.native} px` +
        (crop.page.percent === 100
          ? ""
          : `<span class="scale"> · shown at ${crop.page.percent}%</span>`) +
        `<span class="fit"> · fit to width</span></figcaption>` +
        `<img class="crop${crop.page.percent > 100 ? " px" : ""}" src="${crop.page.src}" width="${crop.page.width}" height="${crop.page.height}" alt="">`
      : `<figcaption>${label}</figcaption><div class="slot">not shown</div>`;
  const noteItem = (n, i, previousLabel) => {
    const crops = n.crops ?? {};
    const pair =
      n.crops && (crops.previous || crops.current)
        ? n.state === "current"
          ? `<figure class="solo">${cropFig(crops.current, "This version")}</figure>`
          : crops.current
            ? flip(cropFig(crops.previous, previousLabel), cropFig(crops.current, "This version"))
            : `<figure class="solo">${cropFig(crops.previous, previousLabel)}</figure>`
        : "";
    const time = n.at.replace("T", " ").replace(/:\d\d(\.\d+)?Z$/, " UTC");
    return (
      `<li class="note ${n.kind} ${n.state}"><div class="head"><span class="num">${i + 1}</span>` +
      `<span class="kind">${kindLabel(n.kind)}</span><span class="text">${esc(n.text)}</span></div>` +
      `<p class="state">${STATE_LABEL[n.state]}</p>${n.flag ? `<p class="flag">${esc(n.flag)}</p>` : ""}` +
      `<p class="meta">${esc(n.author)} · ${esc(time)} · <span class="dest ${n.destination}">${n.destination}</span> · ` +
      `${esc(n.version)} ${short(n.sha256)} · ${where(n)}</p>${pair}</li>`
    );
  };
  const body = result.views
    .map((v, vi) => {
      const row = report.views[vi];
      const boxes = { previous: [], current: [] };
      v.notes.forEach((n, i) => {
        if (!n.region || n.state === "other-version") return;
        const onPrev = row.before && !row.before.missing && n.sha256 === row.before.sha256;
        if (n.state === "current") boxes.current.push({ n: i + 1, r: n.region });
        else if (onPrev) boxes.previous.push({ n: i + 1, r: n.region });
        if (n.state === "carried") boxes.current.push({ n: i + 1, r: n.region, dashed: true });
      });
      const same = v.status === "identical";
      const pair = same
        ? `<figure class="solo">${thumb(row.after, v.current, boxes.current, "Unchanged")}</figure>`
        : flip(
            thumb(row.before, v.previous, boxes.previous, "Previous"),
            thumb(row.after, v.current, boxes.current, "This version"),
          );
      const flag = v.mismatch
        ? `<p class="flag">${esc(v.mismatch.join("+"))}: the versions do not line up</p>`
        : "";
      const legend = boxes.current.some((b) => b.dashed)
        ? `<p class="legend">Dashed box on this version: where a note made on the previous version was; check that spot.</p>`
        : "";
      const list = v.notes.length
        ? `<ol class="notes">${v.notes.map((n, i) => noteItem(n, i, `Previous · ${n.version}`)).join("")}</ol>`
        : `<p class="none">No notes on this view.</p>`;
      return `<section class="view"><h2>${esc(v.name)} <span class="status">${esc(v.status)}</span></h2>${flag}${pair}${legend}${list}</section>`;
    })
    .join("\n");
  const elsewhere = result.elsewhere.length
    ? `<section class="view"><h2>Notes on views not in this comparison</h2><ol class="notes">${result.elsewhere
        .map((n, i) =>
          noteItem({ ...n, state: "other-version", flag: `view ${n.view}` }, i, "Previous"),
        )
        .join("")}</ol></section>`
    : "";
  const scope = result.shareable
    ? `<p class="banner share">Shareable export: only notes marked shareable.</p>`
    : result.privateNotes
      ? `<p class="banner private">Includes ${result.privateNotes} private note${result.privateNotes === 1 ? "" : "s"}: do not share this page. ` +
        `<code>review --shareable</code> writes one to share.</p>`
      : "";
  // An export says nothing about the notes it leaves out, and authoring help stays on the private page.
  const empty = result.notes
    ? ""
    : result.shareable
      ? `<p class="none">No shareable notes in this export.</p>`
      : `<p class="none">No notes yet. Add one with <code>review-notes.mjs add</code> ` +
        `(private unless <code>--destination shareable</code>).</p>`;
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Review notes</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--slot:#f0f0f0;--keep:#15803d;--change:#b45309;--pin:#e0245e;--pin-fg:#fff;--warn:#b45309;--bad:#b91c1c;--chip:#ececec}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--slot:#222;--keep:#4ade80;--change:#f59e0b;--pin:#ff5c8a;--pin-fg:#161616;--warn:#f59e0b;--bad:#f87171;--chip:#2a2a2a}}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;overflow-wrap:anywhere}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:0 0 6px}
.sum,.meta,figcaption,.none{color:var(--muted)}.sum{margin:0 0 12px;font-size:13px}
.banner{margin:0 0 12px;padding:6px 10px;border-radius:6px;font-size:13px;border:1px solid currentColor}
.banner.private{color:var(--bad)}.banner.share{color:var(--keep)}
.view{border-top:1px solid var(--line);padding:12px 0}
.status{font-size:12px;font-weight:600;padding:1px 6px;border-radius:4px;border:1px solid currentColor;color:var(--muted)}
.flag{color:var(--warn);margin:2px 0}
figure{margin:0;min-width:0}figcaption{font-size:12px;margin:0 0 4px;overflow-wrap:anywhere}
.flip>input{position:absolute;opacity:0;pointer-events:none}.flip>label{display:none}
.vers{display:flex;flex-wrap:wrap;gap:16px;margin-top:8px}
.frame{position:relative;display:inline-block;line-height:0;border:1px solid var(--line);max-width:100%}
.frame img{max-width:100%;height:auto}
.pin{position:absolute;outline:2px solid var(--pin);pointer-events:none}.pin.same{outline-style:dashed}
.pin b{position:absolute;left:-2px;top:-18px;font:600 11px/16px system-ui;background:var(--pin);color:var(--pin-fg);padding:0 4px;border-radius:3px;white-space:nowrap}
.legend{font-size:12px;color:var(--muted);margin:6px 0 0}
.slot{width:160px;height:96px;border:2px dashed var(--line);background:var(--slot);display:flex;align-items:center;justify-content:center;color:var(--bad);font-size:12px;text-align:center;padding:4px}
.notes{list-style:none;padding:0;margin:12px 0 0;display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
.note{border:1px solid var(--line);border-left:4px solid var(--keep);border-radius:6px;padding:8px 10px;min-width:0}
.note.change{border-left-color:var(--change)}
.head{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}.head>*{min-width:0}
.num{font-weight:700;color:var(--pin)}
.kind{font-size:12px;font-weight:700;text-transform:uppercase;color:var(--keep)}.change .kind{color:var(--change)}
.text{font-weight:600}
.state{margin:4px 0 0;font-weight:600}.carried .state,.carried-flagged .state,.carried-alone .state{color:var(--warn)}
.file-changed .state,.other-version .state{color:var(--bad)}
.meta{font-size:12px;margin:2px 0 0}
.dest{padding:0 5px;border-radius:3px;background:var(--chip)}.dest.private{color:var(--bad)}
img.crop{border:1px solid var(--line);max-width:100%;height:auto}img.crop.px{image-rendering:pixelated}
.solo{margin-top:8px}.fit{display:none}
code{font-size:12px}
@media (max-width:640px){
.flip{margin-top:8px}
.flip>label{display:inline-block;padding:4px 12px;border:1px solid var(--line);font-size:13px;cursor:pointer}
.flip>label:first-of-type{border-radius:6px 0 0 6px}.flip>label:last-of-type{border-radius:0 6px 6px 0;margin-left:-1px}
.t-previous:checked+label,.t-current:checked+label{background:var(--fg);color:var(--bg);border-color:var(--fg)}
.flip>input:focus-visible+label{outline:2px solid var(--pin);outline-offset:2px}
.vers figure{display:none;width:100%}
.t-previous:checked~.vers .v-previous,.t-current:checked~.vers .v-current{display:block}
.vers .frame,.vers .frame img,img.crop{width:100%}
.scale{display:none}.fit{display:inline}
}
</style></head><body>
<h1>Review notes</h1>
<p class="sum">${esc(NodePath.basename(report.before))} → ${esc(NodePath.basename(report.after))} · ${result.views.length} views · ${result.notes} notes · notes stay on the bytes they were made on (content hash)</p>
${scope}${empty}${body}
${elsewhere}
</body></html>
`;
}

export function summaryLine(out) {
  const order = [
    "current",
    "carried",
    "carried-flagged",
    "carried-alone",
    "file-changed",
    "other-version",
    "elsewhere",
  ];
  const parts = order
    .filter((k) => out.review.counts[k])
    .map((k) => `${out.review.counts[k]} ${k}`);
  const left = out.leftOut ? `; ${out.leftOut} private left out` : "";
  return [
    `review-notes: ${out.review.notes} notes on ${out.review.views.length} views${parts.length ? ` (${parts.join(", ")})` : ""}${left}`,
    `page: ${out.files.html}`,
  ];
}

const USAGE = `usage:
  review-notes.mjs add --evidence DIR [--notes FILE] --view NAME [--side before|after] --kind keep|change
                       --text TEXT --author NAME (--x X --y Y --w W --h H | --from S --to S)
                       [--destination private|shareable] [--version LABEL] [--parent SHA256]
  review-notes.mjs add --file PATH --notes FILE --view NAME ...   (a note on any media, e.g. a recording)
  review-notes.mjs review --evidence DIR [--notes FILE] [--shareable]`;

export function main(argv) {
  const [command, ...rest] = argv;
  if (command === "add") {
    const names = [
      "evidence",
      "notes",
      "file",
      "view",
      "side",
      "kind",
      "text",
      "author",
      "destination",
      "version",
      "parent",
    ];
    const nums = ["x", "y", "w", "h", "from", "to"];
    const { values } = NodeUtil.parseArgs({
      args: rest,
      options: Object.fromEntries([...names, ...nums].map((k) => [k, { type: "string" }])),
    });
    const num = (k) => (values[k] === undefined ? undefined : Number(values[k]));
    const hasRegion = ["x", "y", "w", "h"].some((k) => values[k] !== undefined);
    const hasInterval = ["from", "to"].some((k) => values[k] !== undefined);
    const res = add({
      ...Object.fromEntries(names.map((k) => [k, values[k]])),
      region: hasRegion ? { x: num("x"), y: num("y"), w: num("w"), h: num("h") } : undefined,
      interval: hasInterval ? { from: num("from"), to: num("to") } : undefined,
    });
    const n = res.note;
    return [
      `${res.added ? "added" : "already noted"} ${n.id}: ${n.kind} on ${n.view} ${n.version} (${short(n.sha256)}), ${n.destination}`,
      `notes: ${res.file}`,
    ];
  }
  if (command === "review") {
    const { values } = NodeUtil.parseArgs({
      args: rest,
      options: {
        evidence: { type: "string" },
        notes: { type: "string" },
        shareable: { type: "boolean" },
      },
    });
    if (!values.evidence) throw new InputError(USAGE);
    return summaryLine(
      review({ evidence: values.evidence, notes: values.notes, shareable: !!values.shareable }),
    );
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
    if (e instanceof InputError || e?.code?.startsWith?.("ERR_PARSE_ARGS")) {
      console.error(`review-notes: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
