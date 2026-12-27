import { describe, expect, it } from "@effect/vitest";
import {
  CommandId,
  EventId,
  MessageId,
  NodeId,
  ProjectId,
  ProviderThreadId,
  ProviderTurnId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2AppThread,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
} from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import { isAutoSettlementCandidate } from "../orchestration-v2/ThreadSettlementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { Waits } from "../waits/WaitWorker.ts";
import * as CacheKeepWarm from "./cacheKeepWarm.ts";
import {
  countPing,
  isKeepWarmMessage,
  KEEP_WARM_LEAD_MS,
  keepWarmIds,
  keepWarmStep,
} from "./cacheKeepWarm.ts";
import { delegatedTask, PARENT } from "./delegatedResults/delegatedResults.testkit.ts";

const END = 10 * 3_600_000;
const due = {
  maxPings: 8,
  pingsInARow: 0,
  delegatedChild: true,
  openWaits: true,
  compactsBeforeExpiry: false,
  window: { endMs: END },
  nowMs: END - KEEP_WARM_LEAD_MS,
};

describe("cache keep-warm", () => {
  it("sends one turn just before a waiting child's cache expires, sleeps until then, and stops in time", () => {
    expect(keepWarmStep(due)).toEqual({ type: "send" });
    expect(keepWarmStep({ ...due, nowMs: END - 3_600_000 })).toEqual({
      type: "sleep",
      untilMs: END - KEEP_WARM_LEAD_MS,
    });
    // Woken too late to resume while warm (a long sleep, a busy machine): no turn.
    expect(keepWarmStep({ ...due, nowMs: END - 30_000 }).type).toBe("skip");
  });

  it("never sends without an open wait, a delegated child, a warm window, or past the cap", () => {
    for (const change of [
      { maxPings: 0 },
      { openWaits: false },
      { delegatedChild: false },
      { window: null },
      { compactsBeforeExpiry: true },
      { pingsInARow: 8 },
    ]) {
      expect(keepWarmStep({ ...due, ...change }).type, JSON.stringify(change)).toBe("skip");
    }
    expect(keepWarmStep({ ...due, pingsInARow: 7 })).toEqual({ type: "send" });
  });

  it("names one turn per completed run, and knows its own turns by message id", () => {
    const ids = keepWarmIds(ThreadId.make("t1"), RunId.make("r1"));
    expect(ids).toEqual(keepWarmIds(ThreadId.make("t1"), RunId.make("r1")));
    expect(isKeepWarmMessage(ids.messageId)).toBe(true);
    expect(isKeepWarmMessage("message:wait:w_1")).toBe(false);
  });

  it("counts a run that reports completed again once, and starts again after any other run", () => {
    const ping = (ordinal: number) => ({ ordinal, userMessageId: `keep-warm:t1:r${ordinal}` });
    const first = countPing(countPing(undefined, { ordinal: 1, userMessageId: "m1" }), ping(2));
    expect(first.pings).toBe(1);
    // The same run with its checkpoint, then a late update of the run before it.
    expect(countPing(first, ping(2)).pings).toBe(1);
    expect(countPing(first, { ordinal: 1, userMessageId: "m1" }).pings).toBe(1);
    expect(countPing(first, ping(3)).pings).toBe(2);
    expect(countPing(first, { ordinal: 3, userMessageId: "m3" }).pings).toBe(0);
  });
});

const NOW_MS = Date.parse("2026-12-27T12:00:00.000Z");
const HOUR_MS = 3_600_000;
const at = (offset = 0) => DateTime.makeUnsafe(NOW_MS + offset);
const CHILD = ThreadId.make("child-task-1");
const TASK = NodeId.make("task-1");
const instanceId = ProviderInstanceId.make("claudeAgent");
const driver = ProviderDriverKind.make("claudeAgent");
const modelSelection = { instanceId, model: "claude-opus-5-5" };
const providerThreadId = ProviderThreadId.make("provider-thread");

const thread = (
  id: ThreadId,
  overrides: Partial<OrchestrationV2AppThread> = {},
): OrchestrationV2AppThread => ({
  id,
  projectId: ProjectId.make("project"),
  title: id,
  createdBy: "agent",
  creationSource: "mcp",
  providerInstanceId: instanceId,
  modelSelection,
  runtimeMode: "full-access",
  interactionMode: "default",
  branch: null,
  worktreePath: null,
  activeProviderThreadId: null,
  lineage: { rootThreadId: PARENT, parentThreadId: null, relationshipToParent: null },
  forkedFrom: null,
  createdAt: at(-60_000),
  updatedAt: at(),
  archivedAt: null,
  settledOverride: null,
  settledAt: null,
  lastVisitedAt: at(),
  deletedAt: null,
  ...overrides,
});

