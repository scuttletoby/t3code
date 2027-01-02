/**
 * Fork: the handoff busy check (`dispatchHandoff`), against the real orchestrator. A racing message
 * wins and nothing is lost; a handoff queued only behind its source turn's capture is kept. After a
 * handoff, child results and PR wakes reach the new session. `Orchestrator.ts` stays upstream's.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert, it } from "@effect/vitest";
import {
  CheckpointId,
  CheckpointScopeId,
  CommandId,
  EventId,
  MessageId,
  NodeId,
  type OrchestrationV2Run,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ProviderThreadId,
  ProviderTurnId,
  ScheduledTaskId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import { checkpointWorkspace } from "@t3tools/provider-testing/replayWorkspace";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Stream from "effect/Stream";
import * as SqlClient from "effect/sql/SqlClient";
import * as TestClock from "effect/testing/TestClock";

import * as SqlitePersistence from "../../persistence/Sqlite.ts";
import * as ServerSettings from "../../serverSettings.ts";
import { ClaudeProviderCapabilities } from "../../orchestration-v2/Adapters/ClaudeAdapter.ts";
import { CodexProviderCapabilities } from "../../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as CommandReceiptStore from "../../orchestration-v2/CommandReceiptStore.ts";
import * as EffectOutbox from "../../orchestration-v2/EffectOutbox.ts";
import * as EffectWorker from "../../orchestration-v2/EffectWorker.ts";
import * as EventSink from "../../orchestration-v2/EventSink.ts";
import * as EventStore from "../../orchestration-v2/EventStore.ts";
import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ProviderReplayHarness from "../../../testkit/ProviderReplayHarness.ts";
import * as ThreadQueueGate from "../threadQueueGate.ts";
import { dispatchHandoff, type HandoffDispatchCommand } from "./handoffDispatch.ts";
import {
  HANDOFF_LOUD_SUFFIX,
  HANDOFF_TURN_SUFFIX,
  handoffWriteIds,
  isHandoffSend,
  parseHandoffMessageId,
} from "./handoffFacts.ts";
import { makeEndBackgroundWork } from "./handoffEndWork.ts";

const instanceId = ProviderInstanceId.make("codex");
const modelSelection = { instanceId, model: "gpt-5.1-codex" };
const adapter = {
  instanceId,
  driver: ProviderDriverKind.make("codex"),
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
  openSession: () => Effect.die("Runs here never reach a provider"),
} as ProviderAdapter.ProviderAdapter["Service"];
const layerDatabase = SqlitePersistence.layerMemory;
const layerTest = Layer.mergeAll(
  layerDatabase,
  ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest), Layer.provide(layerDatabase)),
  EventStore.layer.pipe(Layer.provide(layerDatabase)),
  EffectOutbox.layer.pipe(Layer.provide(layerDatabase)),
  ProviderReplayHarness.layerWithRegistry(
    { name: "handoff-busy-check" },
    ProviderAdapterRegistry.layerFromAdapters([adapter]),
    { databaseLayer: layerDatabase, runEffectWorker: false },
  ),
).pipe(
  Layer.provideMerge(ServerSettings.layerTest()),
  Layer.provideMerge(IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom))),
  Layer.provideMerge(CommandReceiptStore.layer.pipe(Layer.provide(layerDatabase))),
);

const runs = (threadId: ThreadId) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.getThreadProjection(threadId),
  ).pipe(Effect.map((projection) => projection.runs));

const send = (
  threadId: ThreadId,
  text: string,
  attachments: HandoffDispatchCommand["attachments"] = [],
) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.dispatch({
      type: "message.dispatch",
      commandId: CommandId.make(`send:${threadId}:${text}`),
      threadId,
      messageId: MessageId.make(`message:${threadId}:${text}`),
      text,
      attachments,
      dispatchMode: { type: "start_immediately" },
      createdBy: "user",
      creationSource: "web",
    }),
  );

/** What the handoff service sends; `command` changes the command id only (a second trigger). */
const handoffCommand = (
  threadId: ThreadId,
  sourceRunId: string,
  command = "",
  retry = "",
): HandoffDispatchCommand => ({
  type: "message.dispatch",
  commandId: CommandId.make(`server:handoff:${threadId}:${sourceRunId}${retry}${command}`),
  threadId,
  messageId: MessageId.make(`handoff:${threadId}:${sourceRunId}${retry}`),
  text: "[T3 handoff 1] context",
  attachments: [],
  createdBy: "agent",
  creationSource: "server",
  freshContext: true,
  modelSelection,
  dispatchMode: { type: "start_immediately" },
});

/** The service's send: through the fork's busy check, never straight to the orchestrator. */
const sendHandoff = (threadId: ThreadId, sourceRunId: string, command = "") =>
  dispatchHandoff(handoffCommand(threadId, sourceRunId, command));

const complete = (run: OrchestrationV2Run, patch: Partial<OrchestrationV2Run> = {}) =>
  Effect.gen(function* () {
    const projections = yield* ProjectionStore.ProjectionStoreV2;
    const now = yield* DateTime.now;
    yield* projections.apply({
      id: EventId.make(`event:${run.id}:completed:${JSON.stringify(patch)}`),
      type: "run.updated",
      threadId: run.threadId,
      runId: run.id,
      occurredAt: now,
      payload: { ...run, status: "completed", completedAt: now, ...patch },
    });
  });

/** A thread whose first run, from the user, has completed; `whileRunning` acts before that. */
const quietThread = <E = never>(
  threadId: ThreadId,
  whileRunning: (run: OrchestrationV2Run) => Effect.Effect<unknown, E> = () => Effect.void,
) =>
  Effect.gen(function* () {
    yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
      orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${threadId}`),
        threadId,
        projectId: ProjectId.make("project:handoff"),
        title: threadId,
        modelSelection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: null,
        createdBy: "user",
        creationSource: "web",
      }),
    );
    yield* send(threadId, "first");
    yield* whileRunning((yield* runs(threadId))[0]!);
    const first = (yield* runs(threadId))[0]!;
    yield* complete(first);
    return first;
  });

const handoffRuns = (all: ReadonlyArray<OrchestrationV2Run>) =>
  all.filter((run) => run.userMessageId.startsWith("handoff:"));

it.effect(
  "every handoff send goes through the fork busy check; Orchestrator.ts stays upstream's",
  () =>
    Effect.gen(function* () {
      const path = yield* Path.Path;
      const fileSystem = yield* FileSystem.FileSystem;
      const read = (relative: string) =>
        Effect.flatMap(path.fromFileUrl(new URL(relative, import.meta.url)), (file) =>
          fileSystem.readFileString(file),
        );
      const service = yield* read("./HandoffService.ts");
      const sends = service.match(/type: "message\.dispatch"/g)?.length ?? 0;
      // The first send, its one retry, the `agent` source's write turn and that turn's send again
      // after a restart, each the first argument of `dispatchHandoff` (a size handoff passes its
      // `holds` after it).
      const handoffSends =
        service.match(/dispatchHandoff\(\s*\{\s*type: "message\.dispatch"/g)?.length ?? 0;
      assert.equal(handoffSends, 4);
      // The one other send is no handoff: the clean pause's resume goes on in the same session, so
      // it must not end that session's background work or write "Handoff not sent".
      const pauseResumes =
        service.match(
          /\.dispatch\(\{\s*type: "message\.dispatch",\s*commandId: CommandId\.make\(`server:clean-pause-resume:/g,
        )?.length ?? 0;
      assert.equal(pauseResumes, 1);
      assert.equal(sends, handoffSends + pauseResumes);
      const orchestrator = yield* read("../../orchestration-v2/Orchestrator.ts");
      assert.notInclude(orchestrator, "fork/handoff");
    }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect(
  "a typed send wins the gap before the run-end reaction starts an older agent message",
  () =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:between-turns");
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      yield* quietThread(threadId, () =>
        orchestrator
          .dispatch({
            type: "message.dispatch",
            commandId: CommandId.make("agent-send"),
            threadId,
            messageId: MessageId.make("agent"),
            text: "A background task finished",
            attachments: [],
            dispatchMode: { type: "queue_after_active" },
            createdBy: "agent",
            creationSource: "server",
          })
          .pipe(Effect.asVoid),
      );
      yield* send(threadId, "second");
      const after = yield* runs(threadId);
      assert.equal(after.find((run) => run.userMessageId === "agent")?.status, "queued");
      assert.equal(after.find((run) => run.userMessageId.endsWith(":second"))?.status, "starting");
    }).pipe(Effect.provide(layerTest)),
);

it.effect("a user message that lands before the check wins and nothing is lost", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-race");
    const first = yield* quietThread(threadId);
    // The service read a quiet thread; the user's message lands before the handoff does.
    yield* send(threadId, "second");
    yield* sendHandoff(threadId, first.id);
    const after = yield* runs(threadId);
    assert.deepEqual(handoffRuns(after), []);
    assert.equal(after.length, 2);
    assert.equal(after[1]?.userMessageId, `message:${threadId}:second`);
    assert.notEqual(after[1]?.status, "interrupted");
    const projection = yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
      orchestrator.getThreadProjection(threadId),
    );
    assert.isTrue(projection.messages.some((message) => message.text === "second"));
    assert.isFalse(projection.messages.some((message) => message.id.startsWith("handoff:")));
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a user message that lands between the check and the send wins and nothing is lost", () =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const threadId = ThreadId.make("thread:handoff-race-between");
    const first = yield* quietThread(threadId);
    // The check read a quiet thread; the user's message lands just before the handoff does.
    const racing = Orchestrator.OrchestratorV2.of({
      ...orchestrator,
      dispatch: (command) =>
        command.type === "message.dispatch" && command.messageId.startsWith("handoff:")
          ? send(threadId, "second").pipe(
              Effect.provideService(Orchestrator.OrchestratorV2, orchestrator),
              Effect.andThen(orchestrator.dispatch(command)),
            )
          : orchestrator.dispatch(command),
    });
    const outcome = yield* sendHandoff(threadId, first.id).pipe(
      Effect.provideService(Orchestrator.OrchestratorV2, racing),
    );
    assert.equal(outcome, "cancelled");
    const after = yield* runs(threadId);
    // The handoff never started; the user's run is the one that runs, in the old session.
    const [handoff] = handoffRuns(after);
    assert.equal(handoff?.status, "cancelled");
    assert.isNull(handoff?.startedAt);
    const second = after.find((run) => run.userMessageId === `message:${threadId}:second`);
    assert.notEqual(second?.status, "interrupted");
    assert.notEqual(second?.status, "cancelled");
    assert.equal(second?.providerThreadId, first.providerThreadId);
    const projection = yield* orchestrator.getThreadProjection(threadId);
    assert.isTrue(projection.messages.some((message) => message.text === "second"));
    assert.equal(projection.thread.activeProviderThreadId, first.providerThreadId);
    // Never silent: the cancelled run carries a notice the thread and t3_thread_read show.
    const notice = projection.turnItems.find(
      (item) => item.type === "system_notice" && item.runId === handoff?.id,
    );
    assert.equal(notice?.title, "Handoff not sent");
  }).pipe(Effect.provide(layerTest)),
);

