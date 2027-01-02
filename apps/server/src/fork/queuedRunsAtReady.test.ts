/**
 * Fork (issue 1499): the queues a restart held start again once the server is ready. Upstream's own
 * orchestrator and recovery over one database: each thread is left as a stop leaves it, recovery
 * runs, then the server is ready.
 */
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import type { ProviderInstance } from "@t3tools/provider-core/server/driver";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import {
  CommandId,
  EventId,
  MessageId,
  type ModelSelection,
  type OrchestrationV2Run,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as CheckpointStore from "../checkpointing/CheckpointStore.ts";
import * as ServerConfig from "../config.ts";
import * as GitWorkflow from "../git/GitWorkflowService.ts";
import * as McpSessionRegistryTestkit from "../mcp/McpSessionRegistry.testkit.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import { queuedRunsInDeliveryOrder } from "../orchestration-v2/QueuedRunOrder.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import { layerNoTaskFolders } from "../../testkit/ProviderTurnStartFixtures.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ProjectSetupScriptRunner from "../project/ProjectSetupScriptRunner.ts";
import * as ModelManifest from "../provider/ModelManifest.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SourceControlProviderRegistry from "../sourceControl/SourceControlProviderRegistry.ts";
import * as VcsDriverRegistry from "../vcs/VcsDriverRegistry.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { HANDOFF_MESSAGE_PREFIX, handoffWriteIds } from "./handoff/handoffFacts.ts";
import * as QueuedRunsAtReady from "./queuedRunsAtReady.ts";
import * as QueuedAlarm from "./supervise/queuedAlarm.ts";
import * as ThreadQueueGate from "./threadQueueGate.ts";

const INSTANCE = ProviderInstanceId.make("codex");
const modelSelection = { instanceId: INSTANCE, model: "gpt-5.4" } satisfies ModelSelection;
const driver = ProviderDriverKind.make("codex");
const providerInstance = {
  instanceId: INSTANCE,
  driverKind: driver,
  continuationIdentity: { driverKind: driver, continuationKey: "codex:test" },
  displayName: "Codex test",
  enabled: true,
  snapshot: { getSnapshot: Effect.succeed({}) } as unknown as ProviderInstance["snapshot"],
  orchestrationAdapter: {
    instanceId: INSTANCE,
    driver,
    getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
    planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" }),
    openSession: () => Effect.die("sessions are not used here"),
  } as ProviderAdapter.ProviderAdapter["Service"],
  textGeneration: {} as ProviderInstance["textGeneration"],
} satisfies ProviderInstance;

// As pullRequestWatchSlot.test.ts builds upstream's runtime.
const layerPlatform = Layer.mergeAll(
  NodeServices.layer,
  NodeCrypto.layer,
  Layer.mock(SourceControlProviderRegistry.SourceControlProviderRegistry)({
    resolveLink: () => Effect.die("unused title link"),
  }),
);
const layerServerConfig = ServerConfig.layerTest(process.cwd(), {
  prefix: "t3-fork-queued-at-ready-",
});
const makeLayerRuntime = (settings?: Parameters<typeof ServerSettings.layerTest>[0]) =>
  Layer.mergeAll(
    RuntimeLayer.layer,
    // The orchestrator's own gate (one layer by reference): unowned, it holds nothing.
    ThreadQueueGate.layer,
    QueuedAlarm.layer,
    RuntimeLayer.layerEventSink,
    ProjectionStore.layer,
    ThreadCommandExecutor.layer,
  ).pipe(
    Layer.provide(Layer.mock(HostResources.HostResources)({})),
    Layer.provide(FetchHttpClient.layer),
    Layer.provide(McpSessionRegistryTestkit.layer),
    Layer.provide(McpProviderSessions.layer),
    Layer.provideMerge(SqlitePersistence.layerMemory),
    Layer.provide(
      CheckpointStore.layer.pipe(
        Layer.provide(
          VcsDriverRegistry.layer.pipe(
            Layer.provide(VcsProcess.layer),
            Layer.provide(layerServerConfig),
            Layer.provide(layerPlatform),
          ),
        ),
      ),
    ),
    Layer.provide(layerServerConfig),
    Layer.provideMerge(ServerSettings.layerTest(settings)),
    Layer.provide(
      Layer.succeed(ProviderInstanceRegistry.ProviderInstanceRegistry, {
        getInstance: (instanceId) =>
          Effect.succeed(instanceId === INSTANCE ? providerInstance : undefined),
        listInstances: Effect.succeed([providerInstance]),
        listUnavailable: Effect.succeed([]),
        streamChanges: Stream.empty,
        subscribeChanges: Effect.never,
      }),
    ),
    Layer.provide(
      Layer.mock(GitWorkflow.GitWorkflowService)({ pruneWorktrees: () => Effect.void }),
    ),
    Layer.provide(Layer.mock(ProjectService.ProjectService)({ getById: () => Effect.succeedNone })),
    Layer.provide(Layer.merge(layerNoTaskFolders, ModelManifest.layerTest)),
    Layer.provide(Layer.mock(ProjectSetupScriptRunner.ProjectSetupScriptRunner)({})),
    Layer.provide(layerPlatform),
  );
const layerRuntime = makeLayerRuntime();

/** The server's `ready` and its gate, as the layer under test reads them. */
const server = (awaitReady: Effect.Effect<void>, heldFromBoot = false) =>
  Layer.merge(
    Layer.mock(ServerLifecycleEvents.ServerLifecycleEvents)({ awaitReady }),
    Layer.succeed(WorkAdmission.WorkAdmission, { heldFromBoot } as never),
  );

/** A thread with a first message starting and a person's message queued behind it. */
const queuedThread = Effect.fn(function* (name: string) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const threadId = ThreadId.make(`queued-at-ready:${name}`);
  yield* orchestrator.dispatch({
    type: "thread.create",
    createdBy: "user",
    creationSource: "web",
    commandId: CommandId.make(`${threadId}:create`),
    threadId,
    projectId: ProjectId.make(`${threadId}:project`),
    title: "Queued at ready",
    modelSelection,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: process.cwd(),
  });
  const handoff = name === "handoff pending";
  for (const type of ["start_immediately", "queue_after_active"] as const) {
    const write = handoff && type === "start_immediately";
    if ((name === "z idle" || handoff) && type === "queue_after_active") {
      // A handoff keeps the queue held for the new session. An ordinary agent report waits.
      const id = handoff ? HANDOFF_MESSAGE_PREFIX + threadId + ":source" : "older-agent";
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        threadId,
        commandId: CommandId.make("server:" + id),
        ...(handoff ? { freshContext: true } : {}),
        messageId: MessageId.make(id),
        createdBy: "agent",
        creationSource: "server",
        text: name,
        modelSelection,
        attachments: [],
        dispatchMode: { type },
      });
    }
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      ...(write || (name === SERVER_START_CUT && type === "start_immediately")
        ? { createdBy: "agent", creationSource: "server" }
        : name === NOTICE_QUEUED && type === "queue_after_active"
          ? { createdBy: "agent", creationSource: "server", notification: NOTICE }
          : { createdBy: "user", creationSource: "web" }),
      commandId: CommandId.make(`${threadId}:${type}`),
      threadId,
      messageId: MessageId.make(
        write ? handoffWriteIds(threadId, "source").messageId : `${threadId}:${type}`,
      ),
      text: type,
      attachments: [],
      modelSelection,
      dispatchMode: { type },
    });
  }
  const { runs } = yield* orchestrator.getThreadRecords(threadId, ["runs"]);
  if (handoff || name === "z idle") {
    expect(runs.map((run) => run.status)).toEqual(["starting", "queued", "queued"]);
  }
  return {
    threadId,
    first: runs.find((run) => run.status === "starting")!,
    queued: runs.find((run) => run.userMessageId === `${threadId}:queue_after_active`)!,
  };
});

