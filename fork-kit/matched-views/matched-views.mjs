#!/usr/bin/env node
// matched-views: compare two folders of captured views by name against expected views; missing views, misaligned
// pairs and unseen rows are reported, never pixel-compared. Writes report.json, thumbnails and one HTML contact sheet;
// `crop` fetches native pixels. Work is reused by content hash. Node's standard library only (README.md).
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng, readPngSize } from "./lib/png.mjs";

export const SIDES = ["before", "after"];
// Bumped when a cached record or thumbnail would come out different: older cache files are then redone.
const CACHE_VERSION = 1;
const THUMB_MAX_WIDTH = 240;
const THUMB_MAX_HEIGHT = 720;
export const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._@+-]{0,119}$/;

export class InputError extends Error {}

export const fmt = (n) => Number(n).toLocaleString("en-US");
export const kb = (n) =>
  n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;
export const sha256 = (buf) => NodeCrypto.createHash("sha256").update(buf).digest("hex");

export function readJson(file, what) {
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

// Written to a temporary name and renamed, so a run that stops half-way never leaves a half-written file that a
// later run would trust.
export function writeAtomic(file, data) {
  const tmp = `${file}.${process.pid}.tmp`;
  NodeFS.writeFileSync(tmp, data);
  NodeFS.renameSync(tmp, file);
  return data.length;
}

const positiveInt = (v) => Number.isInteger(v) && v > 0;

// The expected views: {"views": [{"name": "home", "fullHeight": 5200, "note": "..."}]}.
export function loadViews(file) {
  const doc = readJson(file, "views file");
  if (!doc || !Array.isArray(doc.views))
    throw new InputError(`views file ${file}: needs a "views" list`);
  const seen = new Set();
  return doc.views.map((v, i) => {
    if (!v || typeof v.name !== "string" || !NAME_RE.test(v.name)) {
      throw new InputError(
        `views file ${file}: view ${i + 1} needs a name of letters, digits and ._@+-`,
      );
    }
    if (seen.has(v.name))
      throw new InputError(`views file ${file}: view ${v.name} is listed twice`);
    seen.add(v.name);
    if (v.fullHeight !== undefined && !positiveInt(v.fullHeight)) {
      throw new InputError(
        `views file ${file}: view ${v.name}: fullHeight must be a whole number above 0`,
      );
    }
    return {
      name: v.name,
      fullHeight: v.fullHeight,
      note: typeof v.note === "string" ? v.note : undefined,
    };
  });
}

function folderNames(dir) {
  let entries;
  try {
    entries = NodeFS.readdirSync(dir, { withFileTypes: true });
  } catch (e) {
    throw new InputError(`folder ${dir}: cannot be read (${e.code ?? e.message})`);
  }
  const names = [];
  const ignored = [];
  for (const e of entries) {
    if (!e.isFile() || !e.name.toLowerCase().endsWith(".png")) continue;
    const name = e.name.slice(0, -4);
    if (e.name.endsWith(".png") && NAME_RE.test(name)) names.push(name);
    else ignored.push(e.name);
  }
  return { names: names.sort(), ignored: ignored.sort() };
}

// One side of one view: the file's hash, its size from the header, and the capture conditions of its optional
// sidecar (<name>.json: {"fullHeight": 5200, "scale": 2}), which win over the views list. Also used by blind-review.
export function readSide(dir, view, stats) {
  const file = NodePath.join(dir, `${view.name}.png`);
  if (!NodeFS.existsSync(file)) return { missing: true };
  const buf = NodeFS.readFileSync(file);
  stats.bytesRead += buf.length;
  const side = { file, bytes: buf.length, sha256: sha256(buf) };
  Object.defineProperty(side, "buf", { value: buf, enumerable: false });
  try {
    Object.assign(side, readPngSize(buf));
  } catch (e) {
    return { ...side, error: e.message };
  }
  const sidecarFile = NodePath.join(dir, `${view.name}.json`);
  const sidecar = NodeFS.existsSync(sidecarFile) ? readJson(sidecarFile, "sidecar") : {};
  const fullHeight = sidecar.fullHeight ?? view.fullHeight;
  if (fullHeight !== undefined && !positiveInt(fullHeight)) {
    throw new InputError(`sidecar ${sidecarFile}: fullHeight must be a whole number above 0`);
  }
  if (sidecar.scale !== undefined && !(typeof sidecar.scale === "number" && sidecar.scale > 0)) {
    throw new InputError(`sidecar ${sidecarFile}: scale must be a number above 0`);
  }
  if (sidecar.scale !== undefined) side.scale = sidecar.scale;
  if (fullHeight !== undefined) side.fullHeight = fullHeight;
  side.unseenRows =
    fullHeight !== undefined && fullHeight > side.height ? fullHeight - side.height : 0;
  return side;
}

// Why two captures do not line up, if they do not: `scale` (other pixel ratio, or the same shape at another size),
// `crop` (one edge the same, the other cut), `size` (anything else). A pair with any of these is not pixel-compared.
export function misalignment(a, b) {
  const kinds = [];
  if (a.scale !== undefined && b.scale !== undefined && a.scale !== b.scale) kinds.push("scale");
  if (a.width !== b.width || a.height !== b.height) {
    const ra = a.width / a.height;
    const rb = b.width / b.height;
    if (a.width === b.width || a.height === b.height) kinds.push("crop");
    else if (Math.abs(ra - rb) <= ra * 0.005) {
      if (!kinds.includes("scale")) kinds.push("scale");
    } else kinds.push("size");
  }
  return kinds;
}

export function downscale(img, width, height) {
  const out = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    const y0 = Math.floor((y * img.height) / height);
    const y1 = Math.max(y0 + 1, Math.floor(((y + 1) * img.height) / height));
    for (let x = 0; x < width; x++) {
      const x0 = Math.floor((x * img.width) / width);
      const x1 = Math.max(x0 + 1, Math.floor(((x + 1) * img.width) / width));
      let r = 0;
      let g = 0;
      let b = 0;
      let a = 0;
      for (let sy = y0; sy < y1; sy++) {
        let i = (sy * img.width + x0) * 4;
        for (let sx = x0; sx < x1; sx++, i += 4) {
          r += img.data[i];
          g += img.data[i + 1];
          b += img.data[i + 2];
          a += img.data[i + 3];
        }
      }
      const n = (y1 - y0) * (x1 - x0);
      const o = (y * width + x) * 4;
      out[o] = Math.round(r / n);
      out[o + 1] = Math.round(g / n);
      out[o + 2] = Math.round(b / n);
      out[o + 3] = Math.round(a / n);
    }
  }
  return { width, height, data: out };
}

