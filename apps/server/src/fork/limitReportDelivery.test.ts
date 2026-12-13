// Fork (issue 881): the parent hears once. upstream's delivery asks `quietPlan`; the records live on disk.
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  NodeId,
  type OrchestrationV2Run,
  type OrchestrationV2Subagent,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  LIMIT_REPORTS_FILE,
  type LimitQuietPlan,
  limitAccountKey,
  make,
} from "./limitReportDelivery.ts";

const parent = ThreadId.make("thread:orchestrator");
const main = ProviderInstanceId.make("claude_main");
const mainTwin = ProviderInstanceId.make("claude_main_twin");
const second = ProviderInstanceId.make("claude_second");
const driver = ProviderDriverKind.make("claudeAgent");
const now = DateTime.makeUnsafe("2026-11-29T10:00:05.000Z");
const resetAt = "2026-11-29T15:00:00.000Z";

const providerOf = (instanceId: ProviderInstanceId, email: string): ServerProvider =>
  ({
    instanceId,
    driver,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: { status: "authenticated", email },
    checkedAt: DateTime.formatIso(now),
    models: [],
    slashCommands: [],
    skills: [],
  }) as unknown as ServerProvider;

/** main and its twin are one login; second is another. */
const providers = [
  providerOf(main, "one@example.com"),
  providerOf(mainTwin, "ONE@example.com"),
  providerOf(second, "two@example.com"),
];

/** What the projection store holds: the children's runs and errors, and the parent's stored tasks. */
interface World {
  readonly runs: Map<ThreadId, Array<OrchestrationV2Run>>;
  readonly errors: Map<ThreadId, Array<unknown>>;
  readonly tasks: Map<NodeId, OrchestrationV2Subagent>;
  reads: number;
}

const makeWorld = (): World => ({ runs: new Map(), errors: new Map(), tasks: new Map(), reads: 0 });

const projectionStoreOf = (world: World) =>
  Layer.mock(ProjectionStore.ProjectionStoreV2)({
    getThreadRecords: ((
      threadId: ThreadId,
      _fields: unknown,
      filter?: { subagentIds?: NodeId[] },
    ) =>
      Effect.sync(() => {
        world.reads += 1;
        return {
          thread: {},
          runs: world.runs.get(threadId) ?? [],
          turnItems: world.errors.get(threadId) ?? [],
          subagents: [...world.tasks.values()].filter(
            (task) =>
              task.threadId === threadId &&
              (filter?.subagentIds === undefined || filter.subagentIds.includes(task.id)),
          ),
        };
      })) as unknown as ProjectionStore.ProjectionStoreV2["Service"]["getThreadRecords"],
  });

const layerOf = (world: World, options?: { readonly on?: boolean }) =>
  Layer.mergeAll(
    ServerConfig.layerTest(process.cwd(), { prefix: "t3-limit-report-" }),
    ServerSettings.layerTest({ limitReportOnce: options?.on ?? true }),
    projectionStoreOf(world),
    Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed(providers) }),
  ).pipe(Layer.provideMerge(NodeServices.layer));

interface StopOptions {
  readonly instanceId?: ProviderInstanceId;
  readonly failureClass?: string;
  readonly status?: OrchestrationV2Subagent["status"];
  readonly runStatus?: OrchestrationV2Run["status"];
}

/** A task of the parent whose child's last run ended (on a usage limit unless told otherwise). */
const stopOf = (world: World, name: string, options: StopOptions = {}) => {
  const childThreadId = ThreadId.make(`thread:child-${name}`);
  const instanceId = options.instanceId ?? main;
  const run = {
    id: RunId.make(`run:child-${name}`),
    threadId: childThreadId,
    ordinal: 1,
    providerInstanceId: instanceId,
    rootNodeId: null,
    status: options.runStatus ?? "failed",
    requestedAt: now,
    startedAt: now,
    completedAt: now,
  } as unknown as OrchestrationV2Run;
  world.runs.set(childThreadId, [run]);
  world.errors.set(childThreadId, [
    {
      id: `turn-item:child-${name}-error`,
      type: "error",
      runId: run.id,
      nodeId: null,
      ordinal: 1,
      status: "failed",
      updatedAt: now,
      failure: {
        class: options.failureClass ?? "usage_limit",
        message: "Out of usage.",
        code: null,
        retryable: null,
        resetAt,
      },
    },
  ]);
  const task = {
    id: NodeId.make(`node:task-${name}`),
    threadId: parent,
    runId: RunId.make("run:parent"),
    origin: "app_owned",
    providerInstanceId: instanceId,
    childThreadId,
    title: `Task ${name}`,
    completionWake: "always",
    status: options.status ?? "failed",
    result: "Out of usage.",
  } as unknown as OrchestrationV2Subagent;
  return task;
};

