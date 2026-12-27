/**
 * Fork: an idle delegated Claude child with an open wait gets one short turn shortly before its
 * 1 h prompt cache expires, so the wait's wake reads the cache instead of writing the whole
 * context again; at most `waitFor.keepCacheWarmPings` in a row. Built like upstream's idle
 * compaction (IdleCompactionService.ts): one in-memory timer per thread, armed at a run's end.
 */
import { CommandId, MessageId, type RunId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { isDelegatedAppThread } from "@t3tools/contracts/orchestrationV2";
import {
  resolveIdleCompaction,
  resolveProjectProviderInstanceEnabled,
} from "@t3tools/contracts/settings";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FiberMap from "effect/FiberMap";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { idleCompactionWindow } from "../orchestration-v2/IdleCompaction.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { forkParked } from "../serverActivation.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { Waits } from "../waits/WaitWorker.ts";
import { admitSend, reasonHere } from "./agentSlotRoutes.ts";

/**
 * Below this a cold re-read costs little more than the turns that would avoid it. A turn costs
 * about a twentieth of the context plus ~1.5k (Opus input units); a rebuild twice the context.
 */
const KEEP_WARM_MIN_CONTEXT_TOKENS = 50_000;
/** Sent this long before the cache expires: time for the session to resume while it is warm. */
export const KEEP_WARM_LEAD_MS = 3 * 60_000;
const KEEP_WARM_MESSAGE_PREFIX = "keep-warm:";
const KEEP_WARM_TEXT =
  "[T3 keep-warm] Nothing to do: your wait is still open. T3 sends this only so your prompt cache " +
  "stays warm until the wait wakes you. Use no tools; reply with one word and end your turn.";

/** One keep-warm turn per completed run, also across duplicate events. */
export const keepWarmIds = (threadId: ThreadId, runId: RunId) => ({
  commandId: CommandId.make(`server:keep-warm:${threadId}:${runId}`),
  messageId: MessageId.make(`${KEEP_WARM_MESSAGE_PREFIX}${threadId}:${runId}`),
});

export const isKeepWarmMessage = (messageId: string) =>
  messageId.startsWith(KEEP_WARM_MESSAGE_PREFIX);

/** What to do for an idle thread now; tests read it. */
export type KeepWarmStep =
  | { readonly type: "skip"; readonly reason: string }
  | { readonly type: "sleep"; readonly untilMs: number }
  | { readonly type: "send" };

/**
 * The decision, from facts read by the worker: `window` is the prompt cache window of the run that
 * just completed (`idleCompactionWindow` with this file's minimum), null when there is none.
 */
export function keepWarmStep(input: {
  readonly maxPings: number;
  readonly pingsInARow: number;
  readonly delegatedChild: boolean;
  readonly openWaits: boolean;
  /** Upstream compacts this thread before the cache expires instead. */
  readonly compactsBeforeExpiry: boolean;
  readonly window: { readonly endMs: number } | null;
  readonly nowMs: number;
}): KeepWarmStep {
  if (input.maxPings <= 0) return { type: "skip", reason: "off" };
  if (!input.delegatedChild) return { type: "skip", reason: "not a delegated child" };
  if (input.pingsInARow >= input.maxPings) return { type: "skip", reason: "enough in a row" };
  if (!input.openWaits) return { type: "skip", reason: "no open wait" };
  if (input.compactsBeforeExpiry) return { type: "skip", reason: "idle compaction" };
  if (input.window === null) return { type: "skip", reason: "no warm cache window" };
  const sendAt = input.window.endMs - KEEP_WARM_LEAD_MS;
  if (input.nowMs < sendAt) return { type: "sleep", untilMs: sendAt };
  // Too late to resume while the cache is warm: the turn would pay the rebuild it is for.
  if (input.nowMs >= input.window.endMs - KEEP_WARM_LEAD_MS / 3) {
    return { type: "skip", reason: "too late" };
  }
  return { type: "send" };
}

const make = Effect.fn("CacheKeepWarm.make")(function* () {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const settings = yield* ServerSettings.ServerSettingsService;
  const waits = yield* Waits;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  // Keep-warm turns in a row per thread; in memory, as the timers are.
  const inARow = new Map<ThreadId, number>();

  const keepWarmWhenDue = Effect.fn("CacheKeepWarm.keepWarmWhenDue")(
    function* (threadId: ThreadId, run: { readonly id: RunId }) {
      while (true) {
        const current = yield* settings.getSettings;
        if (current.waitFor.keepCacheWarmPings <= 0 || !current.waitFor.enabled) return;
        const thread = yield* projections.getThread(threadId);
        const claudeInstance = Object.hasOwn(current.providerInstances, thread.providerInstanceId)
          ? current.providerInstances[thread.providerInstanceId]?.driver === "claudeAgent"
          : thread.providerInstanceId === "claudeAgent";
        if (
          !claudeInstance ||
          !resolveProjectProviderInstanceEnabled(
            current,
            thread.projectId,
            thread.providerInstanceId,
          )
        )
          return;
        const active =
          thread.activeProviderThreadId === null ? [] : [thread.activeProviderThreadId];
        const records = yield* projections.getThreadRecords(
          threadId,
          [
            "runs",
            "messages",
            "providerThreads",
            "providerTurns",
            "runtimeRequests",
            "turnItems",
            "contextTransfers",
          ],
          {
            messageRunIds: [run.id],
            turnItemStatuses: ["pending", "running", "waiting"],
            runStatuses: ["preparing", "starting", "running", "rolled_back"],
            includeLatestRun: true,
            providerThreadIds: active,
            providerTurnThreadIds: active,
            latestProviderTurnUsageOnly: true,
            runtimeRequestStatuses: ["pending"],
            contextTransferStatuses: ["pending"],
          },
        );
        const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
        const window = idleCompactionWindow(records, nowMs, KEEP_WARM_MIN_CONTEXT_TOKENS);
        // A newer run completed since: its own timer decides.
        if (window !== null && window.runId !== run.id) return;
        const openWaits = yield* waits.list({ threadId, projectId: records.thread.projectId }).pipe(
          Effect.map((result) => result.storeError === undefined && result.waits.length > 0),
          Effect.orElseSucceed(() => false),
        );
        const step = keepWarmStep({
          maxPings: current.waitFor.keepCacheWarmPings,
          pingsInARow: inARow.get(threadId) ?? 0,
          delegatedChild: isDelegatedAppThread(records.thread),
          openWaits,
          compactsBeforeExpiry:
            resolveIdleCompaction(current, records.thread.providerInstanceId) ===
              "beforeCacheExpires" && idleCompactionWindow(records, nowMs) !== null,
          window,
          nowMs,
        });
        if (step.type === "skip") return;
        if (step.type === "sleep") {
          yield* Effect.sleep(Duration.millis(step.untilMs - nowMs));
          continue;
        }
        // As idle compaction: the run counts as busy until its turn-end capture commits.
        if (yield* orchestrator.hasUnsettledCheckpointCapture(threadId)) return;
        // A turn of a thread that shows no run takes an agent slot; without one, no turn.
        const slot = yield* admitSend(gate, {
          callerThreadId: null,
          threadId,
          instanceId: records.thread.providerInstanceId,
        });
        if (slot.type === "refuse") {
          yield* Effect.logInfo("cache keep-warm skipped: no agent slot", {
            threadId,
            reason: reasonHere(slot.refusal),
          });
          return;
        }
        const ids = keepWarmIds(threadId, run.id);
        yield* orchestrator
          .dispatch({
            type: "message.dispatch",
            commandId: ids.commandId,
            messageId: ids.messageId,
            threadId,
            text: KEEP_WARM_TEXT,
            attachments: [],
            createdBy: "agent",
            creationSource: "server",
            dispatchMode: { type: "start_immediately" },
          })
          .pipe(Effect.tapError(() => slot.unused()));
        return;
      }
    },
    (effect, threadId) =>
      effect.pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("cache keep-warm skipped", { threadId, cause }),
        ),
      ),
  );

  const start = Effect.fn("CacheKeepWarm.start")(function* () {
    // Keyed by thread: a newer completed run replaces the waiting timer.
    const timers = yield* FiberMap.make<ThreadId>();
    yield* forkParked(
      Stream.runForEach(orchestrator.streamDomainEvents, (event) => {
        if (event.type === "run.created") return FiberMap.remove(timers, event.threadId);
        if (event.type !== "run.updated" || event.payload.status !== "completed")
          return Effect.void;
        const run = event.payload;
        inARow.set(
          event.threadId,
          isKeepWarmMessage(run.userMessageId) ? (inARow.get(event.threadId) ?? 0) + 1 : 0,
        );
        return FiberMap.run(timers, event.threadId, keepWarmWhenDue(event.threadId, run));
      }),
    );
  });
  return { start, keepWarmWhenDue };
});

/** Started with the server's other fork workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(make().pipe(Effect.flatMap((service) => service.start())));
