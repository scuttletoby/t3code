#!/usr/bin/env node
// direction-board: one board record per visual decision (liked and rejected references, rough options, neighbours, the
// final) with images kept by content hash, receipts for paid generation, and one HTML board for T3's HTML preview:
// options at their final pixel size and beside their neighbours, options too alike flagged, a shareable copy without
// uncleared entries. Built on matched-views (hashes, thumbnails, the sheet); Node's standard library only (README.md).
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng, readPngSize } from "../matched-views/lib/png.mjs";
import {
  InputError,
  downscale,
  esc,
  readJson,
  sha256,
  thumbScale,
  writeAtomic,
} from "../matched-views/matched-views.mjs";

export { InputError };
export const ROLES = ["liked", "rejected", "option", "neighbour", "final"];
export const CLEARANCES = ["yes", "no", "unknown"];
export const GENERATED_LABEL = "generated: cannot prove layout or timing";

const BOARD_VERSION = 1;
// Bumped when a cached record or picture would come out different: older ones are then redone.
// 2: the perceptual hash puts each pixel over grey before averaging (1 averaged straight colour and alpha).
const CACHE_VERSION = 2;
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const HASH_RE = /^[0-9a-f]{64}$/;
const TEXT_FIELDS = ["label", "reason", "note", "source"];

const positiveInt = (v) => Number.isInteger(v) && v > 0;
const isText = (v) => typeof v === "string" && v.trim() !== "";
const fmt = (n) => Number(n).toLocaleString("en-US");
const short = (hash) => hash.slice(0, 10);
const imagesDir = (boardFile) =>
  NodePath.join(NodePath.dirname(NodePath.resolve(boardFile)), "images");

// Checks a board and fills defaults (clearance "unknown", empty lists). Refuses, naming the entry, anything a board
// must not hold: a rejected reference without a reason, an image not named by its hash, a link to no entry.
export function validateBoard(doc, file) {
  const where = `board ${file}`;
  if (!doc || typeof doc !== "object" || Array.isArray(doc))
    throw new InputError(`${where}: not a board`);
  if (doc.board !== BOARD_VERSION) {
    throw new InputError(
      `${where}: "board" must be ${BOARD_VERSION} (the board format this tool reads)`,
    );
  }
  if (!isText(doc.question)) throw new InputError(`${where}: needs a "question" (the decision)`);
  const t = doc.target;
  if (!t || !positiveInt(t.width) || !positiveInt(t.height)) {
    throw new InputError(`${where}: "target" needs the final width and height in whole pixels`);
  }
  if (t.viewingDistance !== undefined && !isText(t.viewingDistance)) {
    throw new InputError(
      `${where}: target viewingDistance must be text, e.g. "3 m" or "arm's length"`,
    );
  }
  if (t.displayScale !== undefined && !(positiveInt(t.displayScale) && t.displayScale <= 32)) {
    throw new InputError(`${where}: target displayScale must be a whole number from 1 to 32`);
  }
  for (const k of ["entries", "receipts"]) {
    if (doc[k] !== undefined && !Array.isArray(doc[k]))
      throw new InputError(`${where}: "${k}" must be a list`);
  }
  const ids = new Set();
  const uniqueId = (id, what) => {
    if (typeof id !== "string" || !ID_RE.test(id)) {
      throw new InputError(
        `${where}: ${what} id ${JSON.stringify(id)} must be letters, digits and ._-`,
      );
    }
    if (ids.has(id)) throw new InputError(`${where}: id ${id} is used twice`);
    ids.add(id);
  };
  const receipts = (doc.receipts ?? []).map((r) => {
    uniqueId(r?.id, "receipt");
    const at = `${where}: receipt ${r.id}`;
    if (!isText(r.provider)) throw new InputError(`${at}: needs a provider`);
    if (!positiveInt(r.declaredCount)) {
      throw new InputError(
        `${at}: needs declaredCount, the number of images announced before generating`,
      );
    }
    const results = r.results ?? [];
    if (
      !Array.isArray(results) ||
      !results.every((h) => HASH_RE.test(h)) ||
      new Set(results).size !== results.length
    ) {
      throw new InputError(`${at}: results must be a list of distinct SHA-256 hashes`);
    }
    if (r.requestId !== undefined && !isText(r.requestId))
      throw new InputError(`${at}: requestId must be text`);
    if (
      r.cost !== undefined &&
      !(r.cost && Number.isFinite(r.cost.amount) && r.cost.amount >= 0 && isText(r.cost.currency))
    ) {
      throw new InputError(`${at}: cost must be {"amount": number from 0, "currency": text}`);
    }
    return { ...r, results };
  });
  const entries = (doc.entries ?? []).map((e) => {
    uniqueId(e?.id, "entry");
    const at = `${where}: entry ${e.id}`;
    if (!ROLES.includes(e.role))
      throw new InputError(`${at}: role must be one of ${ROLES.join(", ")}`);
    if (typeof e.sha256 !== "string" || !HASH_RE.test(e.sha256)) {
      throw new InputError(`${at}: needs the image's sha256 (add it with the add command)`);
    }
    for (const k of TEXT_FIELDS) {
      if (e[k] !== undefined && typeof e[k] !== "string")
        throw new InputError(`${at}: ${k} must be text`);
    }
    if (e.role === "rejected" && !isText(e.reason)) {
      throw new InputError(`${at}: a rejected reference needs a reason (why it was rejected)`);
    }
    const cleared = e.cleared ?? "unknown";
    if (!CLEARANCES.includes(cleared))
      throw new InputError(`${at}: cleared must be yes, no or unknown`);
    return { ...e, cleared };
  });
  for (const e of entries) {
    if (
      e.redrawOf !== undefined &&
      (e.redrawOf === e.id || !entries.some((x) => x.id === e.redrawOf))
    ) {
      throw new InputError(
        `${where}: entry ${e.id}: redrawOf names no other entry (${e.redrawOf})`,
      );
    }
  }
  return { ...doc, target: t, entries, receipts };
}