const childRun: OrchestrationV2Run = {
  id: RunId.make("run-1"),
  threadId: CHILD,
  ordinal: 1,
  providerInstanceId: instanceId,
  modelSelection,
  providerThreadId,
  userMessageId: MessageId.make("message-1"),
  rootNodeId: NodeId.make("root-node"),
  activeAttemptId: null,
  status: "completed",
  requestedAt: at(-60_000),
  startedAt: at(-60_000),
  completedAt: at(),
  checkpointId: null,
  contextHandoffId: null,
};

/** A child that reported to its parent, settled by itself, and has a cache for one more hour. */
const settledChild: ReadonlyArray<OrchestrationV2DomainEvent> = [
  { type: "thread.created" as const, threadId: PARENT, payload: thread(PARENT) },
  {
    type: "thread.created" as const,
    threadId: CHILD,
    payload: thread(CHILD, {
      activeProviderThreadId: providerThreadId,
      lineage: { rootThreadId: PARENT, parentThreadId: PARENT, relationshipToParent: "subagent" },
      settledOverride: "settled",
      settledAt: at(),
    }),
  },
  {
    type: "subagent.updated" as const,
    threadId: PARENT,
    payload: {
      ...delegatedTask({ completionDelivery: { state: "delivered", observedByRunId: null } }),
      parentNodeId: TASK,
      createdBy: "agent" as const,
      driver,
      providerInstanceId: instanceId,
      providerThreadId,
      childThreadId: CHILD,
      nativeTaskRef: null,
      prompt: "work",
      model: null,
      startedAt: at(-60_000),
      completedAt: at(),
      updatedAt: at(),
    },
  },
  {
    type: "provider-thread.updated" as const,
    threadId: CHILD,
    payload: {
      id: providerThreadId,
      driver,
      providerInstanceId: instanceId,
      providerSessionId: null,
      appThreadId: CHILD,
      ownerNodeId: childRun.rootNodeId,
      nativeThreadRef: null,
      nativeConversationHeadRef: null,
      status: "idle" as const,
      firstRunOrdinal: 1,
      lastRunOrdinal: 1,
      handoffIds: [],
      forkedFrom: null,
      pendingBackgroundTasks: [],
      createdAt: at(-60_000),
      updatedAt: at(),
    },
  },
  {
    type: "message.updated" as const,
    threadId: CHILD,
    payload: {
      id: childRun.userMessageId,
      threadId: CHILD,
      runId: childRun.id,
      nodeId: childRun.rootNodeId,
      role: "user" as const,
      text: "work",
      attachments: [],
      streaming: false,
      createdBy: "agent" as const,
      creationSource: "mcp" as const,
      createdAt: at(-60_000),
      updatedAt: at(-60_000),
    },
  },
  { type: "run.created" as const, threadId: CHILD, runId: childRun.id, payload: childRun },
  {
    type: "provider-turn.updated" as const,
    threadId: CHILD,
    payload: {
      id: ProviderTurnId.make("provider-turn-1"),
      providerThreadId,
      nodeId: childRun.rootNodeId!,
      runAttemptId: null,
      nativeTurnRef: null,
      ordinal: 1,
      status: "completed" as const,
      startedAt: at(-60_000),
      completedAt: at(),
      tokenUsage: {
        usedTokens: 120_000,
        promptCacheExpiresAt: DateTime.formatIso(at(HOUR_MS)),
        updatedAt: DateTime.formatIso(at()),
      },
    },
  },
].map((event, index) => ({ ...event, id: EventId.make(`seed:${index}`), occurredAt: at() }));

const completed = (run: OrchestrationV2Run, id: string): OrchestrationV2DomainEvent => ({
  id: EventId.make(id),
  type: "run.updated",
  threadId: CHILD,
  runId: run.id,
  occurredAt: run.completedAt!,
  payload: run,
});