/** The source turn completed, its checkpoint capture not yet committed (upstream's capture hold). */
const holdCapture = (first: OrchestrationV2Run) =>
  EffectOutbox.EffectOutboxV2.use((outbox) =>
    outbox.enqueue([
      {
        id: `effect:checkpoint.capture:${first.id}`,
        commandId: CommandId.make(`capture:${first.id}`),
        threadId: first.threadId,
        request: {
          type: "checkpoint.capture",
          runId: first.id,
          scopeId: CheckpointScopeId.make("scope:handoff-capture"),
        },
      },
    ]),
  );

/** The capture commits: its row settles and the source run's update repeats with the checkpoint. */
const commitCapture = (first: OrchestrationV2Run) =>
  Effect.gen(function* () {
    const effectId = `effect:checkpoint.capture:${first.id}`;
    const sql = yield* SqlClient.SqlClient;
    yield* sql`UPDATE orchestration_v2_effect_outbox SET status = 'running', lease_owner = 'test' WHERE effect_id = ${effectId}`;
    assert.isTrue(
      yield* EffectOutbox.EffectOutboxV2.use((outbox) =>
        outbox.succeed({ effectId, workerId: "test" }),
      ),
    );
    const current = (yield* runs(first.threadId)).find((run) => run.id === first.id)!;
    const now = yield* DateTime.now;
    const sink = yield* EventSink.EventSinkV2;
    yield* sink.write({
      events: [
        {
          id: EventId.make(`event:${first.id}:captured`),
          type: "run.updated",
          threadId: first.threadId,
          runId: first.id,
          occurredAt: now,
          payload: { ...current, checkpointId: CheckpointId.make(`checkpoint:${first.id}`) },
        },
      ],
    });
  });

/** Waits until the thread's runs meet `done`, reading them again at each event of the thread. */
const until = (threadId: ThreadId, done: (all: ReadonlyArray<OrchestrationV2Run>) => boolean) =>
  Effect.gen(function* () {
    const sink = yield* EventSink.EventSinkV2;
    const afterSequence = yield* sink.latestSequence({ threadId });
    if (done(yield* runs(threadId))) return;
    yield* sink.stream({ threadId, afterSequence }).pipe(
      Stream.mapEffect(() => runs(threadId)),
      Stream.filter(done),
      Stream.runHead,
    );
  });

it.effect(
  "a handoff queued only behind its source turn's capture is kept, and starts after it",
  () =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:handoff-capture");
      const first = yield* quietThread(threadId);
      // Upstream queues the handoff behind the capture (`holdRunAwaitingCapture`).
      yield* holdCapture(first);
      const outcome = yield* sendHandoff(threadId, first.id);
      assert.equal(outcome, "sent");
      const [handoff] = handoffRuns(yield* runs(threadId));
      assert.equal(handoff?.status, "queued");
      // The capture commits: upstream starts the handoff; the watch leaves it.
      yield* commitCapture(first);
      yield* until(threadId, (all) => handoffRuns(all)[0]?.status !== "queued");
      assert.notEqual(handoffRuns(yield* runs(threadId))[0]?.status, "cancelled");
    }).pipe(Effect.provide(layerTest)),
);

it.effect("a person's message that queues behind a held handoff cancels it; the message runs", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-capture-message");
    const first = yield* quietThread(threadId);
    yield* holdCapture(first);
    assert.equal(yield* sendHandoff(threadId, first.id), "sent");
    // After the check: the person's message lines up behind the held handoff. The new session
    // must not act on its notes before it reads this.
    yield* send(threadId, "second");
    yield* until(threadId, (all) => handoffRuns(all)[0]?.status === "cancelled");
    yield* commitCapture(first);
    const second = `message:${threadId}:second`;
    yield* until(
      threadId,
      (all) => all.find((run) => run.userMessageId === second)?.status !== "queued",
    );
    const after = yield* runs(threadId);
    const [handoff] = handoffRuns(after);
    assert.isNull(handoff?.startedAt);
    const message = after.find((run) => run.userMessageId === second)!;
    assert.notEqual(message.status, "cancelled");
    assert.equal(message.providerThreadId, first.providerThreadId);
    const projection = yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
      orchestrator.getThreadProjection(threadId),
    );
    const notice = projection.turnItems.find(
      (item) => item.type === "system_notice" && item.runId === handoff?.id,
    );
    assert.equal(notice?.title, "Handoff not sent");
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a resend of a handoff cancelled before it started does not say sent", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-cancelled-resend");
    const first = yield* quietThread(threadId);
    yield* holdCapture(first);
    assert.equal(yield* sendHandoff(threadId, first.id), "sent");
    yield* send(threadId, "second");
    yield* until(threadId, (all) => handoffRuns(all)[0]?.status === "cancelled");
    // The person takes their message back: the thread looks quiet at the source run again.
    const second = (yield* runs(threadId)).find(
      (run) => run.userMessageId === `message:${threadId}:second`,
    )!;
    yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
      orchestrator.dispatch({
        type: "queued-run.cancel",
        commandId: CommandId.make(`cancel:${second.id}`),
        threadId,
        runId: second.id,
      }),
    );
    // The same ids again (a restart's carry-on): upstream keeps the first receipt, no new run.
    assert.equal(yield* sendHandoff(threadId, first.id), "dropped");
    const handoffs = handoffRuns(yield* runs(threadId));
    assert.equal(handoffs.length, 1);
    assert.equal(handoffs[0]?.status, "cancelled");
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a handoff made from an older run is dropped once a newer run finished", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-older");
    const first = yield* quietThread(threadId);
    yield* send(threadId, "second");
    yield* complete((yield* runs(threadId))[1]!);
    // Quiet again, but the latest run is not the one the handoff was made from.
    yield* sendHandoff(threadId, first.id);
    assert.deepEqual(handoffRuns(yield* runs(threadId)), []);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a child result due before the handoff lands wins", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-child-first");
    const first = yield* quietThread(threadId);
    // The child finished and its result is on its way: the latest run is still the source run.
    yield* complete(first, {
      delegatedCompletion: {
        disposition: "open",
        nextGeneration: 2,
        delivery: { generation: 1, messageId: MessageId.make("message:due"), taskIds: [] },
      },
    });
    yield* sendHandoff(threadId, first.id);
    assert.deepEqual(handoffRuns(yield* runs(threadId)), []);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("the same run never hands off twice, and the new session gets wakes and results", () =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const threadId = ThreadId.make("thread:handoff-once");
    // A child of the first run, still running at the handoff; it does not block it.
    const first = yield* quietThread(threadId, (running) =>
      orchestrator.dispatch({
        type: "delegated_task.request",
        commandId: CommandId.make("delegate:handoff-child"),
        parentThreadId: threadId,
        parentRunId: running.id,
        parentNodeId: running.rootNodeId!,
        task: "a child still running",
        modelSelection,
        runtimeMode: "full-access",
        interactionMode: "default",
        completionWake: "always",
        createdBy: "agent",
        creationSource: "mcp",
      }),
    );
    assert.equal(yield* sendHandoff(threadId, first.id), "sent");
    // The same trigger again and a second trigger (another command id): the check drops both.
    assert.equal(yield* sendHandoff(threadId, first.id), "dropped");
    assert.equal(yield* sendHandoff(threadId, first.id, ":again"), "dropped");
    // Even past the check, the same ids are a replayed receipt, not a second handoff.
    yield* orchestrator.dispatch(handoffCommand(threadId, first.id));
    const handoffs = handoffRuns(yield* runs(threadId));
    assert.equal(handoffs.length, 1);
    const handoff = handoffs[0]!;
    assert.isTrue(handoff.freshContext);
    assert.notEqual(handoff.providerThreadId, first.providerThreadId);
    const thread = (yield* orchestrator.getThreadProjection(threadId)).thread;
    assert.equal(thread.activeProviderThreadId, handoff.providerThreadId);
    yield* complete(handoff);

    // The child reports: its result goes into the new session.
    const task = (yield* orchestrator.getThreadProjection(threadId)).subagents[0]!;
    const resultId = MessageId.make("message:handoff-child-result");
    yield* complete(first, {
      delegatedCompletion: {
        disposition: "open",
        nextGeneration: 2,
        delivery: { generation: 1, messageId: resultId, taskIds: [task.id] },
      },
    });
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      commandId: CommandId.make("server:handoff-child-result"),
      threadId,
      messageId: resultId,
      text: "Delegated task completed",
      attachments: [],
      createdBy: "agent",
      creationSource: "server",
      dispatchMode: { type: "queue_after_active" },
      delegatedCompletion: { parentRunId: first.id, generation: 1, taskIds: [task.id] },
    });
    const result = (yield* runs(threadId)).find((run) => run.userMessageId === resultId)!;
    assert.equal(result.providerThreadId, handoff.providerThreadId);
    yield* complete(result);

    // A watched PR's wake goes into the new session too.
    const wakeId = MessageId.make("message:pr-watch:handoff");
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      commandId: CommandId.make("server:pr-watch:handoff"),
      threadId,
      messageId: wakeId,
      text: "Pull request #7 checks passed.",
      attachments: [],
      createdBy: "agent",
      creationSource: "server",
      dispatchMode: { type: "queue_after_active" },
      notification: { source: { kind: "monitor" }, outcome: "completed", summary: "#7: passed" },
    });
    const wake = (yield* runs(threadId)).find((run) => run.userMessageId === wakeId)!;
    assert.equal(wake.providerThreadId, handoff.providerThreadId);
  }).pipe(Effect.provide(layerTest)),
);

