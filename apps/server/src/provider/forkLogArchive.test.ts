// oxlint-disable effecttsgo/node-builtin-import -- private real-inode fixture and producer receipt checks
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeSqlite from "node:sqlite";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { ThreadId } from "@t3tools/contracts";
import { it } from "@effect/vitest";
import { makeAsyncRotatingFileSink, openLogArchive } from "@t3tools/shared/logging";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as TestClock from "effect/testing/TestClock";
import { expect } from "vite-plus/test";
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
        if (state === "locked") provision();
        using other = state === "locked" || state === "newer" ? db() : undefined;
        other?.exec(state === "locked" ? "BEGIN IMMEDIATE" : "PRAGMA user_version=9");
        const store = yield* makeEventNdjsonLogStore(path, { batchWindowMs: 0 });
        yield* store.logger("native").write({ id: "alive" }, ThreadId.make("test"));
        const log = NodePath.join(logs, "events.test.log");
        expect(NodeFS.readFileSync(log, "utf8")).toContain("alive");
        const marker = NodePath.join(queue, "provider.outage");
        if (state !== "unsafe") expect(NodeFS.existsSync(marker)).toBe(true);
        if (state === "missing") expect(NodeFS.existsSync(source)).toBe(false);
        if (state === "empty") expect(NodeFS.statSync(source).size).toBe(0);
        if (state === "newer")
          expect(other?.prepare("PRAGMA user_version").get()?.user_version).toBe(9);
        if (state === "locked") other?.exec("ROLLBACK");
        const recover = state === "missing" || state === "empty" || state === "locked";
        if (recover) {
          provision();
          yield* TestClock.adjust("1 minute");
          expect(NodeFS.existsSync(marker)).toBe(false);
          yield* store.logger("native").write({ id: "again" }, ThreadId.make("test"));
        }
        yield* store.close();
        if (recover) {
          using reader = db();
          expect(
            reader.prepare("SELECT reason FROM gaps WHERE reason='outage'").get(),
          ).toBeDefined();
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
      const archive = (yield* openLogArchive(filePath, "trace"))!;
      using lock = db();
      lock.exec("BEGIN IMMEDIATE");
      archive.gap("buffer");
      NodeFS.writeFileSync(filePath + ".3", "overflow");
      const sink = yield* makeAsyncRotatingFileSink({
        filePath,
        maxBytes: 2,
        maxFiles: 1,
        archive,
      });
      yield* sink.write("ab");
      yield* sink.write("cd");
      expect(NodeFS.existsSync(filePath + ".3")).toBe(true);
      lock.exec("ROLLBACK");
      archive.tick();
      expect(lock.prepare("SELECT reason FROM gaps WHERE reason='buffer'").get()).toBeDefined();
      yield* sink.write("ef");
      expect(NodeFS.readFileSync(filePath, "utf8")).toBe("ef");
      lock.exec("BEGIN IMMEDIATE");
      archive.close();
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
      expect(reader.prepare("SELECT reason FROM gaps WHERE reason='rotate'").get()).toBeDefined();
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
  it.effect(
    "blocks pressure eviction before removing a legacy base then hands it off on restart",
    () =>
      Effect.gen(function* () {
        const { dir, queue, db } = yield* setup;
        const logs = NodePath.join(dir, "provider");
        NodeFS.mkdirSync(logs);
        const base = NodePath.join(logs, "events.old.log");
        NodeFS.writeFileSync(base, "legacy");
        NodeFS.utimesSync(base, 1, 1);
        yield* TestClock.adjust("30 days");
        const open = makeEventNdjsonLogStore(NodePath.join(logs, "events.log"));
        const seed = (yield* openLogArchive(NodePath.join(dir, "server.trace.ndjson"), "trace"))!;
        seed.close();
        using reader = db();
        reader.exec(
          "INSERT INTO receipts (stream,generation,kind,pin,lo,hi) VALUES ('busy',1,'trace','other',0,2147483648)",
        );
        yield* (yield* open).close();
        expect(NodeFS.existsSync(base)).toBe(true);
        expect(reader.prepare("SELECT 1 FROM gaps WHERE reason='pressure'").get()).toBeDefined();
        reader.exec("UPDATE receipts SET ack=1 WHERE stream='busy'");
        yield* (yield* open).close();
        expect(NodeFS.existsSync(base)).toBe(false);
        const pin = reader.prepare("SELECT pin FROM receipts WHERE reason='evict'").get()!.pin;
        expect(NodeFS.readFileSync(NodePath.join(queue, pin + ".pin"), "utf8")).toBe("legacy");
      }),
  );
});
