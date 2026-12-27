/**
 * Fork: a remote task's record under a settled parent run while a background subagent of its instance
 * runs (also once the parent's next turns started, or settled, during the launch, while a subagent of
 * that run runs), refused without one, except the slot filler's own start; a record under an active run reads no shell. Harness:
 * upstream's RemoteDelegatedTask.test.ts.
 */
import { assert, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  EventId,
  MessageId,
  NodeId,
  ProjectId,
  ProviderThreadId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as Layer from "effect/Layer";
import * as Ref from "effect/Ref";

import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderContinuationRequests from "@t3tools/provider-core/server/ProviderContinuationRequests";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as FillerParentRun from "./fillerParentRun.ts";
import * as ForkRemoteParentRunRecord from "./remoteParentRunRecord.ts";

const instanceId = ProviderInstanceId.make("codex");
const driver = ProviderDriverKind.make("codex");
const modelSelection = { instanceId, model: "gpt-5.4" };
const adapter = {
  instanceId,
  driver,
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
  openSession: () => Effect.die("No provider process needed for delegated task records"),
} as ProviderAdapter.ProviderAdapter["Service"];

/** Every parent wake the orchestrator offers, for the tests to read. */
class Offers extends Context.Service<
  Offers,
  Ref.Ref<ReadonlyArray<ProviderContinuationRequests.ProviderContinuationRequest>>
>()("t3/fork/remoteParentRun.record.test/Offers") {}
const layerOffers = Layer.effect(
  Offers,
  Ref.make<ReadonlyArray<ProviderContinuationRequests.ProviderContinuationRequest>>([]),
);
/** Records what the orchestrator offers; nothing takes it. */
const layerRecordedRequests = Layer.effect(
  ProviderContinuationRequests.ProviderContinuationRequests,
  Offers.pipe(
    Effect.map((offers) => ({
      offer: (request: ProviderContinuationRequests.ProviderContinuationRequest) =>
        Ref.update(offers, (seen) => [...seen, request]),
      take: Effect.never,
    })),
  ),
).pipe(Layer.provide(layerOffers));
/** Set by a test: the parent's shell cannot be read. */
let shellFails = false;
const layerDatabase = SqlitePersistence.layerMemory;
const layerTest = Layer.mergeAll(
  layerDatabase,
  ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest), Layer.provide(layerDatabase)),
  ProviderReplayHarness.layerWithRegistry(
    { name: "remote-delegated-task" },
    ProviderAdapterRegistry.layerFromAdapters([adapter]),
    {
      databaseLayer: layerDatabase,
      runEffectWorker: false,
      continuationRequests: layerRecordedRequests,
      wrapProjectionStore: (store) => ({
        ...store,
        getThreadShell: (threadId) =>
          shellFails
            ? Effect.fail(new ProjectionStore.ProjectionStoreReadError({ threadId }))
            : store.getThreadShell(threadId),
      }),
    },
  ),
).pipe(Layer.provideMerge(layerOffers));

/** A parent thread whose run is live, as when its agent calls delegate_task. */
const seedLiveParent = (name: string) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const now = yield* DateTime.now;
    const threadId = ThreadId.make(`thread:${name}`);
    const runId = RunId.make(`run:${name}`);
    const rootNodeId = NodeId.make(`node:${name}:root`);
    const providerThreadId = ProviderThreadId.make(`provider-thread:${name}`);
    yield* orchestrator.dispatch({
      type: "thread.create",
      createdBy: "user",
      creationSource: "web",
      commandId: CommandId.make(`command:create:${name}`),
      threadId,
      projectId: ProjectId.make("project:remote-delegated-task"),
      title: "Parent",
      modelSelection,
      runtimeMode: "full-access",
      interactionMode: "default",
      branch: null,
      worktreePath: null,
    });
    yield* sink.write({
      commandId: CommandId.make(`command:seed:${name}`),
      events: [
        {
          id: EventId.make(`event:seed-provider-thread:${name}`),
          type: "provider-thread.updated",
          threadId,
          driver,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            id: providerThreadId,
            driver,
            providerInstanceId: instanceId,
            providerSessionId: null,
            appThreadId: threadId,
            ownerNodeId: rootNodeId,
            nativeThreadRef: { driver, nativeId: `native:${name}`, strength: "strong" },
            nativeConversationHeadRef: null,
            status: "active",
            firstRunOrdinal: 1,
            lastRunOrdinal: 1,
            handoffIds: [],
            forkedFrom: null,
            createdAt: now,
            updatedAt: now,
          },
        },
        {
          id: EventId.make(`event:seed-node:${name}`),
          type: "node.updated",
          threadId,
          runId,
          nodeId: rootNodeId,
          driver,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            id: rootNodeId,
            threadId,
            runId,
            parentNodeId: null,
            rootNodeId,
            kind: "root_turn",
            status: "running",
            countsForRun: true,
            providerThreadId,
            providerTurnId: null,
            nativeItemRef: null,
            runtimeRequestId: null,
            checkpointScopeId: null,
            startedAt: now,
            completedAt: null,
          },
        },
        {
          id: EventId.make(`event:seed-run:${name}`),
          type: "run.updated",
          threadId,
          runId,
          nodeId: rootNodeId,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            id: runId,
            threadId,
            ordinal: 1,
            providerInstanceId: instanceId,
            modelSelection,
            providerThreadId,
            userMessageId: MessageId.make(`message:seed-user:${name}`),
            rootNodeId,
            activeAttemptId: null,
            status: "running",
            requestedAt: now,
            startedAt: now,
            completedAt: null,
            checkpointId: null,
            contextHandoffId: null,
          },
        },
      ],
    });
    return { threadId, runId, rootNodeId };
  });

