/**
 * One thread whose stored data cannot be read must not stop what a restart does for the others.
 * Rows are damaged in both ways seen in practice: JSON that is cut off, which makes SQLite
 * refuse the whole statement, and a value this build does not know, which only the decoder refuses.
 */
import { assert, it } from "@effect/vitest";
import {
  EventId,
  NodeId,
  ProviderInstanceId,
  ProviderSessionId,
  RunId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as TestClock from "effect/testing/TestClock";
import * as SqlClient from "effect/sql/SqlClient";

import {
  makeProviderSession,
  makeRun,
  makeThread,
  runEvent,
  threadCreatedEvent,
  turnItemUpdatedEvent,
} from "../../testkit/PersistenceFixtures.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as UsageLimitRecoveryWorker from "../orchestration-v2/UsageLimitRecoveryWorker.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as Scheduler from "../scheduling/Scheduler.ts";
import * as ServerSettings from "../serverSettings.ts";

const startMs = Date.parse("2026-07-01T09:00:00.000Z");
const startAt = DateTime.makeUnsafe(startMs);
const resetAt = DateTime.formatIso(DateTime.makeUnsafe(startMs + 60_000));
const settings = { autoResumeLimitedThreads: true, snoozeLimitedThreads: false };

// Sorts before the healthy thread, so a loop that stops at it never reaches the other.
const bad = ThreadId.make("thread:a-bad");
const healthy = ThreadId.make("thread:b-healthy");
const parent = ThreadId.make("thread:c-parent");
const runOf = (threadId: ThreadId, ordinal = 1) => RunId.make(`run:${threadId}:${ordinal}`);

const layerWorld = Layer.mergeAll(
  ProviderReplayHarness.layerWithRegistry(
    { name: "unreadable-thread-recovery" },
    ProviderAdapterRegistry.layerFromAdapters([]),
    { databaseLayer: SqlitePersistence.layerMemory, runEffectWorker: false, settings },
  ),
  SqlitePersistence.layerMemory,
  Scheduler.layer,
  ServerSettings.layerTest(settings),
);

// The recovery service itself, over the same kind of database, without the orchestrator.
const layerRecovery = Layer.mergeAll(
  EventStore.layer,
  ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest)),
  EffectOutbox.layer,
  IdAllocator.layer,
).pipe(
  Layer.provideMerge(SqlitePersistence.layerMemory),
  (stores) => EventSink.layer.pipe(Layer.provideMerge(stores)),
  (stores) => ProviderRuntimeRecovery.layer.pipe(Layer.provideMerge(stores)),
  Layer.provide(ServerSettings.layerTest()),
  Layer.provide(NodeCrypto.layerSecureRandom),
);

const addThread = Effect.fnUntraced(function* (
  threadId: ThreadId,
  overrides: Parameters<typeof makeThread>[2] = {},
) {
  const sink = yield* EventSink.EventSinkV2;
  yield* sink.write({
    events: [
      threadCreatedEvent(
        `event:${threadId}:created`,
        makeThread(threadId, startAt, overrides),
        startAt,
      ),
    ],
  });
});

const addRun = Effect.fnUntraced(function* (
  threadId: ThreadId,
  overrides: Parameters<typeof makeRun>[3] = {},
) {
  const sink = yield* EventSink.EventSinkV2;
  const run = makeRun(threadId, runOf(threadId, overrides.ordinal), startAt, overrides);
  yield* sink.write({ events: [runEvent(`event:${run.id}:created`, "run.created", run, startAt)] });
  return run.id;
});

const addLimitedThread = Effect.fnUntraced(function* (
  threadId: ThreadId,
  overrides: Parameters<typeof makeThread>[2] = {},
) {
  const sink = yield* EventSink.EventSinkV2;
  yield* addThread(threadId, overrides);
  const rootNodeId = NodeId.make(`node:${threadId}`);
  const runId = yield* addRun(threadId, { status: "failed", completedAt: startAt, rootNodeId });
  yield* sink.write({
    events: [
      turnItemUpdatedEvent(
        `event:${runId}:limit`,
        {
          id: TurnItemId.make(`item:${runId}:limit`),
          threadId,
          runId,
          nodeId: rootNodeId,
          providerThreadId: null,
          providerTurnId: null,
          nativeItemRef: null,
          parentItemId: null,
          ordinal: 1,
          status: "failed",
          title: "Usage limit reached",
          startedAt: startAt,
          completedAt: startAt,
          updatedAt: startAt,
          type: "error",
          failure: {
            class: "usage_limit",
            message: "Plan limit reached.",
            resetAt,
            code: "usageLimitExceeded",
            retryable: null,
          },
        },
        startAt,
      ),
    ],
  });
});

