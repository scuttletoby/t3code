// event-replay: one test per behaviour, on synthetic frames and events made here (no real footage).
import * as NodeAssert from "node:assert/strict";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeTest from "node:test";

import { decodePng, encodePng } from "../../matched-views/lib/png.mjs";
import { clip, replay } from "../event-replay.mjs";

const ROOT = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "event-replay-test-"));
NodeTest.after(() => NodeFS.rmSync(ROOT, { recursive: true, force: true }));

let n = 0;
function workspace() {
  const dir = NodePath.join(ROOT, `case-${++n}`);
  NodeFS.mkdirSync(NodePath.join(dir, "frames"), { recursive: true });
  return { dir, frames: NodePath.join(dir, "frames"), out: NodePath.join(dir, "out") };
}

// Frames at the given footage times: small solid images, each a different shade so every frame has its own hash.
function writeFrames(dir, times) {
  const list = times.map((t, i) => {
    const data = new Uint8Array(32 * 24 * 4).fill(255);
    for (let p = 0; p < data.length; p += 4) data[p] = (i * 7) % 256;
    const file = `f${String(i).padStart(4, "0")}.png`;
    NodeFS.writeFileSync(NodePath.join(dir, file), encodePng({ width: 32, height: 24, data }));
    return { file, t };
  });
  NodeFS.writeFileSync(NodePath.join(dir, "frames.json"), JSON.stringify({ frames: list }));
}

const every = (from, to, step) =>
  Array.from(
    { length: Math.round((to - from) / step) },
    (_, i) => Math.round((from + i * step) * 1000) / 1000,
  );

function writeEvents(dir, name, events) {
  const file = NodePath.join(dir, name);
  NodeFS.writeFileSync(
    file,
    events.map((e) => JSON.stringify(e)).join("\n") + (events.length ? "\n" : ""),
  );
  return file;
}

const byId = (r, id) => r.events.find((e) => e.id === id);

NodeTest.test(
  "a sync mark on a frame aligns another clock onto the footage, with the offset and its uncertainty",
  () => {
    const w = workspace();
    writeFrames(w.frames, every(0, 5, 0.1)); // 50 frames, 0.0-4.9 s, footage ends at 5.0 s
    const events = writeEvents(w.dir, "run.jsonl", [
      { id: "cue", t: 1000, clock: "server", kind: "cue", label: "first cue" },
      { id: "reply", t: 1001, clock: "server", kind: "reply", label: "reply" },
    ]);
    // The cue is first visible on frame 12 (1.2 s): it appeared between 1.1 s and 1.2 s.
    const r = replay({ frames: w.frames, events: [events], sync: ["cue@frame:12"], out: w.out });
    const clock = r.clocks.find((c) => c.clock === "server");
    NodeAssert.equal(clock.marks, 1);
    NodeAssert.ok(Math.abs(clock.offset - (1.15 - 1000)) < 1e-6, `offset ${clock.offset}`);
    NodeAssert.ok(Math.abs(clock.uncertainty - 0.05) < 1e-6, `uncertainty ${clock.uncertainty}`);
    NodeAssert.equal(clock.strength, "strong");
    const reply = byId(r, "reply");
    NodeAssert.ok(Math.abs(reply.at - 2.15) < 1e-6);
    NodeAssert.equal(reply.status, "on-video");
    const html = NodeFS.readFileSync(NodePath.join(w.out, "replay.html"), "utf8");
    NodeAssert.match(html, /offset −998\.850 s ± 0\.050 s/);
  },
);

NodeTest.test("weak alignment marks events uncertain and never claims they were seen", () => {
  const w = workspace();
  writeFrames(w.frames, every(0, 5, 0.1));
  const events = writeEvents(w.dir, "run.jsonl", [
    { id: "a", t: 10, clock: "server", kind: "cue", syncAt: 1 },
    { id: "b", t: 12, clock: "server", kind: "cue", syncAt: 4 }, // disagrees with a by one second
    { id: "c", t: 11, clock: "server", kind: "cue" },
  ]);
  const r = replay({ frames: w.frames, events: [events], out: w.out });
  NodeAssert.equal(r.clocks.find((c) => c.clock === "server").strength, "weak");
  NodeAssert.equal(byId(r, "c").status, "uncertain");
  const html = NodeFS.readFileSync(NodePath.join(w.out, "replay.html"), "utf8");
  NodeAssert.doesNotMatch(html.replace(/does not mean anyone saw it/, ""), /\bseen\b|\bsaw\b/i);
});

