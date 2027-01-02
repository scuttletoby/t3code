// Fork: what is asked or due while the update barrier is up is not lost by the restart.
// Real orchestrator, store, outbox and recovery; only the provider is missing: its turn is written.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert, describe, it } from "@effect/vitest";
import {
  ChatAttachmentId,
  CommandId,
  EventId,
  MessageId,
  NodeId,
  type OrchestrationV2RuntimeRequest,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ProviderSessionId,
  ProviderThreadId,
  ProviderTurnId,
  RunId,
  RuntimeRequestId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import { continueRestartedRun } from "../orchestration-v2/RestartContinuation.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { makeUpdateBarrier } from "./updateBarrier.ts";

const instanceId = ProviderInstanceId.make("codex");
const driver = ProviderDriverKind.make("codex");
const modelSelection = { instanceId, model: "gpt-5.4" };
const threadId = ThreadId.make("thread:barrier-restart");
const requestId = RuntimeRequestId.make("request:barrier-restart");
const sessionId = ProviderSessionId.make("session:barrier-restart");
const creation = { createdBy: "user", creationSource: "web" } as const;

const layerSettings = ServerSettings.layerTest({ continueThreadsAfterServerUpdate: true });
const layerServer = Layer.mergeAll(
  ProjectionStore.layer.pipe(
    Layer.provide(Layer.merge(SqlitePersistence.layerMemory, NodeCrypto.layer)),
  ),
  EffectOutbox.layer.pipe(Layer.provide(SqlitePersistence.layerMemory)),
  ProviderReplayHarness.layerWithRegistry(
    { name: "barrier-restart" },
    ProviderAdapterRegistry.layerFromAdapters([
      {
        instanceId,
        driver,
        getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
        planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
        openSession: () => Effect.die("no provider process needed"),
      } as ProviderAdapter.ProviderAdapter["Service"],
    ]),
    { databaseLayer: SqlitePersistence.layerMemory, runEffectWorker: false },
  ),
);

/** A thread whose turn waits for the answer to `kind`, as the provider's events leave it. */
const askingRun = Effect.fn("test.askingRun")(function* (
  kind: OrchestrationV2RuntimeRequest["kind"],
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const sink = yield* EventSink.EventSinkV2;
  yield* orchestrator.dispatch({
    type: "thread.create",
    ...creation,
    commandId: CommandId.make("command:create"),
    threadId,
    projectId: ProjectId.make("project:barrier-restart"),
    title: "Asks",
    modelSelection,
    runtimeMode: "approval-required",
    interactionMode: "default",
    branch: null,
    worktreePath: null,
  });
  yield* orchestrator.dispatch({
    type: "message.dispatch",
    ...creation,
    commandId: CommandId.make("command:first"),
    threadId,
    messageId: MessageId.make("message:first"),
    text: "hello",
    attachments: [],
    dispatchMode: { type: "start_immediately" },
  });
  const now = yield* DateTime.now;
  const seeded = yield* orchestrator.getThreadProjection(threadId);
  const run = seeded.runs[0]!;
  const attempt = seeded.attempts[0]!;
  const providerThread = seeded.providerThreads[0];
  const providerThreadId =
    providerThread?.id ?? run.providerThreadId ?? ProviderThreadId.make("provider-thread:first");
  const providerTurnId = ProviderTurnId.make("provider-turn:first");
  const nodeId = NodeId.make("node:request");
  const question = kind === "user_input";
  const item = {
    id: TurnItemId.make("item:request"),
    threadId,
    runId: run.id,
    nodeId,
    providerThreadId,
    providerTurnId,
    nativeItemRef: { driver, nativeId: "native-call", strength: "strong" as const },
    parentItemId: null,
    ordinal: 5,
    status: "waiting" as const,
    title: null,
    startedAt: now,
    completedAt: null,
    updatedAt: now,
    requestId,
  };
  yield* sink.write({
    commandId: CommandId.make("command:provider-events"),
    events: [
      {
        id: EventId.make("event:session"),
        type: "provider-session.attached",
        threadId,
        occurredAt: now,
        payload: {
          id: sessionId,
          driver,
          providerInstanceId: instanceId,
          status: "running",
          cwd: process.cwd(),
          model: modelSelection.model,
          capabilities: CodexProviderCapabilities,
          createdAt: now,
          updatedAt: now,
          lastError: null,
        },
      },
      {
        id: EventId.make("event:provider-thread"),
        type: "provider-thread.updated",
        threadId,
        driver,
        providerInstanceId: instanceId,
        occurredAt: now,
        payload: {
          ...(providerThread ?? {
            id: providerThreadId,
            driver,
            providerInstanceId: instanceId,
            appThreadId: threadId,
            ownerNodeId: null,
            nativeConversationHeadRef: null,
            firstRunOrdinal: 1,
            lastRunOrdinal: 1,
            handoffIds: [],
            forkedFrom: null,
            createdAt: now,
            updatedAt: now,
          }),
          providerSessionId: sessionId,
          nativeThreadRef: { driver, nativeId: "native-thread", strength: "strong" },
          status: "active",
        },
      },
      {
        id: EventId.make("event:run"),
        type: "run.updated",
        threadId,
        runId: run.id,
        providerInstanceId: instanceId,
        occurredAt: now,
        payload: { ...run, status: "running", startedAt: now, providerThreadId },
      },
      {
        id: EventId.make("event:attempt"),
        type: "run-attempt.updated",
        threadId,
        runId: run.id,
        occurredAt: now,
        payload: {
          ...attempt,
          status: "running",
          startedAt: now,
          providerThreadId,
          providerTurnId,
        },
      },
      {
        id: EventId.make("event:provider-turn"),
        type: "provider-turn.updated",
        threadId,
        runId: run.id,
        driver,
        occurredAt: now,
        payload: {
          id: providerTurnId,
          providerThreadId,
          nodeId: attempt.rootNodeId,
          runAttemptId: attempt.id,
          nativeTurnRef: null,
          ordinal: 1,
          status: "running",
          startedAt: now,
          completedAt: null,
        },
      },
      {
        id: EventId.make("event:request-node"),
        type: "node.updated",
        threadId,
        nodeId,
        occurredAt: now,
        payload: {
          id: nodeId,
          threadId,
          runId: run.id,
          parentNodeId: attempt.rootNodeId,
          rootNodeId: attempt.rootNodeId,
          kind: question ? "user_input_request" : "approval_request",
          status: "waiting",
          countsForRun: false,
          providerThreadId,
          providerTurnId,
          nativeItemRef: item.nativeItemRef,
          runtimeRequestId: requestId,
          checkpointScopeId: null,
          startedAt: now,
          completedAt: null,
        },
      },
      {
        id: EventId.make("event:request"),
        type: "runtime-request.updated",
        threadId,
        nodeId,
        occurredAt: now,
        payload: {
          id: requestId,
          nodeId,
          providerTurnId,
          nativeRequestRef: null,
          kind,
          status: "pending",
          responseCapability: {
            type: "live",
            providerSessionId: sessionId,
            supportsFeedback: true,
          },
          createdAt: now,
          resolvedAt: null,
        },
      },
      {
        id: EventId.make("event:request-item"),
        type: "turn-item.updated",
        threadId,
        nodeId,
        occurredAt: now,
        payload: question
          ? {
              ...item,
              type: "user_input_request",
              questions: [{ id: "color", header: "Color", question: "Which color?", options: [] }],
            }
          : { ...item, type: "approval_request", requestKind: "command", prompt: "npm publish" },
      },
    ],
  });
  return run.id;
});

const recoveryOn = (gate: WorkAdmission.WorkAdmissionGate) =>
  ProviderRuntimeRecovery.make.pipe(
    Effect.provide(
      Layer.merge(
        layerSettings,
        IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
      ),
    ),
    Effect.provideService(WorkAdmission.WorkAdmission, gate),
  );

/** The stop and the next server's start, with the barrier up around both or an ordinary restart. */
const restart = Effect.fn("test.restart")(function* (
  store: WorkAdmission.UpdateHoldStore,
  stopping: WorkAdmission.WorkAdmissionGate,
) {
  const old = yield* recoveryOn(stopping);
  yield* old.prepareForShutdown;
  yield* old.reconcile("shutdown");
  const gate = yield* WorkAdmission.makeWorkAdmissionGate({ marker: store });
  const next = yield* recoveryOn(gate);
  yield* next.reconcile("startup");
  yield* gate.finishHeldWork;
  yield* gate.liftBarrier;
});

/** Runs the saved continuation of `runId`, as the outbox worker does; false when none was saved. */
const runContinuation = Effect.fn("test.runContinuation")(function* (runId: RunId) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const outbox = yield* EffectOutbox.EffectOutboxV2;
  const saved = yield* outbox.get(`effect:restart-continuation:${runId}`);
  if (Option.isNone(saved) || saved.value.status !== "pending") return false;
  const { request } = saved.value;
  if (request.type !== "provider-runtime.continue") return false;
  const { sourceRunId, processLossCount = 0 } = request;
  yield* continueRestartedRun({ threadId, sourceRunId, processLossCount }).pipe(
    Effect.provideService(ThreadManagement.ThreadManagementService, {
      getThreadRecords: orchestrator.getThreadRecords,
      dispatch: orchestrator.dispatch,
      recoverDelegatedTask: orchestrator.recoverDelegatedTask,
    } as ThreadManagement.ThreadManagementService["Service"]),
    Effect.provide(layerSettings),
  );
  return true;
});

