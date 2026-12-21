/**
 * Fork: upstream does not export its restart continuation row's id, so this runs upstream's real
 * writer (the recovery pass over a write turn a restart cut short) and checks the handoff's id is
 * the one it writes: a rename upstream fails here, not as a handoff that stops waiting.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { describe, expect, it } from "@effect/vitest";
import {
  MessageId,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ProviderSessionId,
  ProviderThreadId,
  ProviderTurnId,
  RunAttemptId,
  RunId,
  ThreadId,
  type OrchestrationV2ThreadProjection,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as EffectOutbox from "../../orchestration-v2/EffectOutbox.ts";
import * as EffectWorker from "../../orchestration-v2/EffectWorker.ts";
import * as EventSink from "../../orchestration-v2/EventSink.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderRuntimeRecovery from "../../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as ServerSettings from "../../serverSettings.ts";
import { continuationEffectId } from "./HandoffService.ts";
import { HANDOFF_MESSAGE_PREFIX, handoffWriteIds } from "./handoffFacts.ts";

const threadId = ThreadId.make("handoff-restart-thread");
const writeRunId = RunId.make("write-2");
const instanceId = ProviderInstanceId.make("codex");
const driver = ProviderDriverKind.make("codex");
const providerThreadId = ProviderThreadId.make("provider-thread:handoff");
const sessionId = ProviderSessionId.make("session:handoff");
const attemptId = RunAttemptId.make("attempt:handoff");

/** A write turn running when the server stopped: its native thread saved, its turn live. */
const cutWriteTurn = (now: DateTime.Utc) =>
  ({
    thread: {
      id: threadId,
      projectId: ProjectId.make("handoff-project"),
      providerInstanceId: instanceId,
      archivedAt: null,
      deletedAt: null,
      lineage: { parentThreadId: null, relationshipToParent: null },
      forkedFrom: null,
    },
    runs: [
      {
        id: writeRunId,
        ordinal: 2,
        providerInstanceId: instanceId,
        modelSelection: { instanceId, model: "gpt-6" },
        providerThreadId,
        userMessageId: MessageId.make(
          handoffWriteIds(threadId, "run-1", { fallback: true }).messageId,
        ),
        activeAttemptId: attemptId,
        status: "running",
        requestedAt: now,
        completedAt: null,
      },
    ],
    providerThreads: [
      {
        id: providerThreadId,
        appThreadId: threadId,
        ownerNodeId: null,
        driver,
        providerInstanceId: instanceId,
        providerSessionId: sessionId,
        nativeThreadRef: { driver, nativeId: "native-thread", strength: "strong" },
        status: "active",
      },
    ],
    providerSessions: [
      { id: sessionId, driver, providerInstanceId: instanceId, status: "running" },
    ],
    providerTurns: [
      {
        id: ProviderTurnId.make("turn:handoff"),
        providerThreadId,
        runAttemptId: attemptId,
        status: "running",
      },
    ],
    runtimeRequests: [],
    attempts: [],
    nodes: [],
    subagents: [],
    messages: [],
    turnItems: [],
  }) as unknown as OrchestrationV2ThreadProjection;

