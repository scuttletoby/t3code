// Run only on a disposable filesystem. Tests use synthetic siblings exclusively.
import * as NodeAssert from "node:assert/strict";
import * as NodeEvents from "node:events";
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { platform, stage } from "./copy.mjs";
import { configuration } from "./windows.mjs";

const { join } = NodePath;
const win = platform === "win32";
const tmp = NodeFS.mkdtempSync(join(NodeFS.realpathSync.native(NodeOS.tmpdir()), "copy-"));
const dir = (...parts) => {
  const path = join(...parts);
  NodeFS.mkdirSync(path, { recursive: true });
  return path;
};
const read = (file) => NodeFS.readFileSync(file, "utf8");
const write = (file, value = "marker") => NodeFS.writeFileSync(file, value);
const socket = NodeNet.createServer();

try {
  const config = configuration("C:\\Copy & Test");
  NodeAssert.ok(config.includes("Copy &amp; Test"));
  NodeAssert.equal(config.match(/<MappedFolder>/g)?.length, 1);
  NodeAssert.ok(config.includes("<ReadOnly>true</ReadOnly>"));
  for (const tag of [
    "Networking",
    "ClipboardRedirection",
    "PrinterRedirection",
    "AudioInput",
    "VideoInput",
    "VGpu",
  ])
    NodeAssert.ok(config.includes("<" + tag + ">Disable</" + tag + ">"));
  NodeAssert.throws(() => configuration("C:\\%variable%"), /literal/);
  const source = dir(tmp, "source"),
    state = dir(tmp, "state"),
    runs = dir(tmp, "staging");
  const launch = (hook) => stage(runs, source, [state], hook);
  const note = join(source, "note.txt");
  write(note);
  write(join(source, "delete.txt"));
  write(join(dir(state, "pi"), "entry"));
  write(join(dir(state, "t3"), "entry"));
  for (const root of [state, dir(state, "pi", "nested")])
    NodeAssert.throws(() => stage(runs, root, [join(state, "pi"), join(state, "t3")]), /Overlaps/);
  NodeFS.symlinkSync(state, join(tmp, "alias"), win ? "junction" : "dir");
  NodeAssert.throws(() => stage(runs, join(tmp, "alias"), [state]), /canonical/);
  NodeAssert.throws(() => stage(runs, state, [join(tmp, "alias")]), /Overlaps/);
  NodeAssert.equal(read(join(tmp, "alias", "pi", "entry")), "marker");
  const outside = join(state, "private");
  write(outside);
  NodeFS.linkSync(outside, join(source, "shared"));
  NodeFS.symlinkSync(state, join(source, "alias"), win ? "junction" : "dir");
  const skipped = [
    "shared",
    "alias",
    ".env.test",
    ".T3",
    ".PI",
    ".git",
    ".agents",
    ".claude",
    ".codex",
    ".vscode",
    "t3.json",
    "node_modules",
  ];
  for (const name of skipped.slice(2, -1)) write(join(source, name));
  NodeFS.linkSync(outside, join(dir(source, "node_modules"), "shared"));
  if (!win) {
    await NodeEvents.once(socket.listen(join(source, "socket")), "listening");
    skipped.push("socket");
    const client = NodeNet.createConnection(join(source, "socket"));
    await NodeEvents.once(client, "connect");
    client.destroy();
  }
  for (const path of skipped) NodeAssert.ok(NodeFS.lstatSync(join(source, path)));
  NodeAssert.equal(read(join(source, "alias", "private")), "marker");
  NodeAssert.equal(read(join(source, "shared")), "marker");
  const first = launch(),
    second = launch();
  NodeAssert.notEqual(first.work, second.work);
  NodeAssert.deepEqual(first.omitted.map(([name]) => name).sort(), skipped.sort());
  console.log("Omitted on import", first.omitted);
  NodeAssert.deepEqual(NodeFS.readdirSync(first.work).sort(), ["delete.txt", "note.txt"]);
  write(join(first.work, "note.txt"), "edited");
  NodeFS.unlinkSync(join(first.work, "delete.txt"));
  write(join(first.work, "new.txt"));
  write(join(first.work, "t3.json"));
  write(join(first.work, "package.json"));
  write(join(dir(first.work, "nested", ".git"), "config"));
  write(join(dir(first.work, ".pi"), "settings.json"));
  NodeFS.linkSync(outside, join(first.work, "second-link"));
  NodeFS.symlinkSync(state, join(first.work, "second-alias"), win ? "junction" : "dir");
  const report = first.finish();
  console.log("Proposed only", report);
  NodeAssert.deepEqual(report.changes, [
    { path: "delete.txt", kind: "delete" },
    { path: "note.txt", kind: "modify" },
    { path: "new.txt", kind: "add" },
  ]);
  NodeAssert.deepEqual(report.later.sort(), [
    ".pi/settings.json",
    "nested/.git/config",
    "package.json",
    "t3.json",
  ]);
  NodeAssert.deepEqual(
    report.omitted.map(([p]) => p),
    ["second-alias", "second-link"],
  );
  NodeAssert.equal(read(note), "marker");
  NodeAssert.equal(read(join(source, "t3.json")), "marker");
  NodeAssert.equal(read(join(source, "delete.txt")), "marker");
  NodeAssert.ok(!NodeFS.existsSync(join(source, "new.txt")));
  NodeAssert.equal(read(join(second.work, "note.txt")), "marker");
  NodeAssert.deepEqual(second.finish().changes, []);
  NodeAssert.throws(() => first.finish(), /Expired/);

  // No ticket is returned on partial import. A failed export is never resumed.
  const interrupt = () => {
    throw new Error("interrupted");
  };
  NodeAssert.throws(() => launch(interrupt), /interrupted/);
  const interrupted = launch();
  NodeAssert.throws(() => interrupted.finish(interrupt), /interrupted/);
  NodeAssert.throws(() => interrupted.finish(), /Expired/);
  NodeAssert.throws(
    () =>
      launch((p) => {
        if (p === "note.txt") write(note, "mutated");
      }),
    /File changed/,
  );
  const conflict = launch();
  write(note, "original restored");
  NodeAssert.throws(() => conflict.finish(), /Project changed/);
  const lateConflict = launch();
  NodeAssert.throws(
    () => lateConflict.finish(() => write(note, "new host edit")),
    /Source changed/,
  );
  const race = launch();
  NodeAssert.throws(
    () => race.finish((p) => write(join(race.work, p), "changed during export")),
    /File changed/,
  );
  for (const damage of [
    (work) => NodeFS.unlinkSync(join(work, "..", "ready")),
    (work) => write(join(work, "..", "ready"), "stale"),
    (work) => NodeFS.renameSync(work, work + "-old"),
    (work) => {
      NodeFS.renameSync(work, work + "-old");
      dir(work);
    },
    (work) => {
      for (const path of NodeFS.readdirSync(work)) NodeFS.unlinkSync(join(work, path));
    },
  ]) {
    const run = launch();
    damage(run.work);
    NodeAssert.throws(() => run.finish(), /ENOENT|Damaged|Replaced|Empty/);
  }
  NodeAssert.deepEqual(launch().finish().changes, []);
  NodeAssert.equal(read(note), "new host edit");
  console.log(
    "Independent runs, interruption, source races, stale tickets and missing, replaced or empty work verified",
  );
  if (process.argv.includes("--benchmark")) {
    const sample = dir(tmp, "sample"),
      cache = dir(sample, "node_modules", ".pnpm");
    const data = Buffer.alloc(1024, 65);
    for (let i = 0; i < 20000; i++) {
      const bucket = join(sample, "dir" + Math.floor(i / 100));
      if (i % 100 === 0) dir(bucket);
      write(join(bucket, i + ".txt"), data);
      if (i % 10 === 0) {
        const shared = join(tmp, "store" + Math.floor(i / 1000));
        if (i % 1000 === 0) write(shared, data);
        NodeFS.linkSync(shared, join(cache, i + ".dep"));
      }
    }
    const start = performance.now();
    const snapshot = stage(runs, sample, [state]);
    const elapsed = performance.now() - start;
    NodeAssert.equal(snapshot.bytes, 20000 * data.length);
    NodeAssert.deepEqual(
      snapshot.omitted.map(([p]) => p),
      ["node_modules"],
    );
    NodeAssert.deepEqual(snapshot.finish().changes, []);
    console.log("20,000 x 1 KiB plus 2,000 dependency links excluded", {
      importMs: Math.round(elapsed),
      reviewMs: Math.round(performance.now() - start - elapsed),
      copiedBytes: snapshot.bytes,
      allocatedFileBytes: snapshot.allocated,
    });
  }
} finally {
  socket.close();
  NodeFS.rmSync(tmp, { recursive: true, force: true, maxRetries: 3 });
}