NodeTest.test(
  "a gap in frame timestamps is reported as dropped frames and an event inside it says so",
  () => {
    const w = workspace();
    writeFrames(w.frames, [...every(0, 2, 0.1), ...every(3, 4, 0.1)]); // nothing between 1.9 s and 3.0 s
    const events = writeEvents(w.dir, "run.jsonl", [{ id: "hit", t: 2.5, kind: "hit" }]);
    const r = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.deepEqual(r.footage.dropped, [{ from: 1.9, to: 3, missing: 10 }]);
    NodeAssert.equal(byId(r, "hit").status, "dropped-frames");
    // The clip's still strip shows the gap: a red bar between the stills either side, and the caption says so.
    const c = clip({ out: w.out, event: "hit", window: 1.5 });
    NodeAssert.deepEqual(c.gaps, [{ from: 1.9, to: 3, missing: 10 }]);
    NodeAssert.equal(c.stills.filter((x) => x.gapBefore === 10).length, 1);
    NodeAssert.match(c.caption, /\[10 dropped\] /);
    const strip = decodePng(NodeFS.readFileSync(NodePath.join(c.dir, "strip.png")));
    NodeAssert.equal(strip.width, 8 * 32 + 6);
  },
);

NodeTest.test(
  "events before or after the footage are marked not on video, and a clock without sync marks is not placed",
  () => {
    const w = workspace();
    writeFrames(w.frames, every(0, 5, 0.1));
    const events = writeEvents(w.dir, "run.jsonl", [
      { id: "early", t: -1, kind: "x" },
      { id: "late", t: 7, kind: "x" },
      { id: "inside", t: 2, kind: "x" },
      { id: "other", t: 2, clock: "device", kind: "x" },
    ]);
    const r = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.equal(byId(r, "early").status, "not-on-video");
    NodeAssert.equal(byId(r, "late").status, "not-on-video");
    NodeAssert.equal(byId(r, "inside").status, "on-video");
    NodeAssert.equal(byId(r, "other").status, "unaligned");
    NodeAssert.equal(byId(r, "other").at, null);
  },
);

NodeTest.test("a clip window is clamped at the start and the end of the footage", () => {
  const w = workspace();
  writeFrames(w.frames, every(0, 5, 0.1));
  const events = writeEvents(w.dir, "run.jsonl", [
    { id: "first", t: 0.5, kind: "x" },
    { id: "last", t: 4.8, kind: "x" },
  ]);
  replay({ frames: w.frames, events: [events], out: w.out });
  const a = clip({ out: w.out, event: "first", window: 2 });
  NodeAssert.deepEqual([a.from, a.to, a.clamped], [0, 2.5, ["start"]]);
  NodeAssert.equal(a.frames, 25);
  const strip = decodePng(NodeFS.readFileSync(NodePath.join(a.dir, "strip.png")));
  NodeAssert.equal(strip.width, 8 * 32); // eight stills from the window, side by side
  const b = clip({ out: w.out, event: "last", window: 2 });
  NodeAssert.deepEqual([b.from, b.to, b.clamped], [2.8, 5, ["end"]]);
  NodeAssert.equal(b.frames, 22);
  NodeAssert.throws(() => clip({ out: w.out, at: 9, window: 2 }), /outside the footage/);
});