const NOTICE_QUEUED = "y grouped notice";
const NOTICE = {
  source: {
    kind: "monitor" as const,
    queuedWaits: [
      "[wait a] first: ended.",
      "[wait b] second: failed.",
      "[wait c] slot: free. Call delegate_task or t3_thread_send within 120 s; the slot is held for this thread. Keep this note.",
    ],
  },
  summary: "Wait ended",
  outcome: "completed" as const,
};

type Saved = { readonly first: OrchestrationV2Run; readonly queued: OrchestrationV2Run };

/** An earlier run that completed, so the thread looks idle by its last executed run. */
const completedRun = (first: OrchestrationV2Run, at: DateTime.Utc, instance = INSTANCE) => ({
  ...first,
  id: RunId.make(`${first.id}:other`),
  ordinal: 3,
  providerInstanceId: instance,
  status: "completed" as const,
  startedAt: at,
  completedAt: at,
});

const SERVER_START_CUT = "a server message still starting, which recovery cancels";

/** What each thread's last events said when the server stopped, before anything reacted to them. */
const savedAtStop: Record<
  string,
  (thread: Saved, now: DateTime.Utc) => ReadonlyArray<OrchestrationV2Run>
> = {
  "a person's message still starting": ({ first }, now) => [completedRun(first, now)],
  [SERVER_START_CUT]: ({ first }, now) => [completedRun(first, now)],
  [NOTICE_QUEUED]: ({ first }, now) => [
    { ...first, status: "completed", startedAt: now, completedAt: now },
  ],
  "its provider failed": ({ first }, now) => [{ ...first, status: "failed", completedAt: now }],
  "held by something else": ({ first, queued }, now) => [
    { ...queued, queueHeld: true },
    { ...first, status: "completed", startedAt: now, completedAt: now },
  ],
  "its provider failed before another ran": ({ first }, now) => [
    { ...first, status: "failed", completedAt: DateTime.subtract(now, { minutes: 1 }) },
    completedRun(first, now, ProviderInstanceId.make("other")),
  ],
  "queued two days ago": ({ first }, now) => [
    { ...first, status: "completed", startedAt: now, completedAt: now },
  ],
  "handoff pending": ({ first }, now) => [
    { ...first, status: "completed", startedAt: now, completedAt: now },
  ],
  // Last in the order the threads are read, so once it starts the others were decided.
  "z idle": ({ first }, now) => [
    { ...first, status: "completed", startedAt: now, completedAt: now },
  ],
};