it.effect.each(["failed", "completed", "interrupted"] as const)(
  "the retry lands only after its own first send failed (first send %s)",
  (outcome) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make(`thread:handoff-retry-${outcome}`);
      const first = yield* quietThread(threadId);
      const retry = (suffix: string) =>
        dispatchHandoff(handoffCommand(threadId, first.id, suffix, ":retry1"));
      // No first send yet: the retry has nothing to follow.
      yield* retry("");
      assert.deepEqual(handoffRuns(yield* runs(threadId)), []);
      yield* sendHandoff(threadId, first.id);
      const handoff = handoffRuns(yield* runs(threadId))[0]!;
      yield* complete(handoff, { status: outcome });
      yield* retry(":after");
      assert.equal(handoffRuns(yield* runs(threadId)).length, outcome === "failed" ? 2 : 1);
      // Only one retry: a failed retry is not followed by another.
      const latest = handoffRuns(yield* runs(threadId)).at(-1)!;
      if (latest.id !== handoff.id) yield* complete(latest, { status: "failed" });
      yield* retry(":again");
      assert.equal(handoffRuns(yield* runs(threadId)).length, outcome === "failed" ? 2 : 1);
    }).pipe(Effect.provide(layerTest)),
);

it.effect("a retry of a retry is dropped, even right after the failed retry", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-retry-of-retry");
    const first = yield* quietThread(threadId);
    yield* sendHandoff(threadId, first.id);
    yield* complete(handoffRuns(yield* runs(threadId))[0]!, { status: "failed" });
    assert.equal(yield* dispatchHandoff(handoffCommand(threadId, first.id, "", ":retry1")), "sent");
    yield* complete(handoffRuns(yield* runs(threadId))[1]!, { status: "failed" });
    // The failed retry is the latest run, and this message names it as its source: still dropped.
    const outcome = yield* dispatchHandoff(
      handoffCommand(threadId, `${first.id}:retry1`, "", ":retry1"),
    );
    assert.equal(outcome, "dropped");
    assert.equal(handoffRuns(yield* runs(threadId)).length, 2);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a handoff sent as one that alerts lands, and so does its own retry; no other", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-loud");
    const first = yield* quietThread(threadId);
    const loud = `${first.id}${HANDOFF_LOUD_SUFFIX}`;
    assert.equal(yield* sendHandoff(threadId, loud), "sent");
    // Runs again (a restart, a second server): the same source run never hands off twice.
    assert.equal(yield* sendHandoff(threadId, loud, ":again"), "dropped");
    assert.equal(yield* sendHandoff(threadId, first.id, ":quiet"), "dropped");
    yield* complete(handoffRuns(yield* runs(threadId))[0]!, { status: "failed" });
    // The retry must name the send it follows: a quiet retry of a loud send is dropped.
    assert.equal(
      yield* dispatchHandoff(handoffCommand(threadId, first.id, "", ":retry1")),
      "dropped",
    );
    assert.equal(yield* dispatchHandoff(handoffCommand(threadId, loud, "", ":retry1")), "sent");
    assert.equal(handoffRuns(yield* runs(threadId)).length, 2);
  }).pipe(Effect.provide(layerTest)),
);

/** The `agent` source's write turn, as the service sends it: on the old session, as it is. */
const writeTurn = (threadId: ThreadId, sourceRunId: string, command = "") => {
  const ids = handoffWriteIds(threadId, sourceRunId);
  return dispatchHandoff({
    type: "message.dispatch",
    commandId: CommandId.make(`${ids.commandId}${command}`),
    threadId,
    messageId: MessageId.make(ids.messageId),
    text: "Write the handoff.",
    attachments: [],
    createdBy: "agent",
    creationSource: "server",
    dispatchMode: { type: "start_immediately" },
  });
};

it.effect("the write turn runs once, on the old session; its handoff lands only after it", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-write");
    const first = yield* quietThread(threadId);
    assert.equal(yield* writeTurn(threadId, first.id), "sent");
    // Runs again (a second trigger, a restart): not a second write turn.
    assert.equal(yield* writeTurn(threadId, first.id, ":again"), "dropped");
    const write = (yield* runs(threadId)).at(-1)!;
    assert.equal(write.userMessageId, handoffWriteIds(threadId, first.id).messageId);
    assert.equal(write.providerThreadId, first.providerThreadId);
    assert.notEqual(write.freshContext, true);
    // Still running: no handoff yet.
    assert.equal(yield* sendHandoff(threadId, first.id), "dropped");
    yield* complete(write);
    assert.equal(yield* sendHandoff(threadId, first.id), "sent");
    assert.equal(handoffRuns(yield* runs(threadId)).length, 1);
  }).pipe(Effect.provide(layerTest)),
);

it.effect.each(["interrupted", "failed"] as const)(
  "after a write turn %s the check lets its handoff through (the service judges the reply)",
  (ending) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make(`thread:handoff-write-ends-${ending}`);
      const first = yield* quietThread(threadId);
      yield* writeTurn(threadId, first.id);
      yield* complete((yield* runs(threadId)).at(-1)!, { status: ending });
      // The size backstop's fallback after a failed or T3-stopped write turn needs it; a person's
      // Stop is no handoff, which the service decides before it sends.
      assert.equal(yield* sendHandoff(threadId, first.id), "sent");
      assert.equal(handoffRuns(yield* runs(threadId)).length, 1);
    }).pipe(Effect.provide(layerTest)),
);

it.effect.each(["message"] as const)(
  "after a write turn and a %s there is no handoff, and the old session carries on",
  (ending) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make(`thread:handoff-write-${ending}`);
      const first = yield* quietThread(threadId);
      yield* writeTurn(threadId, first.id);
      const write = (yield* runs(threadId)).at(-1)!;
      // A message of the person's after the write turn ran: the thread moved on.
      yield* complete(write);
      yield* send(threadId, "second");
      yield* complete((yield* runs(threadId)).at(-1)!);
      assert.equal(yield* sendHandoff(threadId, first.id), "dropped");
      // A write turn made from an older run does not start either.
      assert.equal(yield* writeTurn(threadId, first.id, ":late"), "dropped");
      yield* send(threadId, "next");
      const next = (yield* runs(threadId)).at(-1)!;
      assert.equal(next.userMessageId, `message:${threadId}:next`);
      assert.equal(next.providerThreadId, first.providerThreadId);
      assert.deepEqual(handoffRuns(yield* runs(threadId)), []);
    }).pipe(Effect.provide(layerTest)),
);

/** The size handoff, queued behind its write turn; `meanwhile` happens while its text is built. */
const queueBehindWrite = <E = never, R = never>(
  threadId: ThreadId,
  sourceRunId: string,
  meanwhile: Effect.Effect<unknown, E, R> = Effect.void as never,
) =>
  dispatchHandoff(
    {
      ...handoffCommand(threadId, sourceRunId),
      text: Effect.as(meanwhile, "[T3 handoff 1] notes to come"),
    },
    undefined,
    undefined,
    "behindWrite",
  );

/**
 * The run ends through the event sink, as a provider's turn end does: upstream's queue reacts. Failed:
 * with the provider's error, for which upstream holds the queue.
 */
const endRun = (run: OrchestrationV2Run, status: "completed" | "failed" = "completed") =>
  Effect.gen(function* () {
    const now = yield* DateTime.now;
    const sink = yield* EventSink.EventSinkV2;
    const of = { threadId: run.threadId, runId: run.id, occurredAt: now };
    yield* sink.write({
      events: [
        ...(status === "failed"
          ? [
              {
                ...of,
                id: EventId.make(`event:${run.id}:error`),
                type: "turn-item.updated" as const,
                payload: {
                  id: TurnItemId.make(`turn-item:${run.id}:error`),
                  type: "error" as const,
                  threadId: run.threadId,
                  runId: run.id,
                  nodeId: run.rootNodeId,
                  providerThreadId: null,
                  providerTurnId: null,
                  nativeItemRef: null,
                  parentItemId: null,
                  ordinal: 1,
                  status: "failed" as const,
                  title: "Provider failure",
                  startedAt: now,
                  completedAt: now,
                  updatedAt: now,
                  failure: {
                    class: "provider_error" as const,
                    message: "Provider failed.",
                    code: null,
                    retryable: null,
                  },
                },
              },
            ]
          : []),
        {
          ...of,
          id: EventId.make(`event:${run.id}:ended`),
          type: "run.updated",
          payload: { ...run, status, completedAt: now },
        },
      ],
    });
  });

/** An interrupt by a person or another agent. */
const stop = (run: OrchestrationV2Run, holdQueue = true) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.dispatch({
      type: "run.interrupt",
      commandId: CommandId.make(`stop:${run.id}`),
      threadId: run.threadId,
      runId: run.id,
      holdQueue,
    }),
  );

it.effect.each([
  "just before the handoff",
  "while the write turn runs",
  "between its end and the send",
] as const)(
  "a message that queues %s does not cancel the handoff; it runs next, in the new session",
  (lands) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make(`thread:handoff-late-${lands.split(" ")[0]}`);
      const first = yield* quietThread(threadId);
      const projection = Orchestrator.OrchestratorV2.use((orchestrator) =>
        orchestrator.getThreadProjection(threadId),
      );
      const messageOf = (text: string) =>
        Effect.map(projection, ({ messages }) => messages.filter((one) => one.text === text));
      yield* writeTurn(threadId, first.id);
      const write = (yield* runs(threadId)).at(-1)!;
      // Passed by a reorder, with what it carries.
      const image = {
        type: "image" as const,
        id: "late-image",
        name: "late.png",
        mimeType: "image/png",
        sizeBytes: 4,
      };
      if (lands === "just before the handoff") yield* send(threadId, "second", [image]);
      assert.equal(yield* queueBehindWrite(threadId, first.id), "sent");
      if (lands === "while the write turn runs") yield* send(threadId, "second");
      // The write turn ends; upstream starts the queue once its capture commits.
      yield* holdCapture(write);
      yield* complete(write);
      if (lands === "between its end and the send") yield* send(threadId, "second");
      yield* send(threadId, "third");
      const before = yield* messageOf("second");
      assert.deepEqual(before[0]!.attachments, lands === "just before the handoff" ? [image] : []);
      assert.equal(yield* sendHandoff(threadId, first.id), "sent");
      yield* commitCapture(write);
      yield* until(threadId, (all) => (handoffRuns(all)[0]?.status ?? "queued") !== "queued");
      const [handoff, ...more] = handoffRuns(yield* runs(threadId));
      assert.deepEqual(more, []);
      assert.notEqual(handoff!.status, "cancelled");
      assert.notEqual(handoff!.providerThreadId, first.providerThreadId);
      // With the notes, not the text it queued with.
      assert.equal((yield* messageOf("[T3 handoff 1] context")).length, 1);
      const byText = (all: ReadonlyArray<OrchestrationV2Run>, text: string) =>
        all.filter((run) => run.userMessageId === `message:${threadId}:${text}`);
      assert.equal(byText(yield* runs(threadId), "second")[0]?.status, "queued");
      yield* endRun(handoff!);
      yield* until(threadId, (all) => byText(all, "second")[0]?.status !== "queued");
      const after = yield* runs(threadId);
      const [second, ...again] = byText(after, "second");
      assert.deepEqual(again, []);
      assert.notEqual(second!.status, "cancelled");
      assert.equal(second!.providerThreadId, handoff!.providerThreadId);
      // In their order, and the message is the one that was sent.
      assert.equal(byText(after, "third")[0]?.status, "queued");
      const [message, ...copies] = yield* messageOf("second");
      assert.deepEqual(copies, []);
      assert.deepEqual(
        [message!.id, message!.attachments, message!.createdBy, message!.creationSource],
        [before[0]!.id, before[0]!.attachments, before[0]!.createdBy, before[0]!.creationSource],
      );
    }).pipe(Effect.provide(layerTest)),
);