const remoteChild = {
  environmentId: EnvironmentId.make("environment:box"),
  threadId: ThreadId.make("thread:on-the-box"),
  label: "Box",
};

/** Ends the parent's run; `background`: a native background subagent of its instance still runs. */
const settle = (
  parent: Effect.Success<ReturnType<typeof seedLiveParent>>,
  background: boolean,
  runId: RunId = parent.runId,
) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const now = yield* DateTime.now;
    const projection = yield* orchestrator.getThreadProjection(parent.threadId);
    const run = projection.runs.find((candidate) => candidate.id === runId)!;
    yield* sink.write({
      commandId: CommandId.make(`command:settle:${runId}`),
      events: [
        {
          id: EventId.make(`event:settle-provider-thread:${runId}`),
          type: "provider-thread.updated",
          threadId: parent.threadId,
          // As an adapter's roster: a task new here is attributed to this run, a known one keeps its own.
          runId,
          driver,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            ...projection.providerThreads[0]!,
            pendingBackgroundTasks: background
              ? [{ taskId: "native-agent", kind: "subagent" as const }]
              : [],
            updatedAt: now,
          },
        },
        {
          id: EventId.make(`event:settle-run:${runId}`),
          type: "run.updated",
          threadId: parent.threadId,
          runId,
          nodeId: run.rootNodeId!,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: { ...run, status: "completed", completedAt: now },
        },
      ],
    });
  });

/** The run `runId` (active) starts a native background subagent of its own on the parent's provider thread. */
const startSubagent = (
  parent: Effect.Success<ReturnType<typeof seedLiveParent>>,
  runId: RunId,
  taskId: string,
) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const now = yield* DateTime.now;
    const projection = yield* orchestrator.getThreadProjection(parent.threadId);
    yield* sink.write({
      commandId: CommandId.make(`command:subagent:${runId}:${taskId}`),
      events: [
        {
          id: EventId.make(`event:subagent-provider-thread:${runId}:${taskId}`),
          type: "provider-thread.updated",
          threadId: parent.threadId,
          runId,
          driver,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            ...projection.providerThreads[0]!,
            pendingBackgroundTasks: [{ taskId, kind: "subagent" as const }],
            updatedAt: now,
          },
        },
      ],
    });
  });

