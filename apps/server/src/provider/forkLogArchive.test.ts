// oxlint-disable effecttsgo/node-builtin-import -- private real-inode fixture and producer receipt checks
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeSqlite from "node:sqlite";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { ThreadId } from "@t3tools/contracts";
import { it } from "@effect/vitest";
import { makeAsyncRotatingFileSink, openLogArchive } from "@t3tools/shared/logging";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as TestClock from "effect/testing/TestClock";
import { expect } from "vite-plus/test";
import { readLogArchiveAlarms } from "../fork/supervise/logArchiveAlarms.ts";
import { makeEventNdjsonLogStore } from "./EventNdjsonLogger.ts";

const fixture = Effect.gen(function* () {
  const files = yield* FileSystem.FileSystem;
  const dir = yield* files.makeTempDirectoryScoped();
  const queue = NodePath.join(dir, ".archive-v1");
  NodeFS.mkdirSync(queue, { mode: 0o700 });
  const db = () => new NodeSqlite.DatabaseSync(NodePath.join(queue, "producer.sqlite"));
  const provision = () =>
    NodeChildProcess.execFileSync("python3", [
      "-IB",
      NodePath.resolve(import.meta.dirname, "../../../../fork-kit/log-archive/bin/archive.py"),
      "provision",
      "--logs",
      dir,
    ]);
  return { dir, queue, db, provision };
});

const setup = fixture.pipe(Effect.tap(({ provision }) => Effect.sync(provision)));