const cutOff = (table: string, id: string, value: string) =>
  SqlClient.SqlClient.use(
    (sql) =>
      sql`UPDATE ${sql(`orchestration_v2_projection_${table}`)}
        SET payload_json = substr(payload_json, 1, 40) WHERE ${sql(id)} = ${value}`,
  );
const fromNewerBuild = (table: string, id: string, value: string, field: string) =>
  SqlClient.SqlClient.use(
    (sql) =>
      sql`UPDATE ${sql(`orchestration_v2_projection_${table}`)}
        SET payload_json = json_set(payload_json, ${`$.${field}`}, 'from-a-newer-build')
        WHERE ${sql(id)} = ${value}`,
  );

it.effect.each([
  { what: "thread from a newer build", logged: true },
  { what: "cut-off thread", logged: true },
  { what: "limit error from a newer build", logged: true },
  { what: "cut-off run", logged: true },
  { what: "cut-off provider session", logged: true },
  { what: "cut-off parent", logged: true },
  // Nothing readable says a limit stopped this thread.
  { what: "cut-off limit error", logged: false },
] as const)(
  "after a restart a $what does not stop the other threads' resumes",
  ({ what, logged }) => {
    const logs: Array<unknown> = [];
    const scenario = Effect.gen(function* () {
      const projections = yield* ProjectionStore.ProjectionStoreV2;
      yield* addThread(parent);
      yield* addLimitedThread(
        bad,
        what === "cut-off parent"
          ? {
              lineage: {
                parentThreadId: parent,
                relationshipToParent: "subagent",
                rootThreadId: parent,
              },
            }
          : {},
      );
      yield* addLimitedThread(healthy);
      switch (what) {
        case "thread from a newer build":
          yield* fromNewerBuild("threads", "thread_id", bad, "settledOverride");
          break;
        case "cut-off thread":
          yield* cutOff("threads", "thread_id", bad);
          break;
        case "limit error from a newer build":
          yield* fromNewerBuild("turn_items", "thread_id", bad, "status");
          break;
        case "cut-off limit error":
          yield* cutOff("turn_items", "thread_id", bad);
          break;
        case "cut-off run":
          yield* cutOff("runs", "thread_id", bad);
          break;
        case "cut-off parent":
          yield* cutOff("threads", "thread_id", parent);
          break;
        case "cut-off provider session": {
          const sessionId = ProviderSessionId.make("session:bad");
          const sink = yield* EventSink.EventSinkV2;
          yield* sink.write({
            events: [
              {
                id: EventId.make("event:session:bad"),
                type: "provider-session.attached",
                threadId: bad,
                providerInstanceId: ProviderInstanceId.make("codex"),
                occurredAt: startAt,
                payload: makeProviderSession(sessionId, startAt),
              },
            ],
          });
          yield* cutOff("provider_sessions", "provider_session_id", sessionId);
          break;
        }
      }

      yield* Layer.build(UsageLimitRecoveryWorker.layer);
      yield* TestClock.adjust("5 seconds");

      assert.deepInclude((yield* projections.getThread(healthy)).limitRecovery, {
        runId: runOf(healthy),
        resetAt,
        autoResume: true,
      });
      // Later sweeps skip it again without a line each.
      for (let sweep = 0; sweep < 3; sweep++) {
        yield* projections.getLimitRecoveryCandidates({
          now: startAt,
          autoResume: true,
          snooze: false,
        });
      }
      const skips = logs.filter((line) => String(line).includes("usage-limit recovery"));
      assert.equal(skips.length, logged ? 1 : 0, skips.join("\n"));
      if (logged) assert.include(String(skips[0]), bad);
    }).pipe(
      Effect.provide(
        Layer.merge(
          layerWorld,
          Logger.layer([Logger.map(Logger.formatLogFmt, (line) => logs.push(line))], {
            mergeWithExisting: false,
          }),
        ),
      ),
    );
    // The clock first: the scheduler would run every tick between 1970 and the start.
    return Effect.andThen(TestClock.setTime(startMs), scenario);
  },
);