it.effect.each(["ends", "is stopped by a person"] as const)(
  "a write turn that %s while the handoff's text is built: none is queued, and none starts",
  (act) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make(`thread:handoff-text-${act.split(" ")[0]}`);
      const first = yield* quietThread(threadId);
      yield* writeTurn(threadId, first.id);
      const write = (yield* runs(threadId)).at(-1)!;
      const meanwhile = Effect.gen(function* () {
        if (act === "ends") yield* complete(write);
        else yield* stop(write);
      });
      const outcome = yield* queueBehindWrite(threadId, first.id, meanwhile);
      assert.equal(outcome, "dropped");
      assert.deepEqual(handoffRuns(yield* runs(threadId)), []);
    }).pipe(Effect.provide(layerTest)),
);

/** A person's Stop on the thread, also once its turn ended. */
const stopThread = (threadId: ThreadId) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.dispatch({
      type: "thread.stop",
      commandId: CommandId.make(`stop:${threadId}`),
      threadId,
    }),
  );

it.effect.each([
  { handoff: "queued", at: "before the send's next try", ended: "completed" },
  { handoff: "queued", at: "while its text is built", ended: "completed" },
  { handoff: "queued", at: "before the send's next try", ended: "failed" },
  { handoff: "not queued", at: "before the send's next try", ended: "completed" },
  { handoff: "not queued", at: "while its text is built", ended: "completed" },
] as const)(
  "a person's Stop after the write turn $ended, $at, handoff $handoff: it goes, the messages stay held",
  ({ handoff, at, ended }) =>
    Effect.gen(function* () {
      const threadId = ThreadId.make("thread:handoff-stop-after-write");
      const first = yield* quietThread(threadId);
      yield* writeTurn(threadId, first.id);
      const write = (yield* runs(threadId)).at(-1)!;
      const second = (all: ReadonlyArray<OrchestrationV2Run>) =>
        all.find((run) => run.userMessageId === `message:${threadId}:second`)!;
      if (handoff === "queued") {
        assert.equal(yield* queueBehindWrite(threadId, first.id), "sent");
        yield* send(threadId, "second");
      }
      if (ended === "completed") {
        yield* holdCapture(write);
        yield* complete(write);
      } else {
        yield* endRun(write, "failed");
        yield* until(threadId, (all) => second(all).queueHeld === true);
      }
      if (at === "before the send's next try") yield* stopThread(threadId);
      const outcome = yield* dispatchHandoff({
        ...handoffCommand(threadId, first.id),
        text: Effect.as(
          at === "while its text is built" ? stopThread(threadId) : Effect.void,
          "[T3 handoff 1] context",
        ),
      });
      const after = yield* runs(threadId);
      assert.equal(outcome, "dropped");
      assert.deepEqual(
        handoffRuns(after).map((run) => [run.status, run.startedAt]),
        handoff === "queued" ? [["cancelled", null]] : [],
      );
      if (handoff === "queued") {
        assert.deepEqual([second(after).status, second(after).queueHeld], ["queued", true]);
      }
      // Later turns of the old session can hand off again.
      if (handoff === "not queued") yield* send(threadId, "second");
      else {
        yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
          orchestrator.dispatch({
            type: "queued-run.start",
            commandId: CommandId.make(`start:${threadId}`),
            threadId,
            runId: second(after).id,
          }),
        );
      }
      const next = second(yield* runs(threadId));
      assert.equal(next.providerThreadId, first.providerThreadId);
      yield* complete(next);
      assert.equal(yield* sendHandoff(threadId, next.id), "sent");
    }).pipe(Effect.provide(layerTest)),
);

it.effect("a run that already started in the old session is left; the queued handoff goes", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-late-started");
    const first = yield* quietThread(threadId);
    yield* writeTurn(threadId, first.id);
    const write = (yield* runs(threadId)).at(-1)!;
    yield* queueBehindWrite(threadId, first.id);
    yield* send(threadId, "second");
    const second = (all: ReadonlyArray<OrchestrationV2Run>) =>
      all.find((run) => run.userMessageId === `message:${threadId}:second`)!;
    yield* complete(write);
    // The person pressed "Send now" on their own message.
    yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
      Effect.flatMap(runs(threadId), (all) =>
        orchestrator.dispatch({
          type: "queued-run.start",
          commandId: CommandId.make(`start:${threadId}`),
          threadId,
          runId: second(all).id,
        }),
      ),
    );
    assert.equal(yield* sendHandoff(threadId, first.id), "cancelled");
    const after = yield* runs(threadId);
    assert.deepEqual(
      handoffRuns(after).map((run) => [run.status, run.startedAt]),
      [["cancelled", null]],
    );
    assert.notInclude(["queued", "interrupted", "cancelled"], second(after).status);
    assert.equal(second(after).providerThreadId, first.providerThreadId);
  }).pipe(Effect.provide(layerTest)),
);

it.effect("a failed handoff run is sent again before the message that waits behind it", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-late-retry");
    const first = yield* quietThread(threadId);
    yield* sendHandoff(threadId, first.id);
    yield* send(threadId, "second");
    const second = (all: ReadonlyArray<OrchestrationV2Run>) =>
      all.find((run) => run.userMessageId === `message:${threadId}:second`)!;
    yield* endRun(handoffRuns(yield* runs(threadId))[0]!, "failed");
    yield* until(threadId, (all) => second(all).queueHeld === true);
    assert.equal(yield* dispatchHandoff(handoffCommand(threadId, first.id, "", ":retry1")), "sent");
    const retry = handoffRuns(yield* runs(threadId)).at(-1)!;
    assert.notEqual(retry.status, "queued");
    assert.equal(second(yield* runs(threadId)).status, "queued");
    yield* endRun(retry);
    yield* until(threadId, (all) => second(all).status !== "queued");
    assert.equal(second(yield* runs(threadId)).providerThreadId, retry.providerThreadId);
  }).pipe(Effect.provide(layerTest)),
);

/** A Claude session (one process per thread) that runs background work while `work.running`. */
const claudeAdapter = (
  cwd: string,
  work: { running: boolean },
  instanceId: ProviderInstanceId = ProviderInstanceId.make("claudeAgent"),
) => {
  const claude = instanceId;
  const driver = ProviderDriverKind.make("claudeAgent");
  return {
    instanceId: claude,
    driver,
    getCapabilities: () => Effect.succeed(ClaudeProviderCapabilities),
    planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
    openSession: ({ providerSessionId }) =>
      DateTime.now.pipe(
        Effect.map((now) => ({
          instanceId: claude,
          driver,
          providerSessionId,
          providerSession: {
            id: providerSessionId,
            driver,
            providerInstanceId: claude,
            status: "ready" as const,
            cwd,
            model: "claude-opus-5-5",
            capabilities: ClaudeProviderCapabilities,
            createdAt: now,
            updatedAt: now,
            lastError: null,
          },
          events: Stream.never,
          backgroundTasksEndWithProcess: true as const,
          hasPendingBackgroundWork: Effect.sync(() => work.running),
          ensureThread: ({ threadId }) =>
            Effect.succeed({
              id: ProviderThreadId.make(`provider-thread:${providerSessionId}`),
              driver,
              providerInstanceId: claude,
              providerSessionId,
              appThreadId: threadId,
              ownerNodeId: null,
              nativeThreadRef: { driver, nativeId: "native", strength: "strong" as const },
              nativeConversationHeadRef: null,
              status: "idle" as const,
              firstRunOrdinal: null,
              lastRunOrdinal: null,
              handoffIds: [],
              forkedFrom: null,
              createdAt: now,
              updatedAt: now,
            }),
          resumeThread: ({ providerThread }) => Effect.succeed(providerThread),
          startTurn: () => Effect.void,
          steerTurn: () => Effect.void,
          interruptTurn: () => Effect.void,
          respondToRuntimeRequest: () => Effect.die("unused"),
          readThreadSnapshot: () => Effect.die("unused"),
          rollbackThread: () => Effect.die("unused"),
          forkThread: () => Effect.die("unused"),
        })),
      ),
  } as ProviderAdapter.ProviderAdapter["Service"];
};

const claudeSource = Effect.gen(function* () {
  const { work, selection, cwd } = yield* ClaudeThread;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const worker = yield* EffectWorker.OrchestrationEffectWorkerV2;
  const sessions = yield* ProviderSessionManager.ProviderSessionManagerV2;
  const threadId = ThreadId.make("thread:handoff-background-work");
  yield* orchestrator.dispatch({
    type: "thread.create",
    commandId: CommandId.make(`create:${threadId}`),
    threadId,
    projectId: ProjectId.make("project:handoff"),
    title: threadId,
    modelSelection: selection,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: cwd,
    createdBy: "user",
    creationSource: "web",
  });
  yield* send(threadId, "first");
  yield* worker.drain();
  const before = yield* orchestrator.getThreadProjection(threadId);
  const first = before.runs[0]!;
  const now = yield* DateTime.now;
  yield* (yield* EventSink.EventSinkV2).write({
    events: [
      {
        id: EventId.make("event:first:completed"),
        type: "run.updated",
        threadId,
        runId: first.id,
        occurredAt: now,
        payload: { ...first, status: "completed", completedAt: now },
      },
    ],
  });
  const old = before.providerSessions[0]!.id;
  const handoff = { ...handoffCommand(threadId, first.id), modelSelection: selection };
  return { orchestrator, worker, sessions, threadId, first, old, handoff, work };
});