describe("QueuedRunsAtReady", () => {
  it.each([
    { extra: [] },
    {
      extra: [
        { delegatedCompletion: { generation: 1 } },
        { notification: { source: { kind: "background_task" } } },
      ],
    },
  ])(
    "puts people ahead of agents and schedules with or without older results (%#)",
    ({ extra }) => {
      const person = { createdBy: "user", creationSource: "web" };
      const messages = [
        ...extra,
        { createdBy: "agent" },
        { ...person, scheduledTaskId: "timer" },
        person,
        person,
      ].map((fields, index) => ({ ...fields, id: String(index) }));
      const runs = messages.map(({ id }, ordinal) => ({
        ordinal,
        userMessageId: id,
        status: "queued",
        requestedAt: DateTime.makeUnsafe(0),
      }));
      const order = queuedRunsInDeliveryOrder({ messages, runs } as never);
      expect(order).toEqual([...runs.slice(-2), ...runs.slice(0, -2)]);
    },
  );

  it.effect.each(["crash", "clean stop"] as const)(
    "after a %s, starts the queue that only the restart held and leaves the others held",
    (stop) =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const recovery = yield* ProviderRuntimeRecovery.ProviderRuntimeRecoveryService;
        const eventSink = yield* EventSink.EventSinkV2;
        const locks = yield* ThreadCommandExecutor.ThreadCommandExecutor;
        const projections = yield* ProjectionStore.ProjectionStoreV2;
        const old = yield* queuedThread("queued two days ago");
        yield* TestClock.adjust("2 days");
        const threads = new Map([["queued two days ago", old]]);
        for (const name of Object.keys(savedAtStop))
          if (!threads.has(name)) threads.set(name, yield* queuedThread(name));
        const idle = threads.get("z idle")!;

        // The stop comes before the run-end reactions, which wait for each thread's lock.
        const stopAndRecover = Effect.gen(function* () {
          const now = yield* DateTime.now;
          for (const [name, thread] of threads) {
            const runs = savedAtStop[name]!(thread, now);
            for (const [index, run] of runs.entries()) {
              const event = {
                id: EventId.make(`${thread.threadId}:saved:${index}`),
                threadId: thread.threadId,
                runId: run.id,
                providerInstanceId: run.providerInstanceId,
                occurredAt: now,
                payload: run,
              };
              // A new server sees the completed turn in its projection. Re-emitting it here
              // lets the old server's releaseUnattendedHolds run after recovery and start
              // the agent report (or handoff) independently of the startup queue.
              if (run.status === "completed" && run.id === thread.first.id) {
                yield* projections.apply({ ...event, type: "run.updated" });
              } else {
                yield* eventSink.write({
                  events: [
                    { ...event, type: run.id.endsWith(":other") ? "run.created" : "run.updated" },
                  ],
                });
              }
            }
          }
          if (stop === "clean stop") yield* recovery.reconcile("shutdown");
          yield* recovery.recover;
        });
        yield* [...threads.values()].reduce<typeof stopAndRecover>(
          (effect, { threadId }) => locks.withLock(threadId, effect),
          stopAndRecover,
        );

        yield* Layer.build(QueuedRunsAtReady.layerOver.pipe(Layer.provide(server(Effect.void))));
        yield* eventSink.stream({ threadId: idle.threadId, afterSequence: 0 }).pipe(
          Stream.filter(
            ({ event }) =>
              event.type === "run.updated" &&
              (event.payload.id === idle.queued.id ||
                event.payload.userMessageId === "older-agent") &&
              event.payload.status === "starting",
          ),
          Stream.runHead,
        );

        const held: Array<string> = [];
        for (const [name, { threadId, queued }] of threads) {
          const { runs } = yield* orchestrator.getThreadRecords(threadId, ["runs"]);
          if (name === "handoff pending") {
            expect(runs.map((run) => [run.userMessageId, run.status])).toEqual([
              [handoffWriteIds(threadId, "source").messageId, "completed"],
              [HANDOFF_MESSAGE_PREFIX + threadId + ":source", "queued"],
              [queued.userMessageId, "queued"],
            ]);
            const { messages } = yield* orchestrator.getThreadRecords(threadId, ["messages"]);
            const pending = queuedRunsInDeliveryOrder({ runs, messages });
            expect(pending.map((run) => [run.userMessageId, run.queueHeld])).toEqual([
              [HANDOFF_MESSAGE_PREFIX + threadId + ":source", true],
              [queued.userMessageId, true],
            ]);
          }
          if (name === "z idle")
            expect(runs.find((run) => run.userMessageId === "older-agent")?.status).toBe("queued");
          const run = runs.find((candidate) => candidate.id === queued.id)!;
          if (name === NOTICE_QUEUED) {
            const { messages } = yield* orchestrator.getThreadRecords(threadId, ["messages"]);
            const notices = messages.filter((message) => message.notification !== undefined);
            expect(notices.map((message) => message.text)).toEqual([
              [
                ...NOTICE.source.queuedWaits.slice(0, 2),
                "[wait c] slot: free. The earlier hold may have expired. Try delegate_task or t3_thread_send again. Keep this note.",
              ].join("\n"),
            ]);
            expect(run.status).toBe("starting");
          }
          if (run.status === "queued" && run.queueHeld === true) held.push(name);
        }
        expect(held.toSorted()).toEqual(
          Object.keys(savedAtStop)
            .filter((name) => name !== "z idle" && name !== NOTICE_QUEUED)
            .toSorted(),
        );
      }).pipe(Effect.scoped, Effect.provide(layerRuntime)),
  );

  it.effect("looks once, after `ready`; a server held from boot never does", () =>
    Effect.gen(function* () {
      const looksOf = (heldFromBoot: boolean) =>
        Effect.gen(function* () {
          const ready = yield* Deferred.make<void>();
          const looks: Array<"before ready" | "after ready"> = [];
          yield* Layer.build(
            QueuedRunsAtReady.layerOver.pipe(
              Layer.provide(server(Deferred.await(ready), heldFromBoot)),
              Layer.provide(
                Layer.mock(ProjectionStore.ProjectionStoreV2)({
                  getRecoveryThreadIds: () =>
                    Effect.map(Deferred.isDone(ready), (done) => {
                      looks.push(done ? "after ready" : "before ready");
                      return [];
                    }),
                }),
              ),
              Layer.provide(Layer.mock(Orchestrator.OrchestratorV2)({})),
              Layer.provide(ServerSettings.layerTest()),
              Layer.provide(SqlitePersistence.layerMemory),
            ),
          );
          yield* TestClock.adjust("1 second");
          yield* Deferred.succeed(ready, undefined);
          yield* TestClock.adjust("1 second");
          return looks;
        }).pipe(Effect.scoped);
      expect(yield* looksOf(false)).toEqual(["after ready"]);
      expect(yield* looksOf(true)).toEqual([]);
    }),
  );

  it.effect.each([
    { kind: "handoff", continues: false },
    { kind: "handoff-write", continues: false },
    { kind: "handoff", continues: true },
    { kind: "handoff-write", continues: true },
  ] as const)(
    "after recovery cancels an unstarted $kind run, the queue resumes unless the handoff sends it again (continues: $continues)",
    ({ kind, continues }) =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const recovery = yield* ProviderRuntimeRecovery.ProviderRuntimeRecoveryService;
        const eventSink = yield* EventSink.EventSinkV2;
        const locks = yield* ThreadCommandExecutor.ThreadCommandExecutor;
        const threadId = ThreadId.make(`queued-at-ready:cut-${kind}`);
        yield* orchestrator.dispatch({
          type: "thread.create",
          createdBy: "user",
          creationSource: "web",
          commandId: CommandId.make(`${threadId}:create`),
          threadId,
          projectId: ProjectId.make(`${threadId}:project`),
          title: `Cut ${kind}`,
          modelSelection,
          runtimeMode: "full-access",
          interactionMode: "default",
          branch: null,
          worktreePath: process.cwd(),
        });
        const firstMsgId =
          kind === "handoff"
            ? MessageId.make(`${HANDOFF_MESSAGE_PREFIX}${threadId}:source-run`)
            : MessageId.make(handoffWriteIds(threadId, "source-run", { fallback: true }).messageId);
        yield* orchestrator.dispatch({
          type: "message.dispatch",
          createdBy: "agent",
          creationSource: "server",
          commandId: CommandId.make(`${threadId}:first`),
          threadId,
          messageId: firstMsgId,
          text: "handoff payload",
          attachments: [],
          modelSelection,
          dispatchMode: { type: "start_immediately" },
        });
        yield* orchestrator.dispatch({
          type: "message.dispatch",
          createdBy: "user",
          creationSource: "web",
          commandId: CommandId.make(`${threadId}:queued`),
          threadId,
          messageId: MessageId.make(`${threadId}:queued`),
          text: "follow-up",
          attachments: [],
          modelSelection,
          dispatchMode: { type: "queue_after_active" },
        });
        const { runs } = yield* orchestrator.getThreadRecords(threadId, ["runs"]);
        const first = runs.find((run) => run.status === "starting")!;
        const queued = runs.find((run) => run.status === "queued")!;
        const now = yield* DateTime.now;
        yield* locks.withLock(
          threadId,
          Effect.gen(function* () {
            // An earlier completed run so the thread's last executed run completed.
            yield* eventSink.write({
              events: [
                {
                  id: EventId.make(`${threadId}:prior`),
                  type: "run.created",
                  threadId,
                  runId: RunId.make(`${first.id}:other`),
                  providerInstanceId: first.providerInstanceId,
                  occurredAt: now,
                  // It ended before the restart cut the send.
                  payload: completedRun(first, DateTime.subtract(now, { minutes: 1 })),
                },
              ],
            });
            // Recovery cancels the unstarted handoff/write run (continueAfterRestart=false) and holds the queue.
            yield* recovery.recover;
          }),
        );

        yield* Layer.build(QueuedRunsAtReady.layerOver.pipe(Layer.provide(server(Effect.void))));
        yield* Effect.yieldNow;
        yield* TestClock.adjust("1 second");
        const after = yield* orchestrator.getThreadRecords(threadId, ["runs"]);
        // Where threads continue after a restart, `HandoffService.rearm` sends it again and the
        // queue waits behind that send.
        expect(after.runs.find((run) => run.id === queued.id)?.status).toBe(
          continues ? "queued" : "starting",
        );
      }).pipe(
        Effect.scoped,
        Effect.provide(
          makeLayerRuntime({
            continueThreadsAfterServerUpdate: continues,
            handoff: { mode: "handoff" },
          }),
        ),
      ),
  );
});

