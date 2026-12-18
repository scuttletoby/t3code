#!/usr/bin/env node
// event-replay: line up neutral event tracks with recorded footage (a video or a frame strip) on one clock, from sync
// marks; report offsets and their uncertainty, dropped frames, events not on the footage and quiet stretches; write one
// self-contained HTML replay page and clips around a moment. Work is reused by content hash. Node's standard library
// only, plus ffmpeg/ffprobe when present (README.md).
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng } from "../matched-views/lib/png.mjs";
import { downscale } from "../matched-views/matched-views.mjs";
import { renderPage } from "./lib/page.mjs";

// Bumped when an output would come out different for the same inputs: older outputs are then redone.
const VERSION = 2; // 2: replay.json lists the frames with their hashes, for clips
const FOOTAGE = "footage";
const FRAME_MAX_W = 640;
const FRAME_MAX_H = 400;
const STILL_H = 120;
const STILLS = 8;
const EMBED_VIDEO_MAX = 16 * 1024 * 1024;
const VIDEO_TYPES = {
  ".webm": "video/webm",
  ".mp4": "video/mp4",
  ".mkv": "video/x-matroska",
  ".mov": "video/quicktime",
};
export const STATUSES = ["on-video", "uncertain", "dropped-frames", "not-on-video", "unaligned"];

export class InputError extends Error {}

const sha256 = (buf) => NodeCrypto.createHash("sha256").update(buf).digest("hex");
const round = (n) => (n === null || n === undefined ? n : Math.round(n * 1e6) / 1e6);
const secs = (n) => `${n.toFixed(2)} s`;

function hashFile(file) {
  const h = NodeCrypto.createHash("sha256");
  const fd = NodeFS.openSync(file, "r");
  try {
    const buf = Buffer.alloc(1 << 20);
    let n;
    while ((n = NodeFS.readSync(fd, buf, 0, buf.length, null)) > 0) h.update(buf.subarray(0, n));
  } finally {
    NodeFS.closeSync(fd);
  }
  return h.digest("hex");
}

function readText(file, what) {
  try {
    return NodeFS.readFileSync(file, "utf8");
  } catch (e) {
    throw new InputError(`${what} ${file}: cannot be read (${e.code ?? e.message})`);
  }
}

// Written to a temporary name and renamed, so a run that stops half-way never leaves a half-written file behind.
function writeAtomic(file, data) {
  const tmp = `${file}.${process.pid}.tmp`;
  NodeFS.writeFileSync(tmp, data);
  NodeFS.renameSync(tmp, file);
}

function which(cmd) {
  const r = NodeChildProcess.spawnSync(cmd, ["-version"], { stdio: "ignore" });
  return !r.error && r.status === 0;
}

const optStr = (v) => (typeof v === "string" && v.length > 0 ? v : undefined);

// One events file, JSON lines: {"t": seconds, "clock": "server", "kind": "...", "label": "...", "id": "...",
// "subject": "...", "target": "...", "source": "...", "syncFrame": N | "syncAt": seconds}. Only t and kind are needed.
export function parseEvents(text, file) {
  const source = NodePath.basename(file).replace(/\.jsonl?$/, "");
  const events = [];
  const marks = [];
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) return;
    const where = `events ${file} line ${i + 1}`;
    let e;
    try {
      e = JSON.parse(line);
    } catch {
      throw new InputError(`${where}: not JSON`);
    }
    if (!e || typeof e !== "object" || !Number.isFinite(e.t) || !optStr(e.kind)) {
      throw new InputError(`${where}: needs a number "t" and a text "kind"`);
    }
    const ev = {
      id: optStr(e.id) ?? `${source}:${i + 1}`,
      t: e.t,
      clock: optStr(e.clock) ?? FOOTAGE,
      kind: e.kind,
      label: optStr(e.label) ?? e.kind,
      source: optStr(e.source) ?? source,
    };
    for (const k of ["subject", "target"]) if (optStr(e[k])) ev[k] = e[k];
    events.push(ev);
    if (Number.isInteger(e.syncFrame)) marks.push({ event: ev.id, frame: e.syncFrame });
    else if (Number.isFinite(e.syncAt)) marks.push({ event: ev.id, at: e.syncAt });
  });
  return { events, marks };
}