/** The same thread after a handoff refused for background work. */
const refusedBesideWork = Effect.gen(function* () {
  const source = yield* claudeSource;
  const { handoff, sessions, old } = source;
  const refused = yield* dispatchHandoff(handoff);
  assert.deepInclude(refused, { type: "refused", endedWork: false });
  assert.include(
    typeof refused === "object" && refused.type === "refused" ? refused.detail : "",
    "still running background agents or commands",
  );
  assert.isTrue(yield* sessions.isLive(old));
  return source;
});

/** The Claude provider under {@link refusedBesideWork}, with its work still running. */
class ClaudeThread extends Context.Service<
  ClaudeThread,
  {
    readonly cwd: string;
    readonly work: { running: boolean };
    readonly selection: { readonly instanceId: ProviderInstanceId; readonly model: string };
  }
>()("t3/fork/handoff/handoffBusyCheck.test/ClaudeThread") {}

const layerClaudeThread = Layer.unwrap(
  Effect.gen(function* () {
    const cwd = yield* checkpointWorkspace("handoff-background-work");
    const work = { running: true };
    const claude = claudeAdapter(cwd, work);
    return Layer.mergeAll(
      Layer.succeed(ClaudeThread, {
        cwd,
        work,
        selection: { instanceId: claude.instanceId, model: "claude-opus-5-5" },
      }),
      ProjectionStore.layer.pipe(
        Layer.provide(NodeCrypto.layerDigest),
        Layer.provide(layerDatabase),
      ),
      // The orchestrator's own gate (one layer by reference): unowned, it holds nothing.
      ThreadQueueGate.layer,
      ProviderReplayHarness.layerWithRegistry(
        { name: "handoff-background-work" },
        ProviderAdapterRegistry.layerFromAdapters([claude]),
        { databaseLayer: layerDatabase, runEffectWorker: false },
      ),
      IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
    );
  }),
);