/** Another task of the parent that still runs: its end wakes the parent, so stops may stay quiet. */
const keepRunning = (world: World, name = "keeper") => {
  const task = stopOf(world, name, { status: "running", runStatus: "running" });
  world.tasks.set(task.id, task);
  return task;
};

/** Asks as upstream's delivery does; stores what upstream would store (a wake claims the task). */
const deliver = (
  world: World,
  task: OrchestrationV2Subagent,
  options?: { readonly storeFails?: boolean },
) =>
  Effect.gen(function* () {
    const delivery = yield* make;
    const plan = yield* delivery.quietPlan({
      parentProjection: { thread: {} as never },
      task,
      updatedTask: task,
      now,
    });
    if (options?.storeFails !== true) {
      world.tasks.set(
        task.id,
        plan?.task ?? { ...task, completionDelivery: { state: "claimed", observedByRunId: null } },
      );
    }
    return plan;
  });

const recordsOnDisk = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const config = yield* ServerConfig.ServerConfig;
  const file = path.join(config.stateDir, LIMIT_REPORTS_FILE);
  if (!(yield* fs.exists(file))) return undefined;
  return JSON.parse(yield* fs.readFileString(file)) as {
    readonly version: number;
    readonly records: ReadonlyArray<{
      readonly parentThreadId: string;
      readonly accountKey: string;
      readonly reportedTaskId: string;
      readonly quietTaskIds: ReadonlyArray<string>;
      readonly quietUntil: string;
    }>;
  };
});

const assertQuiet = (plan: LimitQuietPlan | undefined, task: OrchestrationV2Subagent) => {
  assert.isDefined(plan);
  assert.deepEqual(plan, {
    task: { ...task, completionDelivery: { state: "delivered", observedByRunId: null } },
    parentRun: undefined,
    message: undefined,
    offer: false,
  });
};