// T3's preview recording input, one JSON line per input: {"t": seconds since the recording started, "input": {...}}
// with the input as the recording compositor receives it (pointer down/up/click/move, key, clear). Presses and keys
// become events on the footage clock; moves, releases and clears are left out. A key is sent on key-down
// (held: true) and again on key-up (held: false, same label): only the key-down is an event.
export function parsePreviewInput(text, file) {
  const events = [];
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) return;
    let e;
    try {
      e = JSON.parse(line);
    } catch {
      throw new InputError(`preview input ${file} line ${i + 1}: not JSON`);
    }
    const input = e?.input;
    if (!Number.isFinite(e?.t) || !input) return;
    const id = `input:${i + 1}`;
    if (input.type === "pointer" && (input.phase === "down" || input.phase === "click")) {
      const at = `(${Math.round(input.x)}, ${Math.round(input.y)})`;
      events.push({
        id,
        t: e.t,
        clock: FOOTAGE,
        kind: `pointer-${input.phase}`,
        label: `${input.phase} at ${at}`,
        source: "preview input",
      });
    } else if (input.type === "key" && typeof input.label === "string" && input.held !== false) {
      events.push({
        id,
        t: e.t,
        clock: FOOTAGE,
        kind: "key",
        label: input.label,
        source: "preview input",
      });
    }
  });
  return events;
}

// Frame times in seconds, one per line (ffprobe's `-show_entries frame=best_effort_timestamp_time -of csv=p=0`).
export function parseFrameTimes(text) {
  const times = [];
  for (const line of text.split("\n")) {
    const v = Number.parseFloat(line.replace(/,.*$/, ""));
    if (Number.isFinite(v)) times.push(v);
  }
  return [...new Set(times)].sort((a, b) => a - b);
}

function median(xs) {
  const s = [...xs].sort((a, b) => a - b);
  return s.length ? s[Math.floor(s.length / 2)] : 0;
}

// The footage's span, its usual frame interval and its dropped-frame gaps (an interval over 1.5 times the usual one).
export function footageTimeline(times) {
  if (times.length === 0) return { start: 0, end: 0, interval: 0, dropped: [] };
  const deltas = times.slice(1).map((t, i) => t - times[i]);
  const interval = deltas.length ? median(deltas) : 0;
  const dropped = [];
  deltas.forEach((d, i) => {
    if (interval > 0 && d > interval * 1.5) {
      dropped.push({
        from: round(times[i]),
        to: round(times[i + 1]),
        missing: Math.round(d / interval) - 1,
      });
    }
  });
  return { start: times[0], end: times[times.length - 1] + interval, interval, dropped };
}

// Each clock's offset onto the footage clock from its sync marks. A mark on frame N says the event became visible
// between frame N-1 and frame N: the estimate is the middle and half that interval is its uncertainty. Marks that
// disagree widen the uncertainty to half their spread. Weak = uncertainty above maxUncertainty.
export function alignClocks({ events, marks, times, timeline, maxUncertainty }) {
  const byId = new Map(events.map((e) => [e.id, e]));
  const perClock = new Map();
  for (const m of marks) {
    const ev = byId.get(m.event);
    if (!ev) throw new InputError(`sync mark names event ${m.event}, which is in no events file`);
    let at;
    let u;
    if (m.frame !== undefined) {
      if (!times.length)
        throw new InputError(`sync mark ${m.event}@frame:${m.frame}: the frame times are unknown`);
      if (m.frame < 0 || m.frame >= times.length) {
        throw new InputError(
          `sync mark ${m.event}@frame:${m.frame}: the footage has frames 0-${times.length - 1}`,
        );
      }
      const prev = m.frame > 0 ? times[m.frame - 1] : times[0] - timeline.interval;
      at = (prev + times[m.frame]) / 2;
      u = (times[m.frame] - prev) / 2;
    } else {
      at = m.at;
      u = timeline.interval / 2;
    }
    const list = perClock.get(ev.clock) ?? [];
    list.push({ event: m.event, offset: at - ev.t, uncertainty: u });
    perClock.set(ev.clock, list);
  }
  const clocks = new Map();
  for (const clock of new Set(events.map((e) => e.clock))) {
    const list = perClock.get(clock);
    if (!list) {
      clocks.set(
        clock,
        clock === FOOTAGE
          ? { clock, marks: 0, offset: 0, uncertainty: 0, strength: "same clock" }
          : { clock, marks: 0, offset: null, uncertainty: null, strength: "no sync mark" },
      );
      continue;
    }
    const offsets = list.map((m) => m.offset);
    const offset = offsets.reduce((a, b) => a + b, 0) / offsets.length;
    const spread = (Math.max(...offsets) - Math.min(...offsets)) / 2;
    const uncertainty = Math.max(spread, ...list.map((m) => m.uncertainty));
    clocks.set(clock, {
      clock,
      marks: list.length,
      offset: round(offset),
      uncertainty: round(uncertainty),
      strength: uncertainty > maxUncertainty ? "weak" : "strong",
    });
  }
  return clocks;
}