export const loadBoard = (file) => validateBoard(readJson(file, "board"), file);
const saveBoard = (file, board) => writeAtomic(file, `${JSON.stringify(board, null, 2)}\n`);

export function newBoard({ board: file, question, width, height, distance, scale }) {
  if (NodeFS.existsSync(file)) throw new InputError(`${file} already exists`);
  const target = { width, height };
  if (distance !== undefined) target.viewingDistance = distance;
  if (scale !== undefined) target.displayScale = scale;
  const board = validateBoard(
    { board: BOARD_VERSION, question, target, entries: [], receipts: [] },
    file,
  );
  NodeFS.mkdirSync(NodePath.dirname(NodePath.resolve(file)), { recursive: true });
  saveBoard(file, board);
  return board;
}

// Stores the PNG as images/<sha256>.png beside the board, unless a file there already holds exactly these bytes (a
// stored file that no longer matches its name is written again).
function storeImage(file, hash, buf) {
  const store = imagesDir(file);
  NodeFS.mkdirSync(store, { recursive: true });
  const stored = NodePath.join(store, `${hash}.png`);
  try {
    if (sha256(NodeFS.readFileSync(stored)) === hash) return;
  } catch {
    // not stored yet
  }
  writeAtomic(stored, buf);
}

// The first free "<prefix>-<n>" among every id on the board: entries and receipts share one id space.
const freeId = (board, prefix) => {
  const used = new Set([...board.entries, ...board.receipts].map((x) => x.id));
  let n = 1;
  while (used.has(`${prefix}-${n}`)) n++;
  return `${prefix}-${n}`;
};

// Imports one PNG into images/<sha256>.png and adds an entry for that hash. The image is stored before the board names
// it, so a stop leaves at most an unused image. The same image again in the same role updates the fields given on that
// entry (--cleared yes clears it for sharing); with no new field it changes nothing.
export function addEntry({ board: file, image, role, id, cleared, redrawOf, receipt, ...text }) {
  const board = loadBoard(file);
  let buf;
  try {
    buf = NodeFS.readFileSync(image);
  } catch (e) {
    throw new InputError(`image ${image}: cannot be read (${e.code ?? e.message})`);
  }
  try {
    readPngSize(buf);
  } catch (e) {
    throw new InputError(`image ${image}: ${e.message}`);
  }
  const hash = sha256(buf);
  const rec = receipt === undefined ? undefined : board.receipts.find((r) => r.id === receipt);
  if (receipt !== undefined && !rec) {
    throw new InputError(
      `no receipt ${receipt}: declare it before generating (receipt --provider P --count N)`,
    );
  }
  const existing = board.entries.find((e) => e.sha256 === hash && e.role === role);
  if (existing && id !== undefined && id !== existing.id) {
    throw new InputError(`image ${image}: already on the board as ${existing.id} (${role})`);
  }
  const fields = {};
  if (cleared !== undefined) fields.cleared = cleared;
  for (const k of TEXT_FIELDS) if (text[k] !== undefined) fields[k] = text[k];
  if (redrawOf !== undefined) fields.redrawOf = redrawOf;
  const entry = existing
    ? { ...existing, ...fields }
    : { id: id ?? freeId(board, role), role, sha256: hash, cleared: "unknown", ...fields };
  const next = validateBoard(
    {
      ...board,
      entries: existing
        ? board.entries.map((e) => (e === existing ? entry : e))
        : [...board.entries, entry],
      receipts: board.receipts.map((r) =>
        r === rec && !r.results.includes(hash) ? { ...r, results: [...r.results, hash] } : r,
      ),
    },
    file,
  );
  storeImage(file, hash, buf);
  const changed = JSON.stringify(next) !== JSON.stringify(board);
  if (changed) saveBoard(file, next);
  return { entry, added: !existing, updated: Boolean(existing) && changed };
}

// A paid generation request, declared before generating: provider and count. Later, the same id records the request
// id and cost; the declared count cannot change once declared. Results join it through add --receipt.
export function receipt({
  board: file,
  id,
  provider,
  count,
  note,
  requestId,
  cost,
  currency,
  now = new Date(),
}) {
  const board = loadBoard(file);
  const old = id === undefined ? undefined : board.receipts.find((r) => r.id === id);
  let rec;
  if (!old) {
    if (provider === undefined || count === undefined) {
      throw new InputError(
        id === undefined ? "a new receipt needs --provider and --count" : `no receipt ${id}`,
      );
    }
    rec = {
      id: id ?? freeId(board, "receipt"),
      provider,
      declaredCount: count,
      declaredAt: now.toISOString(),
      results: [],
    };
    if (note !== undefined) rec.note = note;
  } else {
    if (
      (count !== undefined && count !== old.declaredCount) ||
      (provider !== undefined && provider !== old.provider)
    ) {
      throw new InputError(
        `receipt ${id}: the provider and count were declared before generating and cannot change`,
      );
    }
    rec = { ...old };
  }
  if (requestId !== undefined) rec.requestId = requestId;
  if (cost !== undefined) {
    if (currency === undefined) throw new InputError("--cost needs --currency");
    rec.cost = { amount: cost, currency };
  }
  const receipts = old
    ? board.receipts.map((r) => (r === old ? rec : r))
    : [...board.receipts, rec];
  if (JSON.stringify(receipts) !== JSON.stringify(board.receipts)) {
    saveBoard(file, validateBoard({ ...board, receipts }, file));
  }
  return rec;
}