describe("limitReportDelivery quietPlan", () => {
  it.effect("is off by default: every stop is delivered as upstream, nothing is written", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      assert.isUndefined(yield* deliver(world, stopOf(world, "a")));
      assert.isUndefined(yield* deliver(world, stopOf(world, "b")));
      assert.isUndefined(yield* recordsOnDisk);
      assert.equal(world.reads, 0);
    }).pipe(Effect.provide(layerOf(world, { on: false })));
  });

  it.effect("delivers the first limit stop, then keeps later stops on the account quiet", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      keepRunning(world);
      const first = stopOf(world, "a");
      assert.isUndefined(yield* deliver(world, first));
      const afterReport = yield* recordsOnDisk;
      assert.equal(afterReport?.version, 1);
      assert.deepEqual(
        afterReport?.records.map((record) => [
          record.parentThreadId,
          record.accountKey,
          record.reportedTaskId,
          record.quietTaskIds,
          record.quietUntil,
        ]),
        [[parent, "login:claudeAgent:one@example.com", first.id, [], resetAt]],
      );

      const later = stopOf(world, "b");
      assertQuiet(yield* deliver(world, later), later);
      // Another instance of the same login shares its limits: quiet too.
      const twin = stopOf(world, "c", { instanceId: mainTwin });
      assertQuiet(yield* deliver(world, twin), twin);
      assert.deepEqual((yield* recordsOnDisk)?.records[0]?.quietTaskIds, [later.id, twin.id]);
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect("runs again: a replayed quiet stop stays quiet and the record is unchanged", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      keepRunning(world);
      yield* deliver(world, stopOf(world, "a"));
      const later = stopOf(world, "b");
      assertQuiet(yield* deliver(world, later), later);
      const before = yield* recordsOnDisk;
      assertQuiet(yield* deliver(world, later), later);
      assert.deepEqual(yield* recordsOnDisk, before);
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect("never keeps the reported task itself quiet, however often it is planned", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      const first = stopOf(world, "a");
      assert.isUndefined(yield* deliver(world, first));
      assert.isUndefined(yield* deliver(world, first));
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect(
    "stops half-way: a report never stored, or whose wake was dropped, keeps nothing quiet",
    () => {
      const world = makeWorld();
      return Effect.gen(function* () {
        keepRunning(world);
        // The record is written, then upstream's delivery fails (or the server stops) before the
        // task's claim is stored: the parent never heard, so the next stop reports again.
        const first = stopOf(world, "a");
        assert.isUndefined(yield* deliver(world, first, { storeFails: true }));
        // A follow-up task is stored `pending` from its start, before its stop is.
        world.tasks.set(first.id, {
          ...first,
          status: "running",
          completionDelivery: { state: "pending", observedByRunId: null },
        });
        const next = stopOf(world, "b");
        assert.isUndefined(yield* deliver(world, next));
        assert.deepEqual(
          (yield* recordsOnDisk)?.records.map((record) => record.reportedTaskId),
          [next.id],
        );
        // Its wake is dropped before it runs: upstream marks it disposed, the parent never read it.
        world.tasks.set(next.id, {
          ...next,
          completionDelivery: { state: "disposed", observedByRunId: null },
        });
        assert.isUndefined(yield* deliver(world, stopOf(world, "d")));
        const third = stopOf(world, "c");
        assertQuiet(yield* deliver(world, third), third);
      }).pipe(Effect.provide(layerOf(world)));
    },
  );

  it.effect("delivers every stop that is not a usage limit, or a task that completed", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      yield* deliver(world, stopOf(world, "a"));
      assert.isUndefined(
        yield* deliver(world, stopOf(world, "b", { failureClass: "provider_error" })),
      );
      assert.isUndefined(yield* deliver(world, stopOf(world, "c", { status: "completed" })));
      assert.isUndefined(yield* deliver(world, stopOf(world, "d", { runStatus: "completed" })));
      assert.isUndefined(yield* deliver(world, stopOf(world, "e", { status: "cancelled" })));
      // Another login reports again.
      assert.isUndefined(yield* deliver(world, stopOf(world, "f", { instanceId: second })));
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect(
    "wakes the parent when no other task of it still runs: it may wait for this one",
    () => {
      const world = makeWorld();
      return Effect.gen(function* () {
        keepRunning(world, "x");
        yield* deliver(world, stopOf(world, "a"));
        const quiet = stopOf(world, "b");
        assertQuiet(yield* deliver(world, quiet), quiet);
        // The store still shows the quiet task running (its stop not committed yet): the records
        // list it as ended, so it keeps no later stop quiet.
        world.tasks.set(quiet.id, { ...quiet, status: "running" });
        world.tasks.delete(NodeId.make("node:task-x"));
        const last = stopOf(world, "c");
        const before = yield* recordsOnDisk;
        assert.isUndefined(yield* deliver(world, last));
        assert.deepEqual(yield* recordsOnDisk, before);
        // Nor does a task whose end may not wake the parent: one queued behind a limit, one whose
        // result goes to a blocking wait, or one whose delivery is already settled.
        const unsure: ReadonlyArray<Partial<OrchestrationV2Subagent>> = [
          { status: "pending" },
          { status: "waiting" },
          { completionWake: "settled_only" },
          { completionDelivery: { state: "disposed", observedByRunId: null } },
        ];
        for (const [index, change] of unsure.entries()) {
          const other = keepRunning(world, `y${index}`);
          world.tasks.set(other.id, { ...other, ...change } as OrchestrationV2Subagent);
          assert.isUndefined(yield* deliver(world, stopOf(world, `d${index}`)), `${index}`);
          world.tasks.delete(other.id);
        }
      }).pipe(Effect.provide(layerOf(world)));
    },
  );

  it.effect(
    "old or empty state: no file, an unreadable file or bad entries report the stop",
    () => {
      const world = makeWorld();
      return Effect.gen(function* () {
        keepRunning(world);
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const file = path.join((yield* ServerConfig.ServerConfig).stateDir, LIMIT_REPORTS_FILE);
        // A file that is not JSON (cut off by a crash, say) reads as no records.
        yield* fs.writeFileString(file, "not json");
        const first = stopOf(world, "a");
        assert.isUndefined(yield* deliver(world, first));
        // The unreadable file was replaced by one this version reads.
        assert.equal((yield* recordsOnDisk)?.records.length, 1);
        const later = stopOf(world, "b");
        assertQuiet(yield* deliver(world, later), later);

        // A newer version's file is not used and kept for that version; an entry this version
        // cannot read is not used.
        const newer = JSON.stringify({ version: 2, records: [] });
        yield* fs.writeFileString(file, newer);
        assert.isUndefined(yield* deliver(world, stopOf(world, "c")));
        assert.equal(yield* fs.readFileString(file), newer);
        yield* fs.writeFileString(file, JSON.stringify({ version: 1, records: [{ id: 1 }] }));
        assert.isUndefined(yield* deliver(world, stopOf(world, "d")));
      }).pipe(Effect.provide(layerOf(world)));
    },
  );

  // live: on Windows the write is tried again for a while, which a test clock never ends.
  it.live("a store that cannot be written delivers every stop as upstream", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      // A folder where the file should be: it can be neither read nor written.
      yield* fs.makeDirectory(
        path.join((yield* ServerConfig.ServerConfig).stateDir, LIMIT_REPORTS_FILE),
      );
      assert.isUndefined(yield* deliver(world, stopOf(world, "a")));
      assert.isUndefined(yield* deliver(world, stopOf(world, "b")));
    }).pipe(Effect.provide(layerOf(world)));
  });
});

describe("limitAccountKey", () => {
  it("keys a login once across its instances, and an unknown login by its instance", () => {
    assert.equal(limitAccountKey(providers, main), limitAccountKey(providers, mainTwin));
    assert.notEqual(limitAccountKey(providers, main), limitAccountKey(providers, second));
    assert.equal(limitAccountKey(providers, ProviderInstanceId.make("codex")), "instance:codex");
  });
});