// Where an event lands on the footage and what can honestly be said about it. A mapped time proves when the event
// was dispatched, not that anyone saw it: the best status is "on-video", and weak alignment says "uncertain".
export function placeEvent(ev, clock, timeline, frameTimesKnown) {
  if (clock.offset === null)
    return {
      at: null,
      uncertainty: null,
      status: "unaligned",
      reason: `clock ${ev.clock} has no sync mark`,
    };
  const at = round(ev.t + clock.offset);
  const u = clock.uncertainty;
  const base = { at, uncertainty: u };
  if (!frameTimesKnown)
    return { ...base, status: "uncertain", reason: "the footage's frame times are unknown" };
  if (at + u < timeline.start || at - u >= timeline.end) {
    return {
      ...base,
      status: "not-on-video",
      reason: `at ${secs(at)}, outside the footage (${secs(timeline.start)}-${secs(timeline.end)})`,
    };
  }
  const gap = timeline.dropped.find((g) => at > g.from && at < g.to);
  if (gap)
    return {
      ...base,
      status: "dropped-frames",
      reason: `in ${gap.missing} dropped frames (${secs(gap.from)}-${secs(gap.to)})`,
    };
  if (clock.strength === "weak")
    return {
      ...base,
      status: "uncertain",
      reason: `clock ${ev.clock} is aligned to ±${secs(u)} only`,
    };
  if (at - u < timeline.start || at + u > timeline.end)
    return { ...base, status: "uncertain", reason: "at the edge of the footage" };
  return { ...base, status: "on-video", reason: "" };
}

// Stretches of the footage with no placed event for at least `quiet` seconds.
export function quietStretches(placedTimes, timeline, quiet) {
  const points = [
    timeline.start,
    ...placedTimes.filter((t) => t >= timeline.start && t <= timeline.end).sort((a, b) => a - b),
    timeline.end,
  ];
  const out = [];
  for (let i = 1; i < points.length; i++) {
    if (points[i] - points[i - 1] >= quiet)
      out.push({ from: round(points[i - 1]), to: round(points[i]) });
  }
  return out;
}

function parseSync(spec) {
  const m = /^(.+)@(?:frame:(\d+)|(-?\d+(?:\.\d+)?)s?)$/.exec(spec);
  if (!m) throw new InputError(`--sync ${spec}: use EVENT_ID@frame:N or EVENT_ID@SECONDS`);
  return m[2] !== undefined
    ? { event: m[1], frame: Number(m[2]) }
    : { event: m[1], at: Number(m[3]) };
}

// A frame file name inside the footage folder: no folder part, no "..".
const frameNameOk = (name) =>
  typeof name === "string" && !name.includes("/") && !name.includes("\\") && !name.includes("..");

// The footage and every input's content hash. Frames: DIR/frames.json {"frames": [{"file": "0001.png", "t": 0}]}.
function loadFootage({ video, frames, frameTimes }) {
  if (!!video === !!frames)
    throw new InputError("give exactly one of --video FILE or --frames DIR");
  const hashes = {};
  if (frames) {
    const dir = NodePath.resolve(frames);
    const listFile = NodePath.join(dir, "frames.json");
    const text = readText(listFile, "frames list");
    hashes[listFile] = sha256(text);
    let doc;
    try {
      doc = JSON.parse(text);
    } catch {
      throw new InputError(`frames list ${listFile}: not JSON`);
    }
    if (!Array.isArray(doc?.frames))
      throw new InputError(`frames list ${listFile}: needs a "frames" list`);
    const list = doc.frames.map((f, i) => {
      if (!frameNameOk(f?.file) || !Number.isFinite(f.t)) {
        throw new InputError(
          `frames list ${listFile}: frame ${i + 1} needs a "file" in the folder and a number "t"`,
        );
      }
      const file = NodePath.join(dir, f.file);
      if (!NodeFS.existsSync(file))
        throw new InputError(`frames list ${listFile}: ${f.file} is missing`);
      return { file, name: f.file, t: f.t, sha256: hashFile(file) };
    });
    list.sort((a, b) => a.t - b.t);
    for (const f of list) hashes[f.file] = f.sha256;
    return {
      kind: "frames",
      dir,
      frames: list,
      times: list.map((f) => f.t),
      known: list.length > 0,
      hashes,
    };
  }
  const file = NodePath.resolve(video);
  if (!NodeFS.existsSync(file)) throw new InputError(`video ${file}: missing`);
  hashes[file] = hashFile(file);
  let times = [];
  let timesFrom = "unknown";
  if (frameTimes) {
    const text = readText(frameTimes, "frame times");
    hashes[NodePath.resolve(frameTimes)] = sha256(text);
    times = parseFrameTimes(text);
    timesFrom = "file";
  } else if (which("ffprobe")) {
    const r = NodeChildProcess.spawnSync(
      "ffprobe",
      [
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "frame=best_effort_timestamp_time",
        "-of",
        "csv=p=0",
        file,
      ],
      { encoding: "utf8", maxBuffer: 256 * 1024 * 1024 },
    );
    if (r.status === 0) {
      times = parseFrameTimes(r.stdout);
      timesFrom = "ffprobe";
    }
  }
  return { kind: "video", file, times, timesFrom, known: times.length > 0, hashes };
}