/** The parent starts its next turn (a user message, or another child's result, woke it). */
const startNext = (parent: Effect.Success<ReturnType<typeof seedLiveParent>>, ordinal: number) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const now = yield* DateTime.now;
    const projection = yield* orchestrator.getThreadProjection(parent.threadId);
    const first = projection.runs.find((candidate) => candidate.id === parent.runId)!;
    const runId = RunId.make(`${parent.runId}:${ordinal}`);
    const rootNodeId = NodeId.make(`${parent.rootNodeId}:${ordinal}`);
    yield* sink.write({
      commandId: CommandId.make(`command:start:${runId}`),
      events: [
        {
          id: EventId.make(`event:start-node:${runId}`),
          type: "node.updated",
          threadId: parent.threadId,
          runId,
          nodeId: rootNodeId,
          driver,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            id: rootNodeId,
            threadId: parent.threadId,
            runId,
            parentNodeId: null,
            rootNodeId,
            kind: "root_turn",
            status: "running",
            countsForRun: true,
            providerThreadId: first.providerThreadId,
            providerTurnId: null,
            nativeItemRef: null,
            runtimeRequestId: null,
            checkpointScopeId: null,
            startedAt: now,
            completedAt: null,
          },
        },
        {
          id: EventId.make(`event:start-run:${runId}`),
          type: "run.updated",
          threadId: parent.threadId,
          runId,
          nodeId: rootNodeId,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: {
            ...first,
            id: runId,
            ordinal,
            userMessageId: MessageId.make(`message:start-user:${runId}`),
            rootNodeId,
            status: "running",
            requestedAt: now,
            startedAt: now,
            completedAt: null,
          },
        },
      ],
    });
    return runId;
  });

const requestFor = (parent: Effect.Success<ReturnType<typeof seedLiveParent>>) => ({
  type: "delegated_task.remote.request" as const,
  commandId: CommandId.make(`command:remote-delegate:${parent.threadId}`),
  parentThreadId: parent.threadId,
  parentRunId: parent.runId,
  parentNodeId: parent.rootNodeId,
  task: "Run the suite there.",
  driver: ProviderDriverKind.make("remote"),
  modelSelection,
  remoteChild,
  completionWake: "always" as const,
});