describe("cache keep-warm worker", () => {
  it.effect(
    "a stored, settled child with an open wait gets its turn; the parent hears nothing and the child settles again",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(NOW_MS);
        const reads = yield* Queue.unbounded<ThreadId>();
        const asks = yield* Queue.unbounded<SlotGate.SlotAcquireInput>();
        const left = yield* Queue.unbounded<string>();
        const events = yield* Queue.unbounded<OrchestrationV2DomainEvent>();
        const slots = { full: true };
        const adapter = {
          instanceId,
          driver,
          getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
          planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
          openSession: () => Effect.die("no provider session expected"),
        } as unknown as Parameters<typeof ProviderAdapterRegistry.layerFromAdapters>[0][number];
        const layerBase = ProviderReplayHarness.layerWithRegistry(
          { name: "cache-keep-warm" },
          ProviderAdapterRegistry.layerFromAdapters([adapter]),
          { databaseLayer: SqlitePersistence.layerMemory, runEffectWorker: false },
        );
        const layerRuntime = Layer.mergeAll(
          layerBase,
          ServerSettings.layerTest({ waitFor: { enabled: true } }),
          // The real orchestrator; the worker's events come from the test, one at a time.
          Layer.effect(
            Orchestrator.OrchestratorV2,
            Effect.map(Orchestrator.OrchestratorV2, (orchestrator) =>
              Orchestrator.OrchestratorV2.of({
                ...orchestrator,
                streamDomainEvents: Stream.fromQueue(events),
              }),
            ),
          ).pipe(Layer.provide(layerBase)),
          Layer.succeed(SlotGate.SlotGate, {
            acquire: (input: SlotGate.SlotAcquireInput) =>
              Queue.offer(asks, input).pipe(
                Effect.as(
                  slots.full
                    ? {
                        type: "refuse",
                        message: "full",
                        refusal: { type: "unread", problem: "timeout" },
                      }
                    : { type: "allow", token: 1 },
                ),
              ),
            started: () => Effect.void,
            release: () => Effect.void,
            leave: (keys: ReadonlyArray<string>) => Queue.offerAll(left, keys),
          } as unknown as SlotGate.SlotGate["Service"]),
          Layer.succeed(Waits, {
            list: ({ threadId }: { readonly threadId: ThreadId }) =>
              Queue.offer(reads, threadId).pipe(
                Effect.as({ enabled: true, checks: [], waits: threadId === CHILD ? [{}] : [] }),
              ),
          } as unknown as Waits["Service"]),
        );
        yield* Effect.gen(function* () {
          const sink = yield* EventSink.EventSinkV2;
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const projections = yield* ProjectionStore.ProjectionStoreV2;
          yield* sink.write({ events: settledChild });
          const parentBefore = yield* projections.getThreadProjection(PARENT);

          // Due three minutes before the cache expires; no agent slot is free then.
          yield* Queue.offer(events, completed(childRun, "completed"));
          expect(yield* Queue.take(reads)).toBe(CHILD);
          yield* TestClock.adjust(HOUR_MS - KEEP_WARM_LEAD_MS);
          expect((yield* Queue.take(asks)).place).toEqual({ key: `keep-warm:${CHILD}` });
          slots.full = false;
          yield* TestClock.adjust(5_000);
          expect((yield* Queue.take(asks)).intoThreadId).toBe(CHILD);
          expect(yield* Queue.take(left)).toBe(`keep-warm:${CHILD}`);
          const pinged = yield* projections.getThreadProjection(CHILD);
          const ping = pinged.runs.at(-1)!;
          expect(ping.userMessageId).toBe(keepWarmIds(CHILD, childRun.id).messageId);
          expect(ping.delegatedTaskId).toBeUndefined();
          expect(pinged.thread.settledOverride).toBeNull();

          // Its turn ends without a usage report: the old expiry sends no second one.
          const endedAt = yield* DateTime.now;
          const ended = completed(
            { ...ping, status: "completed", startedAt: endedAt, completedAt: endedAt },
            "ping-completed",
          );
          yield* sink.write({ events: [ended] });
          yield* Queue.offer(events, ended);
          expect(yield* Queue.take(left)).toBe(`keep-warm:${CHILD}`);
          expect((yield* projections.getThreadProjection(CHILD)).runs).toHaveLength(2);

          // The child is due to settle again, and its parent has nothing new.
          const [candidate] = yield* projections.getSettlementCandidates(CHILD);
          yield* TestClock.adjust(3 * 60_000);
          const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
          expect(isAutoSettlementCandidate(candidate!, nowMs)).toBe(true);
          yield* orchestrator.dispatch({
            type: "thread.auto-settle",
            commandId: CommandId.make("settle-again"),
            threadId: CHILD,
            snapshotAt: candidate!.updatedAt,
          });
          expect((yield* projections.getThread(CHILD)).settledOverride).toBe("settled");
          const parentAfter = yield* projections.getThreadProjection(PARENT);
          expect(parentAfter.runs).toEqual(parentBefore.runs);
          expect(parentAfter.messages).toEqual(parentBefore.messages);
          expect(parentAfter.subagents).toEqual(parentBefore.subagents);
        }).pipe(Effect.provide(CacheKeepWarm.layer.pipe(Layer.provideMerge(layerRuntime))));
      }),
  );
});