// A frame's small copy for the page, kept by content hash so a rerun decodes nothing it has seen.
function frameThumb(out, frame, stats, maxW = FRAME_MAX_W, maxH = FRAME_MAX_H) {
  const name = `${frame.sha256.slice(0, 24)}-${maxW}x${maxH}.png`;
  const file = NodePath.join(out, "thumbs", name);
  if (NodeFS.existsSync(file)) {
    stats.reused++;
    return file;
  }
  const img = decodePng(NodeFS.readFileSync(frame.file));
  const k = Math.min(1, maxW / img.width, maxH / img.height);
  const small =
    k < 1
      ? downscale(
          img,
          Math.max(1, Math.round(img.width * k)),
          Math.max(1, Math.round(img.height * k)),
        )
      : img;
  NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
  writeAtomic(file, encodePng(small));
  stats.decoded++;
  return file;
}

function readManifest(out) {
  try {
    const doc = JSON.parse(NodeFS.readFileSync(NodePath.join(out, "replay.json"), "utf8"));
    return doc.version === VERSION ? doc : undefined;
  } catch {
    return undefined;
  }
}

// Build (or reuse) the replay in `out`: replay.json is written last and names the page's hash, so a run that stopped
// before the end, or a page changed since, is rebuilt rather than trusted.
export function replay({
  events: eventFiles = [],
  video,
  frames,
  frameTimes,
  previewInput,
  sync = [],
  out,
  quiet = 5,
  maxUncertainty = 0.25,
  title = "Event replay",
}) {
  out = NodePath.resolve(out);
  const started = Date.now();
  const footage = loadFootage({ video, frames, frameTimes });
  const hashes = { ...footage.hashes };
  const events = [];
  const marks = sync.map(parseSync);
  for (const f of eventFiles) {
    const text = readText(f, "events");
    hashes[NodePath.resolve(f)] = sha256(text);
    const parsed = parseEvents(text, f);
    events.push(...parsed.events);
    marks.push(...parsed.marks);
  }
  let inputFile = previewInput;
  if (!inputFile && footage.kind === "video") {
    const beside = footage.file.replace(/\.[^./]+$/, ".input.jsonl");
    if (NodeFS.existsSync(beside)) inputFile = beside;
  }
  if (inputFile) {
    const text = readText(inputFile, "preview input");
    hashes[NodePath.resolve(inputFile)] = sha256(text);
    events.push(...parsePreviewInput(text, inputFile));
  }
  const ids = new Set();
  for (const e of events) {
    if (ids.has(e.id)) throw new InputError(`event id ${e.id} is used twice`);
    ids.add(e.id);
  }
  const options = { quiet, maxUncertainty, title, sync: marks };
  const inputKey = sha256(
    JSON.stringify({ version: VERSION, options, hashes: Object.entries(hashes).sort() }),
  );
  const old = readManifest(out);
  const pageFile = NodePath.join(out, "replay.html");
  // A big video is kept beside the page as a copy: the page is only whole while that copy is.
  const copyOk = (c) =>
    !c ||
    (NodeFS.existsSync(NodePath.join(out, c.file)) &&
      hashFile(NodePath.join(out, c.file)) === c.sha256);
  if (
    old?.inputKey === inputKey &&
    NodeFS.existsSync(pageFile) &&
    hashFile(pageFile) === old.page.sha256 &&
    copyOk(old.footageCopy)
  ) {
    return { ...old, reused: true, ms: Date.now() - started };
  }

  const timeline = footageTimeline(footage.times);
  const clocks = alignClocks({ events, marks, times: footage.times, timeline, maxUncertainty });
  const placed = events
    .map((e) => ({ ...e, ...placeEvent(e, clocks.get(e.clock), timeline, footage.known) }))
    .sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity) || a.t - b.t);
  const onFootage = placed.filter((e) => e.at !== null && e.status !== "not-on-video");
  const report = {
    version: VERSION,
    inputKey,
    title,
    footage: {
      kind: footage.kind,
      ...(footage.kind === "video"
        ? {
            file: footage.file,
            frameTimes: footage.timesFrom,
            sha256: footage.hashes[footage.file],
          }
        : {
            dir: footage.dir,
            list: footage.frames.map((x) => ({ file: x.name, t: x.t, sha256: x.sha256 })),
          }),
      frames: footage.times.length,
      start: round(timeline.start),
      end: round(timeline.end),
      interval: round(timeline.interval),
      dropped: timeline.dropped,
    },
    clocks: [...clocks.values()],
    events: placed,
    quiet: footage.known
      ? quietStretches(
          onFootage.map((e) => e.at),
          timeline,
          quiet,
        )
      : [],
    quietSeconds: quiet,
    counts: Object.fromEntries(
      STATUSES.map((s) => [s, placed.filter((e) => e.status === s).length]),
    ),
  };

  NodeFS.mkdirSync(out, { recursive: true });
  const stats = { decoded: 0, reused: 0 };
  let media;
  let footageCopy;
  if (footage.kind === "frames") {
    media = {
      kind: "frames",
      frames: footage.frames.map((f) => ({
        t: f.t,
        src: `data:image/png;base64,${NodeFS.readFileSync(frameThumb(out, f, stats)).toString("base64")}`,
      })),
    };
  } else {
    const ext = NodePath.extname(footage.file).toLowerCase();
    const type = VIDEO_TYPES[ext] ?? "video/webm";
    const size = NodeFS.statSync(footage.file).size;
    if (size <= EMBED_VIDEO_MAX) {
      media = {
        kind: "video",
        src: `data:${type};base64,${NodeFS.readFileSync(footage.file).toString("base64")}`,
        type,
      };
    } else {
      const copy = NodePath.join(out, `footage${ext}`);
      if (!NodeFS.existsSync(copy) || hashFile(copy) !== footage.hashes[footage.file]) {
        NodeFS.copyFileSync(footage.file, `${copy}.${process.pid}.tmp`);
        NodeFS.renameSync(`${copy}.${process.pid}.tmp`, copy);
      }
      footageCopy = { file: `footage${ext}`, sha256: footage.hashes[footage.file] };
      media = {
        kind: "video",
        src: `footage${ext}`,
        type,
        note: `the video (${(size / 1048576).toFixed(1)} MB) is too big to embed: keep footage${ext} beside this page`,
      };
    }
  }
  const html = renderPage(report, media);
  writeAtomic(pageFile, html);
  report.page = { file: "replay.html", sha256: sha256(html), bytes: Buffer.byteLength(html) };
  report.thumbs = stats;
  if (footageCopy) report.footageCopy = footageCopy;
  writeAtomic(NodePath.join(out, "replay.json"), `${JSON.stringify(report, null, 2)}\n`);
  return { ...report, reused: false, ms: Date.now() - started };
}

