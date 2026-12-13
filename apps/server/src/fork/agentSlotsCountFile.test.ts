// oxlint-disable effecttsgo/node-builtin-import -- the file is read back as the agent-slots hook reads it, from disk.
/**
 * Fork: the slot gate's count beside server-runtime.json (agentSlotsCountFile.ts), which the
 * agent-slots hook reads instead of counting processes (fork issue 849). The hook's own tests
 * (fork-kit/agent-guards/tests/agent-slots.test.py) read this file's name from the source.
 */
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import type { OrchestrationV2DomainEvent } from "@t3tools/contracts";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import type * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import type * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../config.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as AgentSlotsCountFile from "./agentSlotsCountFile.ts";

const usage = (used: number, max: number | null): SlotGate.SlotUsage => ({
  machine: { used, max },
  accounts: [],
  freeMemoryMb: 4096,
});

const withConfig = <A, E>(
  effect: Effect.Effect<A, E, ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path>,
) =>
  effect.pipe(
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-agent-slots-count-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

const countFile = (config: ServerConfig.ServerConfig["Service"]) =>
  NodePath.join(
    NodePath.dirname(config.serverRuntimeStatePath),
    AgentSlotsCountFile.AGENT_SLOTS_COUNT_FILE,
  );

const read = (file: string) => JSON.parse(NodeFS.readFileSync(file, "utf8"));

/** A gate whose `usage` answers what `current()` gives at each read. */
const gateLayer = (current: () => SlotGate.SlotUsage | null) =>
  Layer.mock(SlotGate.SlotGate)({ usage: Effect.sync(current) });

it.effect("writes the gate's machine count beside server-runtime.json at start", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = countFile(config);
      assert.strictEqual(NodePath.basename(file), "agent-slots.json");
      assert.isFalse(NodeFS.existsSync(file));
      yield* Layer.build(
        AgentSlotsCountFile.layer.pipe(Layer.provide(gateLayer(() => usage(3, 6)))),
      ).pipe(Effect.scoped);
      assert.isTrue(NodeFS.lstatSync(file).isFile());
      const written = read(file);
      assert.deepStrictEqual(
        { ...written, writtenAt: undefined },
        { version: 1, pid: process.pid, writtenAt: undefined, slots: { used: 3, max: 6 } },
      );
      assert.isFalse(Number.isNaN(Date.parse(written.writtenAt)));
    }),
  ),
);

it.effect("slots off or unread, and no machine limit, are written as null", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = countFile(config);
      yield* Layer.build(AgentSlotsCountFile.layer.pipe(Layer.provide(gateLayer(() => null)))).pipe(
        Effect.scoped,
      );
      assert.isNull(read(file).slots);
      yield* Layer.build(
        AgentSlotsCountFile.layer.pipe(Layer.provide(gateLayer(() => usage(2, null)))),
      ).pipe(Effect.scoped);
      assert.deepStrictEqual(read(file).slots, { used: 2, max: null });
    }),
  ),
);

it.effect("each write has the gate's count then, so a finished child frees its slot", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = countFile(config);
      let used = 4;
      const gate = gateLayer(() => usage(used, 6));
      yield* AgentSlotsCountFile.writeCount.pipe(Effect.provide(gate));
      assert.strictEqual(read(file).slots.used, 4);
      used = 1; // a child finished (or crashed): the gate counts it no longer
      yield* AgentSlotsCountFile.writeCount.pipe(Effect.provide(gate));
      assert.strictEqual(read(file).slots.used, 1);
    }),
  ),
);

