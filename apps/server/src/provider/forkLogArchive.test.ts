// oxlint-disable effecttsgo/node-builtin-import -- private real-inode fixture and producer receipt checks
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeSqlite from "node:sqlite";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { it } from "@effect/vitest";
import { makeAsyncRotatingFileSink, openLogArchive } from "@t3tools/shared/logging";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as TestClock from "effect/testing/TestClock";
import { expect } from "vite-plus/test";
import { makeEventNdjsonLogStore } from "./EventNdjsonLogger.ts";

const setup = Effect.gen(function* () {
  const files = yield* FileSystem.FileSystem;
  const dir = yield* files.makeTempDirectoryScoped();
  const queue = NodePath.join(dir, ".archive-v1");
  NodeFS.mkdirSync(queue, { mode: 0o700 });
  const db = () => new NodeSqlite.DatabaseSync(NodePath.join(queue, "producer.sqlite"));
  return { dir, queue, db };
});

it.layer(NodeServices.layer)("archive handoff", (it) => {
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