export function summaryLines(r, out) {
  const lines = [];
  const f = r.footage;
  lines.push(
    `footage: ${f.kind}, ${f.frames} frames, ${secs(f.start)}-${secs(f.end)}${f.frameTimes === "unknown" ? " (frame times unknown: no ffprobe and no --frame-times)" : ""}`,
  );
  for (const g of f.dropped)
    lines.push(`dropped: ${g.missing} frames between ${secs(g.from)} and ${secs(g.to)}`);
  for (const c of r.clocks) {
    if (c.clock === FOOTAGE && c.marks === 0) continue;
    lines.push(
      c.offset === null
        ? `clock ${c.clock}: no sync mark, its events are not placed`
        : `clock ${c.clock}: offset ${c.offset >= 0 ? "+" : ""}${c.offset.toFixed(3)} s ± ${c.uncertainty.toFixed(3)} s from ${c.marks} sync mark${c.marks === 1 ? "" : "s"} (${c.strength})`,
    );
  }
  for (const e of r.events)
    if (e.status !== "on-video")
      lines.push(`${e.status}: ${e.id} ${e.label}${e.reason ? ` (${e.reason})` : ""}`);
  for (const q of r.quiet) lines.push(`quiet: ${secs(q.from)}-${secs(q.to)}`);
  const counts = STATUSES.filter((s) => r.counts[s])
    .map((s) => `${r.counts[s]} ${s}`)
    .join(", ");
  lines.push(
    `events ${r.events.length}${counts ? `: ${counts}` : ": none"}; page ${NodePath.join(out, "replay.html")}${r.reused ? " (reused, inputs unchanged)" : ""}; ${r.ms} ms`,
  );
  return lines;
}