NodeTest.test(
  "a rerun with unchanged inputs reuses the page and the clips; a changed input rebuilds",
  () => {
    const w = workspace();
    writeFrames(w.frames, every(0, 3, 0.1));
    const events = writeEvents(w.dir, "run.jsonl", [{ id: "x", t: 1, kind: "x" }]);
    const first = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.equal(first.reused, false);
    const page = NodePath.join(w.out, "replay.html");
    const mtime = NodeFS.statSync(page).mtimeMs;
    const second = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.equal(second.reused, true);
    NodeAssert.equal(NodeFS.statSync(page).mtimeMs, mtime);
    const c1 = clip({ out: w.out, event: "x", window: 1 });
    const c2 = clip({ out: w.out, event: "x", window: 1 });
    NodeAssert.equal(c1.reused, false);
    NodeAssert.equal(c2.reused, true);
    NodeAssert.equal(c2.dir, c1.dir);
    writeEvents(w.dir, "run.jsonl", [{ id: "x", t: 1.5, kind: "x" }]);
    const third = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.equal(third.reused, false);
    NodeAssert.equal(byId(third, "x").at, 1.5);
    // A clip is cut from the frames the replay saw: a frame changed since then stops it instead of a stale clip.
    NodeFS.writeFileSync(
      NodePath.join(w.frames, "f0010.png"),
      NodeFS.readFileSync(NodePath.join(w.frames, "f0011.png")),
    );
    NodeAssert.throws(() => clip({ out: w.out, event: "x", window: 0.8 }), /run replay again/);
    // A big video is kept beside the page: deleting that copy makes the rerun rebuild, not report "reused".
    const big = NodePath.join(w.dir, "big.webm");
    NodeFS.writeFileSync(big, Buffer.alloc(17 * 1024 * 1024, 1));
    const times = NodePath.join(w.dir, "times.txt");
    NodeFS.writeFileSync(times, every(0, 3, 0.1).join("\n"));
    const v = NodePath.join(w.dir, "out-video");
    replay({ video: big, frameTimes: times, out: v });
    NodeAssert.equal(replay({ video: big, frameTimes: times, out: v }).reused, true);
    NodeFS.rmSync(NodePath.join(v, "footage.webm"));
    NodeAssert.equal(replay({ video: big, frameTimes: times, out: v }).reused, false);
    NodeAssert.ok(NodeFS.existsSync(NodePath.join(v, "footage.webm")));
  },
);

NodeTest.test("a stopped run's partial output is rebuilt, never reused", () => {
  const w = workspace();
  writeFrames(w.frames, every(0, 3, 0.1));
  const events = writeEvents(w.dir, "run.jsonl", [{ id: "x", t: 1, kind: "x" }]);
  replay({ frames: w.frames, events: [events], out: w.out });
  const page = NodePath.join(w.out, "replay.html");
  const full = NodeFS.readFileSync(page, "utf8");
  NodeFS.writeFileSync(page, full.slice(0, 200)); // the page was cut off half-way
  const again = replay({ frames: w.frames, events: [events], out: w.out });
  NodeAssert.equal(again.reused, false);
  NodeAssert.equal(NodeFS.readFileSync(page, "utf8"), full);
  // A clip folder left half-built by a stopped run is not taken for the clip.
  const done = clip({ out: w.out, event: "x", window: 1 });
  NodeFS.rmSync(done.dir, { recursive: true });
  NodeFS.mkdirSync(`${done.dir}.partial-99999`, { recursive: true });
  const redo = clip({ out: w.out, event: "x", window: 1 });
  NodeAssert.equal(redo.reused, false);
  NodeAssert.ok(NodeFS.existsSync(NodePath.join(redo.dir, "clip.json")));
  NodeAssert.equal(NodeFS.existsSync(`${done.dir}.partial-99999`), false);
  // The build folder of a run of the same clip that is still going (its process is alive) is left alone.
  const other = clip({ out: w.out, event: "x", window: 0.5 });
  NodeFS.rmSync(other.dir, { recursive: true });
  const live = `${other.dir}.partial-${process.ppid}`;
  NodeFS.mkdirSync(live, { recursive: true });
  NodeAssert.equal(clip({ out: w.out, event: "x", window: 0.5 }).reused, false);
  NodeAssert.ok(NodeFS.existsSync(live));
});

NodeTest.test(
  "an empty events file gives a page that says there are no events, and the footage is all quiet",
  () => {
    const w = workspace();
    writeFrames(w.frames, every(0, 6, 0.5));
    const events = writeEvents(w.dir, "run.jsonl", []);
    const r = replay({ frames: w.frames, events: [events], out: w.out });
    NodeAssert.deepEqual(r.events, []);
    NodeAssert.deepEqual(r.quiet, [{ from: 0, to: 6 }]);
    NodeAssert.match(
      NodeFS.readFileSync(NodePath.join(w.out, "replay.html"), "utf8"),
      /No events in the event files/,
    );
  },
);