export function thumbScale(width, height) {
  return Math.min(1, THUMB_MAX_WIDTH / width, THUMB_MAX_HEIGHT / height);
}

// Pixels whose largest channel difference is above the tolerance, and the box around them.
function diffPixels(a, b, tolerance) {
  let changed = 0;
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -1;
  let y1 = -1;
  for (let y = 0, i = 0; y < a.height; y++) {
    for (let x = 0; x < a.width; x++, i += 4) {
      if (
        Math.abs(a.data[i] - b.data[i]) > tolerance ||
        Math.abs(a.data[i + 1] - b.data[i + 1]) > tolerance ||
        Math.abs(a.data[i + 2] - b.data[i + 2]) > tolerance ||
        Math.abs(a.data[i + 3] - b.data[i + 3]) > tolerance
      ) {
        changed++;
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
      }
    }
  }
  return {
    changedPixels: changed,
    box: changed ? { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 } : null,
  };
}

function cacheRead(file) {
  if (!NodeFS.existsSync(file)) return undefined;
  try {
    const doc = JSON.parse(NodeFS.readFileSync(file, "utf8"));
    return doc.cacheVersion === CACHE_VERSION ? doc : undefined;
  } catch {
    return undefined;
  }
}

export function compare({ before, after, out, views, tolerance = 8 }) {
  const started = performance.now();
  const dirs = { before: NodePath.resolve(before), after: NodePath.resolve(after) };
  out = NodePath.resolve(out);
  if (!Number.isInteger(tolerance) || tolerance < 0 || tolerance > 255) {
    throw new InputError("tolerance must be a whole number from 0 to 255");
  }
  const stats = {
    bytesRead: 0,
    bytesWritten: 0,
    images: 0,
    decoded: 0,
    reused: 0,
    sheetImages: 0,
    ms: 0,
  };
  const found = { before: folderNames(dirs.before), after: folderNames(dirs.after) };
  for (const sub of ["thumbs", ".cache"])
    NodeFS.mkdirSync(NodePath.join(out, sub), { recursive: true });

  const listed = views ?? [];
  const known = new Set(listed.map((v) => v.name));
  const extras = [...new Set([...found.before.names, ...found.after.names])]
    .filter((n) => !known.has(n))
    .sort();
  const all = [
    ...listed.map((v) => ({ ...v, listed: views ? true : undefined })),
    ...extras.map((name) => ({ name, listed: views ? false : undefined })),
  ];

  const rows = all.map((view) => {
    const row = { name: view.name };
    if (view.note) row.note = view.note;
    if (view.listed !== undefined) row.listed = view.listed;
    for (const s of SIDES) row[s] = readSide(dirs[s], view, stats);

    const decoded = {};
    const decode = (s) => {
      if (!decoded[s]) {
        decoded[s] = decodePng(row[s].buf);
        stats.decoded++;
      }
      return decoded[s];
    };

    for (const s of SIDES) {
      const side = row[s];
      if (side.missing || side.error) continue;
      stats.images++;
      const record = NodePath.join(out, ".cache", `image-${side.sha256}.json`);
      const thumbFile = NodePath.join(out, "thumbs", `${side.sha256}.png`);
      const cached = cacheRead(record);
      if (cached && NodeFS.existsSync(thumbFile)) {
        side.thumb = cached.thumb;
        stats.reused++;
        continue;
      }
      try {
        const img = decode(s);
        const k = thumbScale(img.width, img.height);
        const small = downscale(
          img,
          Math.max(1, Math.round(img.width * k)),
          Math.max(1, Math.round(img.height * k)),
        );
        stats.bytesWritten += writeAtomic(thumbFile, encodePng(small));
        side.thumb = {
          file: `thumbs/${side.sha256}.png`,
          width: small.width,
          height: small.height,
        };
        stats.bytesWritten += writeAtomic(
          record,
          JSON.stringify({ cacheVersion: CACHE_VERSION, thumb: side.thumb }),
        );
      } catch (e) {
        side.error = e.message;
        stats.images--;
      }
    }

    const [a, b] = [row.before, row.after];
    const messages = [];
    if (a.missing || b.missing) {
      row.status = "missing";
      messages.push(
        SIDES.filter((s) => row[s].missing)
          .map((s) => `${s}: no file`)
          .join(", "),
      );
    } else if (a.error || b.error) {
      row.status = "unreadable";
      messages.push(
        SIDES.filter((s) => row[s].error)
          .map((s) => `${s}: ${row[s].error}`)
          .join(", "),
      );
    } else if (a.sha256 === b.sha256) {
      row.status = "identical";
    } else {
      const kinds = misalignment(a, b);
      if (kinds.length) {
        row.status = "mismatch";
        row.mismatch = kinds;
        const scales =
          a.scale !== undefined && b.scale !== undefined
            ? ` at scale ${a.scale} and ${b.scale}`
            : "";
        messages.push(
          `${kinds.join("+")}: before ${a.width}x${a.height}, after ${b.width}x${b.height}${scales} (pixel comparison skipped)`,
        );
      } else {
        const record = NodePath.join(
          out,
          ".cache",
          `pair-${a.sha256}-${b.sha256}-t${tolerance}.json`,
        );
        let result = cacheRead(record);
        if (!result) {
          result = {
            cacheVersion: CACHE_VERSION,
            ...diffPixels(decode("before"), decode("after"), tolerance),
          };
          stats.bytesWritten += writeAtomic(record, JSON.stringify(result));
        }
        row.status = "compared";
        row.changedPixels = result.changedPixels;
        row.changedFraction = result.changedPixels / (a.width * a.height);
        row.changedBox = result.box;
        const pct = (row.changedFraction * 100).toFixed(2);
        const box = result.box
          ? ` in ${result.box.x},${result.box.y} ${result.box.w}x${result.box.h}`
          : "";
        messages.push(`${pct}% changed (${fmt(result.changedPixels)} px)${box}`);
      }
    }
    for (const s of SIDES) {
      const side = row[s];
      if (side.unseenRows > 0) {
        messages.push(
          `${s}: ${fmt(side.unseenRows)} unseen rows (captured ${fmt(side.height)} of ${fmt(side.fullHeight)})`,
        );
      }
    }
    if (row.listed === false) messages.push("not in the views list");
    row.messages = messages.filter(Boolean);
    return row;
  });

  const report = {
    tool: "matched-views",
    version: 1,
    before: dirs.before,
    after: dirs.after,
    tolerance,
    ignored: { before: found.before.ignored, after: found.after.ignored },
    views: rows,
    stats,
  };
  const sheet = renderSheet(report, out);
  stats.sheetImages = sheet.images;
  stats.bytesWritten += writeAtomic(NodePath.join(out, "sheet.html"), sheet.html);
  stats.ms = Math.round(performance.now() - started);
  stats.bytesWritten += writeAtomic(
    NodePath.join(out, "report.json"),
    `${JSON.stringify(report, null, 2)}\n`,
  );
  return report;
}