// Stills strip: up to STILLS stills side by side at STILL_H pixels high, one PNG. A red bar between two stills marks
// dropped frames between them, and a band under the stills is blue under the one nearest the selected moment.
const GAP_W = 6;
const BAND_H = 6;
function stillStrip(stills, selected) {
  const imgs = stills.map(({ file }) => {
    const img = decodePng(NodeFS.readFileSync(file));
    const k = Math.min(1, STILL_H / img.height);
    return k < 1
      ? downscale(
          img,
          Math.max(1, Math.round(img.width * k)),
          Math.max(1, Math.round(img.height * k)),
        )
      : img;
  });
  const gapW = (i) => (i > 0 && stills[i].gapBefore > 0 ? GAP_W : 0);
  const width = imgs.reduce((a, img, i) => a + gapW(i) + img.width, 0);
  const stillsH = Math.max(...imgs.map((i) => i.height));
  const height = stillsH + BAND_H;
  const data = new Uint8Array(width * height * 4);
  const fill = (x0, y0, w, h, [r, g, b]) => {
    for (let y = y0; y < y0 + h; y++)
      for (let x = x0; x < x0 + w; x++) data.set([r, g, b, 255], (y * width + x) * 4);
  };
  let x0 = 0;
  imgs.forEach((img, i) => {
    if (gapW(i)) {
      fill(x0, 0, GAP_W, height, [208, 48, 48]);
      x0 += GAP_W;
    }
    for (let y = 0; y < img.height; y++)
      data.set(img.data.subarray(y * img.width * 4, (y + 1) * img.width * 4), (y * width + x0) * 4);
    fill(x0, stillsH, img.width, BAND_H, i === selected ? [37, 99, 235] : [128, 128, 128]);
    x0 += img.width;
  });
  return encodePng({ width, height, data });
}

const evenPick = (list, n) =>
  list.length <= n
    ? list
    : Array.from({ length: n }, (_, i) => list[Math.round((i * (list.length - 1)) / (n - 1))]);

// Each still's footage time, the dropped frames between it and the one before, and which still is nearest the
// selected moment, as data and as one caption line: the strip alone would make a gap look like any other interval.
function stillsCaption(times, dropped, center) {
  const stills = times.map((t, i) => ({
    t: round(t),
    gapBefore:
      i === 0
        ? 0
        : dropped
            .filter((g) => g.from < t && g.to > times[i - 1])
            .reduce((a, g) => a + g.missing, 0),
  }));
  let selected = 0;
  times.forEach((t, i) => {
    if (Math.abs(t - center) < Math.abs(times[selected] - center)) selected = i;
  });
  const caption =
    `stills at ${stills.map((x, i) => `${x.gapBefore ? `[${x.gapBefore} dropped] ` : ""}${i === selected ? `*${x.t.toFixed(2)}*` : x.t.toFixed(2)}`).join(", ")} s` +
    ` (*selected moment ${round(center).toFixed(2)} s*)`;
  return { stills, selected, caption };
}

// A clip's build folder from a run that is still going (its process is alive) is not a leftover.
function partialAlive(name) {
  const pid = Number(name.slice(name.lastIndexOf("-") + 1));
  if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
}

// The replay's footage must still be what the replay saw: frames named in replay.json (checked again, so an edited
// manifest cannot reach outside the folder) with the same content hash, or the same video.
function checkedFrames(f, from, to) {
  if (!Array.isArray(f.list)) throw new InputError("replay.json lists no frames: run replay again");
  return f.list
    .filter((x) => x.t >= from && x.t < to)
    .sort((a, b) => a.t - b.t)
    .map((x) => {
      if (!frameNameOk(x.file))
        throw new InputError(`replay.json: frame ${x.file} is not a file in the footage folder`);
      const file = NodePath.join(f.dir, x.file);
      if (!NodeFS.existsSync(file) || hashFile(file) !== x.sha256)
        throw new InputError(
          `footage frame ${x.file} changed or is gone since the replay: run replay again`,
        );
      return { ...x, path: file };
    });
}