// Fork: the handoff's queue hold (threadQueueGate.ts) in upstream's own orchestrator; its use by the
// handoff: handoff/HandoffService.test.ts.
describe("a held queue (threadQueueGate.ts)", () => {
  const threadId = ThreadId.make("queue-gate:thread");

  const send = (name: string, type: "start_immediately" | "queue_after_active") =>
    Effect.flatMap(Orchestrator.OrchestratorV2, (orchestrator) =>
      orchestrator.dispatch({
        type: "message.dispatch",
        ...(name === "person"
          ? { createdBy: "user", creationSource: "web" }
          : { createdBy: "agent", creationSource: "server" }),
        commandId: CommandId.make(`${threadId}:${name}`),
        threadId,
        messageId: MessageId.make(name),
        text: name,
        attachments: [],
        modelSelection,
        dispatchMode: { type },
      }),
    );

  const runsByMessage = Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const { runs } = yield* orchestrator.getThreadRecords(threadId, ["runs"]);
    return (name: string) => runs.find((run) => run.userMessageId === name)!;
  });

  /** The run's end as its events record it (no provider runs here). */
  const ends = (name: string) =>
    Effect.gen(function* () {
      const eventSink = yield* EventSink.EventSinkV2;
      const locks = yield* ThreadCommandExecutor.ThreadCommandExecutor;
      const run = (yield* runsByMessage)(name);
      const now = yield* DateTime.now;
      yield* locks.withLock(
        threadId,
        eventSink.write({
          events: [
            {
              id: EventId.make(`${threadId}:${name}:ended`),
              type: "run.updated",
              threadId,
              runId: run.id,
              providerInstanceId: run.providerInstanceId,
              occurredAt: now,
              payload: { ...run, status: "completed", startedAt: now, completedAt: now },
            },
          ],
        }),
      );
    });

  it.effect(
    "a held queue starts only its owner's sends; once let go, the queue goes on in order",
    () =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const eventSink = yield* EventSink.EventSinkV2;
        const gate = yield* ThreadQueueGate.ThreadQueueGate;
        const decided: Array<string> = [];
        yield* gate.setOwner({
          decide: (_, runId) => Effect.sync(() => (decided.push(runId), runId)),
          passes: (_, { userMessageId }) => userMessageId.startsWith("owner:"),
        });
        yield* orchestrator.dispatch({
          type: "thread.create",
          createdBy: "user",
          creationSource: "web",
          commandId: CommandId.make(`${threadId}:create`),
          threadId,
          projectId: ProjectId.make(`${threadId}:project`),
          title: "Queue gate",
          modelSelection,
          runtimeMode: "full-access",
          interactionMode: "default",
          branch: null,
          worktreePath: process.cwd(),
        });
        yield* send("turn", "start_immediately");
        yield* send("wake", "queue_after_active");
        yield* ends("turn");

        // The first ask after the turn's end decides: held, a person's message queues behind it.
        yield* send("person", "start_immediately");
        let run = yield* runsByMessage;
        expect(decided).toEqual([run("turn").id]);
        expect([run("wake").status, run("person").status]).toEqual(["queued", "queued"]);
        // The owner's own send starts on the held thread.
        yield* send("owner:notes", "start_immediately");
        run = yield* runsByMessage;
        expect(run("owner:notes").status).toBe("starting");
        yield* ends("owner:notes");

        // Let go: the queue starts in its order, and the owner's ended run is not decided again.
        yield* gate.release(threadId, { settles: run("owner:notes").id });
        yield* eventSink.stream({ threadId, afterSequence: 0 }).pipe(
          Stream.filter(
            ({ event }) =>
              event.type === "run.updated" &&
              event.payload.userMessageId === "person" &&
              event.payload.status === "starting",
          ),
          Stream.runHead,
        );
        run = yield* runsByMessage;
        expect(run("wake").status).toBe("queued");
        expect(decided).toEqual([run("turn").id]);
      }).pipe(Effect.scoped, Effect.provide(layerRuntime)),
  );

  it.effect("a queued alarm is looked at again at its start: over, it starts no turn", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const asked: Array<string> = [];
      yield* (yield* QueuedAlarm.QueuedAlarm).setJudge((_, messageId) =>
        messageId === "alarm-broken"
          ? Effect.die("cannot be read")
          : Effect.sync(() => (asked.push(messageId), messageId === "alarm-over")),
      );
      yield* orchestrator.dispatch({
        type: "thread.create",
        createdBy: "user",
        creationSource: "web",
        commandId: CommandId.make(`${threadId}:create`),
        threadId,
        projectId: ProjectId.make(`${threadId}:project`),
        title: "Queued alarm",
        modelSelection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: process.cwd(),
      });
      yield* send("turn", "start_immediately");
      for (const name of ["alarm-over", "alarm-stands", "alarm-broken"]) {
        yield* send(name, "queue_after_active");
      }
      // Nothing is asked while it waits, only when its turn would start.
      expect(asked).toEqual([]);
      const next = (name: string) =>
        Effect.gen(function* () {
          yield* ends(name);
          yield* send(`after-${name}`, "queue_after_active");
          return yield* runsByMessage;
        });
      let run = yield* next("turn");
      expect(asked).toEqual(["alarm-over", "alarm-stands"]);
      expect([run("alarm-over").status, run("alarm-stands").status]).toEqual([
        "cancelled",
        "starting",
      ]);
      // One that cannot be judged is told.
      run = yield* next("alarm-stands");
      expect(run("alarm-broken").status).toBe("starting");
    }).pipe(Effect.scoped, Effect.provide(layerRuntime)),
  );
});