export function summaryLines(report, out) {
  const width = Math.max(4, ...report.views.map((v) => v.name.length));
  const lines = report.views.map((v) =>
    `${v.name.padEnd(width)}  ${v.status.padEnd(10)}  ${v.messages.join("; ")}`.trimEnd(),
  );
  for (const s of SIDES) {
    if (report.ignored[s].length)
      lines.push(`${s}: ignored (not a view name): ${report.ignored[s].join(", ")}`);
  }
  const count = (st) => report.views.filter((v) => v.status === st).length;
  const parts = ["compared", "identical", "missing", "mismatch", "unreadable"]
    .map((st) => [st, count(st)])
    .filter(([, n]) => n)
    .map(([st, n]) => `${n} ${st}`);
  const s = report.stats;
  lines.push(
    `matched-views: ${report.views.length} views (${parts.join(", ") || "none"}); ` +
      `images ${s.images}: ${s.decoded} decoded, ${s.reused} reused; ` +
      `read ${kb(s.bytesRead)}, wrote ${kb(s.bytesWritten)}; sheet ${s.sheetImages} images; ${s.ms} ms`,
  );
  lines.push(`sheet: ${NodePath.join(NodePath.resolve(out), "sheet.html")}`);
  return lines;
}

export const esc = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );

function renderSheet(report, out) {
  let images = 0;
  const cell = (row, s) => {
    const side = row[s];
    const label = `<div class="label">${s}</div>`;
    if (side.missing) return `<div class="cell">${label}<div class="slot">missing</div></div>`;
    if (side.error || !side.thumb) {
      return `<div class="cell">${label}<div class="slot">unreadable: ${esc(side.error ?? "")}</div></div>`;
    }
    images++;
    const t = side.thumb;
    const k = t.width / side.width;
    const src = `data:image/png;base64,${NodeFS.readFileSync(NodePath.join(out, t.file)).toString("base64")}`;
    const box =
      row.status === "compared" && row.changedBox
        ? `<div class="box" style="left:${Math.floor(row.changedBox.x * k)}px;top:${Math.floor(row.changedBox.y * k)}px;` +
          `width:${Math.max(2, Math.ceil(row.changedBox.w * k))}px;height:${Math.max(2, Math.ceil(row.changedBox.h * k))}px"></div>`
        : "";
    const unseen =
      side.unseenRows > 0
        ? `<div class="unseen" style="width:${t.width}px;height:${Math.max(16, Math.round(side.unseenRows * k))}px">` +
          `${fmt(side.unseenRows)} rows never captured</div>`
        : "";
    const scale = side.scale !== undefined ? ` · scale ${side.scale}` : "";
    return (
      `<div class="cell">${label}<div class="frame"><img src="${src}" width="${t.width}" height="${t.height}" alt="${esc(row.name)} ${s}">${box}</div>` +
      `${unseen}<div class="meta">${side.width}×${side.height}${scale} · ${side.sha256.slice(0, 10)}</div></div>`
    );
  };
  const body = report.views
    .map(
      (row) =>
        `<section class="view ${row.status}"><h2>${esc(row.name)} <span class="status">${row.status}</span></h2>` +
        (row.note ? `<p class="note">${esc(row.note)}</p>` : "") +
        row.messages.map((m) => `<p class="msg">${esc(m)}</p>`).join("") +
        `<div class="pair">${cell(row, "before")}${cell(row, "after")}</div></section>`,
    )
    .join("\n");
  const s = report.stats;
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Matched views</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--muted:#666;--line:#d4d4d4;--slot:#f0f0f0;--box:#e0245e;--warn:#b45309;--bad:#b91c1c;--ok:#15803d}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--muted:#a0a0a0;--line:#3a3a3a;--slot:#222;--box:#ff5c8a;--warn:#f59e0b;--bad:#f87171;--ok:#4ade80}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:0 0 4px}
.sum,.note,.meta,.label{color:var(--muted)}.sum{margin:0 0 16px;font-size:13px}
.view{border-top:1px solid var(--line);padding:12px 0}.msg{margin:2px 0}
.status{font-size:12px;font-weight:600;padding:1px 6px;border-radius:4px;border:1px solid currentColor}
.missing .status,.unreadable .status{color:var(--bad)}.mismatch .status{color:var(--warn)}.identical .status{color:var(--ok)}
.pair{display:flex;flex-wrap:wrap;gap:16px;margin-top:8px}.cell{min-width:120px}
.frame{position:relative;display:inline-block;line-height:0;border:1px solid var(--line)}
.frame img{image-rendering:auto;max-width:100%;height:auto}
.box{position:absolute;outline:2px solid var(--box);pointer-events:none}
.slot{width:160px;height:120px;border:2px dashed var(--line);background:var(--slot);display:flex;align-items:center;justify-content:center;color:var(--bad)}
.unseen{border:1px dashed var(--warn);color:var(--warn);font-size:12px;display:flex;align-items:center;justify-content:center;text-align:center;
background:repeating-linear-gradient(45deg,transparent 0 6px,var(--slot) 6px 12px)}
code{font-size:12px}
</style></head><body>
<h1>Matched views</h1>
<p class="sum">${esc(NodePath.basename(report.before))} → ${esc(NodePath.basename(report.after))} · ${report.views.length} views · read ${kb(s.bytesRead)} · thumbnails only: native pixels with <code>matched-views.mjs crop --out ${esc(out)} --view NAME --x X --y Y --w W --h H</code></p>
${body}
</body></html>
`;
  return { html, images };
}

// Native pixels of one region of a view, on demand, from the files the last compare recorded.
export function crop({ out, view, side, x, y, w, h }) {
  out = NodePath.resolve(out);
  const report = readJson(NodePath.join(out, "report.json"), "report");
  const row = report.views?.find((v) => v.name === view);
  if (!row) throw new InputError(`view ${view} is not in ${NodePath.join(out, "report.json")}`);
  for (const [k, v] of Object.entries({ x, y, w, h })) {
    if (!Number.isInteger(v) || v < 0 || ((k === "w" || k === "h") && v === 0)) {
      throw new InputError(
        `--${k} must be a whole number${k === "w" || k === "h" ? " above 0" : " from 0"}`,
      );
    }
  }
  const sides = side ? [side] : SIDES;
  NodeFS.mkdirSync(NodePath.join(out, "crops"), { recursive: true });
  return sides.map((s) => {
    const info = row[s];
    if (!info || info.missing) return { side: s, missing: true };
    if (info.error) return { side: s, error: info.error };
    const buf = NodeFS.readFileSync(info.file);
    if (sha256(buf) !== info.sha256) {
      throw new InputError(`${info.file} changed since the last compare: run compare again`);
    }
    const rowsBelow = Math.max(0, y + h - Math.max(y, info.height));
    if (x >= info.width || y >= info.height) {
      return { side: s, outside: true, width: info.width, height: info.height, rowsBelow };
    }
    const img = decodePng(buf);
    const cw = Math.min(w, img.width - x);
    const ch = Math.min(h, img.height - y);
    const data = new Uint8Array(cw * ch * 4);
    for (let r = 0; r < ch; r++) {
      const from = ((y + r) * img.width + x) * 4;
      data.set(img.data.subarray(from, from + cw * 4), r * cw * 4);
    }
    const file = NodePath.join(out, "crops", `${view}-${s}-${x}-${y}-${w}x${h}.png`);
    writeAtomic(file, encodePng({ width: cw, height: ch, data }));
    return { side: s, file, width: cw, height: ch, rowsBelow };
  });
}

const USAGE = `usage:
  matched-views.mjs compare BEFORE AFTER --out DIR [--views FILE] [--tolerance N]
  matched-views.mjs crop --out DIR --view NAME [--side before|after] --x X --y Y --w W --h H`;

export function main(argv) {
  const [command, ...rest] = argv;
  if (command === "compare") {
    const { values, positionals } = NodeUtil.parseArgs({
      args: rest,
      allowPositionals: true,
      options: {
        out: { type: "string" },
        views: { type: "string" },
        tolerance: { type: "string" },
      },
    });
    if (positionals.length !== 2 || !values.out) throw new InputError(USAGE);
    const tolerance = values.tolerance === undefined ? 8 : Number(values.tolerance);
    const report = compare({
      before: positionals[0],
      after: positionals[1],
      out: values.out,
      views: values.views ? loadViews(values.views) : undefined,
      tolerance,
    });
    return summaryLines(report, values.out);
  }
  if (command === "crop") {
    const { values } = NodeUtil.parseArgs({
      args: rest,
      options: Object.fromEntries(
        ["out", "view", "side", "x", "y", "w", "h"].map((k) => [k, { type: "string" }]),
      ),
    });
    if (!values.out || !values.view || ["x", "y", "w", "h"].some((k) => values[k] === undefined)) {
      throw new InputError(USAGE);
    }
    if (values.side && !SIDES.includes(values.side))
      throw new InputError("--side must be before or after");
    const n = (k) => Number(values[k]);
    const results = crop({
      out: values.out,
      view: values.view,
      side: values.side,
      x: n("x"),
      y: n("y"),
      w: n("w"),
      h: n("h"),
    });
    return results.map((r) => {
      if (r.missing) return `${r.side}: missing`;
      if (r.error) return `${r.side}: unreadable: ${r.error}`;
      const below = r.rowsBelow ? ` (${fmt(r.rowsBelow)} rows below the capture)` : "";
      if (r.outside) return `${r.side}: outside the capture (${r.width}x${r.height})${below}`;
      return `${r.side}: ${r.file} ${r.width}x${r.height}${below}`;
    });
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
      console.error(`matched-views: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