// A clip around an event or a time, clamped to the footage, from the last replay in `out`. Built in a .partial
// folder and renamed when complete: a stopped clip is never taken for a finished one, and a rerun reuses it.
export function clip({ out, event, at, window = 3 }) {
  out = NodePath.resolve(out);
  const r = readManifest(out);
  if (!r) throw new InputError(`${out}: no replay.json from this tool version: run replay first`);
  let center = at;
  let name = `t${at}`;
  if (event !== undefined) {
    const ev = r.events.find((e) => e.id === event);
    if (!ev) throw new InputError(`event ${event}: not in the replay`);
    if (ev.at === null || ev.status === "not-on-video")
      throw new InputError(`event ${event} is not on the footage (${ev.status}: ${ev.reason})`);
    center = ev.at;
    name = event;
  }
  if (!Number.isFinite(center)) throw new InputError("clip needs --event ID or --at SECONDS");
  if (!(window > 0)) throw new InputError("--window must be above 0");
  const f = r.footage;
  if (f.frames === 0)
    throw new InputError(
      "the footage's frame times are unknown: give --frame-times to replay first",
    );
  const from = round(Math.max(f.start, center - window));
  const to = round(Math.min(f.end, center + window));
  if (to <= from)
    throw new InputError(
      `${secs(center)} is outside the footage (${secs(f.start)}-${secs(f.end)})`,
    );
  const clamped = [
    center - window < f.start ? "start" : null,
    center + window > f.end ? "end" : null,
  ].filter(Boolean);
  const key = sha256(
    JSON.stringify({ inputKey: r.inputKey, from, to, center: round(center) }),
  ).slice(0, 12);
  const safe = name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 60);
  const dir = NodePath.join(out, "clips", `${safe}-${key}`);
  const base = { dir, from, to, clamped };
  const finished = () =>
    NodeFS.existsSync(NodePath.join(dir, "clip.json"))
      ? {
          ...base,
          ...JSON.parse(NodeFS.readFileSync(NodePath.join(dir, "clip.json"), "utf8")),
          reused: true,
        }
      : undefined;
  const done = finished();
  if (done) return done;
  // Leftovers of stopped clip runs are never read: remove them. A run of the same clip that is still going is left.
  const clips = NodePath.dirname(dir);
  if (NodeFS.existsSync(clips)) {
    for (const n of NodeFS.readdirSync(clips))
      if (n.startsWith(`${NodePath.basename(dir)}.partial-`) && !partialAlive(n))
        NodeFS.rmSync(NodePath.join(clips, n), { recursive: true, force: true });
  }
  const tmp = `${dir}.partial-${process.pid}`;
  NodeFS.rmSync(tmp, { recursive: true, force: true });
  NodeFS.mkdirSync(tmp, { recursive: true });
  const doc = { from, to, center: round(center), clamped };
  const gaps = f.dropped.filter((g) => g.to > from && g.from < to);
  if (gaps.length) doc.gaps = gaps;
  try {
    if (f.kind === "frames") {
      const list = checkedFrames(f, from, to);
      NodeFS.mkdirSync(NodePath.join(tmp, "frames"));
      for (const x of list) NodeFS.copyFileSync(x.path, NodePath.join(tmp, "frames", x.file));
      writeAtomic(
        NodePath.join(tmp, "frames", "frames.json"),
        `${JSON.stringify({ frames: list.map((x) => ({ file: x.file, t: x.t })) }, null, 2)}\n`,
      );
      doc.frames = list.length;
      if (list.length) {
        const picked = evenPick(list, STILLS);
        const c = stillsCaption(
          picked.map((x) => x.t),
          f.dropped,
          center,
        );
        Object.assign(doc, c);
        writeAtomic(
          NodePath.join(tmp, "strip.png"),
          stillStrip(
            picked.map((x, i) => ({ file: x.path, gapBefore: c.stills[i].gapBefore })),
            c.selected,
          ),
        );
      }
    } else {
      if (!which("ffmpeg"))
        throw new InputError(
          "clipping a video needs ffmpeg, which is not installed (a frame strip needs nothing)",
        );
      if (!NodeFS.existsSync(f.file) || (f.sha256 && hashFile(f.file) !== f.sha256))
        throw new InputError(
          `video ${f.file} changed or is gone since the replay: run replay again`,
        );
      const ext = NodePath.extname(f.file);
      const run = (args) =>
        NodeChildProcess.spawnSync("ffmpeg", ["-v", "error", "-y", ...args], { stdio: "ignore" })
          .status === 0;
      if (
        !run([
          "-ss",
          String(from),
          "-to",
          String(to),
          "-i",
          f.file,
          "-c",
          "copy",
          NodePath.join(tmp, `clip${ext}`),
        ])
      )
        throw new InputError("ffmpeg could not cut the clip");
      doc.file = `clip${ext}`;
      doc.note = "cut without re-encoding: it may start up to one keyframe before the window";
      const shots = Array.from(
        { length: STILLS },
        (_, i) => from + ((to - from) * (i + 0.5)) / STILLS,
      )
        .map((t, i) => {
          const png = NodePath.join(tmp, `still-${i}.png`);
          return run(["-ss", String(t), "-i", f.file, "-frames:v", "1", png])
            ? { t, file: png }
            : null;
        })
        .filter(Boolean);
      if (shots.length) {
        const c = stillsCaption(
          shots.map((x) => x.t),
          f.dropped,
          center,
        );
        Object.assign(doc, c);
        writeAtomic(
          NodePath.join(tmp, "strip.png"),
          stillStrip(
            shots.map((x, i) => ({ file: x.file, gapBefore: c.stills[i].gapBefore })),
            c.selected,
          ),
        );
      }
      for (const s of shots) NodeFS.rmSync(s.file);
    }
  } catch (e) {
    NodeFS.rmSync(tmp, { recursive: true, force: true });
    throw e;
  }
  writeAtomic(NodePath.join(tmp, "clip.json"), `${JSON.stringify(doc, null, 2)}\n`);
  try {
    NodeFS.renameSync(tmp, dir);
  } catch (e) {
    // Another run of the same clip finished first: its clip is the same one.
    const other = finished();
    NodeFS.rmSync(tmp, { recursive: true, force: true });
    if (other) return other;
    throw e;
  }
  return { ...base, ...doc, reused: false };
}