// The image as it will be seen: every target pixel takes the source pixel at its centre, no blending.
export function nearest(img, width, height) {
  const data = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    const sy = Math.min(img.height - 1, Math.floor(((y + 0.5) * img.height) / height));
    for (let x = 0; x < width; x++) {
      const sx = Math.min(img.width - 1, Math.floor(((x + 0.5) * img.width) / width));
      data.set(
        img.data.subarray((sy * img.width + sx) * 4, (sy * img.width + sx) * 4 + 4),
        (y * width + x) * 4,
      );
    }
  }
  return { width, height, data };
}

// A 768-bit perceptual hash of light and dark layout: 16x16 grey cells (transparency over mid grey), three bits per
// cell: lighter than 1/4, 1/2 and 3/4 of the way from the darkest cell to the lightest. Not a DCT pHash (on flat art
// its bits flip with a recolour) nor one bit against the mean (an outline and a glow of one size look alike).
export const HASH_BITS = 768;
// Options fewer bits apart than this are flagged "similar layout": about a tenth of the bits.
export const DEFAULT_THRESHOLD = 77;
export function perceptualHash(img) {
  // Each pixel is put over mid grey before the cells are averaged, so the colour hidden under a fully transparent
  // pixel (transparent black or transparent white) never reaches the hash.
  const grey = new Uint8Array(img.width * img.height * 4);
  for (let i = 0; i < img.width * img.height; i++) {
    const [r, g, b, a] = img.data.subarray(i * 4, i * 4 + 4);
    const l = ((0.299 * r + 0.587 * g + 0.114 * b) * a + 128 * (255 - a)) / 255;
    grey.fill(Math.round(l), i * 4, i * 4 + 3);
    grey[i * 4 + 3] = 255;
  }
  const small = downscale({ width: img.width, height: img.height, data: grey }, 16, 16);
  const lum = [];
  for (let i = 0; i < 256; i++) lum.push(small.data[i * 4]);
  const lo = Math.min(...lum);
  const span = Math.max(...lum) - lo;
  let bits = 0n;
  for (const level of [0.25, 0.5, 0.75]) {
    for (const v of lum) bits = (bits << 1n) | (span > 0 && v > lo + span * level ? 1n : 0n);
  }
  return bits.toString(16).padStart(HASH_BITS / 4, "0");
}

export function hashDistance(a, b) {
  let x = BigInt(`0x${a}`) ^ BigInt(`0x${b}`);
  let n = 0;
  for (; x; x &= x - 1n) n++;
  return n;
}

function cacheRead(file) {
  try {
    const doc = JSON.parse(NodeFS.readFileSync(file, "utf8"));
    // A record of another version, or one without a well-formed image (written by hand or by another tool), is redone.
    const image = doc?.image;
    const ok =
      doc?.cacheVersion === CACHE_VERSION &&
      typeof image?.perceptualHash === "string" &&
      /^[0-9a-f]+$/.test(image.perceptualHash) &&
      image.perceptualHash.length === HASH_BITS / 4 &&
      positiveInt(image.width) &&
      positiveInt(image.height) &&
      typeof image.thumb?.file === "string";
    return ok ? doc : undefined;
  } catch {
    return undefined;
  }
}

function writeIfChanged(file, data) {
  try {
    if (NodeFS.readFileSync(file).equals(Buffer.from(data))) return 0;
  } catch {
    // not there yet
  }
  return writeAtomic(file, data);
}

// One stored image: hashed, and decoded only when its thumbnail, target picture or record is not in the work folder.
function picture(sha, ctx) {
  if (ctx.pictures.has(sha)) return ctx.pictures.get(sha);
  const result = (() => {
    const file = NodePath.join(ctx.store, `${sha}.png`);
    if (!NodeFS.existsSync(file)) return { status: "missing" };
    const buf = NodeFS.readFileSync(file);
    ctx.stats.bytesRead += buf.length;
    if (sha256(buf) !== sha)
      return { status: "unreadable", error: "the stored file does not match its hash" };
    const { width: tw, height: th } = ctx.target;
    const recordFile = NodePath.join(ctx.out, ".cache", `image-${sha}.json`);
    const thumbFile = NodePath.join(ctx.out, "thumbs", `${sha}.png`);
    const targetFile = `target/${sha}-${tw}x${th}.png`;
    const cached = cacheRead(recordFile);
    if (
      cached &&
      NodeFS.existsSync(thumbFile) &&
      NodeFS.existsSync(NodePath.join(ctx.out, targetFile))
    ) {
      ctx.stats.reused++;
      return { status: "ok", ...cached.image, targetFile };
    }
    let img;
    try {
      img = decodePng(buf);
    } catch (e) {
      return { status: "unreadable", error: e.message };
    }
    ctx.stats.decoded++;
    const k = thumbScale(img.width, img.height);
    const thumb = downscale(
      img,
      Math.max(1, Math.round(img.width * k)),
      Math.max(1, Math.round(img.height * k)),
    );
    ctx.stats.bytesWritten += writeAtomic(thumbFile, encodePng(thumb));
    ctx.stats.bytesWritten += writeAtomic(
      NodePath.join(ctx.out, targetFile),
      encodePng(nearest(img, tw, th)),
    );
    const image = {
      width: img.width,
      height: img.height,
      perceptualHash: perceptualHash(img),
      thumb: { file: `thumbs/${sha}.png`, width: thumb.width, height: thumb.height },
    };
    ctx.stats.bytesWritten += writeAtomic(
      recordFile,
      JSON.stringify({ cacheVersion: CACHE_VERSION, image }),
    );
    return { status: "ok", ...image, targetFile };
  })();
  ctx.pictures.set(sha, result);
  return result;
}