it.layer(layerTest)("a remote task after its parent's run settled", (it) => {
  it.effect("is recorded under that run while a background subagent of its instance runs", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("settled-background");
      yield* settle(parent, true);
      yield* orchestrator.dispatch(requestFor(parent));
      // A retry of the same command records nothing more.
      yield* orchestrator.dispatch(requestFor(parent));
      const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
      assert.equal(subagents.length, 1);
      assert.equal(subagents[0]?.runId, parent.runId);
      assert.deepEqual(subagents[0]?.remoteChild, remoteChild);
    }),
  );

  it.effect("is refused with nothing of its instance still running", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("settled-idle");
      yield* settle(parent, false);
      const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
      assert.isTrue(Exit.isFailure(exit));
      assert.equal((yield* orchestrator.getThreadProjection(parent.threadId)).subagents.length, 0);
    }),
  );

  it.effect("is recorded for the slot filler, and its result then wakes the idle parent", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("filler-idle");
      yield* settle(parent, false);
      const recorded = orchestrator
        .dispatch(requestFor(parent))
        .pipe(Effect.provideService(FillerParentRun.FillerStart, true));
      yield* recorded;
      yield* recorded;
      const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
      assert.deepEqual(
        subagents.map((task) => task.runId),
        [parent.runId],
      );
      const offers = yield* Offers;
      const wakes = Ref.get(offers).pipe(
        Effect.map((seen) => seen.filter((offer) => offer.threadId === parent.threadId).length),
      );
      assert.equal(yield* wakes, 0);
      yield* orchestrator.dispatch({
        type: "delegated_task.remote.complete",
        commandId: CommandId.make("command:complete:filler-idle"),
        parentThreadId: parent.threadId,
        taskId: subagents[0]!.id,
        status: "completed",
        result: "Done there.",
      });
      assert.equal(yield* wakes, 1);
    }),
  );

  it.effect("is recorded for the slot filler when that run ended during the launch", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("filler-next-turn");
      yield* settle(parent, false);
      yield* startNext(parent, 2);
      yield* orchestrator
        .dispatch(requestFor(parent))
        .pipe(Effect.provideService(FillerParentRun.FillerStart, true));
      const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
      assert.equal(subagents[0]?.runId, parent.runId);
    }),
  );

  it.effect("is not for the slot filler under a run the idle parent was stopped after", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("filler-stopped-idle");
      yield* settle(parent, false);
      yield* orchestrator.dispatch({
        type: "thread.stop",
        commandId: CommandId.make("command:stop:filler-stopped-idle"),
        threadId: parent.threadId,
      });
      const { runs } = yield* orchestrator.getThreadProjection(parent.threadId);
      // Stop leaves the ended run as it was, but for its stop request.
      assert.equal(runs[0]?.status, "completed");
      const asFiller = Effect.provideService(FillerParentRun.FillerStart, true);
      const chosen = yield* FillerParentRun.endedRun(orchestrator, runs, instanceId).pipe(asFiller);
      assert.deepEqual(chosen, []);
      // Stopped while the task launched: the refused record finds the run no longer qualifies, so the parent is woken.
      const qualifies = yield* ForkRemoteParentRunRecord.settledRunQualifies(
        orchestrator,
        runs[0]!,
        runs,
      ).pipe(asFiller);
      assert.isFalse(qualifies);
    }),
  );

  it.effect(
    "is recorded under that run when the parent started its next turn while the task launched there",
    () =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const parent = yield* seedLiveParent("settled-then-next-turn");
        yield* settle(parent, true);
        // delegate chose the settled run, then the parent woke before the record arrived.
        const next = yield* startNext(parent, 2);
        yield* orchestrator.dispatch(requestFor(parent));
        const { subagents, runs } = yield* orchestrator.getThreadProjection(parent.threadId);
        assert.equal(subagents.length, 1);
        assert.equal(subagents[0]?.runId, parent.runId);
        assert.equal(runs.find((run) => run.id === next)?.status, "running");
      }),
  );

  it.effect("is refused when the next turn started and nothing of its instance runs", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("settled-idle-next-turn");
      yield* settle(parent, false);
      yield* startNext(parent, 2);
      const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
      assert.isTrue(Exit.isFailure(exit));
      assert.equal((yield* orchestrator.getThreadProjection(parent.threadId)).subagents.length, 0);
    }),
  );

  // Lens round 2: the next turn starts and settles during the launch (a short reply to a woken
  // parent), or a third one starts; the first run's subagent still runs, so the record still goes
  // under that run. Replaces round 1's "is refused under an older run once a newer one has settled
  // too", which pinned this refusal after the launch.
  it.effect.each([
    ["settled", false],
    ["settled and a third one started", true],
  ] as const)(
    "is recorded under that run when the next turn %s while the task launched there",
    ([name, third]) =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const parent = yield* seedLiveParent(`settled-next-${third ? "third" : "settled"}`);
        yield* settle(parent, true);
        const next = yield* startNext(parent, 2);
        yield* settle(parent, true, next);
        if (third) yield* startNext(parent, 3);
        const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
        assert.isTrue(Exit.isSuccess(exit), `${name}: ${JSON.stringify(exit)}`);
        const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
        assert.equal(subagents.length, 1);
        assert.equal(subagents[0]?.runId, parent.runId);
      }),
  );

  it.effect.each([
    ["is still active", false],
    ["settled", true],
  ] as const)(
    "is refused when only a subagent of the next turn runs and that turn %s",
    ([, settleNext]) =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const parent = yield* seedLiveParent(
          `settled-next-own-${settleNext ? "settled" : "active"}`,
        );
        yield* settle(parent, false);
        const next = yield* startNext(parent, 2);
        yield* startSubagent(parent, next, "next-turn-agent");
        if (settleNext) yield* settle(parent, true, next);
        const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
        assert.isTrue(Exit.isFailure(exit));
        assert.equal(
          (yield* orchestrator.getThreadProjection(parent.threadId)).subagents.length,
          0,
        );
      }),
  );
});

it.layer(layerTest)("a remote task during its parent's turn", (it) => {
  it.effect("is recorded under the active run", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("active");
      yield* orchestrator.dispatch(requestFor(parent));
      const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
      assert.equal(subagents.length, 1);
      assert.equal(subagents[0]?.runId, parent.runId);
    }),
  );

  it.effect(
    "is recorded under the active run without a shell read, so a failed read does not refuse it",
    () =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const parent = yield* seedLiveParent("active-shell-fails");
        shellFails = true;
        const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
        shellFails = false;
        assert.isTrue(Exit.isSuccess(exit), JSON.stringify(exit));
        const { subagents } = yield* orchestrator.getThreadProjection(parent.threadId);
        assert.equal(subagents.length, 1);
        assert.equal(subagents[0]?.runId, parent.runId);
      }),
  );

  it.effect("after its run settled is refused when the parent's shell cannot be read", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* seedLiveParent("settled-shell-fails");
      yield* settle(parent, true);
      shellFails = true;
      const exit = yield* Effect.exit(orchestrator.dispatch(requestFor(parent)));
      shellFails = false;
      assert.isTrue(Exit.isFailure(exit));
      assert.equal((yield* orchestrator.getThreadProjection(parent.threadId)).subagents.length, 0);
    }),
  );
});