const USAGE = `usage:
  event-replay.mjs replay (--video FILE [--frame-times FILE] | --frames DIR) [--events FILE]... [--sync ID@frame:N|ID@SECONDS]...
                   [--preview-input FILE] [--quiet SECONDS] [--max-uncertainty SECONDS] [--title TEXT] --out DIR
  event-replay.mjs clip --out DIR (--event ID | --at SECONDS) [--window SECONDS]`;

const num = (v, name, dflt) => {
  if (v === undefined) return dflt;
  const n = Number(v);
  if (!Number.isFinite(n)) throw new InputError(`--${name} must be a number`);
  return n;
};

export function main(argv) {
  const [command, ...rest] = argv;
  if (command === "replay") {
    const { values } = NodeUtil.parseArgs({
      args: rest,
      options: {
        out: { type: "string" },
        video: { type: "string" },
        frames: { type: "string" },
        "frame-times": { type: "string" },
        events: { type: "string", multiple: true },
        sync: { type: "string", multiple: true },
        "preview-input": { type: "string" },
        quiet: { type: "string" },
        "max-uncertainty": { type: "string" },
        title: { type: "string" },
      },
    });
    if (!values.out) throw new InputError(USAGE);
    const r = replay({
      out: values.out,
      video: values.video,
      frames: values.frames,
      frameTimes: values["frame-times"],
      events: values.events ?? [],
      sync: values.sync ?? [],
      previewInput: values["preview-input"],
      quiet: num(values.quiet, "quiet", 5),
      maxUncertainty: num(values["max-uncertainty"], "max-uncertainty", 0.25),
      title: values.title,
    });
    return summaryLines(r, values.out);
  }
  if (command === "clip") {
    const { values } = NodeUtil.parseArgs({
      args: rest,
      options: {
        out: { type: "string" },
        event: { type: "string" },
        at: { type: "string" },
        window: { type: "string" },
      },
    });
    if (!values.out || (values.event === undefined) === (values.at === undefined))
      throw new InputError(USAGE);
    const c = clip({
      out: values.out,
      event: values.event,
      at: num(values.at, "at", undefined),
      window: num(values.window, "window", 3),
    });
    const edge = c.clamped.length
      ? ` (window clamped at the ${c.clamped.join(" and ")} of the footage)`
      : "";
    const what = c.file ? c.file : `${c.frames} frames`;
    return [
      `clip ${secs(c.from)}-${secs(c.to)}${edge}: ${what}${c.note ? `; ${c.note}` : ""}`,
      ...(c.gaps ?? []).map(
        (g) => `dropped: ${g.missing} frames between ${secs(g.from)} and ${secs(g.to)}`,
      ),
      ...(c.caption ? [`strip.png: ${c.caption}`] : []),
      `${c.dir}${c.reused ? " (reused)" : ""}`,
    ];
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
      console.error(`event-replay: ${e.message}`);
      process.exit(2);
    }
    throw e;
  }
}