// The option at the target size between its neighbours at the same size (half on each side), as one picture.
function strip(option, neighbours, ctx) {
  const shown = neighbours.filter((n) => n.picture.status === "ok");
  if (!shown.length) return undefined;
  const half = Math.ceil(shown.length / 2);
  const row = [...shown.slice(0, half), option, ...shown.slice(half)];
  const { width: tw, height: th } = ctx.target;
  const key = sha256(JSON.stringify([CACHE_VERSION, tw, th, row.map((e) => e.sha256)])).slice(
    0,
    32,
  );
  const file = `strips/${key}.png`;
  const full = NodePath.join(ctx.out, file);
  if (!NodeFS.existsSync(full)) {
    const width = tw * row.length;
    const data = new Uint8Array(width * th * 4);
    row.forEach((e, i) => {
      const img = decodePng(NodeFS.readFileSync(NodePath.join(ctx.out, e.picture.targetFile)));
      for (let y = 0; y < th; y++)
        data.set(img.data.subarray(y * tw * 4, (y + 1) * tw * 4), (y * width + i * tw) * 4);
    });
    ctx.stats.bytesWritten += writeAtomic(full, encodePng({ width, height: th, data }));
  }
  return { file, width: tw * row.length, height: th, order: row.map((e) => e.id) };
}

function analyse(board, ctx, threshold) {
  const entries = board.entries.map((e) => ({ ...e, picture: picture(e.sha256, ctx), flags: [] }));
  const options = entries.filter((e) => e.role === "option" && e.picture.status === "ok");
  const pairs = [];
  for (let i = 0; i < options.length; i++) {
    for (let j = i + 1; j < options.length; j++) {
      const distance = hashDistance(
        options[i].picture.perceptualHash,
        options[j].picture.perceptualHash,
      );
      if (distance < threshold) pairs.push({ a: options[i].id, b: options[j].id, distance });
    }
  }
  const receipts = board.receipts.map((r) => {
    const messages = [];
    const actual = r.results.length + (r.withheldResults ?? 0);
    const countMismatch = actual !== r.declaredCount;
    if (countMismatch) messages.push(`declared ${r.declaredCount}, got ${actual}`);
    if (!r.requestId) messages.push("no request id recorded");
    if (!r.cost) messages.push("no cost recorded");
    const results = r.results.map((h) => ({
      sha256: h,
      entry: entries.find((e) => e.sha256 === h)?.id,
    }));
    const off = results.filter((x) => !x.entry).length;
    if (off) messages.push(`${off} result${off > 1 ? "s" : ""} not on the board`);
    return { ...r, actualCount: actual, countMismatch, results, messages };
  });
  for (const e of entries) {
    e.receipts = receipts
      .filter((r) => r.results.some((x) => x.sha256 === e.sha256))
      .map((r) => r.id);
    e.redrawnBy = entries.filter((x) => x.redrawOf === e.id).map((x) => x.id);
    if (e.receipts.length) {
      e.generated = e.redrawnBy.length
        ? `generated: redrawn as ${e.redrawnBy.join(", ")}`
        : GENERATED_LABEL;
    }
    for (const p of pairs) {
      const other = p.a === e.id ? p.b : p.b === e.id ? p.a : undefined;
      if (other) e.flags.push({ kind: "not-different", other, distance: p.distance });
    }
  }
  return { board, entries, pairs, receipts, threshold };
}

// The shareable copy: every entry not cleared "yes" is left out, with every trace of it (hash, text, pictures);
// what pointed at it says only that something was withheld.
function shareable(model) {
  const keep = (e) => e.cleared === "yes";
  const kept = new Set(model.entries.filter(keep).map((e) => e.id));
  const entries = model.entries.filter(keep).map((e) => ({
    ...e,
    redrawOf: kept.has(e.redrawOf) ? e.redrawOf : undefined,
    redrawnBy: e.redrawnBy.filter((id) => kept.has(id)),
    generated:
      e.generated &&
      e.redrawnBy.some((id) => !kept.has(id)) &&
      !e.redrawnBy.some((id) => kept.has(id))
        ? "generated: redrawn (the redraw is not cleared)"
        : e.generated,
    flags: e.flags.map((f) => (kept.has(f.other) ? f : { ...f, other: undefined })),
  }));
  const hashes = new Set(entries.map((e) => e.sha256));
  const receipts = model.receipts.map((r) => ({
    ...r,
    results: r.results.filter((x) => hashes.has(x.sha256)),
    withheldResults: r.results.filter((x) => !hashes.has(x.sha256)).length,
  }));
  return {
    ...model,
    entries,
    pairs: model.pairs.filter((p) => kept.has(p.a) && kept.has(p.b)),
    receipts,
    withheld: model.entries.length - entries.length,
    withheldByRole: Object.fromEntries(
      ROLES.map((role) => [role, model.entries.filter((e) => e.role === role && !keep(e)).length]),
    ),
    share: true,
  };
}

