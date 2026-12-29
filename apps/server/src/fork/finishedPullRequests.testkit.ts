import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert } from "@effect/vitest";
import {
  CommandId,
  EventId,
  MessageId,
  type ModelSelection,
  type ThreadId,
  type ThreadPullRequestKey,
  type ThreadPullRequestWatch,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Stream from "effect/Stream";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as Finished from "./finishedPullRequests.ts";

export const testLayer = Finished.layer.pipe(
  Layer.provide(ServerSettings.layerTest()),
  Layer.provide(NodeCrypto.layer),
);

const makeCleanup = Finished.make.pipe(
  Effect.provide(
    Layer.merge(IdAllocator.layer, ServerSettings.layerTest()).pipe(
      Layer.provide(NodeCrypto.layer),
    ),
  ),
);

export const waitForUnlink = Effect.fnUntraced(function* (
  threadId: ThreadId,
  afterSequence: number,
) {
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

export const verifyFinalWake = Effect.fnUntraced(function* (
  {
    threadId,
    key,
    watch,
  }: { threadId: ThreadId; key: ThreadPullRequestKey; watch: ThreadPullRequestWatch },
  modelSelection: ModelSelection,
) {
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
    modelSelection,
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
});