it.effect.each(["the work ends by itself", "its wait is over"] as const)(
  "a handoff beside the old session's background work is refused, then lands once %s",
  (then) =>
    Effect.gen(function* () {
      const { orchestrator, sessions, threadId, first, old, handoff, work } =
        yield* refusedBesideWork;
      const endWork = yield* makeEndBackgroundWork;
      // Upstream answers a repeat of the refused command with its stored refusal: the same
      // handoff must still land afterwards.
      if (then === "the work ends by itself") work.running = false;
      assert.equal(
        yield* dispatchHandoff(
          handoff,
          undefined,
          then === "its wait is over" ? endWork : undefined,
        ),
        "sent",
      );
      assert.equal(yield* sessions.isLive(old), then === "the work ends by itself");
      assert.equal(yield* dispatchHandoff(handoff), "dropped");
      const after = yield* orchestrator.getThreadProjection(threadId);
      assert.equal(handoffRuns(after.runs).length, 1);
      assert.notEqual(after.runs.at(-1)?.providerThreadId, first.providerThreadId);
    }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect(
  "a handoff that holds the queue ends the old work; the message held behind it follows",
  () =>
    Effect.gen(function* () {
      const { orchestrator, sessions, threadId, old, handoff } = yield* refusedBesideWork;
      // As the handoff service owns the gate: a due handoff holds the queue, its own send passes.
      yield* (yield* ThreadQueueGate.ThreadQueueGate).setOwner({
        decide: (_, runId) => Effect.succeed(runId),
        passes: (id, { userMessageId }) => parseHandoffMessageId(id, userMessageId) !== null,
      });
      yield* send(threadId, "second");
      const second = (all: ReadonlyArray<OrchestrationV2Run>) =>
        all.find((run) => run.userMessageId === `message:${threadId}:second`)!;
      assert.equal(second(yield* runs(threadId)).status, "queued");
      // The held message is no move on: the wait is over, so the old work ends and the handoff goes.
      assert.equal(
        yield* dispatchHandoff(handoff, undefined, yield* makeEndBackgroundWork),
        "sent",
      );
      assert.isFalse(yield* sessions.isLive(old));
      const after = yield* orchestrator.getThreadProjection(threadId);
      assert.equal(handoffRuns(after.runs).length, 1);
      assert.equal(second(after.runs).status, "queued");
    }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect("a turn that starts while the handoff's text is built keeps its session", () =>
  Effect.gen(function* () {
    const { worker, sessions, threadId, old, handoff, work } = yield* refusedBesideWork;
    const outcome = yield* dispatchHandoff(
      {
        ...handoff,
        // A person's message starts its turn on the old session before the old work is ended.
        text: send(threadId, "second").pipe(
          Effect.andThen(worker.drain()),
          Effect.orDie,
          Effect.as(handoff.text),
        ),
      },
      undefined,
      yield* makeEndBackgroundWork,
    );
    assert.deepInclude(outcome, { type: "refused", endedWork: false });
    // The old work ends; the new turn stays silent (a long tool call) past the idle time.
    work.running = false;
    yield* TestClock.adjust("10 minutes");
    assert.isTrue(yield* sessions.isLive(old));
  }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect("two sends at once after a refusal make one handoff, with no false notice", () =>
  Effect.gen(function* () {
    const { orchestrator, threadId, handoff, work } = yield* refusedBesideWork;
    work.running = false;
    // Each builds its text for a while, and the second trigger's relay view made it one that alerts.
    const text = Effect.sleep("1 second").pipe(Effect.as(handoff.text));
    const both = yield* Effect.forkChild(
      Effect.all(
        [
          dispatchHandoff({ ...handoff, text }),
          dispatchHandoff({
            ...handoff,
            messageId: MessageId.make(`${handoff.messageId}${HANDOFF_LOUD_SUFFIX}`),
            text,
          }),
        ],
        { concurrency: "unbounded" },
      ),
    );
    for (let second = 0; second < 3; second++) yield* TestClock.adjust("1 second");
    assert.deepEqual(yield* Fiber.join(both), ["sent", "dropped"]);
    const after = yield* orchestrator.getThreadProjection(threadId);
    assert.equal(handoffRuns(after.runs).length, 1);
    assert.isFalse(after.turnItems.some((item) => item.type === "system_notice"));
  }).pipe(Effect.provide(layerClaudeThread)),
);

const markRunning = (active: OrchestrationV2Run) =>
  Effect.gen(function* () {
    const sink = yield* EventSink.EventSinkV2;
    const threadId = active.threadId;
    const now = yield* DateTime.now;
    yield* sink.write({
      events: [
        {
          id: EventId.make(`event:${active.id}:running`),
          type: "run.updated",
          threadId,
          runId: active.id,
          occurredAt: now,
          payload: { ...active, status: "running", startedAt: now },
        },
        {
          id: EventId.make(`event:${active.id}:turn-running`),
          type: "provider-turn.updated",
          threadId,
          runId: active.id,
          occurredAt: now,
          payload: {
            id: ProviderTurnId.make(`provider-turn:${active.id}`),
            providerThreadId: active.providerThreadId!,
            nodeId: active.rootNodeId!,
            runAttemptId: active.activeAttemptId!,
            nativeTurnRef: null,
            ordinal: 1,
            status: "running",
            startedAt: now,
            completedAt: null,
          },
        },
      ],
    });
  });

it.effect.each([false, true])(
  "typed during handoff notes, gap and startup reach the fresh turn once (Send now %s)",
  (press) =>
    Effect.gen(function* () {
      const { orchestrator, worker, threadId, first, handoff, work } = yield* claudeSource;
      work.running = false;
      const gate = yield* ThreadQueueGate.ThreadQueueGate;
      yield* gate.setOwner({ decide: () => Effect.undefined, passes: isHandoffSend });
      yield* gate.hold(threadId, first.id);
      yield* writeTurn(threadId, first.id);
      yield* worker.drain();
      const write = (yield* runs(threadId)).at(-1)!;
      yield* markRunning(write);
      yield* gate.park(threadId, handoff.messageId);
      yield* orchestrator.dispatch({ ...handoff, dispatchMode: { type: "queue_after_active" } });
      const fresh = handoffRuns(yield* runs(threadId))[0]!;
      const type = (phase: string, target?: OrchestrationV2Run) =>
        Effect.gen(function* () {
          const messageId = MessageId.make("typed:" + phase);
          yield* orchestrator.dispatch({
            type: "message.dispatch",
            commandId: CommandId.make(phase),
            threadId,
            messageId,
            text: phase,
            attachments: [],
            dispatchMode: { type: "start_immediately" },
            deliveryIntent: "steer",
            createdBy: "user",
            creationSource: "web",
          });
          const typed = (yield* runs(threadId)).find((r) => r.userMessageId === messageId)!;
          assert.equal(typed.status, "queued");
          if (press) {
            const commandId = CommandId.make("send-now:" + phase);
            const command =
              target === undefined
                ? { type: "queued-run.start" as const, threadId, commandId, runId: typed.id }
                : {
                    type: "queued-message.promote-to-steer" as const,
                    commandId,
                    threadId,
                    queuedRunId: typed.id,
                    targetRunId: target.id,
                  };
            const refused = yield* orchestrator.dispatch(command).pipe(Effect.flip);
            assert.equal(
              refused._tag === "OrchestratorDispatchError" && refused.cause,
              "Starting a fresh session. Your message stays in the queue.",
            );
            assert.isTrue(
              (yield* orchestrator.dispatch(command).pipe(Effect.exit))._tag === "Failure",
            );
          }
          assert.equal((yield* runs(threadId)).find((r) => r.id === typed.id)?.status, "queued");
        });
      yield* type("notes", write);
      yield* endRun(write);
      yield* type("gap");
      yield* gate.unpark(threadId);
      yield* until(threadId, (all) => handoffRuns(all)[0]?.status !== "queued");
      const started = handoffRuns(yield* runs(threadId))[0]!;
      yield* type("starting", started);
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make("wait"),
        threadId,
        messageId: MessageId.make("wait"),
        text: "Wait until done",
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        explicitQueue: true,
        createdBy: "user",
        creationSource: "mobile",
      });
      yield* worker.drain();
      yield* markRunning(started);
      yield* until(threadId, (all) =>
        all.some((run) => run.userMessageId === "typed:starting" && run.status === "cancelled"),
      );
      const after = yield* orchestrator.getThreadProjection(threadId);
      assert.deepEqual(
        after.turnItems.flatMap((item) =>
          item.type === "user_message" && item.messageId.startsWith("typed:")
            ? [[item.runId, item.text]]
            : [],
        ),
        [
          [fresh.id, "notes"],
          [fresh.id, "gap"],
          [fresh.id, "starting"],
        ],
      );
      assert.deepEqual(
        after.runs.filter((run) => run.status === "queued").map((run) => run.userMessageId),
        ["wait"],
      );
      assert.lengthOf(
        after.messages.filter((message) => message.id.startsWith("typed:")),
        3,
      );
    }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect(
  "automated deliveries and scheduled sends never steer into a running handoff-write or handoff run",
  () =>
    Effect.gen(function* () {
      const { work, selection, cwd } = yield* ClaudeThread;
      work.running = false;
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const worker = yield* EffectWorker.OrchestrationEffectWorkerV2;
      const gate = yield* ThreadQueueGate.ThreadQueueGate;
      yield* gate.setOwner({
        decide: () => Effect.undefined,
        passes: isHandoffSend,
      });

      const startRunningTurn = (
        threadId: ThreadId,
        messageId: MessageId,
        extra: { readonly freshContext?: true } = {},
      ) =>
        Effect.gen(function* () {
          yield* orchestrator.dispatch({
            type: "thread.create",
            commandId: CommandId.make(`create:${threadId}`),
            threadId,
            projectId: ProjectId.make("project:handoff"),
            title: threadId,
            modelSelection: selection,
            runtimeMode: "full-access",
            interactionMode: "default",
            branch: null,
            worktreePath: cwd,
            createdBy: "user",
            creationSource: "web",
          });
          yield* orchestrator.dispatch({
            type: "message.dispatch",
            commandId: CommandId.make(`start:${threadId}:${messageId}`),
            threadId,
            messageId,
            text: "Active turn",
            attachments: [],
            dispatchMode: { type: "start_immediately" },
            createdBy: "agent",
            creationSource: "server",
            modelSelection: selection,
            ...extra,
          });
          yield* worker.drain();
          const proj = yield* orchestrator.getThreadProjection(threadId);
          const active = proj.runs[0]!;
          yield* markRunning(active);
          return active;
        });

      const sendAutomatedWake = (threadId: ThreadId, tag: string) =>
        orchestrator.dispatch({
          type: "message.dispatch",
          commandId: CommandId.make(`wake:${threadId}:${tag}`),
          threadId,
          messageId: MessageId.make(`message:wake:${tag}`),
          text: "Child finished.",
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          createdBy: "agent",
          creationSource: "server",
          notification: {
            source: { kind: "delegated_task", taskIds: [NodeId.make(`task:${tag}`)] },
            outcome: "completed",
            summary: "Child finished",
          },
        });

      // 1. Control: a normal running turn accepts the automated wake as a steer.
      const normalThread = ThreadId.make("thread:steer-normal");
      const normalRun = yield* startRunningTurn(normalThread, MessageId.make("message:normal"));
      yield* sendAutomatedWake(normalThread, "normal");
      const normalAfter = yield* orchestrator.getThreadProjection(normalThread);
      assert.equal(normalAfter.runs.length, 1);
      assert.isTrue(
        normalAfter.turnItems.some(
          (item) => item.type === "notification" && item.runId === normalRun.id,
        ),
      );

      // 2. Running handoff-write turn and running handoff run: automated wakes & scheduled sends stay queued.
      for (const [label, makeId, extra] of [
        [
          "write",
          (id: ThreadId) => MessageId.make(handoffWriteIds(id, "run-source").messageId),
          {},
        ],
        [
          "handoff",
          (id: ThreadId) => MessageId.make(`handoff:${id}:run-source`),
          { freshContext: true as const },
        ],
      ] as const) {
        const tid = ThreadId.make(`thread:steer-${label}`);
        const active = yield* startRunningTurn(tid, makeId(tid), extra);
        yield* sendAutomatedWake(tid, label);
        yield* orchestrator.dispatch({
          type: "message.dispatch",
          commandId: CommandId.make(`cron:${tid}`),
          threadId: tid,
          messageId: MessageId.make(`message:cron:${label}`),
          scheduledTaskId: ScheduledTaskId.make("scheduled:daily"),
          text: "Daily check",
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          deliveryIntent: "auto",
          createdBy: "user",
          creationSource: "server",
        });
        const after = yield* orchestrator.getThreadProjection(tid);
        const steeredIntoActive = after.turnItems.filter(
          (item) =>
            item.runId === active.id &&
            (item.type === "notification" ||
              (item.type === "user_message" && item.messageId !== active.userMessageId)),
        );
        assert.deepEqual(steeredIntoActive, [], `${label} turn must not be steered`);
        const queuedWake = after.runs.find(
          (r) => r.userMessageId === MessageId.make(`message:wake:${label}`),
        );
        const queuedCron = after.runs.find(
          (r) => r.userMessageId === MessageId.make(`message:cron:${label}`),
        );
        assert.equal(queuedWake?.status, "queued");
        assert.equal(queuedCron?.status, "queued");
        // A person's typed steer waits for the new session too, then goes into its run.
        yield* orchestrator.dispatch({
          type: "message.dispatch",
          commandId: CommandId.make(`typed:${tid}`),
          threadId: tid,
          messageId: MessageId.make(`message:typed:${label}`),
          text: "Use the other branch",
          attachments: [],
          dispatchMode: { type: "start_immediately" },
          deliveryIntent: "steer",
          createdBy: "user",
          creationSource: "web",
        });
        const typed = yield* orchestrator.getThreadProjection(tid);
        assert.equal(
          typed.runs.find((r) => r.userMessageId === `message:typed:${label}`)?.status,
          label === "write" ? "queued" : undefined,
        );
        assert.lengthOf(
          typed.messages.filter((message) => message.id === `message:typed:${label}`),
          1,
        );
        // An unattended promotion of the queued scheduled send is also refused.
        const promoted = yield* orchestrator
          .dispatch({
            type: "queued-message.promote-to-steer",
            commandId: CommandId.make(`promote:${tid}`),
            threadId: tid,
            queuedRunId: queuedCron!.id,
            targetRunId: active.id,
            unattended: true,
          })
          .pipe(Effect.exit);
        assert.isTrue(promoted._tag === "Failure");
      }
    }).pipe(Effect.provide(layerClaudeThread)),
);
it.effect(
  "a passing handoff send never inherits queueHeld, non-retry sends keep user-stopped runs held, and Stop on the source run drops write/handoff sends",
  () =>
    Effect.gen(function* () {
      const { cwd, selection, work } = yield* ClaudeThread;
      work.running = false;
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const projections = yield* ProjectionStore.ProjectionStoreV2;
      const gate = yield* ThreadQueueGate.ThreadQueueGate;
      yield* gate.setOwner({
        decide: () => Effect.undefined,
        passes: isHandoffSend,
      });

      const threadId = ThreadId.make("thread:queue-held-and-stop");
      const now = yield* DateTime.now;
      yield* orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${threadId}`),
        threadId,
        projectId: ProjectId.make("project:handoff-test"),
        title: "Queue held and stop test",
        modelSelection: selection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: cwd,
        createdBy: "user",
        creationSource: "web",
      });
      yield* send(threadId, "first");
      const first = (yield* runs(threadId))[0]!;
      // Queue a user message behind the running first turn, then mark it `queueHeld: true` (as an earlier Stop does).
      yield* send(threadId, "held-user");
      const heldUser = (yield* runs(threadId)).find(
        (r) => r.userMessageId === `message:${threadId}:held-user`,
      )!;
      yield* projections.apply({
        id: EventId.make(`event:${heldUser.id}:hold`),
        type: "run.updated",
        threadId,
        runId: heldUser.id,
        occurredAt: now,
        payload: { ...heldUser, queueHeld: true },
      });

      // 1. A passing gate send queued while `heldUser` has `queueHeld: true` must NOT inherit `queueHeld: true`.
      const writeIds = handoffWriteIds(threadId, first.id, { fallback: true });
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(writeIds.commandId),
        threadId,
        messageId: MessageId.make(writeIds.messageId),
        text: "Write handoff notes.",
        attachments: [],
        createdBy: "agent",
        creationSource: "server",
        dispatchMode: { type: "queue_after_active" },
      });
      const queuedWrite = (yield* runs(threadId)).find(
        (r) => r.userMessageId === writeIds.messageId,
      )!;
      assert.equal(queuedWrite.status, "queued");
      assert.notEqual(queuedWrite.queueHeld, true);
      // Cancel the queued write so we can test non-retry handoff dispatch on the completed first run.
      yield* orchestrator.dispatch({
        type: "queued-run.cancel",
        commandId: CommandId.make(`cancel:${queuedWrite.id}`),
        threadId,
        runId: queuedWrite.id,
      });

      // 2. Non-retry handoff dispatched while `gate` is held and `heldUser` is `queueHeld: true` must NOT resume `heldUser`.
      yield* complete(first);
      yield* gate.hold(threadId, first.id);
      const handoff = { ...handoffCommand(threadId, first.id), modelSelection: selection };
      assert.equal(yield* dispatchHandoff(handoff), "sent");
      const afterHandoff = yield* runs(threadId);
      const userAfter = afterHandoff.find((r) => r.id === heldUser.id)!;
      assert.equal(userAfter.status, "queued");
      assert.equal(userAfter.queueHeld, true);

      // 3. User Stop (`thread.stop`) on a completed source run drops BOTH `handoff-write:` and `handoff:` sends.
      const stopThread = ThreadId.make("thread:source-stopped");
      yield* orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${stopThread}`),
        threadId: stopThread,
        projectId: ProjectId.make("project:handoff-test"),
        title: "Source stopped test",
        modelSelection: selection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: cwd,
        createdBy: "user",
        creationSource: "web",
      });
      yield* send(stopThread, "first");
      const stopFirst = (yield* runs(stopThread))[0]!;
      yield* complete(stopFirst);
      yield* orchestrator.dispatch({
        type: "thread.stop",
        commandId: CommandId.make(`stop:${stopThread}`),
        threadId: stopThread,
      });
      const stopWriteIds = handoffWriteIds(stopThread, stopFirst.id, { fallback: true });
      assert.equal(
        yield* dispatchHandoff({
          type: "message.dispatch",
          commandId: CommandId.make(stopWriteIds.commandId),
          threadId: stopThread,
          messageId: MessageId.make(stopWriteIds.messageId),
          text: "Write notes",
          attachments: [],
          createdBy: "agent",
          creationSource: "server",
          dispatchMode: { type: "start_immediately" },
        }),
        "dropped",
      );
      assert.equal(
        yield* dispatchHandoff({
          ...handoffCommand(stopThread, stopFirst.id),
          modelSelection: selection,
        }),
        "dropped",
      );
    }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect(
  "a queued handoff blocked in startNextQueuedRunOnce releases the queue gate, and a client message unholding a held queue restarts it",
  () =>
    Effect.gen(function* () {
      const { cwd, selection, work } = yield* ClaudeThread;
      work.running = false;
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const projections = yield* ProjectionStore.ProjectionStoreV2;
      const gate = yield* ThreadQueueGate.ThreadQueueGate;
      const projectId = ProjectId.make("project:handoff-blocked");
      const now = yield* DateTime.now;

      // 1. Blocked handoff (`providerFailed`): `startNextQueuedRunOnce` marks it `queueHeld: true`
      // and calls `onBlocked`, releasing the gate so subsequent sends do not deadlock behind it.
      yield* gate.setOwner({
        decide: () => Effect.undefined,
        passes: isHandoffSend,
      });
      const blockedThread = ThreadId.make("thread:gate-blocked");
      yield* orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${blockedThread}`),
        threadId: blockedThread,
        projectId,
        title: "Blocked handoff test",
        modelSelection: selection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: cwd,
        createdBy: "user",
        creationSource: "web",
      });
      yield* send(blockedThread, "first");
      const first = (yield* runs(blockedThread))[0]!;
      yield* orchestrator.dispatch({
        ...handoffCommand(blockedThread, first.id),
        modelSelection: selection,
        dispatchMode: { type: "queue_after_active" },
      });
      // End `first` as a failed provider run (with a root provider error item so `providerFailed` fires).
      yield* projections.apply({
        id: EventId.make(`event:${first.id}:error`),
        type: "turn-item.updated",
        threadId: blockedThread,
        runId: first.id,
        nodeId: first.rootNodeId!,
        providerInstanceId: first.providerInstanceId,
        occurredAt: now,
        payload: {
          id: TurnItemId.make(`error:${first.id}`),
          threadId: blockedThread,
          runId: first.id,
          nodeId: first.rootNodeId!,
          providerThreadId: first.providerThreadId!,
          providerTurnId: null,
          nativeItemRef: null,
          parentItemId: null,
          ordinal: 9,
          type: "error",
          status: "failed",
          title: "Provider error",
          startedAt: now,
          completedAt: now,
          updatedAt: now,
          failure: {
            code: "provider_error",
            class: "provider_error",
            message: "Transient provider error",
            retryable: true,
            resetAt: null,
          },
        },
      });
      yield* complete(first, { status: "failed" });
      yield* gate.hold(blockedThread, first.id);
      assert.isTrue(gate.isHeld(blockedThread));
      // Trigger `startNextQueuedRun(blockedThread, { latestRunEnded: true })` via a new send:
      // `startNextQueuedRunOnce` hits `providerFailed`, holds the queued handoff, and releases the gate.
      yield* send(blockedThread, "unblock");
      assert.isFalse(gate.isHeld(blockedThread));
      const afterBlocked = yield* runs(blockedThread);
      const unblockRun = afterBlocked.find(
        (r) => r.userMessageId === `message:${blockedThread}:unblock`,
      )!;
      assert.notEqual(unblockRun.status, "queued");

      // 2. Client message unholding a `queueHeld` handoff behind an owned held gate restarts the queue.
      yield* gate.setOwner({
        decide: () => Effect.undefined,
        passes: isHandoffSend,
        onBlocked: () => Effect.void,
      });
      const unholdThread = ThreadId.make("thread:client-unhold");
      yield* orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${unholdThread}`),
        threadId: unholdThread,
        projectId,
        title: "Client unhold test",
        modelSelection: selection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: cwd,
        createdBy: "user",
        creationSource: "web",
      });
      yield* send(unholdThread, "first");
      const first2 = (yield* runs(unholdThread))[0]!;
      yield* orchestrator.dispatch({
        ...handoffCommand(unholdThread, first2.id),
        modelSelection: selection,
        dispatchMode: { type: "queue_after_active" },
      });
      const queuedHandoff = (yield* runs(unholdThread)).find((r) =>
        r.userMessageId.startsWith("handoff:"),
      )!;
      yield* complete(first2);
      yield* projections.apply({
        id: EventId.make(`event:${queuedHandoff.id}:hold`),
        type: "run.updated",
        threadId: unholdThread,
        runId: queuedHandoff.id,
        occurredAt: now,
        payload: { ...queuedHandoff, queueHeld: true },
      });
      yield* gate.hold(unholdThread, first2.id);
      // User sends a web message: unholds `queuedHandoff`, queues the user message behind the gate,
      // and restarts the queue so `queuedHandoff` starts immediately instead of stranding idle.
      yield* send(unholdThread, "second");
      const afterSend = yield* runs(unholdThread);
      const handoffAfter = afterSend.find((r) => r.id === queuedHandoff.id)!;
      const secondAfter = afterSend.find(
        (r) => r.userMessageId === `message:${unholdThread}:second`,
      )!;
      assert.notEqual(handoffAfter.status, "queued");
      assert.equal(secondAfter.status, "queued");
    }).pipe(Effect.provide(layerClaudeThread)),
);

it.effect("a handoff retry queued behind capture is not cancelled by a queued run behind it", () =>
  Effect.gen(function* () {
    const threadId = ThreadId.make("thread:handoff-retry-capture");
    const first = yield* quietThread(threadId);
    yield* sendHandoff(threadId, first.id);
    yield* send(threadId, "second");
    const second = (all: ReadonlyArray<OrchestrationV2Run>) =>
      all.find((run) => run.userMessageId === `message:${threadId}:second`)!;
    const firstHandoff = handoffRuns(yield* runs(threadId))[0]!;
    yield* endRun(firstHandoff, "failed");
    yield* until(threadId, (all) => second(all).queueHeld === true);
    // Simulate `:retry1` landing as `queued` (e.g. behind capture/deferral) while `second` is also
    // `queued` (`queueHeld: true`) and no queue gate is held: `checkQueued` must treat `:retry1`
    // like a held queue and keep it instead of cancelling it for `second`.
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const queuedRetryOrchestrator = Orchestrator.OrchestratorV2.of({
      ...orchestrator,
      dispatch: (command) =>
        orchestrator.dispatch(command).pipe(
          Effect.tap(() =>
            command.type === "message.dispatch" && command.messageId.endsWith(":retry1")
              ? Effect.gen(function* () {
                  const created = (yield* orchestrator.getThreadProjection(threadId)).runs.find(
                    (run) => run.userMessageId === command.messageId,
                  )!;
                  const now = yield* DateTime.now;
                  yield* sink.write({
                    events: [
                      {
                        id: EventId.make(`event:${created.id}:queued-behind-capture`),
                        type: "run.updated",
                        threadId,
                        runId: created.id,
                        occurredAt: now,
                        payload: { ...created, status: "queued", startedAt: null },
                      },
                    ],
                  });
                }).pipe(Effect.orDie)
              : Effect.void,
          ),
        ),
    });
    const outcome = yield* dispatchHandoff(handoffCommand(threadId, first.id, "", ":retry1")).pipe(
      Effect.provideService(Orchestrator.OrchestratorV2, queuedRetryOrchestrator),
    );
    assert.equal(outcome, "sent");
    const after = yield* runs(threadId);
    const retry = handoffRuns(after).at(-1)!;
    assert.isTrue(retry.userMessageId.endsWith(":retry1"));
    assert.equal(retry.status, "queued");
  }).pipe(Effect.provide(layerTest)),
);

const layerTwoClaudeAccounts = Layer.unwrap(
  Effect.gen(function* () {
    const cwd = yield* checkpointWorkspace("handoff-queue-resume-gate");
    const work = { running: false };
    const spent = claudeAdapter(cwd, work, ProviderInstanceId.make("claudeAgent"));
    const open = claudeAdapter(cwd, work, ProviderInstanceId.make("claudeAgent_open"));
    return Layer.mergeAll(
      Layer.succeed(ClaudeThread, {
        cwd,
        work,
        selection: { instanceId: spent.instanceId, model: "claude-opus-5-5" },
      }),
      ProjectionStore.layer.pipe(
        Layer.provide(NodeCrypto.layerDigest),
        Layer.provide(layerDatabase),
      ),
      ThreadQueueGate.layer,
      ProviderReplayHarness.layerWithRegistry(
        { name: "handoff-queue-resume-gate" },
        ProviderAdapterRegistry.layerFromAdapters([spent, open]),
        { databaseLayer: layerDatabase, runEffectWorker: false },
      ),
      IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
    );
  }),
);

it.effect(
  "queue.resume while the queue gate is held judges usage limits on the gate-passing handoff run, not a child result ahead of it",
  () =>
    Effect.gen(function* () {
      const { work, selection, cwd } = yield* ClaudeThread;
      work.running = false;
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const worker = yield* EffectWorker.OrchestrationEffectWorkerV2;
      const sink = yield* EventSink.EventSinkV2;
      const gate = yield* ThreadQueueGate.ThreadQueueGate;
      yield* gate.setOwner({
        decide: () => Effect.undefined,
        passes: isHandoffSend,
      });

      const threadId = ThreadId.make("thread:queue-resume-gate-passing");
      const openSelection = {
        instanceId: ProviderInstanceId.make("claudeAgent_open"),
        model: selection.model,
      };
      yield* orchestrator.dispatch({
        type: "thread.create",
        commandId: CommandId.make(`create:${threadId}`),
        threadId,
        projectId: ProjectId.make("project:handoff"),
        title: threadId,
        modelSelection: selection,
        runtimeMode: "full-access",
        interactionMode: "default",
        branch: null,
        worktreePath: cwd,
        createdBy: "user",
        creationSource: "web",
      });
      yield* send(threadId, "first");
      yield* worker.drain();
      const first = (yield* runs(threadId))[0]!;
      const now = yield* DateTime.now;
      // Start a write turn while a delegated completion (automatic wake, sorted first in delivery
      // order and following thread selection = spent `claudeAgent`) and a handoff run wait queued.
      yield* sink.write({
        events: [
          {
            id: EventId.make(`event:${first.id}:done`),
            type: "run.updated",
            threadId,
            runId: first.id,
            occurredAt: now,
            payload: { ...first, status: "completed", completedAt: now },
          },
        ],
      });
      const writeIds = handoffWriteIds(threadId, first.id, { fallback: true });
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(writeIds.commandId),
        threadId,
        messageId: MessageId.make(writeIds.messageId),
        text: "Write handoff notes.",
        attachments: [],
        dispatchMode: { type: "start_immediately" },
        createdBy: "agent",
        creationSource: "server",
        modelSelection: selection,
      });
      yield* worker.drain();
      const write = (yield* runs(threadId)).find((r) => r.userMessageId === writeIds.messageId)!;
      yield* sink.write({
        events: [
          {
            id: EventId.make(`event:${write.id}:running`),
            type: "run.updated",
            threadId,
            runId: write.id,
            occurredAt: now,
            payload: { ...write, status: "running", startedAt: now },
          },
        ],
      });
      // Queue an automatic child-result notification (no explicit model -> follows spent thread
      // selection) and the handoff run (later edited to the open account).
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(`wake:${threadId}`),
        threadId,
        messageId: MessageId.make(`message:wake:${threadId}`),
        text: "Child finished.",
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "agent",
        creationSource: "server",
        notification: {
          source: { kind: "delegated_task", taskIds: [NodeId.make("task:1")] },
          outcome: "completed",
          summary: "Child finished",
        },
      });
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(`server:handoff:${threadId}:${first.id}`),
        threadId,
        messageId: MessageId.make(`handoff:${threadId}:${first.id}`),
        text: "Handoff notes",
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "agent",
        creationSource: "server",
        freshContext: true,
        modelSelection: openSelection,
      });
      // Write turn fails at usage_limit on spent `selection`; both queued runs are held.
      const queuedBefore = (yield* runs(threadId)).filter((r) => r.status === "queued");
      yield* sink.write({
        events: [
          {
            id: EventId.make(`event:${write.id}:limit-error`),
            type: "turn-item.updated",
            threadId,
            runId: write.id,
            nodeId: write.rootNodeId!,
            occurredAt: now,
            payload: {
              id: TurnItemId.make(`error:${write.id}`),
              threadId,
              runId: write.id,
              nodeId: write.rootNodeId!,
              providerThreadId: write.providerThreadId!,
              providerTurnId: null,
              nativeItemRef: null,
              parentItemId: null,
              ordinal: 1,
              type: "error",
              status: "failed",
              title: "Usage limit reached",
              failure: {
                class: "usage_limit",
                message: "Plan limit reached.",
                resetAt: null,
                code: null,
                retryable: null,
              },
              startedAt: now,
              completedAt: now,
              updatedAt: now,
            },
          },
          {
            id: EventId.make(`event:${write.id}:failed`),
            type: "run.updated",
            threadId,
            runId: write.id,
            occurredAt: now,
            payload: { ...write, status: "failed", completedAt: now },
          },
          ...queuedBefore.map((q) => ({
            id: EventId.make(`event:${q.id}:held`),
            type: "run.updated" as const,
            threadId,
            runId: q.id,
            occurredAt: now,
            payload: { ...q, queueHeld: true },
          })),
        ],
      });
      yield* gate.hold(threadId, first.id);
      // `queue.resume` must check usage limits on the gate-passing handoff (`openSelection`),
      // not on the child-result wake at `queuedRunsInDeliveryOrder[0]` (`selection`).
      const resumed = yield* orchestrator
        .dispatch({
          type: "queue.resume",
          commandId: CommandId.make(`resume:${threadId}`),
          threadId,
        })
        .pipe(Effect.exit);
      assert.equal(resumed._tag, "Success");
      const after = yield* runs(threadId);
      const handoffRun = after.find(
        (r) => r.userMessageId === MessageId.make(`handoff:${threadId}:${first.id}`),
      )!;
      const wakeRun = after.find(
        (r) => r.userMessageId === MessageId.make(`message:wake:${threadId}`),
      )!;
      assert.notEqual(handoffRun.status, "queued");
      assert.equal(handoffRun.providerInstanceId, openSelection.instanceId);
      assert.equal(wakeRun.status, "queued");
    }).pipe(Effect.provide(layerTwoClaudeAccounts)),
);