const uncleared = (model) => {
  const n = model.entries.filter((e) => e.cleared !== "yes").length;
  return `${n} entr${n === 1 ? "y" : "ies"}`;
};

function attention(model) {
  const lines = [];
  for (const p of model.pairs) {
    lines.push(
      `similar layout: ${p.a} and ${p.b} (perceptual hash ${p.distance} of ${HASH_BITS} bits apart)`,
    );
  }
  for (const e of model.entries) {
    if (e.flags.some((f) => f.kind === "not-different" && f.other === undefined)) {
      lines.push(`similar layout: ${e.id} and an option not cleared for sharing`);
    }
  }
  for (const r of model.receipts)
    if (r.countMismatch)
      lines.push(`receipt ${r.id}: declared ${r.declaredCount}, got ${r.actualCount}`);
  for (const e of model.entries) {
    if (e.generated === GENERATED_LABEL)
      lines.push(`${e.id}: ${GENERATED_LABEL} (no redraw entry yet)`);
    if (e.picture.status !== "ok") lines.push(`${e.id}: image ${e.picture.status}`);
  }
  if (!model.share && model.entries.some((e) => e.cleared !== "yes")) {
    lines.push(`${uncleared(model)} not cleared: left out of the shareable copy`);
  }
  return lines;
}