it.effect.each(["follow-up task", "held message"] as const)(
  "a cut-off %s does not hide the other waiting subagent results",
  (damaged) =>
    Effect.gen(function* () {
      const projections = yield* ProjectionStore.ProjectionStoreV2;
      const sink = yield* EventSink.EventSinkV2;
      yield* addThread(parent);
      for (const threadId of [bad, healthy]) {
        yield* addThread(threadId, {
          lineage: {
            parentThreadId: parent,
            relationshipToParent: "subagent",
            rootThreadId: parent,
          },
          forkedFrom: { type: "node", nodeId: NodeId.make(`node:${threadId}`) },
        });
        yield* addRun(threadId);
      }
      if (damaged === "held message") {
        yield* cutOff(
          "runs",
          "run_id",
          yield* addRun(bad, { ordinal: 2, status: "queued", queueHeld: true }),
        );
      } else {
        const taskId = NodeId.make("node:follow-up");
        yield* addRun(bad, { ordinal: 2, delegatedTaskId: taskId });
        yield* sink.write({
          events: [
            {
              id: EventId.make("event:follow-up"),
              type: "subagent.updated",
              threadId: parent,
              occurredAt: startAt,
              payload: {
                id: taskId,
                threadId: parent,
                runId: null,
                parentNodeId: NodeId.make("node:parent"),
                origin: "app_owned",
                createdBy: "agent",
                driver: makeProviderSession(ProviderSessionId.make("unused"), startAt).driver,
                providerInstanceId: ProviderInstanceId.make("codex"),
                providerThreadId: null,
                childThreadId: bad,
                nativeTaskRef: null,
                prompt: "Check the follow-up.",
                title: null,
                model: null,
                status: "completed",
                result: "Done.",
                startedAt: startAt,
                completedAt: startAt,
                updatedAt: startAt,
              },
            },
          ],
        });
        yield* cutOff("subagents", "subagent_id", taskId);
      }

      assert.include(yield* projections.getRecoveryThreadIds("subagent-results"), healthy);
    }).pipe(Effect.provide(layerWorld)),
);

it.effect.each(["from a newer build", "cut off"] as const)(
  "startup recovers the other threads when one thread's run is %s, also after a shutdown that could not",
  (how) =>
    Effect.gen(function* () {
      const projections = yield* ProjectionStore.ProjectionStoreV2;
      const recovery = yield* ProviderRuntimeRecovery.ProviderRuntimeRecoveryService;
      for (const threadId of [bad, healthy]) {
        yield* addThread(threadId);
        yield* addRun(threadId, { status: "running" });
      }
      yield* how === "cut off"
        ? cutOff("runs", "run_id", runOf(bad))
        : fromNewerBuild("runs", "run_id", runOf(bad), "status");

      // A shutdown writes its threads as one group, so it changes none of them.
      yield* Effect.flip(recovery.reconcile("shutdown"));
      assert.deepEqual(yield* projections.getRecoveryThreadIds("runtime"), [bad, healthy]);

      assert.equal((yield* recovery.reconcile("startup")).terminalizedRuns, 1);
      // Left as it was, for a later start that can read it; that start repeats nothing.
      assert.deepEqual(yield* projections.getRecoveryThreadIds("runtime"), [bad]);
      assert.equal((yield* recovery.reconcile("startup")).terminalizedRuns, 0);
    }).pipe(Effect.provide(layerRecovery)),
);

it.effect("a database that fails still stops startup recovery", () =>
  Effect.gen(function* () {
    const recovery = yield* ProviderRuntimeRecovery.ProviderRuntimeRecoveryService;
    const sql = yield* SqlClient.SqlClient;
    yield* addThread(healthy);
    yield* addRun(healthy, { status: "running" });
    yield* sql`DROP TABLE orchestration_v2_projection_run_attempts`;
    const error = yield* Effect.flip(recovery.reconcile("startup"));
    assert.equal(error.operation, "read-projections");
  }).pipe(Effect.provide(layerRecovery)),
);