describe("restart continuation row id (#973)", () => {
  it.effect("is the id upstream's restart writes for the write turn's continuation", () =>
    Effect.gen(function* () {
      const projection = cutWriteTurn(yield* DateTime.now);
      const written: Array<EffectOutbox.PendingOrchestrationEffectV2> = [];
      const recovery = yield* ProviderRuntimeRecovery.make.pipe(
        Effect.provide(
          Layer.mergeAll(
            ServerSettings.layerTest({ continueThreadsAfterServerUpdate: true }),
            Layer.mock(ProjectionStore.ProjectionStoreV2)({
              getRecoveryThreadIds: () => Effect.succeed([threadId]),
              getRuntimeRecoveryProjection: () => Effect.succeed(projection),
            }),
            Layer.mock(EventSink.EventSinkV2)({
              commitCommand: (input) => {
                written.push(...input.effects);
                return Effect.succeed({ committed: true, cancelledEffectCount: 0 } as never);
              },
            }),
            IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
            Layer.mock(EffectWorker.OrchestrationEffectWorkerV2)({}),
            Layer.mock(EffectOutbox.EffectOutboxV2)({
              get: () => Effect.succeedNone,
              listByCommandId: () => Effect.succeed([]),
              reconcileAfterProcessLoss: Effect.succeed({ requeued: 0, cancelled: 0 }),
            }),
          ),
        ),
      );
      yield* recovery.reconcile("startup");
      const continuations = written.filter(
        (effect) => effect.request.type === "provider-runtime.continue",
      );
      expect(continuations.map((effect) => effect.request)).toMatchObject([
        { type: "provider-runtime.continue", sourceRunId: writeRunId },
      ]);
      expect(continuations.map((effect) => effect.id)).toEqual([continuationEffectId(writeRunId)]);
    }),
  );

  it.effect.each([
    {
      name: "handoff run",
      messageId: MessageId.make(`${HANDOFF_MESSAGE_PREFIX}${threadId}:run-1`),
    },
    {
      name: "write turn",
      messageId: MessageId.make(handoffWriteIds(threadId, "run-1", { fallback: true }).messageId),
    },
  ])(
    "recovery resends an unstarted server $name instead of cancelling it, bounded by MAX_RESENDS",
    ({ messageId }) =>
      Effect.gen(function* () {
        const now = yield* DateTime.now;
        const startingRun = {
          id: writeRunId,
          ordinal: 2,
          providerInstanceId: instanceId,
          modelSelection: { instanceId, model: "gpt-6" },
          providerThreadId,
          userMessageId: messageId,
          activeAttemptId: attemptId,
          status: "starting" as const,
          requestedAt: now,
          startedAt: null,
          completedAt: null,
        };
        const unstartedProjection = {
          ...cutWriteTurn(now),
          runs: [startingRun],
          providerTurns: [],
          attempts: [{ id: attemptId, runId: writeRunId, rootNodeId: null, status: "pending" }],
          nodes: [],
        } as unknown as OrchestrationV2ThreadProjection;
        const serverMessage = {
          id: messageId,
          threadId,
          runId: writeRunId,
          nodeId: null,
          role: "user" as const,
          streaming: false,
          createdBy: "agent" as const,
          creationSource: "server" as const,
          text: "Handoff payload",
          attachments: [],
          createdAt: now,
          updatedAt: now,
        };

        const runRecovery = (priorAttempts: number) =>
          Effect.gen(function* () {
            const committedEvents: Array<{ readonly type: string; readonly payload: unknown }> = [];
            const writtenResends: Array<EffectOutbox.PendingOrchestrationEffectV2> = [];
            const recovery = yield* ProviderRuntimeRecovery.make.pipe(
              Effect.provide(
                Layer.mergeAll(
                  ServerSettings.layerTest({ continueThreadsAfterServerUpdate: true }),
                  Layer.mock(ProjectionStore.ProjectionStoreV2)({
                    getRecoveryThreadIds: () => Effect.succeed([threadId]),
                    getRuntimeRecoveryProjection: () => Effect.succeed(unstartedProjection),
                    getMessagesById: () => Effect.succeed(new Map([[messageId, serverMessage]])),
                    getThreadRecords: () => Effect.succeed({ turnItems: [] } as never),
                  }),
                  Layer.mock(EventSink.EventSinkV2)({
                    commitCommand: (input) => {
                      committedEvents.push(...input.events);
                      return Effect.succeed({ committed: true, cancelledEffectCount: 0 } as never);
                    },
                    writeWithEffects: (input) => {
                      writtenResends.push(...input.effects);
                      return Effect.succeed({ committed: true } as never);
                    },
                  }),
                  IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
                  Layer.mock(EffectWorker.OrchestrationEffectWorkerV2)({}),
                  Layer.mock(EffectOutbox.EffectOutboxV2)({
                    get: () => Effect.succeedNone,
                    listByCommandId: () =>
                      Effect.succeed(
                        Array.from({ length: priorAttempts }, (_, index) => ({
                          id: `prior-${index}`,
                          attemptCount: 1,
                        })) as never,
                      ),
                    reconcileAfterProcessLoss: Effect.succeed({ requeued: 0, cancelled: 0 }),
                  }),
                ),
              ),
            );
            yield* recovery.reconcile("startup");
            return { committedEvents, writtenResends };
          });

        // First restart: resent via provider-turn.start, not cancelled.
        const first = yield* runRecovery(0);
        expect(first.writtenResends.map((effect) => effect.request)).toEqual([
          { type: "provider-turn.start", runId: writeRunId },
        ]);
        expect(
          first.committedEvents.some(
            (event) =>
              event.type === "run.updated" &&
              (event.payload as { readonly status?: string }).status === "cancelled",
          ),
        ).toBe(false);

        // Past MAX_RESENDS (3): cancelled instead of resending forever.
        const capped = yield* runRecovery(3);
        expect(capped.writtenResends).toEqual([]);
        expect(
          capped.committedEvents.some(
            (event) =>
              event.type === "run.updated" &&
              (event.payload as { readonly status?: string }).status === "cancelled",
          ),
        ).toBe(true);
      }),
  );
});