const raised = Effect.gen(function* () {
  const store = yield* WorkAdmission.memoryUpdateHoldStore;
  const gate = yield* WorkAdmission.makeWorkAdmissionGate({ marker: store });
  yield* gate.finishHeldWork;
  yield* gate.raiseBarrier({ by: "test", targetVersion: "next" });
  return { store, gate };
});

const continuationsOf = Effect.fn("test.continuationsOf")(function* (runId: RunId) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const after = yield* orchestrator.getThreadProjection(threadId);
  const runs = after.runs.filter((run) => run.restartContinuationOfRunId === runId);
  return runs.map(
    (run) => after.messages.find((message) => message.id === run.userMessageId)?.text ?? "",
  );
});

describe("a restart behind the update barrier", () => {
  it.effect("an approval nobody answered: the run goes on and is told to ask again, once", () =>
    Effect.gen(function* () {
      const runId = yield* askingRun("command");
      const { store, gate } = yield* raised;
      yield* restart(store, gate);
      assert.isTrue(yield* runContinuation(runId));
      yield* runContinuation(runId);
      const texts = yield* continuationsOf(runId);
      assert.lengthOf(texts, 1);
      // An answer just before the stop may still have reached the call.
      assert.include(texts[0], "may or may not have run. Check that first");
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const after = yield* orchestrator.getThreadProjection(threadId);
      const card = after.turnItems.find((item) => item.type === "approval_request");
      assert.equal(card?.status, "cancelled");
      assert.equal(after.nodes.find((node) => node.id === card?.nodeId)?.status, "cancelled");
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("an approval declined while the barrier is up: the run is told no, and why", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const runId = yield* askingRun("command");
      const { store, gate } = yield* raised;
      yield* orchestrator.dispatch({
        type: "runtime-request.respond",
        commandId: CommandId.make("command:answer"),
        threadId,
        requestId,
        decision: "decline",
        feedback: "Publish on Monday",
      });
      yield* restart(store, gate);
      assert.isTrue(yield* runContinuation(runId));
      const texts = yield* continuationsOf(runId);
      assert.lengthOf(texts, 1);
      assert.include(texts[0], "The user declined the approval");
      assert.include(texts[0], "npm publish\n\nThe user said:\nPublish on Monday");
      assert.notInclude(texts[0], "make it again only if it did not");
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("the same approval at a restart without the barrier ends the turn, as before", () =>
    Effect.gen(function* () {
      const runId = yield* askingRun("command");
      const store = yield* WorkAdmission.memoryUpdateHoldStore;
      yield* restart(store, yield* WorkAdmission.makeWorkAdmissionGate({ marker: store }));
      assert.isFalse(yield* runContinuation(runId));
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("a question nobody answered: its card stays, and the answer starts one run", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const runId = yield* askingRun("user_input");
      const { store, gate } = yield* raised;
      yield* restart(store, gate);
      assert.isFalse(yield* runContinuation(runId));
      const card = (yield* orchestrator.getThreadProjection(threadId)).runtimeRequests[0]!;
      assert.equal(card.status, "pending");
      assert.equal(card.responseCapability.type, "message");
      yield* orchestrator.dispatch({
        type: "runtime-request.respond",
        commandId: CommandId.make("command:answer"),
        threadId,
        requestId,
        answers: { color: "Blue" },
      });
      const after = yield* orchestrator.getThreadProjection(threadId);
      assert.equal(after.messages.at(-1)?.text, "Which color?\nBlue");
      assert.lengthOf(after.runs, 2);
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("a question answered while the barrier is up: the run goes on with the answer", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const runId = yield* askingRun("user_input");
      const { store, gate } = yield* raised;
      // Its delivery waits at the gate, and the restart ends the provider it was for.
      yield* orchestrator.dispatch({
        type: "runtime-request.respond",
        commandId: CommandId.make("command:answer"),
        threadId,
        requestId,
        answers: { color: "Blue" },
      });
      yield* restart(store, gate);
      assert.isTrue(yield* runContinuation(runId));
      const texts = yield* continuationsOf(runId);
      assert.lengthOf(texts, 1);
      assert.include(texts[0], "Which color?\nBlue");
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("an answer that is only an attachment goes on with the run too", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const runId = yield* askingRun("user_input");
      const { store, gate } = yield* raised;
      const image = {
        type: "image",
        id: ChatAttachmentId.make("swatch"),
        name: "swatch.png",
        mimeType: "image/png",
        sizeBytes: 1,
      } as const;
      yield* orchestrator.dispatch({
        type: "runtime-request.respond",
        commandId: CommandId.make("command:answer"),
        threadId,
        requestId,
        answers: { color: "" },
        attachmentsByQuestionId: { color: [image] },
      });
      yield* restart(store, gate);
      assert.isTrue(yield* runContinuation(runId));
      const { messages } = yield* orchestrator.getThreadProjection(threadId);
      assert.include(messages.at(-1)?.text, "Which color?");
      assert.deepEqual(messages.at(-1)?.attachments, [image]);
    }).pipe(Effect.provide(layerServer)),
  );

  // Waits, watched pull requests, child results and scheduled tasks all send a message like this.
  const wakeOf = (id: string) =>
    ({
      type: "message.dispatch",
      createdBy: "agent",
      creationSource: "server",
      commandId: CommandId.make(`command:${id}`),
      threadId,
      messageId: MessageId.make(`message:${id}`),
      text: `result of ${id}`,
      attachments: [],
      dispatchMode: { type: "queue_after_active" },
      explicitQueue: true,
      notification: {
        source: { kind: "monitor", id },
        outcome: "updated",
        summary: id,
        detail: id,
      },
    }) as const;
  const runFor = Effect.fn("test.runFor")(function* (id: string) {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const { runs } = yield* orchestrator.getThreadProjection(threadId);
    return runs.filter((run) => run.userMessageId === `message:${id}`);
  });

  it.effect("a wake queued behind an open question stays queued behind its answer", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      yield* askingRun("user_input");
      const { store, gate } = yield* raised;
      yield* orchestrator.dispatch(wakeOf("wait"));
      yield* restart(store, gate);
      const [run] = yield* runFor("wait");
      assert.equal(run?.status, "queued");
      assert.isUndefined(run?.queueHeld);
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect("the same queue at a restart without the barrier is held for the user, as before", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      yield* askingRun("command");
      yield* orchestrator.dispatch(wakeOf("wait"));
      const store = yield* WorkAdmission.memoryUpdateHoldStore;
      yield* restart(store, yield* WorkAdmission.makeWorkAdmissionGate({ marker: store }));
      assert.isTrue((yield* runFor("wait"))[0]?.queueHeld);
    }).pipe(Effect.provide(layerServer)),
  );

  it.effect(
    "wakes and messages queued behind a paused run stay queued, not held for the user",
    () =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const runId = yield* askingRun("command");
        const typed = { ...wakeOf("typed"), createdBy: "user", creationSource: "web" } as const;
        const { notification: _, ...message } = typed;
        yield* orchestrator.dispatch(message);
        const { store, gate } = yield* raised;
        yield* orchestrator.dispatch(wakeOf("wait"));
        yield* restart(store, gate);
        assert.isTrue(yield* runContinuation(runId));
        for (const id of ["typed", "wait"]) {
          const [run, ...more] = yield* runFor(id);
          assert.lengthOf(more, 0);
          assert.equal(run?.status, "queued");
          assert.isUndefined(run?.queueHeld, id);
        }
      }).pipe(Effect.provide(layerServer)),
  );

  it.effect("the wait for a busy run ends with that run's own event in the real store", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const events = yield* EventSink.EventSinkV2;
      yield* askingRun("command");
      const { gate } = yield* raised;
      const barrier = makeUpdateBarrier({
        gate,
        projections: yield* ProjectionStore.ProjectionStoreV2,
        outbox: yield* EffectOutbox.EffectOutboxV2,
        events,
      });
      // This provider has no safe point: the barrier waits for the turn's end.
      const { notPaused } = yield* barrier.status;
      assert.lengthOf(notPaused, 1);
      const before = yield* DateTime.now;
      const waiting = yield* Effect.forkChild(barrier.whenEnded({ threadIds: [threadId], before }));
      const write = Effect.fn("test.write")(function* (
        id: string,
        status: "running" | "completed",
      ) {
        const now = yield* DateTime.now;
        const run = (yield* orchestrator.getThreadProjection(threadId)).runs[0]!;
        yield* events.write({
          commandId: CommandId.make(`command:${id}`),
          events: [
            {
              id: EventId.make(`event:${id}`),
              type: "run.updated",
              threadId,
              runId: run.id,
              providerInstanceId: instanceId,
              occurredAt: now,
              payload: { ...run, status },
            },
          ],
        });
      });
      yield* write("still", "running");
      assert.isUndefined(waiting.pollUnsafe());
      yield* write("end", "completed");
      yield* Fiber.join(waiting);
      // Asked after it ended, as a kit that lost the answer does: at once.
      yield* barrier.whenEnded({ threadIds: [threadId], before });
    }).pipe(Effect.provide(layerServer)),
  );
});
