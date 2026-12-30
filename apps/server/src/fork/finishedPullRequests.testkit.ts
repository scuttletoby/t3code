import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert } from "@effect/vitest";
import { CommandId, EventId, MessageId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import {
  type ThreadPullRequestKey,
  type ThreadPullRequestWatch,
} from "@t3tools/contracts/threadPullRequest";
import * as DateTime from "effect/DateTime";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as Finished from "./finishedPullRequests.ts";

export const testLayer = Finished.layer.pipe(
  Layer.provideMerge(ServerSettings.layerTest()),
  Layer.provideMerge(SqlitePersistence.layerMemory),
  Layer.provide(NodeCrypto.layer),
);

const makeCleanup = Finished.make.pipe(
  Effect.provide(
    Layer.merge(IdAllocator.layer, ServerSettings.layerTest()).pipe(
      Layer.provide(NodeCrypto.layer),
    ),
  ),
);

const waitForUnlink = Effect.fnUntraced(function* (threadId: ThreadId, afterSequence: number) {
  const sink = yield* EventSink.EventSinkV2;
  yield* sink.stream({ threadId, afterSequence }).pipe(
    Stream.filter(
      ({ event }) =>
        event.type === "thread.pull-request-synced" &&
        event.payload.pullRequests?.some((link) => link.source === "stack-dismissed") === true,
    ),
    Stream.take(1),
    Stream.runDrain,
  );
});

export const hiddenReview = Finished.hideFinished;

export const verifyMerged = Effect.fnUntraced(function* (
  events: Queue.Queue<OrchestrationV2DomainEvent>,
  threadId: ThreadId,
) {
  // The harness drives the reactor stream separately from the real projection store.

  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const link = (yield* projections.getThread(threadId)).pullRequests![0]!;
  const afterSequence = yield* (yield* EventSink.EventSinkV2).latestSequence({ threadId });
  yield* Queue.offer(events, {
    type: "thread.pull-request-link-updated",
    threadId,
    payload: link,
    id: EventId.make("merged-link"),
    occurredAt: yield* DateTime.now,
  });
  yield* waitForUnlink(threadId, afterSequence);
  const hidden = (yield* projections.getThread(threadId)).pullRequests![0]!;
  assert.equal(hidden.source, "stack-dismissed");
  assert.equal(hidden.snapshot?.state, "merged");
});

export const verifyWake = Effect.fnUntraced(function* <E, R>(
  create: (
    name: string,
  ) => Effect.Effect<
    { threadId: ThreadId; key: ThreadPullRequestKey; watch: ThreadPullRequestWatch },
    E,
    R
  >,
) {
  const { threadId, key, watch } = yield* create("final");
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const sink = yield* EventSink.EventSinkV2;
  const cleanup = yield* makeCleanup;
  const source = () =>
    Effect.map(
      orchestrator.getThreadProjection(threadId),
      (state) => state.thread.pullRequests?.[0]?.source,
    );
  yield* orchestrator.dispatch({
    type: "message.dispatch",
    createdBy: "user",
    creationSource: "web",
    commandId: CommandId.make("work"),
    threadId,
    messageId: MessageId.make("work"),
    text: "work",
    attachments: [],
    modelSelection: (yield* orchestrator.getThreadProjection(threadId)).thread.modelSelection,
    dispatchMode: { type: "queue_after_active" },
  });
  const work = (yield* orchestrator.getThreadProjection(threadId)).runs[0]!;
  const now = yield* DateTime.now;
  yield* orchestrator.dispatch({
    type: "thread.pull-request-link.sync",
    commandId: CommandId.make("closed"),
    threadId,
    ...key,
    snapshot: {
      state: "closed",
      title: "PR",
      headBranch: "feature",
      baseBranch: "main",
      isDraft: false,
      updatedAt: null,
      syncedAt: DateTime.formatIso(now),
    },
    stack: null,
  });
  yield* cleanup.check(threadId);
  assert.equal(yield* source(), "agent");
  const messageId = MessageId.make("closure");
  yield* orchestrator.dispatch({
    type: "thread.pull-request-watch.sync",
    commandId: CommandId.make("final-wake"),
    threadId,
    ...key,
    startedAt: watch.startedAt,
    watch: null,
    wake: {
      messageId,
      text: "Closed",
      notification: { source: { kind: "monitor" }, outcome: "updated", summary: "Closed" },
    },
  });
  const wake = () =>
    Effect.map(orchestrator.getThreadProjection(threadId), (state) =>
      state.runs.find((run) => run.userMessageId === messageId),
    );
  assert.equal((yield* wake())?.status, "queued");
  yield* cleanup.check(threadId);
  assert.equal(yield* source(), "agent");
  const afterSequence = yield* sink.latestSequence({ threadId });
  yield* sink.commitCommand({
    commandId: CommandId.make("work-end"),
    threadId,
    commandType: "provider-runtime.reconcile",
    acceptedAt: now,
    effects: [],
    events: [
      {
        id: EventId.make("work-end"),
        type: "run.updated",
        threadId,
        runId: work.id,
        occurredAt: now,
        payload: { ...work, status: "completed", completedAt: now },
      },
    ],
  });
  yield* sink.stream({ threadId, afterSequence }).pipe(
    Stream.filter(
      ({ event }) =>
        event.type === "run.updated" &&
        event.payload.userMessageId === messageId &&
        event.payload.status !== "queued",
    ),
    Stream.tap(({ event }) => Effect.sync(() => cleanup.observe(event))),
    Stream.take(1),
    Stream.runDrain,
  );
  assert.equal((yield* wake())?.status, "starting");
  yield* Effect.forkScoped(cleanup.drain);
  yield* waitForUnlink(threadId, afterSequence);
  assert.equal(yield* source(), "stack-dismissed");
  yield* orchestrator.dispatch({
    type: "thread.pull-request.link",
    commandId: CommandId.make("restore"),
    threadId,
    ...key,
    source: "manual",
    url: `https://${key.host}/${key.repository}/pull/${key.number}`,
  });
  const restored = (yield* orchestrator.getThreadProjection(threadId)).thread.pullRequests![0]!;
  assert.equal(restored.source, "manual");
  assert.isNull(restored.snapshot);
  assert.isUndefined(restored.reviewTarget);
  assert.isDefined(restored.endedWatch);
});

// More than one page with identical update times exercises the thread-id tie breaker.
export function oldThreads<T extends { id: ThreadId }>(settled: T, empty: T) {
  return [
    empty,
    ...Array.from({ length: 33 }, (_, i) => ({
      ...settled,
      id: ThreadId.make(`old-${i.toString().padStart(2, "0")}`),
    })),
  ];
}

export const verifyBackfill = Effect.gen(function* () {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const settings = yield* ServerSettings.ServerSettingsService;
  const sink = yield* EventSink.EventSinkV2;
  const empty = yield* projections.getThread(ThreadId.make("empty"));
  const before = yield* sink.latestSequence();
  yield* settings.updateSettings({ autoUnlinkFinishedPullRequests: false });
  yield* Finished.backfill;
  assert.equal(yield* sink.latestSequence(), before);
  yield* settings.updateSettings({ autoUnlinkFinishedPullRequests: true });
  yield* Finished.backfill;
  assert.equal(yield* sink.latestSequence(), before + 33);
  for (const id of ["old-00", "old-32"]) {
    const thread = yield* projections.getThread(ThreadId.make(id));
    assert.deepStrictEqual(
      thread.pullRequests?.map((link) => link.source),
      ["manual", "stack-dismissed", "manual"],
    );
    assert.equal(thread.settledOverride, "settled");
  }
  assert.deepStrictEqual(yield* projections.getThread(empty.id), empty);
  yield* Finished.backfill;
  assert.equal(yield* sink.latestSequence(), before + 33);
});