it.layer(NodeServices.layer)("archive handoff", (it) => {
  it.effect.each(["locked", "damaged", "newer", "unsafe", "empty", "missing"] as const)(
    "keeps the provider ring writable when the archive is %s",
    (state) =>
      Effect.gen(function* () {
        const { dir, queue, db, provision } = yield* fixture;
        const logs = NodePath.join(dir, "provider");
        const path = NodePath.join(logs, "events.log");
        const source = NodePath.join(queue, "producer.sqlite");
        if (state === "damaged") NodeFS.writeFileSync(source, "broken");
        if (state === "empty") NodeFS.writeFileSync(source, "");
        if (state === "unsafe") NodeFS.chmodSync(queue, 0o755);
        const marker = NodePath.join(queue, "provider.outage");
        if (state === "locked") {
          provision();
          NodeFS.writeFileSync(marker, "");
          NodeFS.utimesSync(marker, 0, 0);
          yield* TestClock.adjust("1 minute");
        }
        using other = state === "locked" || state === "newer" ? db() : undefined;
        other?.exec(state === "locked" ? "BEGIN IMMEDIATE" : "PRAGMA user_version=9");
        const store = yield* makeEventNdjsonLogStore(path, { batchWindowMs: 0 });
        yield* store.logger("native").write({ id: "alive" }, ThreadId.make("test"));
        const log = NodePath.join(logs, "events.test.log");
        expect(NodeFS.readFileSync(log, "utf8")).toContain("alive");
        if (state !== "unsafe") expect(NodeFS.existsSync(marker)).toBe(true);
        if (state === "missing") expect(NodeFS.existsSync(source)).toBe(false);
        if (state === "empty") expect(NodeFS.statSync(source).size).toBe(0);
        if (state === "newer")
          expect(other?.prepare("PRAGMA user_version").get()?.user_version).toBe(9);
        if (state === "locked") {
          yield* TestClock.adjust("1 minute");
          expect(NodeFS.statSync(marker).mtimeMs).toBe(0);
          other?.exec("ROLLBACK");
        }
        if (state === "damaged" || state === "newer") {
          NodeFS.unlinkSync(source);
          provision();
          yield* TestClock.adjust("2 minutes");
        }
        const recover = state === "missing" || state === "empty" || state === "locked";
        if (recover) {
          if (state !== "locked") provision();
          yield* TestClock.adjust("1 minute");
          expect(NodeFS.existsSync(marker)).toBe(false);
          yield* store.logger("native").write({ id: "again" }, ThreadId.make("test"));
        }
        yield* store.close();
        if (state === "damaged" || state === "newer") expect(NodeFS.existsSync(marker)).toBe(true);
        if (recover) {
          using reader = db();
          expect(reader.prepare("SELECT since FROM gaps WHERE reason='outage'").all()).toEqual([
            { since: state === "locked" ? 0 : yield* Clock.currentTimeMillis },
          ]);
          expect(reader.prepare("SELECT sum(hi-lo) AS bytes FROM receipts").get()?.bytes).toBe(
            NodeFS.statSync(log).size,
          );
        }
      }),
  );

  it.effect("retries a failed gap and keeps appending through a busy rotation and shutdown", () =>
    Effect.gen(function* () {
      const { dir, db } = yield* setup;
      const filePath = NodePath.join(dir, "server.trace.ndjson");
      NodeFS.writeFileSync(filePath + ".3", "overflow");
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      using lock = db();
      lock.exec("BEGIN IMMEDIATE");
      const sink = yield* makeAsyncRotatingFileSink({
        filePath,
        maxBytes: 2,
        maxFiles: 1,
        archive,
      });
      yield* sink.write("ab");
      yield* sink.write("cd");
      expect(NodeFS.existsSync(filePath + ".3")).toBe(true);
      yield* archive.adopt;
      archive.tick();
      lock.exec("ROLLBACK");
      yield* archive.adopt;
      expect(lock.prepare("SELECT hi FROM receipts WHERE reason='restart'").get()?.hi).toBe(8);
      yield* sink.write("ef");
      expect(NodeFS.readFileSync(filePath, "utf8")).toBe("ef");
      expect(lock.prepare("SELECT lo,hi FROM receipts WHERE reason='rotate'").all()).toEqual([
        { lo: 0, hi: 4 },
      ]);
      const idle = (yield* Clock.currentTimeMillis) + 60_000;
      lock.exec("BEGIN IMMEDIATE");
      archive.tick(idle);
      lock.exec("ROLLBACK");
      archive.tick(idle);
      expect(lock.prepare("SELECT reason FROM gaps").all()).toEqual([]);
      expect(lock.prepare("SELECT hi FROM receipts WHERE reason='idle'").get()?.hi).toBe(2);

      lock.exec("BEGIN IMMEDIATE");
      archive.gap("buffer");
      lock.exec("ROLLBACK");
      archive.tick();
      expect(lock.prepare("SELECT reason FROM gaps").all()).toEqual([{ reason: "buffer" }]);
      lock.exec("BEGIN IMMEDIATE");
      archive.appendSync(filePath, "gh");
      lock.exec("ROLLBACK");
      archive.close();
      expect(lock.prepare("SELECT lo,hi FROM receipts WHERE reason='shutdown'").get()).toEqual({
        lo: 2,
        hi: 4,
      });
      const again = (yield* openLogArchive(filePath, "trace"))!;
      lock.exec("BEGIN IMMEDIATE");
      again.close();
    }),
  );

  it.effect("keeps the active log on a disk rollback and seals the whole tail after recovery", () =>
    Effect.gen(function* () {
      const { dir, db } = yield* setup;
      const filePath = NodePath.join(dir, "server.trace.ndjson");
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      const sink = yield* makeAsyncRotatingFileSink({
        filePath,
        maxBytes: 2,
        maxFiles: 1,
        archive,
      });
      yield* sink.write("ab");
      using reader = db();
      // SQLITE_FULL can roll the transaction back before the writer gets control.
      reader.exec(`
        CREATE TRIGGER full BEFORE INSERT ON receipts BEGIN SELECT RAISE(ROLLBACK,'full'); END;
        CREATE TRIGGER lost BEFORE INSERT ON gaps BEGIN SELECT RAISE(ROLLBACK,'full'); END;
      `);
      yield* sink.write("cd");
      expect(NodeFS.readFileSync(filePath, "utf8")).toBe("abcd");
      reader.exec("DROP TRIGGER full; DROP TRIGGER lost");
      archive.tick();
      yield* sink.write("ef");
      archive.close();
      expect(reader.prepare("SELECT reason FROM gaps").all()).toEqual([]);
      expect(reader.prepare("SELECT hi FROM receipts WHERE reason='rotate'").get()?.hi).toBe(4);
      expect(NodeFS.readFileSync(filePath, "utf8")).toBe("ef");
    }),
  );

  it.effect("resumes a partial restart pass after a pin fails without duplicating ranges", () =>
    Effect.gen(function* () {
      const { dir, queue, db } = yield* setup;
      const filePath = NodePath.join(dir, "server.trace.ndjson");
      NodeFS.writeFileSync(filePath, "old");
      NodeFS.writeFileSync(filePath + ".1", "older");
      const stat = NodeFS.statSync(filePath + ".1", { bigint: true });
      const conflict = NodePath.join(
        queue,
        [stat.dev, stat.ino, stat.birthtimeNs].join("-") + ".pin",
      );
      NodeFS.writeFileSync(conflict, "unrelated");
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      using reader = db();
      expect(reader.prepare("SELECT count(*) AS n FROM receipts").get()?.n).toBe(0);
      yield* archive.adopt;
      expect(reader.prepare("SELECT sum(hi-lo) AS n FROM receipts").get()?.n).toBe(3);
      expect(NodeFS.existsSync(NodePath.join(queue, "trace.outage"))).toBe(true);
      archive.close();
      NodeFS.unlinkSync(conflict);
      const again = (yield* openLogArchive(filePath, "trace"))!;
      yield* again.adopt;
      again.close();
      expect(reader.prepare("SELECT sum(hi-lo) AS n FROM receipts").get()?.n).toBe(8);
    }),
  );

  it.effect("keeps all ranges across burst rotation, idle resume, shutdown and restart", () =>
    Effect.gen(function* () {
      const { dir, queue, db } = yield* setup;
      const filePath = NodePath.join(dir, "server.trace.ndjson");
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      const sink = yield* makeAsyncRotatingFileSink({
        filePath,
        maxBytes: 4,
        maxFiles: 1,
        archive,
      });
      for (const c of "abcdefghijkl") yield* sink.write(c.repeat(4));
      yield* sink.write("x");
      yield* TestClock.adjust("2 minutes");
      archive.tick();
      yield* sink.write("y");
      archive.close();
      const restarted = (yield* openLogArchive(filePath, "trace"))!;
      restarted.close();
      using reader = db();
      const rows = reader.prepare("SELECT * FROM receipts ORDER BY seq").all();
      expect(rows.map((r) => r.generation)).toEqual(rows.map((_, i) => i + 1));
      expect(rows.map((r) => r.reason)).toEqual(
        expect.arrayContaining(["idle", "shutdown", "rotate", "evict"]),
      );
      expect(
        rows
          .map((r) =>
            NodeFS.readFileSync(NodePath.join(queue, r.pin + ".pin"))
              .subarray(Number(r.lo), Number(r.hi))
              .toString(),
          )
          .join(""),
      ).toBe("aaaabbbbccccddddeeeeffffgggghhhhiiiijjjjkkkkllllxy");
    }),
  );
  it.effect("defers busy provider retention without reporting a lost write", () =>
    Effect.gen(function* () {
      const { dir, db } = yield* setup;
      const logs = NodePath.join(dir, "provider");
      const base = NodePath.join(logs, "events.old.log");
      yield* TestClock.adjust("30 days");
      const store = yield* makeEventNdjsonLogStore(NodePath.join(logs, "events.log"), {
        batchWindowMs: 0,
      });
      yield* TestClock.adjust("270 seconds");
      const logger = store.logger("native");
      yield* logger.write({ id: "first" }, ThreadId.make("test"));
      yield* TestClock.adjust("30 seconds");
      NodeFS.writeFileSync(base, "legacy");
      NodeFS.utimesSync(base, 1, 1);
      using reader = db();
      reader.exec("BEGIN IMMEDIATE");
      yield* logger.write({ id: "alive" }, ThreadId.make("test"));
      expect(NodeFS.existsSync(base)).toBe(true);
      reader.exec("ROLLBACK");
      yield* logger.write({ id: "again" }, ThreadId.make("test"));
      yield* TestClock.adjust("5 minutes");
      yield* store.close();
      expect(NodeFS.existsSync(base)).toBe(false);
      expect(reader.prepare("SELECT hi FROM receipts WHERE reason='evict'").get()?.hi).toBe(6);
      expect(reader.prepare("SELECT reason FROM gaps").all()).toEqual([]);
    }),
  );

  it.effect("rotates and retires logs over a full queue, and raises the collector alarm", () =>
    Effect.gen(function* () {
      const { dir, queue, db } = yield* setup;
      const logs = NodePath.join(dir, "provider");
      NodeFS.mkdirSync(logs);
      const base = NodePath.join(logs, "events.old.log");
      NodeFS.writeFileSync(base, "legacy");
      NodeFS.utimesSync(base, 1, 1);
      yield* TestClock.adjust("30 days");
      const filePath = NodePath.join(dir, "server.trace.ndjson");
      // The live log is itself over the old 2 GiB limit (a sparse file, no disk use).
      NodeFS.writeFileSync(filePath, "");
      NodeFS.truncateSync(filePath, 3 * 2 ** 30);
      using reader = db();
      reader.exec(
        "INSERT INTO receipts (stream,generation,kind,pin,lo,hi) VALUES ('busy',1,'trace','other',0,2147483648)",
      );
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      yield* Effect.forkChild(archive.pulse);
      const sink = yield* makeAsyncRotatingFileSink({
        filePath,
        maxBytes: 2,
        maxFiles: 1,
        archive,
      });
      yield* sink.write("ab");
      yield* sink.write("cd");
      expect(NodeFS.readFileSync(filePath, "utf8")).toBe("cd");
      const store = yield* makeEventNdjsonLogStore(NodePath.join(logs, "events.log"));
      yield* store.close();
      expect(NodeFS.existsSync(base)).toBe(false);
      const pin = reader
        .prepare("SELECT pin FROM receipts WHERE kind='provider' AND hi=6")
        .get()!.pin;
      expect(NodeFS.readFileSync(NodePath.join(queue, pin + ".pin"), "utf8")).toBe("legacy");
      expect(reader.prepare("SELECT reason FROM gaps").all()).toEqual([]);

      const alarms = () => readLogArchiveAlarms(dir, 0).map(({ kind, problem }) => kind + problem);
      yield* TestClock.adjust("29 minutes");
      expect(alarms()).toEqual([]);
      yield* TestClock.adjust("1 minute");
      expect(alarms()).toEqual(["traceuncollected"]);
      reader.exec("UPDATE receipts SET ack=1");
      yield* TestClock.adjust("1 minute");
      expect(alarms()).toEqual([]);
      archive.close();
    }),
  );

  it.effect(
    "rotates after a bounded wait for receipts and seals the kept pins after a restart",
    () =>
      Effect.gen(function* () {
        const { dir, queue, db } = yield* setup;
        const filePath = NodePath.join(dir, "server.trace.ndjson");
        const open = Effect.gen(function* () {
          const archive = (yield* openLogArchive(filePath, "trace"))!;
          yield* archive.adopt;
          const sink = yield* makeAsyncRotatingFileSink({
            filePath,
            maxBytes: 2,
            maxFiles: 1,
            archive,
          });
          return { archive, sink };
        });
        const { archive, sink } = yield* open;
        yield* sink.write("ab");
        yield* sink.write("cd");
        using lock = db();
        lock.exec("BEGIN IMMEDIATE");
        yield* sink.write("ef");
        expect(NodeFS.readFileSync(filePath, "utf8")).toBe("cdef");
        // Each name waits on its own: first the live log, then the oldest backup.
        for (const text of ["gh", "ij", "kl"]) {
          yield* TestClock.adjust("10 minutes");
          yield* sink.write(text);
        }
        expect(NodeFS.readFileSync(filePath, "utf8")).toBe("kl");
        expect(NodeFS.existsSync(NodePath.join(queue, "trace.outage"))).toBe(true);
        archive.close();
        lock.exec("ROLLBACK");

        const again = yield* open;
        again.archive.close();
        const bytes = lock
          .prepare("SELECT * FROM receipts WHERE hi>lo ORDER BY seq")
          .all()
          .map((r) =>
            NodeFS.readFileSync(NodePath.join(queue, r.pin + ".pin"), "utf8").slice(
              Number(r.lo),
              Number(r.hi),
            ),
          );
        expect([...bytes].sort().join("")).toBe("abcdefghijkl");
        // Every pin without a log name got its last receipt, so the collector can let go of it.
        for (const row of lock.prepare("SELECT id,reason FROM pins").all())
          if (NodeFS.statSync(NodePath.join(queue, row.id + ".pin")).nlink === 1)
            expect(row.reason).toBe("evict");
      }),
  );
});