function renderBoard(model, ctx) {
  let images = 0;
  const { width: tw, height: th } = ctx.target;
  const scale =
    model.board.target.displayScale ??
    Math.min(16, Math.max(1, Math.floor(128 / Math.max(tw, th))));
  const src = (file) => {
    images++;
    return `data:image/png;base64,${NodeFS.readFileSync(NodePath.join(ctx.out, file)).toString("base64")}`;
  };
  const pixelImg = (file, w, h, k, alt) =>
    `<img class="px" src="${src(file)}" width="${w * k}" height="${h * k}" alt="${esc(alt)}">`;
  const art = (e) => {
    const p = e.picture;
    if (p.status === "missing")
      return `<div class="slot">missing: no image ${short(e.sha256)} in images/</div>`;
    if (p.status !== "ok") return `<div class="slot">unreadable: ${esc(p.error)}</div>`;
    const k = Math.max(1, Math.floor(96 / Math.max(p.thumb.width, p.thumb.height)));
    return pixelImg(p.thumb.file, p.thumb.width, p.thumb.height, k, e.label ?? e.id);
  };
  const link = (id) => `<a href="#e-${esc(id)}">${esc(id)}</a>`;
  const apart = (d) => `<span class="dist">perceptual hash ${d} of ${HASH_BITS} bits apart</span>`;
  const flagHtml = (f) =>
    `<p class="flag">Similar layout to ${f.other === undefined ? "an option not cleared for sharing" : link(f.other)} ${apart(f.distance)}</p>`;
  const card = (e, { html: extra = "", width } = {}) => {
    const p = e.picture;
    const meta = [
      `source: ${e.source ? esc(e.source) : "not recorded"}`,
      `<span class="clear ${e.cleared}">cleared: ${e.cleared}</span>`,
      p.status === "ok" ? `${p.width}×${p.height}` : "",
      short(e.sha256),
    ].filter(Boolean);
    return (
      `<figure class="card ${e.role}" id="e-${esc(e.id)}"${width ? ` style="width:${width}px"` : ""}><div class="art">${art(e)}</div><figcaption>` +
      `<div class="title">${esc(e.label ?? e.id)}${e.label ? ` <span class="id">${esc(e.id)}</span>` : ""}</div>` +
      (e.role === "rejected" ? `<p class="reason"><b>Rejected:</b> ${esc(e.reason)}</p>` : "") +
      (e.note ? `<p class="note">${esc(e.note)}</p>` : "") +
      (e.redrawOf ? `<p class="note">redraw of ${esc(e.redrawOf)}</p>` : "") +
      (e.generated
        ? `<p class="gen${e.generated === GENERATED_LABEL ? " warn" : ""}">${esc(e.generated)}</p>`
        : "") +
      e.flags.map(flagHtml).join("") +
      `<p class="meta">${meta.join(" · ")}</p>${extra}</figcaption></figure>`
    );
  };
  const neighbours = model.entries.filter((e) => e.role === "neighbour");
  // The option at the target size, 1:1 and magnified, and between its neighbours: the card widens so that the
  // magnified pictures keep whole pixels (a narrow screen still shrinks them).
  const shot = (file, w, h, k, caption, alt) =>
    `<figure class="shot">${pixelImg(file, w, h, k, alt)}<figcaption class="cap">${caption}</figcaption></figure>`;
  const atTarget = (e) => {
    if (e.picture.status !== "ok") return { html: "" };
    const s = strip(e, neighbours, ctx);
    const others = s ? s.order.length - 1 : 0;
    const context = s
      ? shot(
          s.file,
          s.width,
          s.height,
          scale,
          `beside ${others} neighbour${others > 1 ? "s" : ""}, ×${scale}`,
          `${e.id} between neighbours`,
        )
      : `<p class="cap">no neighbours on the board</p>`;
    return {
      width: Math.max(260, (s ? s.width : tw) * scale + 18),
      html:
        `<div class="target"><p class="cap">at the target size, ${tw}×${th} px</p><div class="row">` +
        shot(e.picture.targetFile, tw, th, 1, "1:1", `${e.id} at ${tw}x${th}`) +
        shot(
          e.picture.targetFile,
          tw,
          th,
          scale,
          `×${scale}`,
          `${e.id} at ${tw}x${th}, magnified`,
        ) +
        `</div>${context}</div>`,
    };
  };
  const section = (title, role, empty, extra) => {
    const list = model.entries.filter((e) => e.role === role);
    const left = model.withheldByRole?.[role] ?? 0;
    const note = left
      ? `<p class="empty">${left} more not cleared for sharing: left out of this copy.</p>`
      : "";
    return (
      `<section><h2>${title} <span class="count">${list.length}</span></h2>` +
      (list.length
        ? `<div class="grid">${list.map((e) => card(e, extra?.(e))).join("")}</div>`
        : left
          ? ""
          : `<p class="empty">${empty}</p>`) +
      `${note}</section>`
    );
  };
  const money = (c) => (c ? `${c.amount.toFixed(2)} ${esc(c.currency)}` : "not recorded");
  const receiptRows = model.receipts
    .map((r) => {
      const res = r.results.map((x) =>
        x.entry
          ? `<a href="#e-${esc(x.entry)}">${esc(x.entry)}</a>`
          : `${short(x.sha256)} (not on the board)`,
      );
      if (r.withheldResults) res.push(`${r.withheldResults} withheld`);
      const cells = [
        ["receipt", esc(r.id)],
        ["received", `${r.actualCount} of ${r.declaredCount}`],
        ["cost", money(r.cost)],
        ["results", res.join(", ") || "none"],
        ["provider", esc(r.provider)],
        ["request id", r.requestId ? esc(r.requestId) : "not recorded"],
        ["flags", r.messages.map(esc).join("; ") || "none"],
      ];
      return `<tr class="${r.countMismatch ? "bad" : ""}">${cells.map(([k, v]) => `<td data-label="${k}">${v}</td>`).join("")}</tr>`;
    })
    .join("");
  const receiptsHtml =
    `<section><h2>Paid generation <span class="count">${model.receipts.length}</span></h2>` +
    (model.receipts.length
      ? `<div class="scroll"><table><thead><tr><th>receipt</th><th>received</th><th>cost</th><th>results</th><th>provider</th><th>request id</th><th>flags</th></tr></thead><tbody>${receiptRows}</tbody></table></div>`
      : `<p class="empty">No paid generation recorded.</p>`) +
    `</section>`;
  // Options flagged as similar, side by side at the top with small previews, so the pair can be compared without
  // scrolling between cards (on a phone the cards are a screen apart). Only pairs where both are in this copy.
  const byId = new Map(model.entries.map((e) => [e.id, e]));
  const preview = (e) => {
    const p = e.picture;
    const k = Math.max(1, Math.floor(48 / Math.max(p.thumb.width, p.thumb.height)));
    return `<a class="pv" href="#e-${esc(e.id)}">${pixelImg(p.thumb.file, p.thumb.width, p.thumb.height, k, e.label ?? e.id)}<span>${esc(e.label ?? e.id)}</span></a>`;
  };
  const similarHtml = model.pairs.length
    ? `<div class="similar"><h2>Similar layout <span class="count">${model.pairs.length}</span></h2>` +
      model.pairs
        .map(
          (p) =>
            `<div class="pair">${preview(byId.get(p.a))}${preview(byId.get(p.b))}<p class="cap">${apart(p.distance)}</p></div>`,
        )
        .join("") +
      `</div>`
    : "";
  const t = model.board.target;
  const todo = attention(model);
  const scope = model.share
    ? `Shareable copy: ${model.withheld} entr${model.withheld === 1 ? "y" : "ies"} not cleared ${model.withheld === 1 ? "was" : "were"} left out.`
    : model.entries.some((e) => e.cleared !== "yes")
      ? `Private board: ${uncleared(model)} not cleared for sharing.`
      : "Private board.";
  const body =
    `<header><h1>${esc(model.board.question)}</h1>` +
    `<p class="sum">Target ${tw}×${th} px${t.viewingDistance ? ` · seen from ${esc(t.viewingDistance)}` : ""} · ${model.entries.length} entries · ${scope}</p>` +
    (todo.length ? `<ul class="todo">${todo.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : "") +
    similarHtml +
    `</header>` +
    `<div class="refs">${section("Liked", "liked", "No liked reference yet.")}${section("Rejected", "rejected", "No rejected reference yet.")}</div>` +
    section("Options", "option", "No options yet.", atTarget) +
    section("Final", "final", "No final yet.", atTarget) +
    section("Neighbours", "neighbour", "No neighbours: options cannot be seen in context.") +
    receiptsHtml;
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Direction board</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--slot:#f0f0f0;--card:#fff;--warn:#b45309;--bad:#b91c1c;--ok:#15803d;--like:#15803d;--reject:#b91c1c}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--slot:#222;--card:#1e1e1e;--warn:#f59e0b;--bad:#f87171;--ok:#4ade80;--like:#4ade80;--reject:#f87171}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:0 0 8px}.count{color:var(--muted);font-weight:400}
.sum,.note,.meta,.id,.cap,.empty{color:var(--muted)}.sum{margin:0 0 8px;font-size:13px}
.todo{margin:0 0 8px;padding-left:20px;color:var(--warn)}
section{border-top:1px solid var(--line);padding:12px 0}
.refs{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:0 24px}
.grid{display:flex;flex-wrap:wrap;gap:12px}
.card{margin:0;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px;width:260px;max-width:100%}
.card.liked{border-top:3px solid var(--like)}.card.rejected{border-top:3px solid var(--reject)}
.art{min-height:96px;display:flex;align-items:center;justify-content:center;background:var(--slot);border-radius:4px}
.card p{margin:4px 0}.title{font-weight:600;margin-top:6px}.meta,.cap{font-size:12px}
.reason b{color:var(--reject)}.gen{font-size:12px}.warn,.flag{color:var(--warn);font-weight:600}
.clear.no,.clear.unknown{color:var(--bad)}.clear.yes{color:var(--ok)}
.px{image-rendering:pixelated;image-rendering:crisp-edges;max-width:100%;height:auto}
.target{border-top:1px dashed var(--line);margin-top:6px;padding-top:6px}.row{display:flex;flex-wrap:wrap;align-items:flex-end;gap:12px}
.shot{margin:4px 0}.shot img{display:block}
.slot{width:160px;height:96px;border:2px dashed var(--line);display:flex;align-items:center;justify-content:center;text-align:center;color:var(--bad);font-size:12px;padding:4px}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--line);padding:4px 8px;text-align:left;vertical-align:top}
.card,td,.sum{overflow-wrap:anywhere}.dist{color:var(--muted);font-weight:400;font-size:12px}
.similar{margin:8px 0}.pair{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;margin:4px 0}.pair .cap{margin:0;flex-basis:100%}
.pv{display:flex;align-items:center;gap:6px;text-decoration:none}.pv span{text-decoration:underline}
@media (max-width:640px){table,tbody,tr,td{display:block}thead{display:none}tr{border-bottom:1px solid var(--line);padding:4px 0}td{border:0;padding:2px 0}td::before{content:attr(data-label) ": ";color:var(--muted)}}
tr.bad td{color:var(--bad)}a{color:inherit}
</style></head><body>
${body}
</body></html>
`;
  return { html, images };
}

// The share folder gets board.html and board.json written over whatever is there, so it must not be the work folder,
// the board's own folder (its board.json may be the board: the copy would delete every entry not cleared), or a folder
// whose board.json is any other private board. Refused before anything is written.
function checkShareDir(shareDir, out, boardFile) {
  const real = (p) => {
    try {
      return NodeFS.realpathSync(p);
    } catch {
      return NodePath.resolve(p);
    }
  };
  const dir = real(shareDir);
  const boardReal = real(boardFile);
  if (dir === real(out)) {
    throw new InputError("the shareable copy needs its own folder, not the work folder");
  }
  if (
    dir === NodePath.dirname(boardReal) ||
    dir === NodePath.dirname(NodePath.resolve(boardFile))
  ) {
    throw new InputError(
      "the shareable copy needs its own folder, not the board's folder (it would overwrite the board)",
    );
  }
  for (const name of ["board.json", "board.html"]) {
    if (real(NodePath.join(shareDir, name)) === boardReal) {
      throw new InputError(
        `the shareable copy would overwrite the board (${name} is the board file)`,
      );
    }
  }
  let existing;
  try {
    existing = JSON.parse(NodeFS.readFileSync(NodePath.join(shareDir, "board.json"), "utf8"));
  } catch {
    return; // nothing there, or not a board
  }
  if (
    existing &&
    typeof existing === "object" &&
    "board" in existing &&
    !("withheldEntries" in existing)
  ) {
    throw new InputError(
      `the shareable copy would overwrite ${NodePath.join(shareDir, "board.json")}, a private board, not an earlier shareable copy`,
    );
  }
}

// Writes DIR/board.html and DIR/report.json (work files under DIR, reused by hash) and, with share, SHARE/board.html
// and SHARE/board.json holding only entries cleared "yes". Outputs that would come out the same are not rewritten.
export function render({ board: file, out, share, threshold = DEFAULT_THRESHOLD }) {
  const started = performance.now();
  if (!Number.isInteger(threshold) || threshold < 0 || threshold > HASH_BITS) {
    throw new InputError(`threshold must be a whole number from 0 to ${HASH_BITS}`);
  }
  out = NodePath.resolve(out);
  const board = loadBoard(file);
  if (share !== undefined) checkShareDir(NodePath.resolve(share), out, file);
  for (const sub of [".cache", "thumbs", "target", "strips"])
    NodeFS.mkdirSync(NodePath.join(out, sub), { recursive: true });
  const stats = { bytesRead: 0, bytesWritten: 0, decoded: 0, reused: 0, boardImages: 0, ms: 0 };
  const ctx = { out, store: imagesDir(file), target: board.target, stats, pictures: new Map() };
  const model = analyse(board, ctx, threshold);
  const page = renderBoard(model, ctx);
  stats.boardImages = page.images;
  stats.bytesWritten += writeIfChanged(NodePath.join(out, "board.html"), page.html);
  const report = {
    tool: "direction-board",
    version: 1,
    question: board.question,
    target: board.target,
    threshold,
    attention: attention(model),
    entries: model.entries.map(({ picture: p, ...e }) => ({
      ...e,
      image:
        p.status === "ok"
          ? {
              status: "ok",
              width: p.width,
              height: p.height,
              perceptualHash: p.perceptualHash,
              thumb: p.thumb.file,
              target: p.targetFile,
            }
          : p,
    })),
    notDifferent: model.pairs,
    receipts: model.receipts,
  };
  stats.bytesWritten += writeIfChanged(
    NodePath.join(out, "report.json"),
    `${JSON.stringify(report, null, 2)}\n`,
  );
  let shared;
  if (share !== undefined) {
    const shareDir = NodePath.resolve(share);
    NodeFS.mkdirSync(shareDir, { recursive: true });
    const sm = shareable(model);
    const sp = renderBoard(sm, ctx);
    const keptIds = new Set(sm.entries.map((e) => e.id));
    const keptHashes = new Set(sm.entries.map((e) => e.sha256));
    const record = {
      board: BOARD_VERSION,
      question: board.question,
      target: board.target,
      withheldEntries: sm.withheld,
      entries: board.entries
        .filter((e) => keptIds.has(e.id))
        .map((e) =>
          Object.fromEntries(
            Object.entries(e).filter(([k]) => k !== "redrawOf" || keptIds.has(e.redrawOf)),
          ),
        ),
      receipts: board.receipts.map((r) => ({
        ...r,
        results: r.results.filter((h) => keptHashes.has(h)),
        withheldResults: r.results.filter((h) => !keptHashes.has(h)).length,
      })),
    };
    stats.bytesWritten += writeIfChanged(NodePath.join(shareDir, "board.html"), sp.html);
    stats.bytesWritten += writeIfChanged(
      NodePath.join(shareDir, "board.json"),
      `${JSON.stringify(record, null, 2)}\n`,
    );
    shared = { dir: shareDir, withheld: sm.withheld };
  }
  stats.ms = Math.round(performance.now() - started);
  return { report, stats, shared };
}

const USAGE = `usage:
  direction-board.mjs new BOARD --question TEXT --width W --height H [--distance TEXT] [--scale N]
  direction-board.mjs add BOARD IMAGE.png --role ${ROLES.join("|")} [--reason TEXT] [--label TEXT] [--note TEXT]
                      [--source TEXT] [--cleared yes|no|unknown] [--id ID] [--redraw-of ID] [--receipt ID]
  direction-board.mjs receipt BOARD --provider NAME --count N [--id ID] [--note TEXT]
  direction-board.mjs receipt BOARD --id ID [--request-id TEXT] [--cost AMOUNT --currency CODE]
  direction-board.mjs render BOARD --out DIR [--share DIR] [--threshold N]`;

const whole = (v, name) => {
  if (v === undefined) return undefined;
  const n = Number(v);
  if (!Number.isInteger(n)) throw new InputError(`--${name} must be a whole number`);
  return n;
};

export function main(argv) {
  const [command, ...rest] = argv;
  const strings = (names) => Object.fromEntries(names.map((k) => [k, { type: "string" }]));
  const parse = (names) =>
    NodeUtil.parseArgs({ args: rest, allowPositionals: true, options: strings(names) });
  if (command === "new") {
    const { values: v, positionals: p } = parse([
      "question",
      "width",
      "height",
      "distance",
      "scale",
    ]);
    if (p.length !== 1 || v.question === undefined) throw new InputError(USAGE);
    newBoard({
      board: p[0],
      question: v.question,
      width: whole(v.width, "width"),
      height: whole(v.height, "height"),
      distance: v.distance,
      scale: whole(v.scale, "scale"),
    });
    return [`board: ${NodePath.resolve(p[0])}`];
  }
  if (command === "add") {
    const { values: v, positionals: p } = parse([
      "role",
      "reason",
      "label",
      "note",
      "source",
      "cleared",
      "id",
      "redraw-of",
      "receipt",
    ]);
    if (p.length !== 2 || v.role === undefined) throw new InputError(USAGE);
    const { entry, added, updated } = addEntry({
      board: p[0],
      image: p[1],
      role: v.role,
      reason: v.reason,
      label: v.label,
      note: v.note,
      source: v.source,
      cleared: v.cleared,
      id: v.id,
      redrawOf: v["redraw-of"],
      receipt: v.receipt,
    });
    const what = added ? "added" : updated ? "updated" : "already on the board, unchanged:";
    return [`${what} ${entry.id} (${entry.role}, ${short(entry.sha256)})`];
  }
  if (command === "receipt") {
    const { values: v, positionals: p } = parse([
      "provider",
      "count",
      "id",
      "note",
      "request-id",
      "cost",
      "currency",
    ]);
    if (p.length !== 1) throw new InputError(USAGE);
    const cost = v.cost === undefined ? undefined : Number(v.cost);
    if (cost !== undefined && !(Number.isFinite(cost) && cost >= 0))
      throw new InputError("--cost must be a number from 0");
    const r = receipt({
      board: p[0],
      id: v.id,
      provider: v.provider,
      count: whole(v.count, "count"),
      note: v.note,
      requestId: v["request-id"],
      cost,
      currency: v.currency,
    });
    return [
      `receipt ${r.id}: ${r.provider}, ${r.declaredCount} declared, ${r.results.length} results so far`,
    ];
  }
  if (command === "render") {
    const { values: v, positionals: p } = parse(["out", "share", "threshold"]);
    if (p.length !== 1 || !v.out) throw new InputError(USAGE);
    const threshold =
      v.threshold === undefined ? DEFAULT_THRESHOLD : whole(v.threshold, "threshold");
    const {
      report,
      stats: s,
      shared,
    } = render({ board: p[0], out: v.out, share: v.share, threshold });
    const lines = report.attention.map((l) => `! ${l}`);
    lines.push(
      `entries ${report.entries.length}: images ${s.decoded} decoded, ${s.reused} reused; ` +
        `read ${fmt(s.bytesRead)} B, wrote ${fmt(s.bytesWritten)} B; board ${s.boardImages} images; ${s.ms} ms`,
    );
    lines.push(`board: ${NodePath.join(NodePath.resolve(v.out), "board.html")}`);
    if (shared)
      lines.push(
        `shareable: ${NodePath.join(shared.dir, "board.html")} (${shared.withheld} not cleared left out)`,
      );
    return lines;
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
      console.error(`direction-board: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