NodeTest.test(
  "a T3 preview recording's input sidecar is read as events on the footage clock",
  () => {
    const w = workspace();
    const video = NodePath.join(w.dir, "browser-recording-test.webm");
    NodeFS.writeFileSync(video, Buffer.from("not a real video: the page only embeds it"));
    NodeFS.writeFileSync(
      NodePath.join(w.dir, "browser-recording-test.input.jsonl"),
      [
        { t: 0.5, input: { type: "pointer", phase: "move", x: 1, y: 1, width: 10, height: 10 } },
        {
          t: 1.0,
          input: { type: "pointer", phase: "click", x: 40.4, y: 60.6, width: 10, height: 10 },
        },
        { t: 2.0, input: { type: "key", label: "Enter", held: true, width: 40 } },
        { t: 2.1, input: { type: "key", label: "Enter", held: false, width: 40 } }, // key-up: no second event
      ]
        .map((e) => JSON.stringify(e))
        .join("\n"),
    );
    const times = NodePath.join(w.dir, "times.txt");
    NodeFS.writeFileSync(times, every(0, 3, 0.1).join("\n"));
    const r = replay({ video, frameTimes: times, out: w.out });
    NodeAssert.deepEqual(
      r.events.map((e) => [e.kind, e.label, e.at, e.status]),
      [
        ["pointer-click", "click at (40, 61)", 1, "on-video"],
        ["key", "Enter", 2, "on-video"],
      ],
    );
  },
);

NodeTest.test(
  "a video clip is an ffmpeg stream copy of the window, with the still strip",
  // oxlint-disable-next-line t3code/no-global-process-runtime -- plain Node test, no Effect runtime; Windows cannot run the shebang fake ffmpeg.
  { skip: process.platform === "win32" && "the fake ffmpeg is a shebang script" },
  () => {
    const w = workspace();
    // A fake ffmpeg on PATH: it logs its arguments and writes a small PNG for a still, a stand-in file otherwise.
    const bin = NodePath.join(w.dir, "bin");
    NodeFS.mkdirSync(bin);
    writeFrames(w.frames, [0]);
    const log = NodePath.join(w.dir, "ffmpeg.log");
    NodeFS.writeFileSync(
      NodePath.join(bin, "ffmpeg"),
      `#!${process.execPath}
const fs = require("node:fs");
const args = process.argv.slice(2);
fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify(args) + "\\n");
const target = args.at(-1);
if (target.endsWith(".png")) fs.copyFileSync(${JSON.stringify(NodePath.join(w.frames, "f0000.png"))}, target);
else if (!args.includes("-version")) fs.writeFileSync(target, "clip");
`,
      { mode: 0o755 },
    );
    const video = NodePath.join(w.dir, "run.mp4");
    NodeFS.writeFileSync(video, Buffer.from("stand-in video"));
    const times = NodePath.join(w.dir, "times.txt");
    NodeFS.writeFileSync(times, every(0, 10, 0.5).join("\n"));
    const events = writeEvents(w.dir, "run.jsonl", [{ id: "x", t: 4, kind: "x" }]);
    replay({ video, frameTimes: times, events: [events], out: w.out });
    const path = process.env.PATH;
    process.env.PATH = `${bin}${NodePath.delimiter}${path}`;
    try {
      const c = clip({ out: w.out, event: "x", window: 2 });
      NodeAssert.equal(c.file, "clip.mp4");
      NodeAssert.ok(NodeFS.existsSync(NodePath.join(c.dir, "clip.mp4")));
      NodeAssert.equal(
        decodePng(NodeFS.readFileSync(NodePath.join(c.dir, "strip.png"))).width,
        8 * 32,
      );
      const calls = NodeFS.readFileSync(log, "utf8")
        .trim()
        .split("\n")
        .map((l) => JSON.parse(l));
      NodeAssert.ok(
        calls.some(
          (a) =>
            a.join(" ") ===
            `-v error -y -ss 2 -to 6 -i ${video} -c copy ${NodePath.join(`${c.dir}.partial-${process.pid}`, "clip.mp4")}`,
        ),
      );
      NodeAssert.equal(c.stills.length, 8);
    } finally {
      process.env.PATH = path;
    }
  },
);
