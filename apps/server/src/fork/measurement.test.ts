// oxlint-disable effecttsgo/node-builtin-import -- tests synchronous fs writer directly.
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { afterEach, assert, describe, it } from "@effect/vitest";

import { measurementWriter } from "./measurement.ts";

describe("measurementWriter", () => {
  const dirs: string[] = [];
  const makeTmp = () => {
    const dir = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-measurement-test-"));
    dirs.push(dir);
    return dir;
  };

  afterEach(() => {
    for (const dir of dirs.splice(0)) {
      NodeFS.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("is opt-in and writes atomic private .ready segments with monotonic sequences", () => {
    const dir = makeTmp();
    const logPath = NodePath.join(dir, "slot-observe.ndjson");
    const outbox = NodePath.join(dir, ".measurements");
    const write = measurementWriter(logPath, "slots");

    // No .measurements directory: writes nothing.
    write({ at: "2026-12-27T00:00:00Z", today: "admit", rule: "admit", kind: "writer" });
    assert.strictEqual(NodeFS.existsSync(outbox), false);

    // Private .measurements directory: publishes immutable .ready segments.
    NodeFS.mkdirSync(outbox, { mode: 0o700 });
    NodeFS.chmodSync(outbox, 0o700);
    write({
      at: "2026-12-27T00:00:01Z",
      today: "admit",
      rule: "refuse",
      reason: "memory",
      level: "elevated",
      costMb: 1024,
      owedMb: 2048,
      freeMb: 512,
      kind: "writer",
    });
    write({
      at: "2026-12-27T00:00:02Z",
      today: "admit",
      rule: "admit",
      reason: "fits",
      level: "ok",
      costMb: 1024,
      owedMb: 2048,
      freeMb: 4096,
      kind: "writer",
    });

    const files = NodeFS.readdirSync(outbox).toSorted();
    assert.strictEqual(files.length, 2);
    assert.isTrue(files.every((f) => f.startsWith("slots.") && f.endsWith(".ready")));

    const rows = files.map((f) =>
      JSON.parse(NodeFS.readFileSync(NodePath.join(outbox, f), "utf8").trim()),
    );
    assert.strictEqual(rows[0].v, 1);
    assert.strictEqual(rows[0].gen, rows[1].gen);
    assert.deepStrictEqual(
      rows.map((r) => [r.seq, r.first]),
      [
        [1, 1],
        [2, 2],
      ],
    );
    assert.strictEqual(rows[0].data.rule, "refuse");
  });

  it("refuses a group/world-readable outbox directory without throwing", () => {
    const dir = makeTmp();
    const logPath = NodePath.join(dir, "event-loop-stalls.ndjson");
    const outbox = NodePath.join(dir, ".measurements");
    NodeFS.mkdirSync(outbox, { mode: 0o755 });
    NodeFS.chmodSync(outbox, 0o755);

    const write = measurementWriter(logPath, "stalls");
    write({ at: "2026-12-27T00:00:00Z", delayMaxMs: 6200 });
    assert.deepStrictEqual(NodeFS.readdirSync(outbox), []);
  });
});