it.effect("the count is read again every interval while the server runs", () =>
  withConfig(
    Effect.gen(function* () {
      const reads = yield* Queue.unbounded<number>();
      let calls = 0;
      const gate = Layer.mock(SlotGate.SlotGate)({
        usage: Effect.sync(() => ++calls).pipe(
          Effect.tap((n) => Queue.offer(reads, n)),
          Effect.as(usage(2, 6)),
        ),
      });
      yield* Effect.scoped(
        Effect.gen(function* () {
          yield* Layer.build(AgentSlotsCountFile.layer.pipe(Layer.provide(gate)));
          assert.strictEqual(yield* Queue.take(reads), 1);
          // The forked writer's first step is its wait: let it reach that before the clock moves.
          yield* Effect.forEach(Array.from({ length: 5 }), () => Effect.yieldNow, {
            discard: true,
          });
          yield* TestClock.adjust(AgentSlotsCountFile.AGENT_SLOTS_COUNT_INTERVAL);
          assert.strictEqual(yield* Queue.take(reads), 2);
        }),
      );
    }),
  ),
);

it.effect("a file that cannot be written fails nothing: the hook then counts processes", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = countFile(config);
      NodeFS.mkdirSync(file);
      NodeFS.writeFileSync(NodePath.join(file, "keep"), "x");
      // Windows waits between tries at a rename that is refused, so this needs a clock that moves.
      yield* Layer.build(
        AgentSlotsCountFile.layer.pipe(Layer.provide(gateLayer(() => usage(1, 6)))),
      ).pipe(Effect.scoped, TestClock.withLive);
      assert.isTrue(NodeFS.lstatSync(file).isDirectory());
    }),
  ),
);

const taskUpdate = (id: string, status: string, fields: Record<string, unknown> = {}) =>
  ({
    type: "subagent.updated",
    threadId: "parent",
    payload: { id, origin: "app_owned", childThreadId: `child-${id}`, status, ...fields },
  }) as unknown as OrchestrationV2DomainEvent;

it.effect("each delegated child's end writes agent-ended.json again, which wakes the filler", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = NodePath.join(
        NodePath.dirname(config.serverRuntimeStatePath),
        AgentSlotsCountFile.AGENT_ENDED_FILE,
      );
      assert.strictEqual(NodePath.basename(file), "agent-ended.json");
      const remote = { childThreadId: null, remoteChild: { environmentId: "linked" } };
      yield* AgentSlotsCountFile.writeOnEnds(
        Stream.fromIterable([
          taskUpdate("a", "running"),
          taskUpdate("own", "completed", { origin: "provider_owned" }), // a provider's own subagent
          {
            type: "run.updated",
            threadId: "parent",
            payload: { status: "completed" },
          } as unknown as OrchestrationV2DomainEvent,
        ]),
      );
      assert.isFalse(NodeFS.existsSync(file), "nothing ended: no file");

      yield* AgentSlotsCountFile.writeOnEnds(
        Stream.fromIterable([
          taskUpdate("a", "completed"),
          taskUpdate("a", "completed"), // the same end reported again
          taskUpdate("b", "cancelled", remote), // a thread on a linked machine
          taskUpdate("a", "running"), // continued, then ends again
          taskUpdate("a", "failed"),
        ]),
      );
      const written = read(file);
      assert.deepStrictEqual(
        { ...written, endedAt: undefined },
        { version: 1, pid: process.pid, endedAt: undefined, ends: 3 },
      );
      assert.isFalse(Number.isNaN(Date.parse(written.endedAt)));
    }),
  ),
);

it("the server's runtime services write it, beside the one slot gate", () => {
  const source = NodeFS.readFileSync(NodePath.join(import.meta.dirname, "forkLayers.ts"), "utf8");
  const services = source.slice(source.indexOf("export const layerRuntimeServices"));
  const block = services.slice(0, services.indexOf("\n);"));
  assert.match(
    block,
    /Layer\.mergeAll\(WorkPanel\.layer, AgentSlotsCountFile\.layer\)\.pipe\(\s*Layer\.provideMerge\(SlotGate\.layer\)/,
  );
  assert.strictEqual(source.split("SlotGate.layer").length - 1, 1, "one slot gate only");
  assert.match(block, /\n  AgentSlotsCountFile\.endedLayer,\n/);
});