it.effect.each([
  ["moved, its first task", "moved", "task"],
  ["moved, a later task", "moved", "follow-up"],
  ["the move taken out of the queue", "taken out", "task"],
] as const)("a parent gets one result of a child's long turn: %s", ([, then, which]) =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const parentId = ThreadId.make(`thread:long-turn-parent-${then[0]}-${which}`);
    const parent = orchestrator.getThreadProjection(parentId);
    // As the handoff service owns the gate: the move waits for its notes.
    const gate = yield* ThreadQueueGate.ThreadQueueGate;
    yield* gate.setOwner({
      decide: (_, runId) => Effect.succeed(runId),
      passes: isHandoffSend,
    });
    yield* quietThread(parentId, (running) =>
      orchestrator.dispatch({
        type: "delegated_task.request",
        commandId: CommandId.make(`delegate:${parentId}`),
        parentThreadId: parentId,
        parentRunId: running.id,
        parentNodeId: running.rootNodeId!,
        task: "Ship X",
        modelSelection,
        runtimeMode: "full-access",
        interactionMode: "default",
        completionWake: "always",
        createdBy: "agent",
        creationSource: "mcp",
      }),
    );
    const childId = (yield* parent).subagents[0]!.childThreadId!;
    /** The reply and the end of a turn, as a provider writes them. */
    const answer = (run: OrchestrationV2Run, text: string) =>
      Effect.gen(function* () {
        const now = yield* DateTime.now;
        const messageId = MessageId.make(`message:${run.id}:reply`);
        const of = { threadId: childId, runId: run.id, nodeId: run.rootNodeId };
        yield* (yield* EventSink.EventSinkV2).write({
          events: [
            {
              id: EventId.make(`event:${run.id}:reply`),
              type: "message.updated",
              threadId: childId,
              runId: run.id,
              occurredAt: now,
              payload: {
                ...of,
                id: messageId,
                role: "assistant",
                text,
                attachments: [],
                streaming: false,
                createdBy: "agent",
                creationSource: "provider",
                createdAt: now,
                updatedAt: now,
              },
            },
            {
              id: EventId.make(`event:${run.id}:reply-item`),
              type: "turn-item.updated",
              threadId: childId,
              runId: run.id,
              occurredAt: now,
              payload: {
                ...of,
                id: TurnItemId.make(`turn-item:${run.id}:reply`),
                type: "assistant_message",
                messageId,
                text,
                streaming: false,
                providerThreadId: run.providerThreadId,
                providerTurnId: null,
                nativeItemRef: null,
                parentItemId: null,
                ordinal: 5,
                status: "completed",
                title: null,
                startedAt: now,
                completedAt: now,
                updatedAt: now,
              },
            },
          ],
        });
        yield* endRun(run);
      });
    if (which === "follow-up") {
      yield* answer((yield* runs(childId))[0]!, "X is shipped.");
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(`next:${childId}`),
        threadId: childId,
        messageId: MessageId.make(`message:next:${childId}`),
        text: "Now ship Y",
        attachments: [],
        dispatchMode: { type: "start_immediately" },
        createdBy: "agent",
        creationSource: "mcp",
        senderThreadId: parentId,
      });
    }
    const earlier = (yield* parent).subagents.length - 1;
    const long = (yield* runs(childId)).at(-1)!;
    yield* markRunning(long);
    const working = (yield* runs(childId)).find((run) => run.id === long.id)!;
    const command = handoffCommand(childId, long.id);
    const moveId = MessageId.make(`${command.messageId}${HANDOFF_TURN_SUFFIX}:loud`);
    yield* gate.park(childId, moveId);
    assert.equal(
      yield* dispatchHandoff(
        {
          ...command,
          messageId: moveId,
          senderThreadId: childId,
        },
        undefined,
        undefined,
        "behindWrite",
      ),
      "sent",
    );
    const task = () => Effect.map(parent, ({ subagents }) => subagents[earlier]!);
    /** The task once the parent has its result: that lands a moment after the child's run ends. */
    const reported = Effect.gen(function* () {
      const sink = yield* EventSink.EventSinkV2;
      const afterSequence = yield* sink.latestSequence({ threadId: parentId });
      const now = (yield* task()).result;
      if (now !== null) return now;
      const first = yield* sink.stream({ threadId: parentId, afterSequence }).pipe(
        Stream.mapEffect(task),
        Stream.filter(({ result }) => result !== null),
        Stream.runHead,
      );
      return Option.getOrThrow(first).result ?? "";
    });
    const tasks = (yield* parent).subagents.length;
    const moved = handoffRuns(yield* runs(childId))[0]!;
    assert.equal(moved.status, "queued");
    assert.equal(moved.delegatedTaskId, long.delegatedTaskId);
    if (then === "taken out") {
      yield* answer(working, "X is shipped after all.");
      yield* orchestrator.dispatch({
        type: "queued-run.cancel",
        commandId: CommandId.make(`cancel:${moved.id}`),
        threadId: childId,
        runId: moved.id,
      });
      assert.include(yield* reported, "X is shipped after all.");
      return;
    }
    // The turn ends with its notes: they are no result.
    yield* answer(working, "[T3 handoff notes]\nNext: run the tests.");
    assert.equal(handoffRuns(yield* runs(childId))[0]!.status, "queued");
    yield* gate.unpark(childId);
    yield* until(childId, (all) => handoffRuns(all)[0]?.status !== "queued");
    const fresh = handoffRuns(yield* runs(childId))[0]!;
    assert.isNull((yield* task()).result);
    assert.notEqual(fresh.providerThreadId, long.providerThreadId);
    yield* markRunning(fresh);
    yield* answer(handoffRuns(yield* runs(childId))[0]!, "All of it is shipped, with tests.");
    const result = yield* reported;
    assert.include(result, "All of it is shipped, with tests.");
    assert.notInclude(result, "[T3 handoff notes]");
    // The move is no task of its own, which would be a second result.
    assert.lengthOf((yield* parent).subagents, tasks);
  }).pipe(Effect.provide(Layer.mergeAll(ThreadQueueGate.layer, layerTest))),
);
