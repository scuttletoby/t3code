/**
 * Fork: hands a long thread off to a fresh session in the same thread (design 4.4). At each turn end
 * it asks `handoffDecision`, sleeps to the idle window or waits for a busy thread to change, settles
 * (`HANDOFF_SETTLE_MS`, watching the relay's view), then sends one fresh-context message through
 * `dispatchHandoff`, which drops or cancels a late one.
 */
import {
  accountThreadRuleOf,
  CommandId,
  HANDOFF_MAX_TOKENS,
  handoffWhen,
  holdsThreadRole,
  isDelegatedAppThread,
  MessageId,
  type ModelSelection,
  type OrchestrationV2Run,
  type OrchestrationV2TurnItem,
  type ProjectId,
  type ProviderInstanceId,
  type RunId,
  type ThreadId,
  TurnId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Cause from "effect/Cause";
import * as Exit from "effect/Exit";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Fiber from "effect/Fiber";
import * as FiberMap from "effect/FiberMap";
import * as Context from "effect/Context";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schedule from "effect/Schedule";
import * as Stream from "effect/Stream";
import * as KeyedLock from "@t3tools/shared/KeyedLock";
import { latestRootProviderFailure } from "@t3tools/shared/orchestrationV2ThreadError";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";

import { isActiveRun } from "../../orchestration-v2/CommandPolicy.ts";
import * as EffectOutbox from "../../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../../orchestration-v2/ProviderAdapterRegistry.ts";
import * as RuntimeLayer from "../../orchestration-v2/runtimeLayer.ts";
import * as ProviderRegistry from "../../provider/ProviderRegistry.ts";
import { continuationStartRetryDelayMs } from "../../orchestration-v2/RestartBackgroundNote.ts";
import {
  restartContinuationBlocked,
  restartStopRequested,
} from "../../orchestration-v2/RestartContinuation.ts";
import { forkParked } from "../../serverActivation.ts";
import * as ServerSettings from "../../serverSettings.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import * as AccountOrder from "../../usage/accountOrder.ts";
import * as UsagePacer from "../../usage/UsagePacer.ts";
import * as UsageReadingsHistory from "../../usage/UsageReadingsHistory.ts";
import { Waits } from "../../waits/WaitWorker.ts";
import * as ScheduledTaskService from "../../scheduledTasks/ScheduledTaskService.ts";
import {
  type AccountMove,
  accountMoveOf,
  type HandoffAccountInput,
  handoffAccountPlan,
  limitFailureCounts,
} from "./handoffAccount.ts";
import * as HandoffAccountMoves from "./handoffAccountMoves.ts";
import * as CleanPauseWaits from "./cleanPauseWaits.ts";
import { handoffModelPlan, handoffModelPolicyOn } from "./handoffModel.ts";
import {
  HANDOFF_AGENT_MARKER,
  HANDOFF_WRITE_STOP_REASON,
  type HandoffAgentResult,
  handoffAgentReply,
  handoffWriteJoined,
  handoffWriteStopped,
  handoffWriteText,
  handoffWriteTimedOut,
} from "./handoffAgent.ts";
import * as HandoffCommand from "./handoffCommand.ts";
import {
  HANDOFF_IDLE_LEAD_MS,
  type HandoffBlocker,
  type HandoffDecision,
  type HandoffFacts,
  type HandoffReason,
  type HandoffSkipReason,
  type HandoffTrigger,
  handoffAtTurnEnd,
  handoffDecision,
  handoffDueAt,
  handoffHardLine,
  handoffSizeGuard,
  sizeHandoffHolds,
} from "./handoffDecision.ts";
import { leaveLine } from "../agentSlotRoutes.ts";
import {
  type CleanPauseAccounts,
  type CleanPauseHold,
  type CleanPauseToolCall,
  cleanPauseDecision,
  cleanPauseResumeDue,
  cleanPauseResumeMessage,
} from "../cleanPause.ts";
import {
  type CleanPauseGateAnswer,
  type CompactReport,
  registerCleanPauseCheck,
} from "../cleanPauseGate.ts";
import {
  dispatchHandoff,
  dropBehindWrite,
  handoffTakenBack,
  HANDOFF_NOT_SENT_TITLE,
  handoffPlace,
  type HandoffRefused,
  type HandoffWaitsForSlot,
  noticeHandoffNotSent,
  readHandoffRecords,
  readWriteItems,
  resumeBehindStarted,
} from "./handoffDispatch.ts";
import { makeEndBackgroundWork } from "./handoffEndWork.ts";
import {
  backgroundWaits,
  HANDOFF_AGENT_WAIT_MS,
  HANDOFF_LOUD_SUFFIX,
  HANDOFF_MESSAGE_PREFIX,
  HANDOFF_RETRY_SUFFIX,
  HANDOFF_TURN_SUFFIX,
  type HandoffRecords,
  compactAtTokens,
  fullLineOf,
  handoffBehindWrite,
  handoffThreadFacts,
  newestTokenUsage,
  handoffRunRemoved,
  handoffWriteChain,
  handoffWriteIds,
  handoffWriteItems,
  latestStartedRun,
  midTurnFullLine,
  recordsAtRunEnd,
  runUnderWay,
  sessionStartRun,
  threadAvailable,
  parseHandoffMessageId,
  parseHandoffWrite,
  parseHandoffWriteMessageId,
  isHandoffSend,
  cutSendToRepeat,
  withoutQueued,
} from "./handoffFacts.ts";
import * as RecoveryCancels from "./recoveryCancels.ts";
import {
  fitsHandoff,
  HANDOFF_MOVE_NOTES_IN_THREAD,
  HANDOFF_MOVE_RULES,
  HANDOFF_NOTES_IN_THREAD,
  HANDOFF_RULES,
  handoffMessageText,
  needsHandoffHistory,
} from "./handoffMessage.ts";
import { readStateLists } from "../orchestratorState.ts";
import { OrchestratorStateSources } from "../orchestratorStateSources.ts";
import { HANDOFF_SETTLE_CHECK_MS, HANDOFF_SETTLE_MS } from "./handoffQuiet.ts";
import * as ThreadQueueGate from "../threadQueueGate.ts";
import { queuedSenders } from "./handoffNewer.ts";
import { relayShowsFinish } from "./handoffRelayView.ts";
import { readHandoffRuns } from "./handoffRuns.ts";
import {
  endsTheWork,
  handoffChainTakenBack,
  movedRequestMessages,
  movedRequestRuns,
  movedTurnReply,
  recordsAtTurnMove,
  turnMoveRefusal,
} from "./turnMove.ts";
import { makeThreadMcpProfiles } from "../claudeMcpProfile.ts";
import { handoffInstanceBlocked, threadHandoff, threadHandoffSettings } from "./handoffOwner.ts";

/** A turn that could not move is not tried again at each of its tool calls. */
const HANDOFF_MOVE_RETRY = Duration.seconds(15);

/**
 * The moved turn's task stays this run's: a delegated child's parent waits for it (a send of the
 * thread's own continues the task, any other would start a new one), and so does a program that
 * asked for a result in a set shape.
 */
const carriesTask = (threadId: ThreadId, run: OrchestrationV2Run) => ({
  senderThreadId: threadId,
  ...(run.outputSchema === undefined ? {} : { outputSchema: run.outputSchema }),
});

/** Part 3 reads the turn items of this many latest runs; the budget keeps the newest of them. */
const TRANSCRIPT_RUNS = 20;

const isWork = (blocker: HandoffBlocker) => blocker.kind === "background-work";
/** What a handoff's message says it ended when the session gave T3 no list of it. */
const UNNAMED_WORK: HandoffBlocker = {
  kind: "background-work",
  detail: "T3 has no name for (a wakeup the session set, for example)",
};

const CLEAN_PAUSE_RUN: CleanPauseGateAnswer = { kind: "run" };

/** A clean pause check slower than this lets the call run: a pause never rests on no reading. */
const CLEAN_PAUSE_CHECK_TIMEOUT = Duration.seconds(10);

/**
 * How often a `pause` wait reads its account again (a reading or the reset passing resumes it);
 * a wait older than `CLEAN_PAUSE_WAIT_LIMIT` ends without a resume, as its kept record does.
 */
export const CLEAN_PAUSE_WAIT_CHECK = Duration.minutes(5);
const CLEAN_PAUSE_WAIT_LIMIT = Duration.days(7);

/** Added to a held call's refusal: the turn's end is what hands the thread off. */
export const CLEAN_PAUSE_END_TURN =
  "End this turn now with a short note of where the work stands: every further call in it is held too.";

/** A held turn's later calls read no accounts: the kept hold decides them. */
const noAccounts = (selection: ModelSelection): CleanPauseAccounts => ({
  order: undefined,
  selection,
  providers: [],
  stateOf: () => AccountOrder.accountStateOf(undefined),
  blocked: new Set(),
});

/**
 * The idle timers live in memory, so a restart drops them; at start the service sets them again
 * (`rearm`). It reads only the active threads touched this long before the start: a prompt cache
 * lasts from its request, and no provider's lasts longer (Claude's longest is one hour).
 */
const HANDOFF_REARM_LOOKBACK = Duration.hours(1);

/**
 * A thread whose last run is a notes turn this recent still gets its handoff after a restart: its
 * send can wait for a slot for hours, and the server may have been down.
 */
const HANDOFF_REARM_NOTES_LOOKBACK = Duration.hours(24);
/** An older one, up to this, gets no late run but a notice, once. */
const HANDOFF_REARM_NOTICE_LOOKBACK = Duration.days(7);

/** A handoff refused a slot asks again after this (or at the thread's next event). */
export const HANDOFF_SLOT_RETRY = Duration.seconds(5);

/** A send the orchestrator refused, or a failed read, is tried again after this, for `HANDOFF_AGENT_WAIT_MS` in all. */
const HANDOFF_REFUSED_RETRY = Duration.minutes(1);

/**
 * A write turn not ended this long after it was requested (the idle window the agent source starts
 * in) is stopped, and does not count. From its request, so a restart does not give it more time.
 */
export const HANDOFF_WRITE_TIMEOUT = Duration.millis(HANDOFF_IDLE_LEAD_MS.agent);
/** After T3 asked it to stop, how long the wait goes on for the write turn to end. */
export const HANDOFF_WRITE_STOP_WAIT = Duration.minutes(1);
const WRITE_ENDED = new Set(["completed", "interrupted", "failed", "cancelled", "rolled_back"]);
/** A run that ended, for an agent's request: the same ends as a write turn's. */
const RUN_ENDED: ReadonlySet<string> = WRITE_ENDED;
/**
 * A write turn that ended this way may have a restart continuation: upstream cancels a run
 * a restart cut short, and continues again a continuation that failed before its prompt.
 */
const CUT_SHORT = new Set(["cancelled", "failed"]);
/**
 * Upstream's outbox row that starts a run's restart continuation (`Orchestrator.ts`
 * `retryContinuationStart`, `ProviderRuntimeRecoveryService.ts`). Upstream does not export the id:
 * `handoffContinuationRow.test.ts` checks it against upstream's restart writer.
 */
export const continuationEffectId = (runId: string) => `effect:restart-continuation:${runId}`;
/** A handoff's sources' lines are read again after this long: a slot wait, or a slow write turn. */
const HANDOFF_SOURCE_LINES_KEPT = Duration.minutes(5);
/**
 * A continuation that failed before its prompt gets upstream's retry row just after its failure
 * (no thread event marks it): read again this often until it is there.
 */
const CONTINUATION_RECHECK = Duration.seconds(5);

/** The session is at the size backstop. */
const sizeDue = (
  facts: Pick<ReturnType<typeof handoffThreadFacts>, "usedTokens" | "startTokens">,
  sizeTokens: number,
) =>
  facts.usedTokens !== undefined &&
  Number.isFinite(facts.usedTokens) &&
  facts.usedTokens >= handoffDueAt(sizeTokens, facts.startTokens);

/**
 * The write turns' own items left out of part 3: the prompt and the notes are not conversation.
 * A write turn a person steered into keeps that exchange: only its prompt and a marked reply go.
 */
function withoutWriteTurns(
  writes: ReadonlyArray<OrchestrationV2Run>,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
): ReadonlyArray<OrchestrationV2TurnItem> {
  const drop = new Set<string>();
  for (const write of writes) {
    const own = items.filter((item) => item.runId === write.id);
    const joined = handoffWriteJoined(write, own);
    for (const item of own) {
      if (
        !joined ||
        (item.type === "user_message" && item.messageId === write.userMessageId) ||
        (item.type === "assistant_message" && item.text.trim().startsWith(HANDOFF_AGENT_MARKER))
      )
        drop.add(item.id);
    }
  }
  return drop.size === 0 ? items : items.filter((item) => !drop.has(item.id));
}

const hasType = (outcome: unknown): outcome is { readonly type: unknown } =>
  typeof outcome === "object" && outcome !== null && "type" in outcome;
const waitsForSlot = (outcome: unknown): outcome is HandoffWaitsForSlot =>
  hasType(outcome) && outcome.type === "waitsForSlot";
const wasRefused = (outcome: unknown): outcome is HandoffRefused =>
  hasType(outcome) && outcome.type === "refused";

/**
 * The answer to a person's "Hand off now" (design 4.5): `started`, or why not now. `wait` names
 * what the thread waits on; nothing is queued, so a busy thread is asked again once it is quiet.
 */
export type HandoffAskAnswer =
  | { readonly kind: "off" }
  | { readonly kind: "started" }
  | { readonly kind: "skip"; readonly reason: HandoffSkipReason }
  | { readonly kind: "wait"; readonly blockers: ReadonlyArray<HandoffBlocker> };

/**
 * The answer to an agent's `handoff_now` for its own thread: `queued` hands the thread off once the
 * calling turn ends and the thread is quiet; `started` (no turn running) once it is quiet; `skip`
 * and `off` start nothing; `already` (no turn running, a handoff for the last run under way) starts
 * no second one and keeps a person's press waiting out a busy thread.
 */
export type HandoffRequestAnswer =
  | { readonly kind: "off" }
  | { readonly kind: "queued" }
  | { readonly kind: "started" }
  | { readonly kind: "already" }
  | { readonly kind: "skip"; readonly reason: HandoffSkipReason };

/** A thread's handoff for the thread menu and the "handoff waiting on" chip. */
export interface HandoffThreadState {
  /** The thread's resolved mode is `handoff` and it can run. */
  readonly on: boolean;
  /** The last provider turn's size; null when unknown. */
  readonly usedTokens: number | null;
  /** What "Hand off now" would answer now, without starting anything. */
  readonly ask: HandoffAskAnswer;
  /** What a due handoff waits on now; empty when none waits. In memory: a restart clears it. */
  readonly waitingOn: ReadonlyArray<HandoffBlocker>;
}

export const make = Effect.gen(function* () {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;
  const profileFor = yield* makeThreadMcpProfiles;
  const outbox = yield* EffectOutbox.EffectOutboxV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  // A due handoff holds its thread's queue (threadQueueGate.ts); without the gate nothing is held.
  const queueGate = Option.getOrUndefined(
    yield* Effect.serviceOption(ThreadQueueGate.ThreadQueueGate),
  );
  // The account order's paces (handoffAccount.ts); a server without a pacer moves nothing.
  const pacer = yield* Effect.serviceOption(UsagePacer.UsagePacer);
  // The size guard's look at a Read's file size (none: such a Read past the hard line is refused).
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const providerRegistry = yield* ProviderRegistry.ProviderRegistry;
  const commandSource = yield* HandoffCommand.HandoffCommand;
  // Each thread's last move off an account (handoffAccountMoves.ts); the layer gives it, a test
  // without one keeps no moves.
  const accountMoves = yield* Effect.serviceOption(HandoffAccountMoves.HandoffAccountMoves);
  // The clean pause's `pause` waits (cleanPauseWaits.ts); without the store a restart drops them.
  const pauseWaits = yield* Effect.serviceOption(CleanPauseWaits.CleanPauseWaits);
  // Which unstarted sends restart recovery cancelled (recoveryCancels.ts); the layer gives it, a
  // test without one sends none of them again.
  const recoveryCancels = yield* Effect.serviceOption(RecoveryCancels.RecoveryCancels);
  // A handoff that does not go writes a notice on the thread (handoffDispatch.ts); a server without
  // the sink logs only. The thread's open waits go into the handoff message, where waits run.
  const eventSink = yield* Effect.serviceOption(EventSink.EventSinkV2);
  const idAllocator = yield* Effect.serviceOption(IdAllocator.IdAllocatorV2);
  // Ends an old session whose background work a size handoff no longer waits for.
  const endWork = yield* makeEndBackgroundWork;
  const waits = yield* Effect.serviceOption(Waits);
  const scheduled = yield* Effect.serviceOption(ScheduledTaskService.ScheduledTaskService);
  // The `orchestratorState` sources, run again for each handoff (none: no lines).
  const stateSources = yield* Effect.serviceOption(OrchestratorStateSources);
  // Tag the individual wait, since a different loop may take over the same thread.
  const wakes = new Map<ThreadId, Deferred.Deferred<void>>();
  const writeWakes = new WeakSet<Deferred.Deferred<void>>();
  // Completed by a request or run change of any thread (a child's request shows on its parent), so
  // a settle checks the relay's view again at once; replaced each time.
  let anyRequestOrRun = Deferred.makeUnsafe<void>();
  const readRuns = (threadId: ThreadId) =>
    readHandoffRuns(threadId).pipe(
      Effect.provideService(ProjectionStore.ProjectionStoreV2, projections),
    );
  const withStores = <A, E, R>(effect: Effect.Effect<A, E, R>) =>
    effect.pipe(
      Effect.provideService(Orchestrator.OrchestratorV2, orchestrator),
      Effect.provideService(ProjectionStore.ProjectionStoreV2, projections),
      (provided) =>
        Option.isSome(gate)
          ? Effect.provideService(provided, SlotGate.SlotGate, gate.value)
          : provided,
      (provided) =>
        Option.isSome(eventSink)
          ? Effect.provideService(provided, EventSink.EventSinkV2, eventSink.value)
          : provided,
      (provided) =>
        Option.isSome(idAllocator)
          ? Effect.provideService(provided, IdAllocator.IdAllocatorV2, idAllocator.value)
          : provided,
      (provided) =>
        queueGate === undefined
          ? provided
          : Effect.provideService(provided, ThreadQueueGate.ThreadQueueGate, queueGate),
    );
  // Keyed by thread: a newer finished run (or a person's "Hand off now") replaces the waiting one.
  // In memory: a restart drops it.
  const timers = yield* FiberMap.make<ThreadId>();
  // Off the event stream: a dispatch from inside its handler would wait on the stream itself.
  // One per thread: declared here so `dueAtTurnEnd` and `releaseUnlessUnderWay` see retries too.
  const followUps = yield* FiberMap.make<ThreadId>();
  // The failed handoff run each live `followUps` fiber is handling, so a duplicate `run.updated`
  // for the same run does not interrupt an in-flight retry armed by `dueAtTurnEnd`.
  const followUpRun = new Map<ThreadId, RunId>();
  // Per thread, the loop that owns the entry (a replaced loop's late clean-up leaves a newer one):
  // what a due handoff waits on (the chip), and the run a loop is handing off now (settle onward).
  const waitingOn = new Map<
    ThreadId,
    { readonly loop: object; readonly blockers: ReadonlyArray<HandoffBlocker> }
  >();
  const handingOff = new Map<ThreadId, { readonly loop: object; readonly runId: string }>();
  // The run a person's press (or an agent's request) is handing off, from the press until its loop ends.
  // `waits`: a busy thread is waited for, not dropped (an agent asked, first or while a press ran).
  const pressed = new Map<
    ThreadId,
    { readonly loop: object; readonly runId: string; waits: boolean; readonly atMs: number }
  >();
  // The running turn whose agent asked to hand its thread off (`handoff_now`), until that run ends.
  // In memory: a restart drops it.
  const requested = new Map<ThreadId, string>();
  const clearMarks = (threadId: ThreadId, loop: object) => {
    if (waitingOn.get(threadId)?.loop === loop) waitingOn.delete(threadId);
    if (handingOff.get(threadId)?.loop === loop) handingOff.delete(threadId);
  };
  const ownsRun = (threadId: ThreadId, runId: string) =>
    handingOff.get(threadId)?.runId === runId || pressed.get(threadId)?.runId === runId;
  const logSlotWait = (threadId: ThreadId, outcome: HandoffWaitsForSlot) =>
    Effect.logInfo("handoff waits for an agent slot", { threadId, detail: outcome.detail });
  const hasQueuedInteractiveUserSend = (
    runs: ReadonlyArray<OrchestrationV2Run>,
    messages: ReadonlyArray<HandoffRecords["messages"][number]>,
  ) =>
    runs.some((run) => {
      if (run.status !== "queued") return false;
      const message = messages.find((candidate) => candidate.id === run.userMessageId);
      return (
        message !== undefined &&
        message.createdBy === "user" &&
        (message.creationSource === "web" || message.creationSource === "mobile") &&
        message.scheduledTaskId === undefined &&
        message.notification === undefined
      );
    });
  const slotHoldExpired = (slotWaitSinceMs: number, run: OrchestrationV2Run, nowMs: number) =>
    nowMs - slotWaitSinceMs >= HANDOFF_AGENT_WAIT_MS ||
    (run.completedAt !== null &&
      nowMs - DateTime.toEpochMillis(run.completedAt) >= 2 * HANDOFF_AGENT_WAIT_MS);

  /**
   * The account order's plan input (handoffAccount.ts) for the thread; null: no order or no pacer.
   * The plan and the clean pause both read it, so a hold rests on the plan a turn end would make.
   */
  const accountInput = Effect.fn("HandoffService.accountInput")(
    function* (
      current: Effect.Success<typeof serverSettings.getSettings>,
      thread: Effect.Success<ReturnType<typeof projections.getThread>>,
      selection: Effect.Success<ReturnType<typeof projections.getThread>>["modelSelection"],
      limitHit?: { readonly resetAt: string | null },
      options?: { readonly failedHandoffRun?: OrchestrationV2Run | undefined },
    ) {
      if (Option.isNone(pacer)) return null;
      const providers = yield* providerRegistry.getProviders;
      const resolved = AccountOrder.effectiveOrder(current, thread.projectId, providers);
      if (resolved === undefined) return null;
      const { order, automatic } = resolved;
      const ids = [...new Set([thread.modelSelection.instanceId, selection.instanceId, ...order])];
      const states = new Map(
        yield* Effect.forEach(ids, (id) =>
          pacer.value.paceOf(id).pipe(
            Effect.map((pace) =>
              AccountOrder.accountStateOf(pace, {
                allowNoLimits:
                  !automatic ||
                  id === thread.modelSelection.instanceId ||
                  id === selection.instanceId,
              }),
            ),
            Effect.orElseSucceed(() => AccountOrder.accountStateOf(undefined)),
            Effect.map((state) => [id, state] as const),
          ),
        ),
      );
      const blocked = new Set(
        (yield* Effect.forEach(order, (id) =>
          handoffInstanceBlocked(current, thread.projectId, id),
        )).flatMap((one) => (one === null ? [] : [one.instanceId])),
      );
      const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
      let lastMove = Option.isNone(accountMoves) ? null : yield* accountMoves.value.last(thread.id);
      // If this handoff run itself moved onto its account and failed at its usage limit on that
      // first run, do not let that uncompleted move trap `:retry1` on the spent account; still
      // block bouncing back to the account it just left.
      const failedRun = options?.failedHandoffRun;
      if (
        failedRun !== undefined &&
        lastMove !== null &&
        lastMove.to === failedRun.modelSelection.instanceId &&
        Math.abs(DateTime.toEpochMillis(failedRun.requestedAt) - Date.parse(lastMove.at)) <
          5 * 60_000
      ) {
        blocked.add(lastMove.from);
        lastMove = null;
      }
      const input: HandoffAccountInput = {
        order,
        threadInstanceId: thread.modelSelection.instanceId,
        selection,
        providers,
        stateOf: (id) => states.get(id) ?? AccountOrder.accountStateOf(undefined),
        blocked,
        rule: accountThreadRuleOf(current.accountThreadRules, thread.id),
        ...(lastMove === null ? {} : { lastMove: { move: lastMove, nowMs } }),
        threadLimitHit: limitHit !== undefined,
        threadLimitResetAt: limitHit?.resetAt,
      };
      return { input, nowMs };
    },
    (effect) =>
      effect.pipe(
        Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
        Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
      ),
  );

  /**
   * The account order's plan (handoffAccount.ts), read at every step; null: no order or no pacer.
   * A read that fails moves nothing. The last kept move holds the thread until its window resets;
   * `keep` is the move to keep once this plan's handoff is sent.
   */
  const accountPlan = Effect.fn("HandoffService.accountPlan")(
    function* (
      current: Effect.Success<typeof serverSettings.getSettings>,
      thread: Effect.Success<ReturnType<typeof projections.getThread>>,
      selection: Effect.Success<ReturnType<typeof projections.getThread>>["modelSelection"],
      limitHit: { readonly resetAt: string | null } | undefined,
      options?: { readonly failedHandoffRun?: OrchestrationV2Run | undefined },
    ) {
      const read = yield* accountInput(current, thread, selection, limitHit, options);
      if (read === null) return null;
      const plan = handoffAccountPlan(read.input);
      return plan === null ? null : { ...plan, keep: accountMoveOf(read.input, plan, read.nowMs) };
    },
    (effect, _current, thread) =>
      effect.pipe(
        Effect.catchCauseIf(
          (cause) => !Cause.hasInterruptsOnly(cause),
          (cause) =>
            Effect.logWarning("handoff: the account order unread; the new session stays", {
              threadId: thread.id,
              cause: Cause.pretty(cause),
            }).pipe(Effect.as(null)),
        ),
      ),
  );

  // Clean pause (cleanPause.ts): each thread's last hold, in memory. A restart drops it: the held
  // turn has ended by then, and its handoff's message only loses the "Paused before" line.
  const cleanPauseHolds = new Map<ThreadId, CleanPauseHold>();
  // Threads whose held turn ended with no handoff using its hold: their later turns run, with no
  // reading, until the thread hands off. A turn end that waits on a goal or a person never
  // leaves the thread refusing every turn. Memory only, as the holds.
  const cleanPauseUnused = new Set<ThreadId>();

  // `pause` holds whose turn ended: each waits on its own account (`resumeWhenRoom`), one per
  // thread, and is kept in the state folder too, so a restart still resumes the thread.
  const pausedWaits = yield* FiberMap.make<ThreadId>();

  /** The kept record of a `pause` wait goes (resumed, or ended without a resume). */
  const forgetWait = (hold: CleanPauseHold) =>
    Option.isNone(pauseWaits)
      ? Effect.void
      : pauseWaits.value.drop(hold.threadId, hold.id).pipe(
          Effect.catch((issue) =>
            Effect.logWarning("clean pause: the ended wait is still kept; a restart ends it", {
              threadId: hold.threadId,
              issue,
            }),
          ),
        );

  /**
   * The hold of `turnId` ended with no handoff: drop it, and let the thread's later turns run. A
   * `pause` hold's wait ends instead (a Stop, or a newer turn): the thread's next calls are read
   * afresh, so it stays paused while its account is at its limit.
   */
  const dropUnusedHold = (threadId: ThreadId, turnId: string) =>
    Effect.suspend(() => {
      const kept = cleanPauseHolds.get(threadId);
      if (kept === undefined || kept.turnId !== turnId) return Effect.void;
      cleanPauseHolds.delete(threadId);
      if (kept.next === "wait") {
        return FiberMap.remove(pausedWaits, threadId).pipe(
          Effect.andThen(forgetWait(kept)),
          Effect.andThen(
            Effect.logInfo("clean pause: the thread's wait ends with no resume", {
              threadId,
              runId: turnId,
            }),
          ),
        );
      }
      cleanPauseUnused.add(threadId);
      return Effect.logInfo(
        "clean pause: the held turn ended with no handoff; the thread's later turns run",
        { threadId, runId: turnId },
      );
    });

  /**
   * What the clean pause decides for a call, before anything is written; null: the call runs.
   * Reads only: the timeout may stop it anywhere. Settings first, so a thread with handoff off or
   * no order reads nothing more; a hold only where the turn's end hands off (`handoffAtTurnEnd`).
   */
  const cleanPauseDecide = Effect.fn("HandoffService.cleanPauseDecide")(function* (
    threadId: ThreadId,
    tool: CleanPauseToolCall,
  ) {
    const current = yield* serverSettings.getSettings;
    const rule = accountThreadRuleOf(current.accountThreadRules, threadId);
    // A `pause` hold needs no handoff, so an earlier hold that no handoff used does not stop it.
    if (cleanPauseUnused.has(threadId) && rule !== "pause") return null;
    const thread = yield* projections.getThread(threadId);
    let kept = cleanPauseHolds.get(threadId);
    if (kept === undefined) {
      if (threadHandoffSettings(current, thread.projectId, threadId).mode !== "handoff")
        return null;
      if (Option.isNone(pacer)) return null;
      const order = AccountOrder.effectiveOrder(
        current,
        thread.projectId,
        yield* providerRegistry.getProviders,
      );
      if (order === undefined) return null;
    }
    const runs = yield* readRuns(threadId);
    const run = runUnderWay(runs);
    if (run === undefined || handoffWriteChain(threadId, run, runs) !== null) return null;
    const turnId = TurnId.make(run.id);
    // A hold of an earlier turn that no handoff used (its turn end missed, a restart of the loop).
    if (kept !== undefined && kept.turnId !== turnId) {
      // The handoff's own new session: its send drops the hold.
      const handoffSend = parseHandoffMessageId(threadId, run.userMessageId) !== null;
      if (!handoffSend) yield* dropUnusedHold(threadId, kept.turnId);
      // A `pause` wait that a newer turn ended: that turn's calls are read afresh.
      if (handoffSend || kept.next !== "wait") return null;
      kept = undefined;
    }
    // A held turn stays held for its later calls, whatever the order or the handoff reads now.
    const input = {
      threadId,
      turnId,
      instanceId: thread.modelSelection.instanceId,
      rule,
      accounts: noAccounts(thread.modelSelection),
      tool,
      hold: kept,
      now: DateTime.formatIso(yield* DateTime.now),
    };
    if (kept !== undefined) return { input, decision: cleanPauseDecision(input) };
    const { blocked, ...resolved } = yield* threadHandoff(current, thread, profileFor).pipe(
      Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
      Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
    );
    if (resolved.mode !== "handoff" || blocked !== null) return null;
    const read = yield* accountInput(
      current,
      thread,
      resolved.settings.modelSelection ?? thread.modelSelection,
    );
    if (read === null) return null;
    const { threadInstanceId: _threadInstanceId, ...accounts } = read.input;
    const decided = {
      input: { ...input, accounts },
      decision: cleanPauseDecision({ ...input, accounts }),
    };
    if (decided.decision.kind === "run") return null;
    // A `pause` hold needs no handoff: its turn's end waits on the account (`resumeWhenRoom`).
    if (decided.decision.hold.next === "wait") return decided;
    // Only a turn whose end hands off is held: the turn end's own rule, as if it ended now.
    // With a queue gate, queued follow-ups wait behind a due handoff, so strip them here too.
    const records = yield* withStores(readHandoffRecords(threadId));
    const atEnd = handoffAtTurnEnd({
      ...(yield* factsFor(
        recordsAtRunEnd(queueGate === undefined ? records : withoutQueued(records), run.id),
      )),
      runId: run.id,
      threadId,
      mode: resolved.mode,
      source: resolved.settings.source,
      sizeTokens: resolved.settings.sizeTokens,
      idleTokens: resolved.settings.idleTokens,
      refuseMarginTokens: resolved.settings.refuseMarginTokens,
      accountDue: decided.decision.hold.next === "move",
      nowMs: read.nowMs,
    });
    return atEnd.kind === "handoff" ? decided : null;
  });

  /**
   * Before a Claude tool call starts (cleanPauseGate.ts): whether it runs or is held, by the
   * thread's rule (`accountThreadRules`: `follow` moves, `pause` waits, `pin` runs). A check that
   * fails or times out lets the call run; the hold is written only after the timeout, so a call
   * that ran is never kept as held.
   */
  const cleanPause = Effect.fn("HandoffService.cleanPause")(function* (
    threadId: ThreadId,
    tool: CleanPauseToolCall,
  ) {
    const decided = yield* cleanPauseDecide(threadId, tool).pipe(
      Effect.timeout(CLEAN_PAUSE_CHECK_TIMEOUT),
      Effect.catchCauseIf(
        (cause) => !Cause.hasInterruptsOnly(cause),
        (cause) =>
          Effect.logWarning("clean pause unread; the tool call runs", {
            threadId,
            cause: Cause.pretty(cause),
          }).pipe(Effect.as(null)),
      ),
    );
    if (decided === null) return CLEAN_PAUSE_RUN;
    let decision = decided.decision;
    // Another call of the thread wrote or dropped its hold meanwhile: decide on what is kept now.
    const latest = cleanPauseHolds.get(threadId);
    if (latest !== decided.input.hold) {
      if (latest?.turnId === decided.input.turnId) {
        decision = cleanPauseDecision({ ...decided.input, hold: latest });
      } else if (decided.input.hold !== undefined) {
        return CLEAN_PAUSE_RUN;
      }
    }
    if (decision.kind === "run") return CLEAN_PAUSE_RUN;
    if (decision.write) {
      if (decision.hold.alsoHeld.length === 0) {
        yield* Effect.logInfo("clean pause holds the thread's tool call", {
          threadId,
          runId: decision.hold.turnId,
          tool: tool.name,
          reason: decision.hold.reason,
        });
      }
      cleanPauseHolds.set(threadId, decision.hold);
    }
    return {
      kind: "hold",
      refusal: `${decision.refusal} ${CLEAN_PAUSE_END_TURN}`,
    } satisfies CleanPauseGateAnswer;
  });

  /** A `pause` wait ends with no resume: its hold and its kept record go. */
  const waitEnded = Effect.fn("HandoffService.waitEnded")(function* (
    hold: CleanPauseHold,
    why: string,
  ) {
    if (cleanPauseHolds.get(hold.threadId) === hold) cleanPauseHolds.delete(hold.threadId);
    yield* forgetWait(hold);
    yield* Effect.logInfo("clean pause: the thread's wait ends with no resume", {
      threadId: hold.threadId,
      runId: hold.turnId,
      why,
    });
    return "ended" as const;
  });

  /**
   * One look at a `pause` wait: `wait` on (at its limit, snoozed), else the thread's next turn
   * starts on its account. The hold goes before the send, so that turn's calls are read afresh.
   */
  const resumeIfDue = Effect.fn("HandoffService.resumeIfDue")(function* (hold: CleanPauseHold) {
    const threadId = hold.threadId;
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    if (cleanPauseHolds.get(threadId) !== hold) return yield* waitEnded(hold, "its hold went");
    const heldMs = Date.parse(hold.heldAt);
    if (!(nowMs - heldMs < Duration.toMillis(CLEAN_PAUSE_WAIT_LIMIT))) {
      return yield* waitEnded(hold, "it waited a week");
    }
    const current = yield* serverSettings.getSettings;
    // The account the resume would run on: a person may have switched it since the hold.
    const runsOn = (yield* projections.getThread(threadId)).modelSelection.instanceId;
    const state = Option.isNone(pacer)
      ? AccountOrder.accountStateOf(undefined)
      : yield* pacer.value.paceOf(runsOn).pipe(
          Effect.map(AccountOrder.accountStateOf),
          Effect.orElseSucceed(() => AccountOrder.accountStateOf(undefined)),
        );
    // Read last, right before the send: this send skips `dispatchHandoff` and its checks, and the
    // orchestrator takes a plain message on an archived thread and un-settles or wakes the others.
    const { thread, runs } = yield* projections.getThreadRecords(threadId, ["runs"]);
    if (!threadAvailable(thread)) {
      return yield* waitEnded(hold, "the thread was archived or deleted");
    }
    if (thread.settledOverride === "settled") {
      return yield* waitEnded(hold, "the thread was settled");
    }
    const latest = latestStartedRun(runs);
    if (runs.some(isActiveRun) || latest === undefined || TurnId.make(latest.id) !== hold.turnId) {
      return yield* waitEnded(hold, "a newer turn started");
    }
    if (thread.snoozedUntil != null && DateTime.toEpochMillis(thread.snoozedUntil) > nowMs) {
      return "wait" as const;
    }
    // Upstream's own resume is armed for the held turn, which failed at the limit: it sends, and
    // its turn ends this wait.
    if (thread.limitRecovery?.autoResume === true && thread.limitRecovery.runId === latest.id) {
      return "wait" as const;
    }
    // A rule no longer `pause` ends the wait at once: the order decides the next turn's calls.
    const stillPause = accountThreadRuleOf(current.accountThreadRules, threadId) === "pause";
    // The hold's reset is its own account's; another one only has to be not at its limit.
    const due =
      runsOn === hold.instanceId ? cleanPauseResumeDue(hold, state, nowMs) : state.kind !== "spent";
    if (stillPause && !due) return "wait" as const;
    cleanPauseHolds.delete(threadId);
    const send = (again = "") =>
      orchestrator.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(`server:clean-pause-resume:${threadId}:${hold.turnId}${again}`),
        messageId: MessageId.make(`clean-pause-resume:${threadId}:${hold.turnId}`),
        threadId,
        text: cleanPauseResumeMessage(hold, { runsOn, state }),
        attachments: [],
        createdBy: "agent",
        creationSource: "server",
        dispatchMode: { type: "start_immediately" },
      });
    yield* send().pipe(
      // Upstream answers every repeat of a refused command id with that refusal. A refused command
      // made nothing, so a later look's try goes under an id of its own, as a handoff's does.
      Effect.catchTags({
        OrchestratorCommandPreviouslyRejectedError: () => send(`:${nowMs}`),
      }),
      Effect.tapError(() => Effect.sync(() => cleanPauseHolds.set(threadId, hold))),
    );
    yield* forgetWait(hold);
    yield* Effect.logInfo("clean pause: the waiting thread resumes on its account", {
      threadId,
      runId: hold.turnId,
      account: runsOn,
    });
    return "resumed" as const;
  });

  /** A `pause` wait: looks every `CLEAN_PAUSE_WAIT_CHECK` until it resumes or ends. */
  const resumeWhenRoom = Effect.fn("HandoffService.resumeWhenRoom")(function* (
    hold: CleanPauseHold,
  ) {
    while (true) {
      const outcome = yield* resumeIfDue(hold).pipe(
        Effect.catchCauseIf(
          (cause) => !Cause.hasInterruptsOnly(cause),
          (cause) =>
            Effect.logWarning("clean pause: the wait was not read; it looks again later", {
              threadId: hold.threadId,
              cause: Cause.pretty(cause),
            }).pipe(Effect.as("wait" as const)),
        ),
      );
      if (outcome !== "wait") return;
      yield* Effect.sleep(CLEAN_PAUSE_WAIT_CHECK);
    }
  });

  /** The held turn of a `pause` hold ended: its thread waits, kept for a restart too. */
  const armWait = Effect.fn("HandoffService.armWait")(function* (hold: CleanPauseHold) {
    yield* Effect.logInfo("clean pause: the thread waits until its account has room", {
      threadId: hold.threadId,
      runId: hold.turnId,
      account: hold.instanceId,
      until: hold.until,
    });
    if (Option.isSome(pauseWaits)) {
      yield* pauseWaits.value.keep(hold).pipe(
        Effect.catch((issue) =>
          Effect.logWarning("clean pause: the wait is not kept; a restart drops it", {
            threadId: hold.threadId,
            issue,
          }),
        ),
      );
    }
    yield* FiberMap.run(pausedWaits, hold.threadId, resumeWhenRoom(hold));
  });

  // When a due size handoff first waited for each background task of a thread. Kept
  // over later turns, so a monitor that wakes the agent again and again does not restart its wait.
  // In memory; a task it has not seen yet waits from the thread's last turn end, a stored time, so a
  // restart gives the work no more time.
  const waitedSince = new Map<ThreadId, ReadonlyMap<string, number>>();

  /** Until when a due size handoff waits for the thread's background work. */
  const backgroundWait = (records: HandoffRecords, nowMs: number) => {
    const known = waitedSince.get(records.thread.id);
    const tasks = backgroundWaits(records);
    const lastEnd = latestStartedRun(withoutQueued(records).runs)?.completedAt ?? null;
    const quietSinceMs =
      lastEnd === null ? nowMs : Math.min(nowMs, DateTime.toEpochMillis(lastEnd));
    const since = new Map(tasks.map(({ taskId }) => [taskId, known?.get(taskId) ?? quietSinceMs]));
    return {
      since,
      untilMs:
        tasks.length === 0
          ? undefined
          : Math.max(...tasks.map(({ taskId, waitMs }) => (since.get(taskId) ?? nowMs) + waitMs)),
    };
  };

  /**
   * Which blockers still hold a size handoff as `records` read now (`sizeHandoffHolds`), and the
   * ones it goes past. The write turn's and the send's own checks use it, so what the decision went
   * past does not drop them. `byWork`: background work is all that holds it. `pastWork`: a handoff
   * already in the queue cannot wait for background work, so it goes past it.
   */
  const sizeHolds = (
    records: HandoffRecords,
    refuseMarginTokens: number | undefined,
    nowMs: number,
    pastWork = false,
  ) => {
    const facts = handoffThreadFacts(records);
    const wait = backgroundWait(records, nowMs);
    const hold = {
      usedTokens: facts.usedTokens ?? 0,
      hardLine: handoffHardLine(facts.compactAtTokens, refuseMarginTokens),
      nowMs,
      backgroundUntilMs: wait.untilMs,
    };
    const holds = (blocker: HandoffBlocker) =>
      !(pastWork && isWork(blocker)) && sizeHandoffHolds(blocker, hold);
    const holding = facts.blockers.filter(holds);
    return {
      holds,
      passed: facts.blockers.filter((blocker) => !holds(blocker)),
      byWork: holding.length > 0 && holding.every((blocker) => blocker.kind === "background-work"),
      wait,
    };
  };

  // Automatic turn ends share the same session and would otherwise spend another notes turn.
  // Read its durable notice once after a restart. A manual handoff can still start a new session.
  const tooLargeNotice = "Handoff not sent: the message exceeds the input limit.";
  type Session = HandoffRecords["thread"]["activeProviderThreadId"];
  const sizeRefusals = new Map<ThreadId, { session: Session; refused: boolean }>();
  const sizeRefused = Effect.fn("HandoffService.sizeRefused")(function* (records: HandoffRecords) {
    const { id, activeProviderThreadId: session } = records.thread;
    const known = sizeRefusals.get(id);
    if (known?.session === session) return known.refused;
    if (Option.isNone(eventSink) || session === null) return false;
    const { turnItems } = yield* projections.getThreadRecords(id, ["turnItems"], {
      turnItemTypes: ["system_notice"],
    });
    const refused = turnItems.some(
      (item) =>
        item.type === "system_notice" &&
        item.title === HANDOFF_NOT_SENT_TITLE &&
        item.providerThreadId === session &&
        item.message.startsWith(tooLargeNotice),
    );
    if (sizeRefusals.get(id) === known) sizeRefusals.set(id, { session, refused });
    return refused;
  });

  // Since when the orchestrator refuses the handoff of a thread's run (`tryRefusedAgain`).
  const refusedSince = new Map<ThreadId, { readonly runId: string; readonly sinceMs: number }>();
  const refusedTooLong = (threadId: ThreadId, run: OrchestrationV2Run, nowMs: number) => {
    const refused = refusedSince.get(threadId);
    if (refused?.runId !== run.id) return false;
    if (nowMs - refused.sinceMs >= HANDOFF_AGENT_WAIT_MS) return true;
    // While holding the queue, also count from the run's stored end so a restart does not delay
    // `unnamedWork`/`endOldWork` past `refusedPastEnd`.
    return (
      queueGate?.isHeld(threadId) === true &&
      run.completedAt !== null &&
      nowMs - DateTime.toEpochMillis(run.completedAt) >= HANDOFF_AGENT_WAIT_MS
    );
  };
  // The background work ended for a run's handoff that was then refused: its next try still names
  // it, another run's does not.
  const endedWork = new Map<
    ThreadId,
    { readonly runId: string; readonly blocker: HandoffBlocker }
  >();

  /**
   * After a refused send: pauses, then true to decide and send again. Refused for
   * `HANDOFF_AGENT_WAIT_MS`: false, with a notice on the thread. A non-size handoff cannot end
   * background work, so it releases any queue hold on refusal rather than freezing the thread.
   */
  const tryRefusedAgain = Effect.fn("HandoffService.tryRefusedAgain")(function* (
    threadId: ThreadId,
    run: OrchestrationV2Run,
    messageId: string,
    refused: HandoffRefused,
    options: {
      readonly session: Session;
      readonly pause?: Effect.Effect<void>;
      /** Size handoffs can end unnamed background work after waiting; others cannot. */
      readonly canEndWork?: boolean;
      readonly heldFor?: RunId | undefined;
      readonly settles?: RunId | undefined;
      readonly onReleaseQueue?: () => void;
    },
  ) {
    const tooLarge = /^Message exceeds [0-9,]+ characters after expanding quotes/.test(
      refused.detail,
    );
    const pause = options?.pause ?? Effect.sleep(HANDOFF_REFUSED_RETRY);
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    const seenBefore = refusedSince.get(threadId)?.runId === run.id;
    // After a restart past the wait window, give a size handoff one shot to call `endOldWork` for
    // unnamed background work before `refusedPastEnd` gives up.
    if (!tooLarge && !seenBefore && options?.canEndWork === true && !refused.endedWork) {
      refusedSince.set(threadId, { runId: run.id, sinceMs: nowMs });
      yield* Effect.logWarning("handoff refused; it is tried again", {
        threadId,
        runId: run.id,
        detail: refused.detail,
      });
      if (refusedTooLong(threadId, run, nowMs)) return true;
      yield* pause;
      return true;
    }
    // While it holds the queue, also counted from the run's stored end, so a restart gives it no
    // more time: its longest background wait, then the refusal time.
    const refusedPastEnd =
      queueGate?.isHeld(threadId) === true &&
      run.completedAt !== null &&
      nowMs - DateTime.toEpochMillis(run.completedAt) >= 2 * HANDOFF_AGENT_WAIT_MS;
    if (tooLarge || refusedPastEnd || refusedTooLong(threadId, run, nowMs)) {
      if (tooLarge) sizeRefusals.set(threadId, { session: options.session, refused: true });
      refusedSince.delete(threadId);
      endedWork.delete(threadId);
      waitedSince.delete(threadId);
      yield* withStores(
        noticeHandoffNotSent({
          threadId,
          messageId,
          runId: run.id,
          ...(tooLarge && { providerThreadId: options.session }),
          message: tooLarge
            ? `${tooLargeNotice} This session continues. Automatic handoffs are paused for this session. Use Hand off now to try again.`
            : `Handoff not sent: T3 refused it for ${HANDOFF_AGENT_WAIT_MS / 60_000} minutes (${refused.detail}). This session carries on; the next turn end decides again.`,
        }),
      );
      return false;
    }
    if (!seenBefore) {
      refusedSince.set(threadId, { runId: run.id, sinceMs: nowMs });
      yield* Effect.logWarning("handoff refused; it is tried again", {
        threadId,
        runId: run.id,
        detail: refused.detail,
      });
    }
    if (options?.canEndWork !== true && queueGate?.isHeld(threadId) === true) {
      options?.onReleaseQueue?.();
      yield* queueGate.release(threadId, {
        heldFor: options?.heldFor ?? (run.id as RunId),
        settles: options?.settles,
      });
    }
    yield* pause;
    return true;
  });

  // The session whose turn end hands off for size, as the guard last read it: a later read that
  // fails past the hard line refuses only there, never on a thread that would not hand off.
  const handsOffAtEnd = new Map<ThreadId, string | null>();
  // Threads whose size the guard could not read, logged once until it reads again.
  const sizeUnknownLogged = new Set<ThreadId>();
  // First measured size of each fresh session (`providerThreadId`), before later model steps inside
  // the handoff run overwrite its single `providerTurn` in place.
  const MAX_TRACKED_SESSIONS = 512;
  const sessionStartTokens = new Map<string, number>();
  const sessionStartResolved = new Set<string>();
  const noteSessionStartTokens = (
    providerThreadId: string | null | undefined,
    usedTokens: number | undefined,
  ) => {
    if (providerThreadId == null || usedTokens === undefined || !Number.isFinite(usedTokens)) {
      return;
    }
    const existing = sessionStartTokens.get(providerThreadId);
    if (existing !== undefined && existing <= usedTokens) return;
    sessionStartTokens.delete(providerThreadId);
    sessionStartTokens.set(providerThreadId, usedTokens);
    for (const oldest of sessionStartTokens.keys()) {
      if (sessionStartTokens.size <= MAX_TRACKED_SESSIONS) break;
      sessionStartTokens.delete(oldest);
      sessionStartResolved.delete(oldest);
    }
  };
  const factsFor = Effect.fn("HandoffService.factsFor")(function* (records: HandoffRecords) {
    const facts = handoffThreadFacts(records);
    const active = records.thread.activeProviderThreadId;
    if (active === null || sessionStartRun(records.runs)?.providerThreadId !== active) {
      return facts;
    }
    let recorded = sessionStartTokens.get(active);
    if (
      !sessionStartResolved.has(active) &&
      facts.startTokens !== undefined &&
      facts.usedTokens !== undefined &&
      facts.startTokens >= facts.usedTokens &&
      (recorded === undefined || recorded >= facts.usedTokens) &&
      typeof orchestrator.streamStoredEventsFrom === "function"
    ) {
      // After a restart the handoff run's providerTurn holds only its latest size: read its first
      // stored one once per session. Only what is stored now: an open read follows live events, so
      // with no stored size it would hold the caller (a send's dispatch) until the thread's next
      // event, on an idle thread forever.
      const first = yield* Stream.unwrap(
        Effect.map(orchestrator.getThreadEventSequence(records.thread.id), (throughSequence) =>
          orchestrator.streamStoredEventsFrom({
            threadId: records.thread.id,
            afterSequence: 0,
            throughSequence,
            eventType: "provider-turn.updated",
          }),
        ),
      ).pipe(
        Stream.filter(
          ({ event }) =>
            event.type === "provider-turn.updated" &&
            event.payload.providerThreadId === active &&
            event.payload.tokenUsage !== undefined &&
            Number.isFinite(event.payload.tokenUsage.usedTokens),
        ),
        Stream.runHead,
        Effect.map(
          Option.map(({ event }) =>
            event.type === "provider-turn.updated"
              ? event.payload.tokenUsage?.usedTokens
              : undefined,
          ),
        ),
        Effect.catchCauseIf(
          (cause) => !Cause.hasInterruptsOnly(cause),
          () => Effect.succeed(Option.none<number | undefined>()),
        ),
      );
      const found = Option.getOrUndefined(first);
      sessionStartResolved.add(active);
      recorded =
        found !== undefined && Number.isFinite(found) ? found : (recorded ?? facts.startTokens);
      noteSessionStartTokens(active, recorded);
    }
    if (recorded === undefined) return facts;
    return facts.startTokens === undefined || recorded < facts.startTokens
      ? { ...facts, startTokens: recorded }
      : facts;
  });

  /** The active session's newest size, from its one row. */
  const activeUsage = Effect.fn("HandoffService.activeUsage")(function* (thread: {
    readonly id: ThreadId;
    readonly activeProviderThreadId: HandoffRecords["thread"]["activeProviderThreadId"];
  }) {
    const active = thread.activeProviderThreadId;
    if (active === null) return undefined;
    const { providerTurns } = yield* projections.getThreadRecords(thread.id, ["providerTurns"], {
      providerTurnThreadIds: [active],
      latestProviderTurnUsageOnly: true,
    });
    return newestTokenUsage(providerTurns, active);
  });

  /**
   * The size guard's cheap read (issue 877), on every Claude tool call of a handoff thread: its
   * settings, its row and one size row. Null: not a handoff thread, or the size is not known.
   */
  const sizeReading = Effect.fn("HandoffService.sizeReading")(function* (threadId: ThreadId) {
    const current = yield* serverSettings.getSettings;
    const thread = yield* projections.getThread(threadId);
    // Elsewhere compaction is the plan, and a refusal would strand the turn.
    const resolved = threadHandoffSettings(current, thread.projectId, threadId);
    const when = handoffWhen(resolved.mode);
    if (when === "never") return null;
    const usage = yield* activeUsage(thread);
    const full = when === "full" ? midTurnFullLine(usage) : undefined;
    if (when === "full" && full === undefined) return null;
    if (usage === undefined || !Number.isFinite(usage.usedTokens)) {
      if (!sizeUnknownLogged.has(threadId)) {
        sizeUnknownLogged.add(threadId);
        yield* Effect.logInfo("handoff size guard: size unknown; tool calls run", { threadId });
      }
      return null;
    }
    sizeUnknownLogged.delete(threadId);
    return {
      current,
      thread,
      /** An ordinary thread: its turn moves (`moveTurn`) where a handoff thread's is cut short. */
      moves: full !== undefined,
      settings:
        full === undefined ? resolved.settings : { ...resolved.settings, sizeTokens: full.at },
      usedTokens: usage.usedTokens,
      compactAt: compactAtTokens(usage),
      hardLine: handoffHardLine(compactAtTokens(usage), resolved.settings.refuseMarginTokens),
    };
  });

  /**
   * Past the size backstop: the guard's answer where the turn's end hands off for size (the same
   * rule, as if the turn ended now), at once or after a limited wait for background work. A thread
   * whose handoff waits on anything else or cannot run is never refused. Null: the call runs.
   */
  const sizeGuardDecide = Effect.fn("HandoffService.sizeGuardDecide")(function* (
    threadId: ThreadId,
    reading: NonNullable<Effect.Success<ReturnType<typeof sizeReading>>>,
    tool: CleanPauseToolCall,
    readPath: string | undefined,
    startsBackground: boolean,
  ) {
    const { blocked } = yield* threadHandoff(reading.current, reading.thread, profileFor).pipe(
      Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
      Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
    );
    if (blocked !== null) return null;
    const records = yield* withStores(readHandoffRecords(threadId));
    const run = runUnderWay(records.runs);
    if (run === undefined) return null;
    // With a queue gate, queued follow-ups wait behind a due size handoff, so they never shut off
    // the size guard for the running turn.
    const atEndRecords = recordsAtRunEnd(
      queueGate === undefined ? records : withoutQueued(records),
      run.id,
    );
    const facts = yield* factsFor(atEndRecords);
    const writeChain = handoffWriteChain(threadId, run, records.runs);
    let handsOff: boolean;
    if (writeChain !== null) {
      // A write turn is already part of an in-progress handoff (often with the handoff run queued
      // behind it): protect it from background work and tools past the hard line unless a person
      // took the write turn back.
      const writeItems = handoffWriteItems(writeChain.chain, records.turnItems);
      handsOff =
        threadAvailable(records.thread) &&
        !handoffChainTakenBack(writeChain, writeItems) &&
        facts.usedTokens !== undefined &&
        facts.usedTokens >= reading.settings.sizeTokens;
    } else {
      const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
      const atEnd = handoffAtTurnEnd({
        ...facts,
        runId: run.id,
        threadId,
        mode: "handoff",
        source: reading.settings.source,
        sizeTokens: reading.settings.sizeTokens,
        idleTokens: reading.settings.idleTokens,
        refuseMarginTokens: reading.settings.refuseMarginTokens,
        backgroundUntilMs: backgroundWait(atEndRecords, nowMs).untilMs,
        nowMs,
      });
      handsOff = atEnd.kind === "handoff" || (atEnd.kind === "wait" && atEnd.untilMs !== undefined);
    }
    if (!handsOff || facts.usedTokens === undefined) return null;
    const hardLine = handoffHardLine(facts.compactAtTokens, reading.settings.refuseMarginTokens);
    const pastLine = hardLine !== undefined && facts.usedTokens >= hardLine;
    // A file that cannot be read counts as big: its Read is refused past the line.
    const readBytes =
      pastLine && tool.name === "Read" && readPath !== undefined
        ? Option.isNone(fileSystem)
          ? undefined
          : yield* fileSystem.value.stat(readPath).pipe(
              Effect.map((stats) => Number(stats.size)),
              Effect.orElseSucceed(() => undefined),
            )
        : undefined;
    return handoffSizeGuard({
      usedTokens: facts.usedTokens,
      hardLine,
      tool: { name: tool.name, readBytes, startsBackground },
    });
  });

  /**
   * A Claude tool call of a thread past its size backstop (issue 877): a wrap-up note, or a refusal
   * (past the hard line, or new background work) so the turn ends and hands off before Claude
   * compacts it. Reads only. An unread size runs the call (logged); so does a failed read where it
   * would refuse, unless this session's last read said it hands off.
   */
  const sizeGuard = Effect.fn("HandoffService.sizeGuard")(function* (
    threadId: ThreadId,
    tool: CleanPauseToolCall,
    readPath: string | undefined,
    startsBackground = false,
  ) {
    const unread = <E>(cause: Cause.Cause<E>) =>
      Effect.logWarning("handoff size guard unread; the tool call runs", {
        threadId,
        cause: Cause.pretty(cause),
      }).pipe(Effect.as(null));
    const reading = yield* sizeReading(threadId).pipe(
      Effect.timeout(CLEAN_PAUSE_CHECK_TIMEOUT),
      Effect.catchCauseIf((cause) => !Cause.hasInterruptsOnly(cause), unread),
    );
    // Most calls end here: a size under the backstop is never due.
    if (reading === null || reading.usedTokens < reading.settings.sizeTokens) {
      return CLEAN_PAUSE_RUN;
    }
    if (reading.moves) {
      const move = yield* moveTurn(threadId, reading, tool).pipe(
        Effect.catchCauseIf((cause) => !Cause.hasInterruptsOnly(cause), unread),
      );
      if (move !== "write-turn") return move ?? CLEAN_PAUSE_RUN;
    }
    const session = reading.thread.activeProviderThreadId;
    const guard = yield* sizeGuardDecide(threadId, reading, tool, readPath, startsBackground).pipe(
      Effect.timeout(CLEAN_PAUSE_CHECK_TIMEOUT),
      Effect.tap((decided) =>
        Effect.sync(() =>
          decided === null ? handsOffAtEnd.delete(threadId) : handsOffAtEnd.set(threadId, session),
        ),
      ),
      Effect.catchCauseIf(
        (cause) => !Cause.hasInterruptsOnly(cause),
        (cause) =>
          (startsBackground ||
            (reading.hardLine !== undefined && reading.usedTokens >= reading.hardLine)) &&
          handsOffAtEnd.has(threadId) &&
          handsOffAtEnd.get(threadId) === session
            ? Effect.logWarning("handoff size guard unread where it refuses; the call is refused", {
                threadId,
                cause: Cause.pretty(cause),
              }).pipe(
                Effect.as(
                  handoffSizeGuard({
                    usedTokens: reading.usedTokens,
                    hardLine: reading.hardLine,
                    tool: { name: tool.name, startsBackground },
                  }),
                ),
              )
            : unread(cause),
      ),
    );
    if (guard === null) return CLEAN_PAUSE_RUN;
    if (guard.kind === "note") return { kind: "note", note: guard.text } as const;
    yield* Effect.logInfo("handoff size guard refuses a tool call", {
      threadId,
      tool: tool.name,
      startsBackground,
      usedTokens: reading.usedTokens,
    });
    return { kind: "hold", refusal: guard.text } as const;
  });

  /**
   * Claude compacts a thread's session (its PreCompact hook): in a handoff thread that is a slip the
   * handoff should have prevented (issue 877), so it is logged as an error for the machine's alerts.
   * A person's `/compact` is only noted.
   */
  const compacted = Effect.fn("HandoffService.compacted")(function* (
    threadId: ThreadId,
    trigger: string,
  ) {
    const current = yield* serverSettings.getSettings;
    const thread = yield* projections.getThread(threadId);
    const resolved = threadHandoffSettings(current, thread.projectId, threadId);
    if (resolved.mode !== "handoff") return;
    const reading = yield* sizeReading(threadId);
    // The compacted session carries on: a later size handoff waits for its work afresh.
    waitedSince.delete(threadId);
    const fields = {
      threadId,
      trigger,
      role: holdsThreadRole(current.threadRoles, thread, current.assistant.enabled),
      usedTokens: reading?.usedTokens,
      sizeTokens: resolved.settings.sizeTokens,
    };
    yield* trigger === "auto"
      ? Effect.logError("handoff thread compacted: Claude compacted it before its handoff", fields)
      : Effect.logInfo("handoff thread compacted on request", fields);
  });

  /** The "Paused before tool X" line for the handoff that moves a held turn's thread. */
  const cleanPauseLine = (hold: CleanPauseHold, runsOn: ProviderInstanceId) =>
    (Option.isNone(pacer)
      ? Effect.succeed(AccountOrder.accountStateOf(undefined))
      : pacer.value.paceOf(runsOn).pipe(
          Effect.map(AccountOrder.accountStateOf),
          Effect.orElseSucceed(() => AccountOrder.accountStateOf(undefined)),
        )
    ).pipe(Effect.map((state) => cleanPauseResumeMessage(hold, { runsOn, state })));

  /**
   * The thread's latest run, when it failed at its account's usage limit (its root error's class,
   * as upstream's limit recovery reads it) and the error's reset time, when it gives one, has not
   * passed (`limitFailureCounts`); undefined for any other run or none.
   */
  const lastRunLimitHit = Effect.fn("HandoffService.lastRunLimitHit")(function* (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const latest = latestStartedRun(runs);
    if (latest?.status !== "failed") return undefined;
    const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
      turnItemRunIds: [latest.id],
      turnItemTypes: ["error"],
    });
    const failure = latestRootProviderFailure(latest, turnItems);
    if (failure?.class !== "usage_limit") return undefined;
    const resetAt = failure.resetAt ?? null;
    if (!limitFailureCounts(resetAt, DateTime.toEpochMillis(yield* DateTime.now))) {
      return undefined;
    }
    return { runId: latest.id, resetAt };
  });

  // The cause last logged for a thread whose handoff cannot run; cleared when it can again.
  const blockedLogged = new Map<ThreadId, string>();
  // The setting's instance last logged as passed over for a thread's MCP profile.
  const modelSkippedLogged = new Map<ThreadId, ProviderInstanceId>();
  /**
   * An ordinary thread's (mode `off`) turn end that is nowhere near full: most are, so their end
   * costs three small reads. False while a handoff of it is under way, as a press can be at any size.
   */
  const farFromFull = Effect.fn("HandoffService.farFromFull")(function* (threadId: ThreadId) {
    const current = yield* serverSettings.getSettings;
    const thread = yield* projections.getThread(threadId);
    const { mode } = threadHandoffSettings(current, thread.projectId, threadId);
    if (handoffWhen(mode) !== "full") return false;
    const runs = yield* readRuns(threadId);
    const latest = latestStartedRun(runs.filter((run) => run.status !== "queued"));
    if (
      runs.some(
        (run) =>
          (run.status === "queued" || run.id === latest?.id) && isHandoffSend(threadId, run, runs),
      )
    ) {
      return false;
    }
    const line = fullLineOf(thread, yield* activeUsage(thread));
    return line === undefined || line.usedTokens < line.at;
  });

  const readThread = Effect.fn("HandoffService.readThread")(function* (threadId: ThreadId) {
    const current = yield* serverSettings.getSettings;
    const thread = yield* projections.getThread(threadId);
    const { blocked, ...resolved } = yield* threadHandoff(current, thread, profileFor).pipe(
      Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
      Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
    );
    const when = handoffWhen(resolved.mode);
    if (when === "never") return null;
    const skippedKey =
      resolved.modelSkipped === null ? undefined : resolved.modelSkipped.instanceId;
    if (skippedKey === undefined) modelSkippedLogged.delete(threadId);
    if (skippedKey !== undefined && modelSkippedLogged.get(threadId) !== skippedKey) {
      modelSkippedLogged.set(threadId, skippedKey);
      yield* Effect.logWarning(
        "handoff: the setting's model cannot run this thread's MCP profile; the new session stays on the thread's model",
        { threadId, ...resolved.modelSkipped },
      );
    }
    // Same rule as the compaction wrapper (handoffOwner.ts): a handoff that cannot run sends
    // nothing, and idle compaction covers the thread instead. Read again at every step.
    if (blocked === null) blockedLogged.delete(threadId);
    if (blocked !== null) {
      // Once per thread and cause: the menu and the chip read it too, at each open and change.
      const key = `${blocked.instanceId}\n${blocked.reason}`;
      if (blockedLogged.get(threadId) !== key) {
        blockedLogged.set(threadId, key);
        yield* Effect.logWarning("handoff cannot run; idle compaction covers this thread", {
          threadId,
          ...blocked,
        });
      }
      return null;
    }
    const all = yield* withStores(readHandoffRecords(threadId));
    // A handoff queued behind its write turn goes before all that queued since: the thread is read
    // as that handoff finds it, at the write turn, with the count of what waits behind it.
    const queued = handoffBehindWrite(threadId, all.runs);
    // A due handoff that holds the queue reads it the same way: what queued since waits behind it.
    const records =
      queued === undefined && queueGate?.isHeld(threadId) !== true ? all : withoutQueued(all);
    // Alone in the queue it says that newer ones may follow; sent after its turn, only what waits.
    const waiting = queuedSenders(all, queued);
    const newer =
      queued === undefined && (records === all || waiting.length === 0) ? undefined : waiting;
    // An ordinary thread never moves for its account alone: upstream's resume does that
    // (limitResumeAccount.ts). Its fresh session still starts on an account with room.
    const limitHit = when === "full" ? undefined : yield* lastRunLimitHit(threadId, records.runs);
    const limitHitRunId = limitHit?.runId;
    const plan = yield* accountPlan(
      current,
      thread,
      resolved.settings.modelSelection ?? thread.modelSelection,
      limitHit,
    );
    const account = plan !== null && when === "full" ? { ...plan, due: false } : plan;
    const full =
      when === "full"
        ? fullLineOf(thread, newestTokenUsage(records.providerTurns, thread.activeProviderThreadId))
        : undefined;
    return {
      ...resolved,
      // From here on an ordinary thread is a handoff thread whose one size is the full line.
      mode: "handoff" as const,
      settings:
        when === "full"
          ? { ...resolved.settings, sizeTokens: full?.at ?? HANDOFF_MAX_TOKENS, idleTokens: 0 }
          : resolved.settings,
      account,
      modelPolicy: current.modelPolicy,
      records,
      /** With the queued runs, which tell a moved turn from any other (`handoffWriteChain`). */
      allRuns: all.runs,
      queued,
      hasQueuedRun: all.runs.some((candidate) => candidate.status === "queued"),
      queuedUserSend: hasQueuedInteractiveUserSend(all.runs, all.messages),
      queuedSenders: newer,
      limitHitRunId,
      autoResume: current.autoResumeLimitedThreads,
    };
  });

  /**
   * Keeps a sent handoff's move off a spent account, so the thread moves once per reset window.
   * After the send: a send that did not happen keeps nothing, and a stop or a failed write between
   * the two costs at most one more move later, never a thread held on a spent account.
   */
  const keepAccountMove = (threadId: ThreadId, move: AccountMove) =>
    Option.isNone(accountMoves)
      ? Effect.void
      : accountMoves.value.keep(threadId, move).pipe(
          Effect.catch((detail) =>
            Effect.logWarning("handoff: the account move was not kept; it may move again", {
              threadId,
              detail,
            }),
          ),
        );

  /** A removed queued message: no part of the thread. */
  const neverStarted = (run: OrchestrationV2Run) =>
    run.status === "cancelled" && run.startedAt === null;

  /** Handed off from `runId`: its waits and its clean pause are over, and the new session's turns are decided again. */
  const handedOff = (threadId: ThreadId, runId: string) => {
    waitedSince.delete(threadId);
    refusedSince.delete(threadId);
    endedWork.delete(threadId);
    sourceLines.delete(threadId);
    cleanPauseUnused.delete(threadId);
    if (cleanPauseHolds.get(threadId)?.turnId === TurnId.make(runId)) {
      cleanPauseHolds.delete(threadId);
    }
  };

  /** The `orchestratorState` sources' lines per thread, as read for the run handed off last. */
  const sourceLines = new Map<
    ThreadId,
    { readonly runId: string; readonly atMs: number; readonly lines: ReadonlyArray<string> }
  >();
  /**
   * The sources take up to seconds, so the handoff queued behind its write turn reads them while the
   * old session writes, and the send after it takes those lines with the time they were read.
   */
  const sourceLinesFor = Effect.fn("HandoffService.sourceLinesFor")(function* (
    ids: { readonly threadId: ThreadId; readonly projectId: ProjectId },
    runId: string,
  ) {
    if (Option.isNone(stateSources)) return [];
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    const kept = sourceLines.get(ids.threadId);
    if (
      kept?.runId === runId &&
      nowMs - kept.atMs <= Duration.toMillis(HANDOFF_SOURCE_LINES_KEPT)
    ) {
      return kept.lines.length === 0
        ? kept.lines
        : [
            `Read at ${DateTime.formatIso(DateTime.makeUnsafe(kept.atMs))}, while the old session wrote its notes:`,
            ...kept.lines,
          ];
    }
    const lines = yield* stateSources.value.lines(ids);
    sourceLines.set(ids.threadId, { runId, atMs: nowMs, lines });
    return lines;
  });

  const send = Effect.fn("HandoffService.send")(function* (
    threadId: ThreadId,
    run: OrchestrationV2Run,
    ids: { readonly commandId: string; readonly messageId: string },
    read: NonNullable<Effect.Success<ReturnType<typeof readThread>>>,
    reason: HandoffReason,
    command: HandoffCommand.HandoffCommandResult | undefined,
    /** "writing": queued behind the write turn that still writes them (`queueBehindWrite`). */
    agent?: HandoffAgentResult | "writing",
  ) {
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    const moved = parseHandoffMessageId(threadId, ids.messageId)?.turn === true;
    const sized =
      reason === "size"
        ? sizeHolds(
            read.records,
            read.settings.refuseMarginTokens,
            nowMs,
            read.queued !== undefined,
          )
        : undefined;
    // Work that began after the decision (in the write turn) gets its wait too.
    if (sized?.byWork === true) {
      waitedSince.set(threadId, sized.wait.since);
      return { type: "work" } as const;
    }
    // An `account` handoff whose send-time plan no longer moves the session (the target went
    // stale or spent during the write turn) sends nothing below the size backstop: a fresh
    // session on the spent account is what it was to avoid. The old session carries on.
    if (reason === "account" && read.account?.due !== true) {
      const facts = yield* factsFor(read.records);
      const size = facts.usedTokens;
      if (
        size === undefined ||
        !Number.isFinite(size) ||
        size < handoffDueAt(read.settings.sizeTokens, facts.startTokens)
      ) {
        yield* Effect.logInfo(
          "handoff not sent: the account order no longer moves the new session; the old session carries on",
          {
            threadId,
            runId: run.id,
            ...(read.account?.note === undefined ? {} : { note: read.account.note }),
          },
        );
        // A turn the clean pause held for this move: no handoff uses its hold.
        yield* dropUnusedHold(threadId, run.id);
        return "not-due" as const;
      }
    }
    const firstSends = new Set(
      read.records.runs.flatMap((other) => {
        const parsed = parseHandoffMessageId(threadId, other.userMessageId);
        return parsed === null || neverStarted(other) ? [] : [parsed.runId];
      }),
    );
    // The setting, else the thread's current model, always written out in full; on the account
    // the order moves it to when that one is spent. Then the model policy decides (handoffModel.ts):
    // a model outside its rows is replaced on the same account in `enforce`.
    // With no policy on, the providers are not read.
    const proposed =
      read.account?.selection ?? read.settings.modelSelection ?? read.records.thread.modelSelection;
    const policyPlan = handoffModelPolicyOn(read.modelPolicy)
      ? handoffModelPlan({
          policy: read.modelPolicy,
          providers: yield* providerRegistry.getProviders,
          selection: proposed,
        })
      : { selection: proposed, switched: false, note: undefined };
    const modelSelection = policyPlan.selection;
    // A size handoff goes past some blockers (issue 877); its message names them.
    if (sized !== undefined && sized.passed.length > 0) {
      yield* Effect.logInfo("size handoff goes past what it would wait on", {
        threadId,
        passed: sized.passed,
      });
    }
    // The orchestrator also refuses for work T3 has no name for (a wakeup the session set itself).
    const unnamedWork =
      sized !== undefined && !sized.passed.some(isWork) && refusedTooLong(threadId, run, nowMs)
        ? UNNAMED_WORK
        : undefined;
    const endsWork = unnamedWork !== undefined || sized?.passed.some(isWork) === true;
    // The old session, with its work, is ended right before the send: not while it writes.
    if (agent === "writing" && endsWork) return "dropped" as const;
    const before = endedWork.get(threadId);
    const endedBefore =
      sized?.passed.some(isWork) === true || before?.runId !== run.id ? undefined : before.blocker;
    const namedWork = endedBefore ?? unnamedWork;
    const passed = [...(sized?.passed ?? []), ...(namedWork === undefined ? [] : [namedWork])];
    // The turn a clean pause held is the one handing off: its message says what did not run.
    const held = cleanPauseHolds.get(threadId);
    const pauseNote =
      held !== undefined && held.turnId === TurnId.make(run.id)
        ? yield* cleanPauseLine(held, modelSelection.instanceId)
        : undefined;
    if (read.account?.moved !== undefined) {
      yield* Effect.logInfo("handoff moves the thread's new session to another account", {
        threadId,
        ...read.account.moved,
      });
    }
    if (policyPlan.note !== undefined) {
      yield* (policyPlan.switched ? Effect.logInfo : Effect.logWarning)(
        policyPlan.switched
          ? "handoff: the model policy picks the new session's model"
          : "handoff: the new session's model is outside the model policy",
        { threadId, note: policyPlan.note },
      );
    }
    const outcome = yield* withStores(
      dispatchHandoff(
        {
          type: "message.dispatch",
          commandId: CommandId.make(ids.commandId),
          messageId: MessageId.make(ids.messageId),
          threadId,
          // Built only with a slot: a refused handoff asks again every 5 s and reads nothing more.
          text: Effect.gen(function* () {
            // The latest runs, write turns (and their restart continuations) not counted; the write
            // turns among them are read too.
            const isWrite = (other: OrchestrationV2Run) =>
              handoffWriteChain(threadId, other, read.records.runs) !== null;
            const newest = read.records.runs.toSorted(
              (left, right) => right.ordinal - left.ordinal,
            );
            const oldest = newest.filter((other) => !isWrite(other)).at(TRANSCRIPT_RUNS - 1);
            const recent = newest.filter(
              (other) => oldest === undefined || other.ordinal >= oldest.ordinal,
            );
            const writes = recent.filter(isWrite);
            // With notes, only a message steered into a write turn needs to be carried separately.
            const onlySteered = !needsHandoffHistory(agent, command, read.limitHitRunId === run.id);
            const more = yield* projections.getThreadRecords(
              threadId,
              ["attempts", "subagents", "turnItems"],
              {
                turnItemRunIds: (onlySteered ? writes : recent).map((recentRun) => recentRun.id),
                omitSettledSubagents: true,
              },
            );
            // The thread's open waits and scheduled tasks, so the new session sets no second wake.
            const ids = { threadId, projectId: read.records.thread.projectId };
            const [lists, stateSourceLines] = yield* Effect.all(
              [readStateLists({ waits, scheduled, ...ids }), sourceLinesFor(ids, run.id)],
              { concurrency: "unbounded" },
            );
            const turnItems = withoutWriteTurns(writes, more.turnItems);
            const requestRuns = moved ? movedRequestRuns(threadId, run, read.records.runs) : [];
            const asked =
              requestRuns.length === 0
                ? []
                : (yield* projections.getThreadRecords(threadId, ["turnItems"], {
                    turnItemRunIds: requestRuns.map((requestRun) => requestRun.id),
                    turnItemTypes: ["user_message"],
                  })).turnItems;
            return handoffMessageText({
              ...(moved
                ? { moved: { requests: movedRequestMessages(threadId, requestRuns, asked) } }
                : {}),
              hasSteeredExchange: onlySteered && turnItems.length > 0,
              records: {
                ...read.records,
                ...more,
                turnItems,
              },
              sourceRunId: run.id,
              number: firstSends.size + 1,
              nowIso: DateTime.formatIso(yield* DateTime.now),
              modelSelection,
              accountNote: read.account?.note,
              modelNote: policyPlan.note,
              pauseNote,
              passed,
              ...(read.limitHitRunId === run.id
                ? { stoppedAtLimit: { autoResume: read.autoResume } }
                : {}),
              command,
              agent,
              queuedSenders: read.queuedSenders,
              waits: lists.waits,
              scheduledTasks: lists.scheduledTasks,
              stateSources: stateSourceLines,
            });
          }),
          attachments: [],
          createdBy: "agent",
          creationSource: "server",
          freshContext: true,
          modelSelection,
          dispatchMode: { type: "start_immediately" },
          ...(moved ? carriesTask(threadId, run) : {}),
        },
        sized?.holds,
        endsWork ? endWork : undefined,
        agent === "writing" ? "behindWrite" : "now",
        reason === "asked" && pressed.get(threadId)?.waits === false
          ? pressed.get(threadId)?.atMs
          : undefined,
      ),
    );
    // Decided when the write turn ends.
    if (agent === "writing") return outcome;
    if (wasRefused(outcome) && outcome.endedWork) {
      endedWork.set(threadId, {
        runId: run.id,
        blocker: passed.find(isWork) ?? UNNAMED_WORK,
      });
    }
    if (outcome === "sent") handedOff(threadId, run.id);
    if (outcome === "sent" && read.account?.keep != null) {
      yield* keepAccountMove(threadId, read.account.keep);
    }
    return outcome;
  });

  /** A handoff's place in the gate's line while it waits for a slot; left when it stops waiting. */
  interface Waiting {
    key: string | undefined;
  }
  const leavePlace = (waiting: Waiting) =>
    Effect.suspend(() => {
      const key = waiting.key;
      waiting.key = undefined;
      return key === undefined ? Effect.void : leaveLine(gate, [key]);
    });

  /** Whether the handoff's run was taken out of the queue before it started (`handoffRunRemoved`). */
  const runRemovedNow = (threadId: ThreadId, messageId: string) => {
    const source = parseHandoffMessageId(threadId, messageId)?.runId;
    return source === undefined
      ? Effect.succeed(false)
      : readRuns(threadId).pipe(Effect.map((runs) => handoffRunRemoved(threadId, source, runs)));
  };

  /**
   * Whether the handoff was taken back, or its run taken out before it started; unread, the send's
   * own look decides.
   */
  const takenBackNow = Effect.fn("HandoffService.takenBackNow")(
    function* (threadId: ThreadId, messageId: string, sourceStoppedAfterMs?: number) {
      return (
        (yield* runRemovedNow(threadId, messageId)) ||
        (yield* withStores(handoffTakenBack(threadId, messageId, sourceStoppedAfterMs)))
      );
    },
    Effect.orElseSucceed(() => false),
  );

  /**
   * The pause between two tries after a write turn. It ends when the handoff is taken back: a handoff
   * left in the queue after a person's Stop would start with their next message.
   */
  const pauseUnlessTakenBack = Effect.fn("HandoffService.pauseUnlessTakenBack")(
    function* (threadId: ThreadId, messageId: string) {
      while (true) {
        // Set before the read, so a change between the read and the wait is not missed.
        const wake = yield* Deferred.make<void>();
        wakes.set(threadId, wake);
        if (yield* takenBackNow(threadId, messageId)) return;
        yield* Deferred.await(wake);
      }
    },
    Effect.timeoutOrElse({ duration: HANDOFF_REFUSED_RETRY, orElse: () => Effect.void }),
  );

  /**
   * Sends a handoff after its write turn: again until a slot is free, background work of the old
   * session ended or had its wait, or a refusal passed; the check drops it once the thread moved on.
   */
  const sendWithSlot = Effect.fn("HandoffService.sendWithSlot")(function* (
    threadId: ThreadId,
    run: OrchestrationV2Run,
    ids: { readonly commandId: string; readonly messageId: string },
    first: NonNullable<Effect.Success<ReturnType<typeof readThread>>>,
    reason: HandoffReason,
    agent: HandoffAgentResult,
    waiting: Waiting,
  ) {
    const pause = pauseUnlessTakenBack(threadId, ids.messageId);
    // Before any wait for background work or a slot: a handoff whose run was taken out of the
    // queue before it started is over, and the queue it held goes on.
    if (yield* runRemovedNow(threadId, ids.messageId).pipe(Effect.orElseSucceed(() => false))) {
      yield* Effect.logInfo("handoff run taken out before it started; not sent again", {
        threadId,
        messageId: ids.messageId,
      });
      return "dropped" as const;
    }
    let currentRead = first;
    let slotWaitSinceMs: number | undefined;
    let outcome = yield* send(threadId, run, ids, currentRead, reason, undefined, agent);
    if (waitsForSlot(outcome)) yield* logSlotWait(threadId, outcome);
    // A wait of minutes: a handoff in the queue starts without its notes rather than wait it out.
    if (typeof outcome === "object" && queueGate !== undefined) yield* queueGate.unpark(threadId);
    while (typeof outcome === "object") {
      if (outcome.type === "refused") {
        slotWaitSinceMs = undefined;
        if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        if (
          !(yield* tryRefusedAgain(threadId, run, ids.messageId, outcome, {
            session: currentRead.records.thread.activeProviderThreadId,
            pause,
            canEndWork: reason === "size",
            settles: settledBy(currentRead.records.runs),
          }))
        ) {
          return "refused";
        }
      } else if (outcome.type === "work") {
        slotWaitSinceMs = undefined;
        if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        yield* leavePlace(waiting);
        yield* pause;
      } else {
        waiting.key = handoffPlace(ids.commandId).key;
        const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
        slotWaitSinceMs ??= nowMs;
        waitingOn.set(threadId, {
          loop: waiting,
          blockers: [{ kind: "slot-waiting", detail: outcome.detail }],
        });
        const releasedQueue =
          queueGate?.isHeld(threadId) === true &&
          (currentRead.queuedUserSend || slotHoldExpired(slotWaitSinceMs, run, nowMs));
        if (releasedQueue) {
          yield* queueGate.release(threadId, {
            heldFor: run.id as RunId,
            settles: settledBy(currentRead.records.runs),
          });
        }
        if (releasedQueue && (currentRead.queuedUserSend || currentRead.hasQueuedRun)) {
          yield* Effect.yieldNow;
        } else {
          const wake = yield* Deferred.make<void>();
          wakes.set(threadId, wake);
          yield* Deferred.await(wake).pipe(
            Effect.timeoutOrElse({ duration: HANDOFF_SLOT_RETRY, orElse: () => Effect.void }),
          );
        }
      }
      // Here too: a try that still waits for background work does not reach the send's look.
      if (yield* takenBackNow(threadId, ids.messageId)) {
        if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        return "dropped" as const;
      }
      // Read again at each try: part 1 is T3's state at the send, and a thread off now sends nothing.
      const again = yield* readThread(threadId);
      if (again === null) {
        if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        return "dropped" as const;
      }
      currentRead = again;
      outcome = yield* send(threadId, run, ids, again, reason, undefined, agent);
    }
    if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
    return outcome;
  });

  /** Write turns this server started or took on, until their handoff is decided. */
  const carrying = new Set<string>();
  /**
   * Whether a loop that finds this write turn as the latest run carries it on: always one this
   * server has in hand; after a restart, one still running or that ended within its timeout. One
   * that ended long before (reported again after a restart) is left, and the next turn end decides.
   */
  const carriesOn = (write: OrchestrationV2Run, nowMs: number) =>
    carrying.has(write.id) ||
    write.completedAt === null ||
    nowMs - DateTime.toEpochMillis(write.completedAt) <= Duration.toMillis(HANDOFF_WRITE_TIMEOUT);

  /**
   * The source run of the write turn a restart continuation carries on, read from the thread's
   * runs; null for any other run. Unread counts as another run: its own turn end decides.
   */
  const continuedWrite = (threadId: ThreadId, run: OrchestrationV2Run) =>
    readRuns(threadId).pipe(
      Effect.map((runs) => handoffWriteChain(threadId, run, runs)?.write.runId ?? null),
      Effect.catchCauseIf(
        (cause) => !Cause.hasInterruptsOnly(cause),
        (cause) =>
          Effect.logWarning("handoff: a restart continuation's runs unread", {
            threadId,
            cause: Cause.pretty(cause),
          }).pipe(Effect.as(null)),
      ),
    );

  /**
   * What follows a write turn a restart cut short: its continuation, or one upstream owes (`row`
   * not settled; `retry` of a failed start, row not yet written, due at `dueMs`; `unread` row,
   * never "no row", read again shortly), or none. Row first: one settling meanwhile shows its run.
   */
  const continuationOf = Effect.fn("HandoffService.continuationOf")(function* (
    threadId: ThreadId,
    write: OrchestrationV2Run,
  ) {
    const effectId = continuationEffectId(write.id);
    const effect = yield* outbox.get(effectId).pipe(
      Effect.catch((cause) =>
        Effect.logWarning("handoff: a restart continuation's outbox row unread", {
          threadId,
          runId: write.id,
          cause,
        }).pipe(Effect.as("unread" as const)),
      ),
    );
    const projection = yield* projections.getThreadRecords(
      threadId,
      ["runs", "providerTurns", "turnItems"],
      { turnItemTypes: ["error"], turnItemRunIds: [write.id] },
    );
    const next = projection.runs.find(
      (candidate) => candidate.restartContinuationOfRunId === write.id,
    );
    if (next !== undefined) return { kind: "next", next } as const;
    if (effect === "unread") return { kind: "owed", wait: "unread" } as const;
    if (Option.isSome(effect)) {
      const { status, availableAt } = effect.value;
      return status === "pending" || status === "running"
        ? ({
            kind: "owed",
            wait: "row",
            effectId,
            dueMs: DateTime.toEpochMillis(DateTime.makeUnsafe(availableAt)),
          } as const)
        : ({ kind: "none" } as const);
    }
    const delayMs = continuationStartRetryDelayMs(write, projection);
    return delayMs === undefined || write.completedAt === null
      ? ({ kind: "none" } as const)
      : ({
          kind: "owed",
          wait: "retry",
          dueMs: DateTime.toEpochMillis(write.completedAt) + delayMs,
        } as const);
  });

  /** The ids of the handoff that follows a write turn. */
  const handoffIdsAfter = (
    threadId: ThreadId,
    write: { readonly runId: string; readonly loud: boolean; readonly turn?: boolean },
  ) => ({
    commandId: `server:${HANDOFF_MESSAGE_PREFIX}${threadId}:${write.runId}`,
    messageId: `${HANDOFF_MESSAGE_PREFIX}${threadId}:${write.runId}${write.turn === true ? HANDOFF_TURN_SUFFIX : ""}${write.loud ? HANDOFF_LOUD_SUFFIX : ""}`,
  });

  /**
   * Queues a size handoff while its write turn runs, so a message that comes meanwhile runs after it,
   * in the new session; the send after the write turn puts the notes in. Best effort: one that did
   * not queue is sent after the write turn, if nothing else runs first. Returns the account move it
   * was queued with, if any. No `reason` (found after a restart): only where the size is due.
   */
  const queueBehindWrite = Effect.fn("HandoffService.queueBehindWrite")(function* (
    threadId: ThreadId,
    write: OrchestrationV2Run,
    parsed: { readonly runId: string; readonly loud: boolean },
    reason: HandoffReason | undefined,
  ) {
    const read = yield* readThread(threadId);
    if (read === null || read.queued !== undefined) return undefined;
    const ids = handoffIdsAfter(threadId, parsed);
    const started = withoutQueued(read.records);
    if (reason === undefined && !sizeDue(yield* factsFor(started), read.settings.sizeTokens)) {
      return undefined;
    }
    const source = started.runs.find((candidate) => candidate.id === parsed.runId);
    if (source === undefined) return undefined;
    // It waits for its notes, not only for the write turn's end: upstream starts it a moment after
    // that end, before the send could put them in.
    if (queueGate !== undefined) yield* queueGate.park(threadId, ids.messageId);
    const outcome = yield* send(
      threadId,
      source,
      ids,
      {
        ...read,
        // As the write turn's end finds the thread.
        records: recordsAtRunEnd(started, write.id),
        queuedSenders: queuedSenders(read.records, undefined),
      },
      "size",
      undefined,
      "writing",
    );
    if (outcome !== "sent" && queueGate !== undefined) yield* queueGate.unpark(threadId);
    return outcome === "sent" ? (read.account?.keep ?? undefined) : undefined;
  });

  /** Turns with a call refused for their move: a reply without notes is then no finished answer. */
  const toldToMove = new Set<string>();
  /** When a turn's move was last tried and not queued: each try builds a text. */
  const moveTriedAt = new Map<ThreadId, { readonly runId: string; readonly atMs: number }>();

  /**
   * An ordinary thread's tool call past the full line: the turn moves to a fresh session
   * (`turnMove.ts`). That session is queued first, and only then is the call refused; where it
   * cannot be queued the call runs, and the provider's compaction stays the way on. Asked again, or
   * after a restart, the queued one is found and the call is only refused. Null: the call runs.
   */
  const moveTurnNow = Effect.fn("HandoffService.moveTurn")(function* (
    threadId: ThreadId,
    reading: NonNullable<Effect.Success<ReturnType<typeof sizeReading>>>,
    tool: CleanPauseToolCall,
  ) {
    if (endsTheWork(tool.name)) return null;
    const runs = yield* readRuns(threadId);
    const run = runUnderWay(runs);
    if (run === undefined || !isActiveRun(run)) return null;
    const refuse = (runId: string) => {
      toldToMove.add(runId);
      const { usedTokens, compactAt = usedTokens } = reading;
      return {
        kind: "hold",
        refusal: turnMoveRefusal(reading.settings.instructions, { usedTokens, compactAt }),
      } as const;
    };
    const known = handoffWriteChain(threadId, run, runs);
    if (known !== null) return known.write.turn ? refuse(known.write.runId) : "write-turn";
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    const tried = moveTriedAt.get(threadId);
    if (tried?.runId === run.id && nowMs - tried.atMs < Duration.toMillis(HANDOFF_MOVE_RETRY)) {
      return null;
    }
    moveTriedAt.set(threadId, { runId: run.id, atMs: nowMs });
    const read = yield* readThread(threadId);
    if (read === null || read.queued !== undefined) return null;
    const records = recordsAtTurnMove(withoutQueued(read.records), run.id);
    const facts = yield* factsFor(records);
    if (
      facts.usedTokens === undefined ||
      facts.usedTokens < handoffDueAt(reading.settings.sizeTokens, facts.startTokens)
    ) {
      return null;
    }
    const ids = handoffIdsAfter(threadId, { runId: run.id, loud: true, turn: true });
    // It waits for its notes, as upstream starts it a moment after the turn's end, and goes before
    // what is queued already, also where upstream refuses to reorder (a child result).
    if (queueGate !== undefined) {
      yield* queueGate.park(threadId, ids.messageId);
      yield* queueGate.hold(threadId, run.id);
    }
    const queued = yield* send(
      threadId,
      run,
      ids,
      { ...read, records, queuedSenders: queuedSenders(read.records, undefined) },
      "size",
      undefined,
      "writing",
    ).pipe(
      Effect.map((outcome) => outcome === "sent"),
      Effect.onExit((exit) =>
        queueGate === undefined || (Exit.isSuccess(exit) && exit.value)
          ? Effect.void
          : Effect.andThen(
              queueGate.unpark(threadId),
              queueGate.release(threadId, { heldFor: run.id }),
            ),
      ),
    );
    if (!queued) {
      yield* Effect.logInfo("long turn not moved to a fresh session; its tool calls run", {
        threadId,
        runId: run.id,
        usedTokens: facts.usedTokens,
        blockers: facts.blockers.map((blocker) => blocker.kind),
      });
      return null;
    }
    moveTriedAt.delete(threadId);
    requested.delete(threadId);
    yield* Effect.logInfo("long turn moves to a fresh session", {
      threadId,
      runId: run.id,
      tool: tool.name,
      usedTokens: facts.usedTokens,
    });
    // The loop waits for the turn's end and puts its notes in.
    carrying.add(run.id);
    const had = yield* FiberMap.has(timers, threadId);
    yield* FiberMap.run(timers, threadId, handOffWhenDue(threadId, run.id), {
      onlyIfMissing: true,
    });
    if (had) yield* wakeExisting(threadId);
    return refuse(run.id);
  });
  /** One at a time: a step's other calls wait for the first one's answer, and get the same. */
  const moveLock = yield* KeyedLock.make<ThreadId>();
  const moveTurn = (...[threadId, reading, tool]: Parameters<typeof moveTurnNow>) =>
    moveLock.withLock(threadId, moveTurnNow(threadId, reading, tool));

  /**
   * Upstream started the queued handoff before the send reached it (or a replaced loop sent it): the
   * thread is handed off all the same. `move`: the account move it was queued with. `resume`: the
   * messages behind it follow.
   */
  const startedFirst = Effect.fn("HandoffService.startedFirst")(function* (
    threadId: ThreadId,
    write: OrchestrationV2Run,
    sourceRunId: string,
    move: AccountMove | undefined,
    resume: boolean,
  ) {
    const runs = yield* readRuns(threadId);
    const own = latestStartedRun(
      withoutQueued({ runs }).runs.filter(
        (one) => parseHandoffMessageId(threadId, one.userMessageId)?.runId === sourceRunId,
      ),
    );
    if (own === undefined) return false;
    handedOff(threadId, sourceRunId);
    if (move !== undefined && own.providerInstanceId !== write.providerInstanceId) {
      yield* keepAccountMove(threadId, move);
    }
    if (resume) yield* withStores(resumeBehindStarted(own, runs));
    return true;
  });

  /**
   * A write turn, from wherever it is, to its handoff: waits for its end, stops it at its timeout,
   * judges the reply and sends (fixed ids: at most once). Any loop that finds a write turn as the
   * latest run comes here. `reason`: the trigger that started it; else the size decides.
   */
  const finishWrite = Effect.fn("HandoffService.finishWrite")(
    function* (
      threadId: ThreadId,
      found: OrchestrationV2Run,
      runs: ReadonlyArray<OrchestrationV2Run>,
      waiting: Waiting,
      reason: HandoffReason | undefined,
      /** Every run of the chain this call took in hand (`carrying`), let go once it is decided. */
      held: Set<string>,
    ) {
      // `found` is the write turn or its restart continuation: the chain is one write turn.
      const origin = handoffWriteChain(threadId, found, runs);
      if (origin === null) return;
      const parsed = origin.write;
      let chain = origin.chain;
      for (const member of chain) held.add(member.id);
      carrying.add(found.id);
      yield* leavePlace(waiting);
      // Queued by a loop this one replaced, or before a restart: its notes are still to come.
      const queuedBefore = handoffBehindWrite(threadId, runs, parsed.runId);
      if (queuedBefore !== undefined && queueGate !== undefined) {
        yield* queueGate.park(threadId, queuedBefore.userMessageId);
      }
      let write = found;
      // Each run of the chain gets the timeout: a restart is not the write turn's slowness, and
      // upstream stops continuing after 3 restarts in a row.
      // A moved turn is the person's own: T3 never stops it, and its refused calls end it.
      const deadlineOf = (member: OrchestrationV2Run) =>
        parsed.turn
          ? Number.POSITIVE_INFINITY
          : DateTime.toEpochMillis(member.requestedAt) + Duration.toMillis(HANDOFF_WRITE_TIMEOUT);
      let deadlineMs = deadlineOf(write);
      const stopWaitMs = Duration.toMillis(HANDOFF_WRITE_STOP_WAIT);
      let stopAsked = false;
      let owedLogged: string | undefined;
      const queuesEarly =
        reason === "size" || (reason === undefined && parsed.fallback && !parsed.account);
      // The run of the chain the early queueing was tried for: once each.
      let queuedFor: string | undefined;
      let queuedMove: AccountMove | undefined;
      let takenBack = false;
      while (true) {
        // Set before the read, so the run's end between the read and the wait is not missed.
        const wake = yield* Deferred.make<void>();
        writeWakes.add(wake);
        wakes.set(threadId, wake);
        const { runs } = yield* projections.getThreadRecords(threadId, ["runs"], {
          runIds: [write.id],
        });
        const now = runs.find((candidate) => candidate.id === write.id);
        if (now === undefined) return;
        write = now;
        if (WRITE_ENDED.has(write.status)) {
          // Continuation checks also read provider turns and errors.
          writeWakes.delete(wake);
          // A restart cut it short and upstream continued it: carry on with the continuation.
          const after = CUT_SHORT.has(write.status)
            ? yield* continuationOf(threadId, write)
            : ({ kind: "none" } as const);
          if (after.kind === "none") break;
          if (after.kind === "owed") {
            // Upstream still starts it: judging now would drop the continuation's notes. A
            // written row is waited for until it settles, however late a busy effect worker
            // runs it, and an unread one is read again until it can be; a retry whose row is not
            // written yet (it is, right after the failure) is given up a minute past its due time.
            const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
            const giveUpMs =
              after.wait === "retry" ? after.dueMs + stopWaitMs : Number.POSITIVE_INFINITY;
            if (nowMs >= giveUpMs) {
              yield* Effect.logWarning(
                "handoff: upstream's restart continuation did not start; the write turn is judged as it is",
                { threadId, runId: write.id },
              );
              break;
            }
            if (owedLogged !== write.id) {
              owedLogged = write.id;
              yield* Effect.logInfo(
                "handoff write turn waits for upstream's restart continuation",
                {
                  threadId,
                  runId: write.id,
                  ...(after.wait === "unread"
                    ? {}
                    : { dueAt: DateTime.formatIso(DateTime.makeUnsafe(after.dueMs)) }),
                },
              );
            }
            yield* after.wait === "row"
              ? Effect.raceFirst(
                  Deferred.await(wake),
                  // A failed wait reads the row again shortly.
                  outbox
                    .awaitSettled(after.effectId)
                    .pipe(Effect.catch(() => Effect.sleep(CONTINUATION_RECHECK))),
                )
              : Deferred.await(wake).pipe(
                  Effect.timeoutOrElse({
                    duration: Duration.millis(
                      Math.min(Duration.toMillis(CONTINUATION_RECHECK), giveUpMs - nowMs),
                    ),
                    orElse: () => Effect.void,
                  }),
                );
            continue;
          }
          const next = after.next;
          yield* Effect.logInfo("handoff write turn continued after a restart", {
            threadId,
            runId: next.id,
          });
          held.add(next.id);
          carrying.add(next.id);
          chain = [...chain.slice(0, -1), write, next];
          write = next;
          deadlineMs = deadlineOf(write);
          stopAsked = false;
          continue;
        }
        // Read the stored messages and stops, including in a restart's continuation. Taken back:
        // the queued handoff goes now, not at the turn's end, where upstream may start it first.
        if (queuesEarly && !takenBack) {
          const items = yield* withStores(readWriteItems(threadId, chain));
          takenBack = handoffChainTakenBack({ write: parsed, chain }, items);
          if (takenBack) {
            yield* withStores(dropBehindWrite(threadId, parsed.runId));
          } else if (!parsed.turn && write.status === "running" && queuedFor !== write.id) {
            // Not before its provider has it: until then a stop ends the turn at once, and upstream
            // would start the handoff before it can be taken out.
            queuedFor = write.id;
            queuedMove = (yield* queueBehindWrite(threadId, write, parsed, reason)) ?? queuedMove;
            // Read again: it may have been taken back while the handoff was queued.
            continue;
          }
        }
        const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
        if (!stopAsked && nowMs >= deadlineMs) {
          stopAsked = true;
          // Upstream keeps one stop per run: T3's would replace a person's, and read as a timeout.
          if (handoffWriteStopped(yield* withStores(readWriteItems(threadId, [write])))) continue;
          yield* Effect.logWarning("handoff write turn did not end in time; T3 stops it", {
            threadId,
            runId: write.id,
          });
          yield* orchestrator
            .dispatch({
              type: "run.interrupt",
              commandId: CommandId.make(`server:handoff-write-stop:${write.userMessageId}`),
              threadId,
              runId: write.id,
              reason: HANDOFF_WRITE_STOP_REASON,
            })
            .pipe(
              Effect.catch((cause) =>
                Effect.logWarning("handoff write turn stop refused", { threadId, cause }),
              ),
            );
          continue;
        }
        if (stopAsked && nowMs >= deadlineMs + stopWaitMs) {
          // Kept in hand: its end, whenever it comes, carries on from here (the event handler).
          yield* Effect.logWarning("handoff write turn did not stop; nothing sent yet", {
            threadId,
            runId: write.id,
          });
          return "kept" as const;
        }
        const untilMs = stopAsked ? deadlineMs + stopWaitMs : deadlineMs;
        if (untilMs === Number.POSITIVE_INFINITY) {
          yield* Deferred.await(wake);
          continue;
        }
        yield* Deferred.await(wake).pipe(
          Effect.timeoutOrElse({
            duration: Duration.millis(untilMs - nowMs),
            orElse: () => Effect.void,
          }),
        );
      }
      const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
        turnItemRunIds: chain.map((member) => member.id),
        turnItemTypes: ["user_message", "assistant_message", "run_interrupt_request"],
      });
      // Judged as one turn: the write turn's prompt, its end, and the chain's items in order,
      // without upstream's "Continue where you left off" prompts (no person's message).
      const ended = { status: write.status, userMessageId: chain[0]!.userMessageId };
      const written = handoffWriteItems(chain, turnItems);
      const agent = parsed.turn
        ? movedTurnReply(ended, written, toldToMove.has(parsed.runId))
        : handoffAgentReply(ended, written);
      const upstreamStartedIt = startedFirst(
        threadId,
        write,
        parsed.runId,
        queuedMove,
        !("noHandoff" in agent),
      );
      if ("noHandoff" in agent) yield* withStores(dropBehindWrite(threadId, parsed.runId));
      // Read now: part 1 is T3's state at the send, not before the write turn.
      const read = yield* readThread(threadId);
      if (read === null) return;
      const latest = latestStartedRun(read.records.runs);
      if (latest?.id !== write.id) {
        // Sent already (a loop replaced after its send), or the thread moved on.
        if (yield* upstreamStartedIt) return "sent" as const;
        yield* Effect.logWarning("handoff write turn spent, nothing sent: the thread moved on", {
          threadId,
          runId: write.id,
        });
        return;
      }
      // Found after a restart: `:account` keeps the account reason (so the send-time guard still
      // stops a fresh session on a spent account); `:fallback` was started where the fallback
      // follows its failure (and its failure is quiet for that), so it gets it; else the size
      // decides.
      const trigger: HandoffReason =
        reason ??
        (parsed.account
          ? "account"
          : parsed.fallback || sizeDue(yield* factsFor(read.records), read.settings.sizeTokens)
            ? "size"
            : "idle");
      if (!agent.ok) {
        // At the idle trigger this log is all T3 adds: the write turn is not marked `:fallback`,
        // so a failed one alerts as upstream's failed run.
        yield* Effect.logWarning("handoff write turn did not count", {
          threadId,
          reason: agent.reason,
          trigger,
        });
        // Stopped by a person or joined: the old session carries on. Else, at the idle trigger
        // nothing is sent; at the size backstop parts 1, 3 and 4 are.
        if ("noHandoff" in agent || trigger === "idle") return;
      }
      const source = read.records.runs.find((candidate) => candidate.id === parsed.runId);
      if (source === undefined) return;
      const outcome = yield* sendWithSlot(
        threadId,
        source,
        handoffIdsAfter(threadId, parsed),
        read,
        trigger,
        agent,
        waiting,
      );
      if (outcome === "sent") return outcome;
      if (outcome !== "not-due" && outcome !== "refused") {
        // Started while the send waited, for a slot say.
        if (yield* upstreamStartedIt) return "sent" as const;
        yield* Effect.logWarning("handoff write turn spent, nothing sent: the thread moved on", {
          threadId,
          runId: write.id,
        });
      }
    },
    (effect, threadId, found, runs, _waiting, _reason, held) =>
      // Decided (sent, judged or left): no run of the chain is in hand any more. A loop replaced
      // mid-way keeps them, so the loop that replaces it carries the chain on.
      effect.pipe(
        Effect.tap((end) => {
          if (end === "kept") return Effect.void;
          const source = handoffWriteChain(threadId, found, runs)?.write.runId;
          // Not handed off: a handoff still queued behind the write turn must not start later.
          return (
            end === "sent" || source === undefined
              ? Effect.void
              : withStores(dropBehindWrite(threadId, source))
          ).pipe(
            Effect.andThen(
              Effect.sync(() => {
                for (const id of held) carrying.delete(id);
                if (source !== undefined) toldToMove.delete(source);
              }),
            ),
          );
        }),
        // Not when replaced: the loop that carries the write turn on parks it again.
        Effect.onExit((exit) =>
          queueGate === undefined || (Exit.isFailure(exit) && Cause.hasInterrupts(exit.cause))
            ? Effect.void
            : queueGate.unpark(threadId),
        ),
      ),
  );

  /**
   * At the size backstop or an `account` handoff, after a write turn T3 had to stop (and no
   * handoff since): the fallback at once, so a slow provider cannot keep the thread growing behind
   * write turn after write turn, nor spend more of a spent account.
   */
  const lastWriteTimedOut = Effect.fn("HandoffService.lastWriteTimedOut")(function* (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const last = runs
      .filter(
        (candidate) =>
          !neverStarted(candidate) &&
          (handoffWriteChain(threadId, candidate, runs) !== null ||
            parseHandoffMessageId(threadId, candidate.userMessageId) !== null),
      )
      .reduce<OrchestrationV2Run | undefined>(
        (newest, candidate) =>
          newest === undefined || candidate.ordinal > newest.ordinal ? candidate : newest,
        undefined,
      );
    if (last === undefined || handoffWriteChain(threadId, last, runs) === null) return false;
    if (last.status !== "interrupted") return false;
    const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
      turnItemRunIds: [last.id],
      turnItemTypes: ["run_interrupt_request"],
    });
    return handoffWriteTimedOut(turnItems.filter((item) => item.runId === last.id));
  });

  /** What a decision for `runId` reads, now. */
  const decisionFacts = Effect.fn("HandoffService.decisionFacts")(function* (
    read: NonNullable<Effect.Success<ReturnType<typeof readThread>>>,
    threadId: ThreadId,
    runId: RunId,
    nowMs: number,
  ) {
    return {
      ...(yield* factsFor(read.records)),
      runId,
      threadId,
      mode: read.mode,
      source: read.settings.source,
      sizeTokens: read.settings.sizeTokens,
      idleTokens: read.settings.idleTokens,
      refuseMarginTokens: read.settings.refuseMarginTokens,
      accountDue: read.account?.due === true,
      lastRunLimitHit: read.limitHitRunId === runId,
      backgroundUntilMs: backgroundWait(read.records, nowMs).untilMs,
      nowMs,
    };
  });

  /**
   * Decides for `trigger`, promoting an agent's `handoff_now` (`waits`) to a size handoff when the
   * turn is also due for size so it keeps the bounded background-work wait and teardown.
   */
  const decideWithSizeFallback = (
    facts: Omit<HandoffFacts, "trigger">,
    trigger: HandoffTrigger,
    waits: boolean,
  ): HandoffDecision => {
    let decision = handoffDecision({ ...facts, trigger });
    if (decision.kind !== "skip" && trigger === "asked" && waits) {
      // An agent's request waits for a quiet thread; due for its size too, it is a size handoff:
      // it waits no longer than one, and ends the work that one ends.
      const atEnd = handoffAtTurnEnd(facts);
      if (
        (atEnd.kind === "handoff" && atEnd.reason === "size") ||
        (atEnd.kind === "wait" && atEnd.untilMs !== undefined)
      ) {
        decision = atEnd;
      }
    }
    return decision;
  };

  /**
   * A handoff that holds the queue: any immediate handoff except `idle` (which never waits for a
   * busy thread), and a due size handoff past the hard line while it waits out bounded session
   * background work (starting a queued turn past the hard line only compacts the session).
   */
  const holdsQueue = (
    decision: HandoffDecision,
    facts?: Pick<HandoffFacts, "usedTokens" | "compactAtTokens" | "refuseMarginTokens">,
  ) => {
    if (decision.kind === "handoff") return decision.reason !== "idle";
    if (
      decision.kind !== "wait" ||
      decision.untilMs === undefined ||
      facts?.usedTokens === undefined
    ) {
      return false;
    }
    const hardLine = handoffHardLine(facts.compactAtTokens, facts.refuseMarginTokens);
    return hardLine !== undefined && facts.usedTokens >= hardLine;
  };

  /**
   * The queue gate's question at the first start after `runId` ended, asked under the thread's lock
   * before any queued run starts: does that end hand off? Yes: the loop that owns the hold is armed,
   * as the run's own end arms it (a write turn's carries it on; a press for the run keeps its own).
   */
  /** The thread's latest ended run, which a release settles: the owner judged it last. */
  const settledBy = (runs: ReadonlyArray<OrchestrationV2Run>) => {
    const latest = latestStartedRun(runs.filter((run) => run.status !== "queued"));
    return latest !== undefined && RUN_ENDED.has(latest.status) ? (latest.id as RunId) : undefined;
  };

  const wakeExisting = (threadId: ThreadId) =>
    Effect.suspend(() => {
      const wake = wakes.get(threadId);
      if (wake === undefined) return Effect.void;
      wakes.delete(threadId);
      return Deferred.succeed(wake, undefined);
    });

  const dueAtTurnEnd = Effect.fn("HandoffService.dueAtTurnEnd")(function* (
    threadId: ThreadId,
    runId: RunId,
  ) {
    const askedFor = pressed.has(threadId) || requested.has(threadId);
    if (!askedFor && (yield* farFromFull(threadId))) return undefined;
    const thread = yield* readThread(threadId);
    if (thread === null) return undefined;
    if (!pressed.has(threadId) && !requested.has(threadId) && (yield* sizeRefused(thread.records)))
      return undefined;
    // Read as the handoff would find it: what queued waits behind it, as once it holds.
    const read = { ...thread, records: withoutQueued(thread.records) };
    const latest = latestStartedRun(read.records.runs);
    if (latest === undefined || latest.id !== runId) return undefined;
    const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
    // A write turn's end carries its source's handoff on, as the event handler's loop does.
    const chain = handoffWriteChain(threadId, latest, thread.allRuns);
    if (chain !== null) {
      const sourceRunId = chain.write.runId as RunId;
      // Its handoff run was taken out before it started: no send starts it again, so a hold for
      // it would never end. What queued goes on in this session.
      if (handoffRunRemoved(threadId, sourceRunId, thread.records.runs)) return undefined;
      const notes = unsentNotes(threadId, thread.allRuns, nowMs);
      const carry =
        carrying.has(latest.id) ||
        (notes !== undefined &&
          notes.run.id === latest.id &&
          notes.endedAgoMs <= Duration.toMillis(HANDOFF_REARM_NOTES_LOOKBACK));
      if (!carry) return undefined;
      carrying.add(latest.id);
      // Hold before arming so an exiting or fast-finishing fiber always sees the hold and releases it.
      if (queueGate !== undefined) yield* queueGate.hold(threadId, sourceRunId);
      const had = yield* FiberMap.has(timers, threadId);
      yield* FiberMap.run(timers, threadId, handOffWhenDue(threadId, sourceRunId), {
        onlyIfMissing: true,
      });
      if (had) yield* wakeExisting(threadId);
      return sourceRunId;
    }
    // A failed first-send handoff is retried once (`handoffRunEnded`): keep the queue held until
    // that retry starts or gives up so queued runs do not overtake and cancel `:retry1`.
    const handoff = parseHandoffMessageId(threadId, latest.userMessageId);
    if (
      handoff !== null &&
      !handoff.retry &&
      latest.status === "failed" &&
      !(handoff.turn && isDelegatedAppThread(thread.records.thread)) &&
      !thread.records.runs.some((candidate) => {
        const parsed = parseHandoffMessageId(threadId, candidate.userMessageId);
        return parsed?.runId === handoff.runId && parsed.retry;
      })
    ) {
      yield* runFollowUp(latest, handoff, { onlyIfMissing: true });
      return handoff.runId as RunId;
    }
    const isPressed = pressed.get(threadId)?.runId === runId;
    const isRequested = latest.status === "completed" && requested.get(threadId) === runId;
    const trigger: HandoffTrigger = isPressed || isRequested ? "asked" : "turn-end";
    // A `pause`-held turn waits for its account to have room instead of handing off on the spent
    // account (unless explicitly asked or moving to another account).
    const heldPause = cleanPauseHolds.get(threadId);
    if (
      trigger !== "asked" &&
      heldPause?.next === "wait" &&
      heldPause.turnId === TurnId.make(runId) &&
      read.account?.due !== true
    ) {
      return undefined;
    }
    const facts = yield* decisionFacts(read, threadId, runId, nowMs);
    const waits = isRequested || (isPressed && pressed.get(threadId)?.waits === true);
    const decision = decideWithSizeFallback(facts, trigger, waits);
    if (!holdsQueue(decision, facts)) {
      return undefined;
    }
    const sourceStoppedAfterMs =
      trigger === "asked" && !waits ? pressed.get(threadId)?.atMs : undefined;
    const checkMessageId =
      decision.kind === "handoff" ? decision.messageId : `handoff:${threadId}:${runId}`;
    if (
      (decision.kind === "handoff" || decision.kind === "wait") &&
      (yield* withStores(handoffTakenBack(threadId, checkMessageId, sourceStoppedAfterMs)).pipe(
        Effect.orElseSucceed(() => false),
      ))
    ) {
      return undefined;
    }
    if (queueGate !== undefined) yield* queueGate.hold(threadId, runId);
    if (isRequested) {
      requested.delete(threadId);
      yield* FiberMap.run(timers, threadId, handOffWhenDue(threadId, runId, "requested"));
    } else if (!ownsRun(threadId, runId)) {
      yield* FiberMap.run(timers, threadId, handOffWhenDue(threadId, runId));
    } else {
      yield* wakeExisting(threadId);
    }
    return runId;
  });

  /**
   * After a loop ended (not replaced) and left the map: its hold goes, unless a later loop holds it
   * or the handoff's own send is still to start.
   */
  const releaseUnlessUnderWay = Effect.fn("HandoffService.releaseUnlessUnderWay")(
    function* (threadId: ThreadId) {
      if (queueGate === undefined || !queueGate.isHeld(threadId)) return;
      // A write turn's end that came while the loop was leaving armed none; one after it, this one.
      if ((yield* FiberMap.has(timers, threadId)) || (yield* FiberMap.has(followUps, threadId))) {
        return;
      }
      const runs = yield* readRuns(threadId);
      // Its start lets go (the event handler); a write turn's end arms a loop that ends this again.
      // A `queueHeld` handoff run cannot start on its own, so it does not keep the gate held.
      const underWay = runs.some(
        (run) =>
          ((run.status === "queued" && run.queueHeld !== true) || isActiveRun(run)) &&
          isHandoffSend(threadId, run, runs),
      );
      if (!underWay) yield* queueGate.release(threadId, { settles: settledBy(runs) });
    },
    // Unread: let go, a held queue is worse than a handoff that loses its place.
    (effect, threadId) =>
      effect.pipe(
        Effect.catchCause(() =>
          queueGate === undefined ? Effect.void : queueGate.release(threadId),
        ),
      ),
  );

  const handOffLoop = Effect.fn("HandoffService.handOffWhenDue")(
    function* (
      threadId: ThreadId,
      sourceRunId: RunId,
      waiting: Waiting,
      firstTrigger: "turn-end" | "idle-timer" | "asked" | "requested",
    ) {
      let runId = sourceRunId;
      // An agent's request decides as a press does, but a busy thread is waited for, not dropped.
      // Read again after a failed read, a press that already ended does not come back.
      let trigger: HandoffTrigger =
        firstTrigger !== "requested" && firstTrigger !== "asked"
          ? firstTrigger
          : pressed.get(threadId)?.loop === waiting
            ? "asked"
            : "turn-end";
      // An agent's request made while a person's press runs joins it: read at each wait, not once.
      const waitsWhenBusy = () => {
        const mark = pressed.get(threadId);
        return mark?.loop === waiting && mark.waits;
      };
      let slotWaitLogged = false;
      let slotWaitSinceMs: number | undefined;
      let queueReleased = false;
      let leftDropped = false;
      // The `command` source's result for one handoff (its ids and command): a slot wait reuses it.
      let commandRun:
        | { readonly key: string; readonly result: HandoffCommand.HandoffCommandResult }
        | undefined;
      // The settle under way: its fixed-length timer (a monotonic sleep, not wall-clock times) and
      // whether any check found the relay not showing the finish. Busy work or a sleep ends it.
      let settle: { readonly timer: Fiber.Fiber<void>; loud: boolean } | undefined;
      const endSettle = Effect.suspend(() => {
        const timer = settle?.timer;
        settle = undefined;
        return timer === undefined ? Effect.void : Fiber.interrupt(timer);
      });
      /** Unsure (a failed read) counts as not shown: the handoff then alerts. */
      const checkRelayView = Effect.suspend(() =>
        relayShowsFinish(threadId).pipe(
          Effect.provideService(Orchestrator.OrchestratorV2, orchestrator),
          Effect.catchCauseIf(
            (cause) => !Cause.hasInterruptsOnly(cause),
            (cause) =>
              Effect.logWarning("handoff relay view unread; the handoff run alerts", {
                threadId,
                cause: Cause.pretty(cause),
              }).pipe(Effect.as(false)),
          ),
          Effect.map((shown) => {
            if (!shown && settle !== undefined) settle.loud = true;
          }),
        ),
      );
      while (true) {
        // Set before the read, so a change between the read and the wait is not missed.
        const wake = yield* Deferred.make<void>();
        wakes.set(threadId, wake);
        const far = trigger !== "asked" && (yield* farFromFull(threadId));
        const read = far ? null : yield* readThread(threadId);
        // Off or blocked: a handoff queued before that must not start later, on old notes.
        // A `pause` hold from this turn still arms its wait so turning handoff off mid-turn does
        // not strand the paused thread.
        if (read === null || (trigger !== "asked" && (yield* sizeRefused(read.records)))) {
          if (!far) yield* withStores(dropBehindWrite(threadId));
          const held = cleanPauseHolds.get(threadId);
          if (held?.next === "wait" && held.turnId === TurnId.make(runId)) {
            if (queueGate !== undefined) yield* queueGate.release(threadId);
            yield* armWait(held);
          } else {
            yield* dropUnusedHold(threadId, runId);
          }
          return;
        }
        // A write turn is the latest run: the loop that started it was replaced (a late update of
        // its source run) or lost (a restart). Carry it on to its handoff, never skip it.
        const latestRun = latestStartedRun(withoutQueued(read.records).runs);
        const writeChain =
          latestRun === undefined ? null : handoffWriteChain(threadId, latestRun, read.allRuns);
        if (latestRun !== undefined && writeChain !== null) {
          yield* endSettle;
          if (!carriesOn(latestRun, DateTime.toEpochMillis(yield* DateTime.now))) return;
          // After a restart the in-memory queue gate is empty: re-hold it for a non-idle write
          // turn so what queued behind it waits for the handoff instead of starting first.
          if (
            queueGate !== undefined &&
            (writeChain.write.fallback ||
              writeChain.write.account ||
              sizeDue(handoffThreadFacts(withoutQueued(read.records)), read.settings.sizeTokens))
          ) {
            yield* queueGate.hold(threadId, writeChain.write.runId as RunId);
          }
          yield* finishWrite(threadId, latestRun, read.allRuns, waiting, undefined, new Set());
          return;
        }
        // Left queued by a write turn the thread has passed (a restart, the mode off meanwhile): its
        // notes are old, so it does not start.
        const left =
          read.queued === undefined
            ? null
            : parseHandoffMessageId(threadId, read.queued.userMessageId);
        if (left !== null && !leftDropped) {
          leftDropped = true;
          yield* withStores(dropBehindWrite(threadId, left.runId));
          // Read again: the messages that waited behind it count now.
          continue;
        }
        const latest = handoffThreadFacts(read.records).lastRun;
        // A late update of an earlier run replaced the latest run's timer or wait: take it over, as
        // upstream's idle compaction does. That run's turn end decides again, with the same ids, and
        // settles afresh. A timer that wakes to a newer run leaves it to that run's own turn end.
        if (trigger === "turn-end" && latest?.state === "completed" && latest.id !== runId) {
          runId = latest.id as RunId;
          slotWaitLogged = false;
          slotWaitSinceMs = undefined;
          queueReleased = false;
          yield* endSettle;
          continue;
        }
        const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
        const work = backgroundWait(read.records, nowMs);
        let facts = yield* decisionFacts(read, threadId, runId, nowMs);
        const waits = waitsWhenBusy();
        let decision = decideWithSizeFallback(facts, trigger, waits);
        // A turn end (or agent `handoff_now`) that hands off goes before what queued meanwhile
        // (the decider's view): it then holds the queue, and what queued reaches the fresh session.
        if (
          queueGate !== undefined &&
          !queueReleased &&
          (trigger === "turn-end" || (trigger === "asked" && waits)) &&
          !holdsQueue(decision, facts)
        ) {
          const aloneFacts = yield* decisionFacts(
            { ...read, records: withoutQueued(read.records) },
            threadId,
            runId,
            nowMs,
          );
          const alone = decideWithSizeFallback(aloneFacts, trigger, waits);
          if (holdsQueue(alone, aloneFacts)) {
            facts = aloneFacts;
            decision = alone;
          }
        }
        const sourceStoppedAfterMs =
          trigger === "asked" && !waitsWhenBusy() ? pressed.get(threadId)?.atMs : undefined;
        // A person's Stop on the source run (during settle or wait) cancels the handoff and releases the gate.
        const takenBack =
          (decision.kind === "handoff" || decision.kind === "wait") &&
          (yield* withStores(
            handoffTakenBack(threadId, `handoff:${threadId}:${runId}`, sourceStoppedAfterMs),
          ).pipe(Effect.orElseSucceed(() => false)));
        if (takenBack) {
          decision = { kind: "skip", reason: "last-run-not-completed" };
        }
        const heldPause = cleanPauseHolds.get(threadId);
        // A `pause`-held turn waits for its account to have room instead of handing off on the
        // spent account (even past `sizeTokens` or while waiting on background work), unless
        // explicitly asked or moving to another account.
        if (
          !takenBack &&
          heldPause?.next === "wait" &&
          heldPause.turnId === TurnId.make(runId) &&
          !(decision.kind === "skip" && decision.reason === "newer-run") &&
          !(trigger === "asked" && (decision.kind === "handoff" || decision.kind === "wait")) &&
          !(read.account?.due === true && decision.kind === "handoff")
        ) {
          yield* endSettle;
          yield* leavePlace(waiting);
          clearMarks(threadId, waiting);
          if (queueGate !== undefined) {
            yield* queueGate.release(threadId, { settles: settledBy(read.records.runs) });
          }
          return yield* armWait(heldPause);
        }
        const workUntilMs = decision.kind === "wait" ? decision.untilMs : undefined;
        if (workUntilMs !== undefined) waitedSince.set(threadId, work.since);
        // The limit for background work also counts while the old session runs on with a message
        // that was queued or has started. A run under way hides the work: read it as at its end.
        else if (
          trigger === "turn-end" &&
          (decision.kind === "wait" ||
            (decision.kind === "skip" && decision.reason === "newer-run")) &&
          sizeDue(handoffThreadFacts(withoutQueued(read.records)), read.settings.sizeTokens)
        ) {
          const started = withoutQueued(read.records);
          const underWay = latestStartedRun(started.runs);
          const atItsEnd = underWay === undefined ? started : recordsAtRunEnd(started, underWay.id);
          waitedSince.set(threadId, backgroundWait(atItsEnd, nowMs).since);
        }
        if (decision.kind !== "handoff") yield* endSettle;
        // Not due now: it needs no slot, so it holds no place from the waiters behind it.
        if (decision.kind !== "handoff") yield* leavePlace(waiting);
        // Keep the slot-waiting chip visible across re-checks while still waiting in line for a slot.
        const keepSlotMark =
          decision.kind === "handoff" &&
          waiting.key !== undefined &&
          waitingOn.get(threadId)?.loop === waiting &&
          waitingOn.get(threadId)?.blockers.some((blocker) => blocker.kind === "slot-waiting") ===
            true;
        if (!keepSlotMark && waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        if (handingOff.get(threadId)?.loop === waiting) handingOff.delete(threadId);
        if (decision.kind === "handoff") handingOff.set(threadId, { loop: waiting, runId });
        // Due, it holds the thread's queue until its run starts; anything else lets the queue go.
        if (queueGate !== undefined) {
          yield* holdsQueue(decision, facts) && !queueReleased
            ? queueGate.hold(threadId, runId)
            : queueGate.release(threadId, { settles: settledBy(read.records.runs) });
        }
        // The turn's end does not hand off now: a hold of it would go unused.
        if (decision.kind === "skip" || decision.kind === "sleep") {
          yield* dropUnusedHold(threadId, runId);
        }
        if (decision.kind === "skip") return;
        if (decision.kind === "sleep") {
          yield* Effect.sleep(Duration.millis(decision.untilMs - nowMs));
          trigger = "idle-timer";
          continue;
        }
        if (decision.kind === "wait") {
          // A person's press is not queued: busy again before it sent, the press ends and the
          // loop goes on as the turn end's it replaced (its wait, then its idle handoff). The
          // person may ask again.
          if (trigger === "asked" && !waitsWhenBusy()) {
            trigger = "turn-end";
            if (pressed.get(threadId)?.loop === waiting) pressed.delete(threadId);
            continue;
          }
          waitingOn.set(threadId, { loop: waiting, blockers: decision.blockers });
          yield* Effect.logInfo("handoff waiting", { threadId, blockers: decision.blockers });
          // Read again when the thread changes: the work ending decides, not only the next turn.
          // Work that never ends (an orchestrator always has some) is waited for only until its
          // limit, and the size guard refuses new background work meanwhile.
          yield* workUntilMs === undefined
            ? Deferred.await(wake)
            : Deferred.await(wake).pipe(
                Effect.timeoutOrElse({
                  duration: Duration.millis(workUntilMs - nowMs),
                  orElse: () => Effect.void,
                }),
              );
          continue;
        }
        // Settle first, on upstream's own view: the relay holds a "finished" alert while a run may
        // continue, longer while a child, a PR watch or a request shows, and a handoff run that
        // starts in that hold drops the person's alert for their own turn. Only a settle that saw
        // the finish shown at every check sends a quiet handoff (handoffQuiet.ts); else it alerts.
        settle ??= {
          timer: yield* Effect.forkChild(Effect.sleep(Duration.millis(HANDOFF_SETTLE_MS))),
          loud: false,
        };
        yield* checkRelayView;
        // Not shown as finished once, the handoff alerts anyway: the rest of the settle earns
        // nothing. An idle one keeps it, as nothing waits for that handoff.
        const settleSpent = () => settle?.loud === true && decision.reason !== "idle";
        if (settle.timer.pollUnsafe() === undefined && !settleSpent()) {
          // Until the settle ends: an event of this thread reads it all again (busy work ends the
          // settle); any thread's request or run, or a second passing, checks the relay's view.
          while (true) {
            const next = yield* Effect.raceFirst(
              Effect.raceFirst(
                Fiber.join(settle.timer).pipe(Effect.as("read" as const)),
                Deferred.await(wake).pipe(Effect.as("read" as const)),
              ),
              Effect.raceFirst(
                Deferred.await(anyRequestOrRun),
                Effect.sleep(Duration.millis(HANDOFF_SETTLE_CHECK_MS)),
              ).pipe(Effect.as("check" as const)),
            );
            if (next === "read") break;
            yield* checkRelayView;
            if (settleSpent()) break;
          }
          continue;
        }
        const run = read.records.runs.find((candidate) => candidate.id === runId);
        if (run === undefined) return;
        const { source, command } = read.settings;
        let commandResult: HandoffCommand.HandoffCommandResult | undefined;
        if (source === "command" && command !== undefined) {
          const key = `${decision.commandId}\n${command.join("\n")}`;
          if (commandRun?.key !== key) {
            const result = yield* commandSource.run({
              command,
              threadId,
              projectId: read.records.thread.projectId,
            });
            commandRun = { key, result };
          }
          commandResult = commandRun.result;
          if (!commandResult.ok) {
            yield* Effect.logWarning("handoff command failed", {
              threadId,
              reason: commandResult.reason,
              trigger: decision.reason,
            });
            // At the idle trigger nothing is sent; at the size backstop parts 1, 3 and 4 are.
            if (decision.reason === "idle") return;
          }
        }
        const ids = {
          commandId: decision.commandId,
          messageId: settle.loud
            ? `${decision.messageId}${HANDOFF_LOUD_SUFFIX}`
            : decision.messageId,
        };
        // The command waiting for a slot or refused: the handoff, or the write turn before it.
        let place = decision.commandId;
        let messageId = ids.messageId;
        let outcome: Effect.Success<ReturnType<typeof send>> | undefined;
        let agentResult: HandoffAgentResult | undefined;
        if (source === "agent") {
          if (read.limitHitRunId === run.id) {
            // Its account is at its limit: a write turn there would fail too.
            agentResult = {
              ok: false,
              reason: "the old session's account is at its usage limit, so it wrote none",
            };
            yield* Effect.logWarning("handoff sent without a write turn", {
              threadId,
              reason: agentResult.reason,
            });
          } else if (
            (decision.reason === "size" || decision.reason === "account") &&
            (yield* lastWriteTimedOut(threadId, read.records.runs))
          ) {
            agentResult = { ok: false, reason: "the last write turn did not end in time" };
            yield* Effect.logWarning("handoff sent without a write turn", {
              threadId,
              reason: agentResult.reason,
            });
          } else {
            // Normal turn on the old session (same model, no fresh context). `:account` keeps the
            // account reason across a restart; `:fallback` marks non-idle triggers so their failure
            // stays quiet and falls back (at idle nothing follows a failed write turn).
            const writeIds = handoffWriteIds(threadId, run.id, {
              loud: settle.loud,
              fallback: decision.reason !== "idle",
              account: decision.reason === "account",
            });
            const written = yield* withStores(
              dispatchHandoff(
                {
                  type: "message.dispatch",
                  commandId: CommandId.make(writeIds.commandId),
                  messageId: MessageId.make(writeIds.messageId),
                  threadId,
                  text: handoffWriteText(
                    read.settings.instructions,
                    sessionStartRun(read.records.runs)?.status === "completed",
                  ),
                  attachments: [],
                  createdBy: "agent",
                  creationSource: "server",
                  dispatchMode: { type: "start_immediately" },
                },
                decision.reason === "size"
                  ? sizeHolds(read.records, read.settings.refuseMarginTokens, nowMs).holds
                  : undefined,
                undefined,
                "now",
                sourceStoppedAfterMs,
              ),
            );
            if (written === "sent") {
              const runs = yield* readRuns(threadId);
              const write = runs.find(
                (candidate) => candidate.userMessageId === writeIds.messageId,
              );
              if (write === undefined) return;
              yield* endSettle;
              yield* finishWrite(threadId, write, runs, waiting, decision.reason, new Set());
              return;
            }
            // Dropped or queued behind a newer run: that run's turn end decides.
            if (written === "dropped" || written === "cancelled") return;
            place = writeIds.commandId;
            messageId = writeIds.messageId;
            outcome = written;
          }
        }
        outcome ??= yield* send(
          threadId,
          run,
          ids,
          read,
          decision.reason,
          commandResult,
          agentResult,
        );
        let currentRead = read;
        while (waitsForSlot(outcome)) {
          if (waiting.key !== handoffPlace(place).key) yield* leavePlace(waiting);
          waiting.key = handoffPlace(place).key;
          const slotNowMs = DateTime.toEpochMillis(yield* DateTime.now);
          slotWaitSinceMs ??= slotNowMs;
          waitingOn.set(threadId, {
            loop: waiting,
            blockers: [{ kind: "slot-waiting", detail: outcome.detail }],
          });
          // Settled already: it decides again and checks the relay's view, without a new settle.
          if (!slotWaitLogged) yield* logSlotWait(threadId, outcome);
          slotWaitLogged = true;
          // Do not block interactive user sends on SlotGate, and bound non-interactive queue holds.
          const releasedQueue =
            queueGate?.isHeld(threadId) === true &&
            (currentRead.queuedUserSend || slotHoldExpired(slotWaitSinceMs, run, slotNowMs));
          if (releasedQueue) {
            queueReleased = true;
            yield* queueGate.release(threadId, {
              heldFor: runId,
              settles: settledBy(currentRead.records.runs),
            });
          }
          if (releasedQueue && (currentRead.queuedUserSend || currentRead.hasQueuedRun)) {
            yield* Effect.yieldNow;
            if (agentResult === undefined) break;
          } else {
            // The loop's own wake decides again; a send again waits on a fresh one each time.
            const slotWake = agentResult === undefined ? wake : yield* Deferred.make<void>();
            wakes.set(threadId, slotWake);
            yield* Deferred.await(slotWake).pipe(
              Effect.timeoutOrElse({ duration: HANDOFF_SLOT_RETRY, orElse: () => Effect.void }),
            );
            // Decides again (the write turn too); only the fallback without a write turn sends again.
            if (agentResult === undefined) break;
          }
          const again = yield* readThread(threadId);
          if (again === null) return;
          currentRead = again;
          outcome = yield* send(threadId, run, ids, again, decision.reason, undefined, agentResult);
        }
        if (!waitsForSlot(outcome)) {
          slotWaitSinceMs = undefined;
          if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
        }
        if (typeof outcome !== "object") return;
        if (outcome.type === "refused") {
          const canEndWork =
            decision.reason === "size" && parseHandoffMessageId(threadId, messageId) !== null;
          if (
            !(yield* tryRefusedAgain(threadId, run, messageId, outcome, {
              session: currentRead.records.thread.activeProviderThreadId,
              canEndWork,
              settles: settledBy(currentRead.records.runs),
              onReleaseQueue: () => {
                queueReleased = true;
              },
            }))
          ) {
            return;
          }
        }
      }
    },
    (effect, threadId, _sourceRunId, waiting) =>
      effect.pipe(
        Effect.tapError((cause) =>
          Effect.andThen(
            Effect.andThen(
              leavePlace(waiting),
              Effect.sync(() => clearMarks(threadId, waiting)),
            ),
            Effect.andThen(
              queueGate === undefined ? Effect.void : queueGate.release(threadId),
              Effect.logWarning("handoff: a read failed", { threadId, cause }),
            ),
          ),
        ),
        Effect.retry({
          schedule: Schedule.spaced(HANDOFF_REFUSED_RETRY),
          times: HANDOFF_AGENT_WAIT_MS / Duration.toMillis(HANDOFF_REFUSED_RETRY),
          while: (error) => error._tag !== "ProjectionStoreThreadNotFoundError",
        }),
        Effect.catch((cause) => Effect.logWarning("handoff skipped", { threadId, cause })),
      ),
  );

  /** Replaced by a newer run's timer, or stopped: its place in the line and its marks go with it. */
  const handOffWhenDue = (
    threadId: ThreadId,
    sourceRunId: RunId,
    trigger: "turn-end" | "idle-timer" | "asked" | "requested" = "turn-end",
  ) => {
    const waiting: Waiting = { key: undefined };
    const marked = Effect.flatMap(DateTime.now, (now) =>
      Effect.sync(() => {
        if (trigger === "asked" || trigger === "requested") {
          pressed.set(threadId, {
            loop: waiting,
            runId: sourceRunId,
            waits: trigger === "requested",
            atMs: DateTime.toEpochMillis(now),
          });
        }
      }),
    );
    // `FiberMap.run` puts a fiber in the map only at its first pause. Pause before the first read
    // (which can resume a press's fiber): else that press finds no timer, and this late install
    // interrupts it. The press's mark comes first: a late update of the pressed run must find it.
    return Effect.andThen(
      Effect.andThen(marked, Effect.yieldNow),
      handOffLoop(threadId, sourceRunId, waiting, trigger),
    ).pipe(
      Effect.ensuring(
        Effect.andThen(
          leavePlace(waiting),
          Effect.sync(() => {
            clearMarks(threadId, waiting);
            // Only here: the loop clears its other marks at each decision, and a late update
            // between two decisions must still find the press.
            if (pressed.get(threadId)?.loop === waiting) pressed.delete(threadId);
          }),
        ),
      ),
      // Replaced (interrupted), the new loop owns the queue hold; ended, this one lets go.
      // Judged once this fiber has left the map, so a write turn's end in between is not lost.
      Effect.onExit((exit) =>
        Exit.isFailure(exit) && Cause.hasInterrupts(exit.cause)
          ? Effect.void
          : Effect.flatMap(Effect.fiber, (self) =>
              Effect.asVoid(
                Effect.forkDetach(
                  Effect.andThen(Fiber.await(self), releaseUnlessUnderWay(threadId)),
                ),
              ),
            ),
      ),
      // The whole timer, its clean-up too (the loop's own span ends before it).
      Effect.withSpan("HandoffService.handOffTimer"),
    );
  };

  /** The decision for the thread's latest run, as a person's press would ask it; null when off. */
  const askDecision = Effect.fn("HandoffService.askDecision")(function* (threadId: ThreadId) {
    const read = yield* readThread(threadId);
    if (read === null) return null;
    const facts = yield* factsFor(read.records);
    const runId = facts.lastRun?.id;
    const decision =
      runId === undefined
        ? ({ kind: "skip", reason: "no-runs" } as const)
        : handoffDecision({
            ...facts,
            trigger: "asked",
            runId,
            threadId,
            mode: read.mode,
            source: read.settings.source,
            sizeTokens: read.settings.sizeTokens,
            idleTokens: read.settings.idleTokens,
            nowMs: DateTime.toEpochMillis(yield* DateTime.now),
          });
    // The turn running now (an agent's request is made in it); a queued run behind it is not it.
    const activeRunId = read.records.runs.find(isActiveRun)?.id;
    return { runId, decision, usedTokens: facts.usedTokens, activeRunId };
  });

  const toAnswer = (
    decision: NonNullable<Effect.Success<ReturnType<typeof askDecision>>>["decision"],
  ): HandoffAskAnswer =>
    decision.kind === "skip"
      ? { kind: "skip", reason: decision.reason }
      : decision.kind === "wait"
        ? { kind: "wait", blockers: decision.blockers }
        : { kind: "started" };

  /**
   * A person's "Hand off now": the same decision, check, settle and ids as a turn end's, so a
   * second press or a turn end at the same time sends one handoff. Not quiet now: answers what it
   * waits on, and starts nothing.
   */
  const ask = Effect.fn("HandoffService.ask")(function* (threadId: ThreadId) {
    const asked = yield* askDecision(threadId);
    if (asked === null) return { kind: "off" } as const satisfies HandoffAskAnswer;
    const answer = toAnswer(asked.decision);
    if (answer.kind !== "started" || asked.runId === undefined) return answer;
    // A loop already handing this run off (settling or sending), or an earlier press, is left to finish.
    if (!ownsRun(threadId, asked.runId)) {
      yield* FiberMap.run(
        timers,
        threadId,
        handOffWhenDue(threadId, asked.runId as RunId, "asked"),
      );
    }
    return answer;
  });

  /**
   * An agent's `handoff_now` for its own thread: the press's decision, made for the running turn.
   * That turn's end then hands off as a press does, once the thread is quiet (it waits, as the size
   * backstop does). A turn that fails or is interrupted, or a newer run, drops the request. No turn
   * running (a call outside one): handed off now, once quiet.
   */
  const request = Effect.fn("HandoffService.request")(function* (threadId: ThreadId) {
    const asked = yield* askDecision(threadId);
    if (asked === null) return { kind: "off" } as const satisfies HandoffRequestAnswer;
    if (asked.decision.kind === "skip" || asked.runId === undefined) {
      return {
        kind: "skip",
        reason: asked.decision.kind === "skip" ? asked.decision.reason : "no-runs",
      } as const satisfies HandoffRequestAnswer;
    }
    if (asked.activeRunId !== undefined) {
      requested.set(threadId, asked.activeRunId);
      return { kind: "queued" } as const satisfies HandoffRequestAnswer;
    }
    if (ownsRun(threadId, asked.runId)) {
      // A handoff for this run is under way already (a person's press, an earlier request, or one
      // sending now): start no second one. A press then waits out a busy thread as a request does,
      // so the agent's request is not dropped with it.
      const mark = pressed.get(threadId);
      if (mark?.runId === asked.runId) mark.waits = true;
      return { kind: "already" } as const satisfies HandoffRequestAnswer;
    }
    yield* FiberMap.run(
      timers,
      threadId,
      handOffWhenDue(threadId, asked.runId as RunId, "requested"),
    );
    return { kind: "started" } as const satisfies HandoffRequestAnswer;
  });

  /** The thread's handoff for the thread menu and the chip; off for a thread it cannot read. */
  const threadState = Effect.fn("HandoffService.threadState")(function* (threadId: ThreadId) {
    const asked = yield* askDecision(threadId);
    if (asked === null) {
      return { on: false, usedTokens: null, ask: { kind: "off" }, waitingOn: [] } as const;
    }
    const size = asked.usedTokens;
    return {
      on: true,
      usedTokens: size !== undefined && Number.isFinite(size) ? size : null,
      // A thread handing off now answers `started`: a press leaves it to finish.
      ask:
        asked.runId !== undefined && ownsRun(threadId, asked.runId)
          ? { kind: "started" }
          : toAnswer(asked.decision),
      waitingOn: waitingOn.get(threadId)?.blockers ?? [],
    } satisfies HandoffThreadState;
  });

  /** Every held queued run was last changed by restart recovery (`recoveryCancels.ts`). */
  const heldByRecovery = (threadId: ThreadId, runs: ReadonlyArray<OrchestrationV2Run>) => {
    const held = runs.filter((one) => one.status === "queued" && one.queueHeld === true);
    if (held.length === 0 || Option.isNone(recoveryCancels)) return Effect.succeed(false);
    return Effect.forEach(held, (one) =>
      recoveryCancels.value.lastChangedByRecovery(threadId, one.id),
    ).pipe(
      Effect.map((byRecovery) => byRecovery.every(Boolean)),
      Effect.catch((cause) =>
        Effect.logWarning("handoff could not read who held the queue; it stays held", {
          threadId,
          cause,
        }).pipe(Effect.as(false)),
      ),
    );
  };

  /** A handoff run that ended: keep the thread read, or send the same text once more if it failed. */
  /**
   * A delegated child's moved turn that failed in the fresh session: that failure is its task's one
   * result, and a retry would work on beside the parent that already has it. Unread counts as no.
   */
  const endsWithItsTask = (
    run: OrchestrationV2Run,
    handoff: { readonly turn: boolean },
  ): Effect.Effect<boolean> =>
    !handoff.turn || run.status !== "failed"
      ? Effect.succeed(false)
      : projections.getThread(run.threadId).pipe(
          Effect.map(isDelegatedAppThread),
          Effect.orElseSucceed(() => false),
        );

  const handoffRunEnded = Effect.fn("HandoffService.handoffRunEnded")(
    function* (
      run: OrchestrationV2Run,
      source: { readonly runId: string; readonly retry: boolean; readonly turn: boolean },
      /** Restart recovery cancelled it before it started (`sendCutAgain`). */
      cutUnstarted = false,
    ) {
      const threadId = run.threadId;
      if (run.status === "completed") {
        const thread = yield* projections.getThread(threadId);
        const { runs, turnItems } = yield* projections.getThreadRecords(
          threadId,
          ["runs", "turnItems"],
          { turnItemRunIds: [run.id], turnItemTypes: ["run_interrupt_request"] },
        );
        const sourceDone = runs.find((candidate) => candidate.id === source.runId)?.completedAt;
        // Read before the handoff stays read: the handoff's own completion is nothing new, but for a
        // moved turn, whose answer it is.
        if (
          !source.turn &&
          run.completedAt !== null &&
          sourceDone != null &&
          thread.lastVisitedAt !== null &&
          DateTime.toEpochMillis(thread.lastVisitedAt) >= DateTime.toEpochMillis(sourceDone)
        ) {
          yield* orchestrator.dispatch({
            type: "thread.visit",
            commandId: CommandId.make(`server:handoff-read:${threadId}:${run.id}`),
            threadId,
            visitedAt: DateTime.formatIso(run.completedAt),
          });
        }
        // A handoff resent after a restart (or started while recovery held the queue) may leave
        // user follow-ups `queueHeld: true` after it completes cleanly; resume them unless stopped.
        // Only recovery's hold: a person's Stop or an unread steer still waits for the person.
        if (!handoffWriteStopped(turnItems) && (yield* heldByRecovery(threadId, runs))) {
          yield* withStores(resumeBehindStarted(run, runs));
        }
        return;
      }
      // A stopped handoff stays stopped: the person's Stop is not overridden by a retry.
      const retryableStatus =
        run.status === "failed" ||
        (run.status === "cancelled" && (run.startedAt !== null || cutUnstarted));
      if (source.retry || !retryableStatus || (yield* endsWithItsTask(run, source))) {
        return yield* Effect.logWarning("handoff not delivered; its text stays in the thread", {
          threadId,
          runId: run.id,
          status: run.status,
        });
      }
      if (run.status === "cancelled") {
        const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
          turnItemRunIds: [run.id],
          turnItemTypes: ["run_interrupt_request"],
        });
        if (handoffWriteStopped(turnItems)) {
          return yield* Effect.logWarning("handoff not delivered; its text stays in the thread", {
            threadId,
            runId: run.id,
            status: run.status,
          });
        }
      }
      const current = yield* serverSettings.getSettings;
      const read = yield* readThread(threadId);
      const { messages } = yield* projections.getThreadRecords(threadId, ["messages"], {
        messageIds: [run.userMessageId],
      });
      const message = messages.find((candidate) => candidate.id === run.userMessageId);
      if (read === null || message === undefined) return;
      // When the first handoff send failed at its account's usage limit, recompute the account plan
      // so `:retry1` fails over to the next open account rather than retrying on the spent one.
      const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
        turnItemRunIds: [run.id],
        turnItemTypes: ["error"],
      });
      const failure = latestRootProviderFailure(run, turnItems);
      const limitHit =
        failure?.class === "usage_limit" &&
        limitFailureCounts(failure.resetAt ?? null, DateTime.toEpochMillis(yield* DateTime.now))
          ? { resetAt: failure.resetAt ?? null }
          : undefined;
      const retryAccount =
        limitHit === undefined
          ? null
          : yield* accountPlan(
              current,
              { ...read.records.thread, modelSelection: run.modelSelection },
              run.modelSelection,
              limitHit,
              { failedHandoffRun: run },
            );
      const proposed = retryAccount?.selection ?? run.modelSelection;
      const policyPlan =
        limitHit !== undefined && handoffModelPolicyOn(read.modelPolicy)
          ? handoffModelPlan({
              policy: read.modelPolicy,
              providers: yield* providerRegistry.getProviders,
              selection: proposed,
            })
          : { selection: proposed, switched: false, note: undefined };
      const retrySelection = policyPlan.selection;
      if (limitHit !== undefined && retrySelection.instanceId === run.modelSelection.instanceId) {
        return yield* Effect.logWarning(
          "handoff not sent again: its account is at its usage limit and no open account can take it",
          { threadId, runId: run.id, instanceId: run.modelSelection.instanceId },
        );
      }
      if (retryAccount?.moved !== undefined) {
        yield* Effect.logInfo("handoff moves the thread's new session to another account", {
          threadId,
          ...retryAccount.moved,
        });
      }
      // The retry sends on its target model, which may not be the one the setting names now:
      // check that instance too, by the same rule. Off or gone: no retry; its text stays.
      const blocked = yield* handoffInstanceBlocked(
        current,
        read.records.thread.projectId,
        retrySelection.instanceId,
      ).pipe(
        Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
        Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
      );
      if (blocked !== null) {
        return yield* Effect.logWarning("handoff not sent again: its run's instance cannot run", {
          threadId,
          runId: run.id,
          ...blocked,
        });
      }
      const messageId = `${run.userMessageId}${HANDOFF_RETRY_SUFFIX}`;
      const commandId = `server:${messageId}`;
      const resend = withStores(
        dispatchHandoff(
          {
            type: "message.dispatch",
            commandId: CommandId.make(commandId),
            messageId: MessageId.make(messageId),
            threadId,
            // Older versions could persist an over-budget handoff. Its notes remain in history.
            text: fitsHandoff(message.text)
              ? message.text
              : source.turn
                ? [HANDOFF_MOVE_NOTES_IN_THREAD, HANDOFF_MOVE_RULES].join("\n\n")
                : [HANDOFF_NOTES_IN_THREAD, HANDOFF_RULES].join("\n\n"),
            attachments: [],
            createdBy: "agent",
            creationSource: "server",
            freshContext: true,
            modelSelection: retrySelection,
            dispatchMode: { type: "start_immediately" },
            ...(source.turn ? carriesTask(threadId, run) : {}),
          },
          // As its first send: a child result still landing arrives in this thread either way.
          (blocker) => blocker.kind !== "child-result-waiting",
        ),
      );
      const waiting: Waiting = { key: undefined };
      let currentRead = read;
      let slotWaitSinceMs: number | undefined;
      // The busy check runs again at each try: a thread that moved on drops it.
      let outcome = yield* resend;
      if (waitsForSlot(outcome)) yield* logSlotWait(threadId, outcome);
      // Its place in the line and UI mark go when it stops waiting, whichever way.
      yield* Effect.gen(function* () {
        while (typeof outcome === "object") {
          if (outcome.type === "refused") {
            slotWaitSinceMs = undefined;
            if (waitingOn.get(threadId)?.loop === waiting) waitingOn.delete(threadId);
            if (
              !(yield* tryRefusedAgain(threadId, run, messageId, outcome, {
                session: currentRead.records.thread.activeProviderThreadId,
                canEndWork: false,
                heldFor: source.runId as RunId,
                settles: settledBy(currentRead.records.runs),
              }))
            ) {
              return;
            }
          } else {
            waiting.key = handoffPlace(commandId).key;
            const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
            slotWaitSinceMs ??= nowMs;
            waitingOn.set(threadId, {
              loop: waiting,
              blockers: [{ kind: "slot-waiting", detail: outcome.detail }],
            });
            const releasedQueue =
              queueGate?.isHeld(threadId) === true &&
              (currentRead.queuedUserSend || slotHoldExpired(slotWaitSinceMs, run, nowMs));
            if (releasedQueue) {
              yield* queueGate.release(threadId, {
                heldFor: source.runId as RunId,
                settles: settledBy(currentRead.records.runs),
              });
            }
            if (releasedQueue && (currentRead.queuedUserSend || currentRead.hasQueuedRun)) {
              yield* Effect.yieldNow;
            } else {
              const wake = yield* Deferred.make<void>();
              wakes.set(threadId, wake);
              yield* Deferred.await(wake).pipe(
                Effect.timeoutOrElse({ duration: HANDOFF_SLOT_RETRY, orElse: () => Effect.void }),
              );
            }
          }
          const again = yield* readThread(threadId);
          if (again === null) return;
          currentRead = again;
          outcome = yield* resend;
        }
        if (outcome === "sent" && retryAccount?.keep != null) {
          yield* keepAccountMove(threadId, retryAccount.keep);
        }
      }).pipe(
        Effect.ensuring(
          Effect.andThen(
            leaveLine(gate, [handoffPlace(commandId).key]),
            Effect.sync(() => clearMarks(threadId, waiting)),
          ),
        ),
      );
    },
    (effect, run) =>
      effect.pipe(
        Effect.catch((cause) =>
          Effect.logWarning("handoff follow-up failed", { threadId: run.threadId, cause }),
        ),
      ),
  );

  const runFollowUp = (
    run: OrchestrationV2Run,
    handoff: { readonly runId: string; readonly retry: boolean; readonly turn: boolean },
    options?: { readonly onlyIfMissing?: boolean },
  ): Effect.Effect<void> =>
    Effect.asVoid(
      FiberMap.run(
        followUps,
        run.threadId,
        Effect.sync(() => {
          followUpRun.set(run.threadId, run.id);
        }).pipe(
          Effect.andThen(handoffRunEnded(run, handoff)),
          Effect.ensuring(
            Effect.sync(() => {
              if (followUpRun.get(run.threadId) === run.id) followUpRun.delete(run.threadId);
            }),
          ),
          Effect.onExit((exit) =>
            Exit.isFailure(exit) && Cause.hasInterrupts(exit.cause)
              ? Effect.void
              : Effect.flatMap(Effect.fiber, (self) =>
                  Effect.asVoid(
                    Effect.forkDetach(
                      Effect.andThen(Fiber.await(self), releaseUnlessUnderWay(run.threadId)),
                    ),
                  ),
                ),
          ),
        ),
        options,
      ),
    );

  /**
   * The write turn that is still the thread's last run, so no handoff followed it, and how long ago
   * it ended; undefined for none, one that ended over `HANDOFF_REARM_NOTICE_LOOKBACK` ago, or one
   * whose end sends none (not completed, no fallback).
   */
  const unsentNotes = (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
    nowMs: number,
  ) => {
    const run = latestStartedRun(withoutQueued({ runs }).runs);
    const write = run === undefined ? undefined : handoffWriteChain(threadId, run, runs)?.write;
    if (run === undefined || write === undefined) return undefined;
    const endedAgoMs =
      run.completedAt === null ? 0 : nowMs - DateTime.toEpochMillis(run.completedAt);
    return (run.status === "completed" || write.fallback) &&
      endedAgoMs <= Duration.toMillis(HANDOFF_REARM_NOTICE_LOOKBACK)
      ? { run, sourceRunId: write.runId as RunId, endedAgoMs }
      : undefined;
  };

  /**
   * A started handoff (or idle write turn) cancelled by server recovery within the notes lookback,
   * which otherwise strands a recovery-held queue when upstream has no continuation for it.
   */
  const recoveryCancelledHandoff = (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
    nowMs: number,
  ) => {
    const run = latestStartedRun(withoutQueued({ runs }).runs);
    if (run === undefined || run.status !== "cancelled" || run.startedAt === null) return undefined;
    const endedAgoMs =
      run.completedAt === null ? 0 : nowMs - DateTime.toEpochMillis(run.completedAt);
    if (endedAgoMs > Duration.toMillis(HANDOFF_REARM_NOTES_LOOKBACK)) return undefined;
    const parsed = parseHandoffMessageId(threadId, run.userMessageId);
    if (parsed !== null) return { kind: "handoff" as const, run, parsed };
    const write = handoffWriteChain(threadId, run, runs)?.write;
    return write !== undefined && !write.fallback
      ? { kind: "idle-write" as const, run }
      : undefined;
  };

  /** `cutSendToRepeat`, within the notes lookback. */
  const unstartedCut = (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
    nowMs: number,
  ) => {
    const run = cutSendToRepeat(threadId, runs);
    if (run === undefined) return undefined;
    const endedAgoMs =
      run.completedAt === null ? 0 : nowMs - DateTime.toEpochMillis(run.completedAt);
    return endedAgoMs <= Duration.toMillis(HANDOFF_REARM_NOTES_LOOKBACK) ? run : undefined;
  };

  /** Upstream's Resume for a queue recovery held behind a cut handoff, unless a person put the thread aside. */
  const resumeRecoveryHold = Effect.fn("HandoffService.resumeRecoveryHold")(function* (
    threadId: ThreadId,
    cutRunId: RunId,
  ) {
    const { thread, runs } = yield* projections.getThreadRecords(threadId, ["runs"], {});
    if (!runs.some((run) => run.status === "queued" && run.queueHeld === true)) return;
    const now = yield* DateTime.now;
    if (
      thread.settledOverride === "settled" ||
      (thread.snoozedUntil != null && DateTime.isGreaterThan(thread.snoozedUntil, now))
    )
      return;
    yield* orchestrator
      .dispatch({
        type: "queue.resume",
        commandId: CommandId.make(`server:handoff-recovery-resume:${threadId}:${cutRunId}`),
        threadId,
      })
      .pipe(
        Effect.catch((cause) =>
          Effect.logWarning("handoff recovery-held queue not resumed", { threadId, cause }),
        ),
      );
  });

  /**
   * Sends a cut handoff once more as its `:retry1`, a cut write turn as its `:resend`, where upstream
   * sends an unattended prompt again: fixed ids, so a later restart makes no new run. Its held
   * queue waits for that send, else resumes here (setting off: `queuedRunsAtReady.ts`).
   */
  const sendCutAgain = Effect.fn("HandoffService.sendCutAgain")(function* (
    entry: { readonly id: ThreadId; readonly projectId: ProjectId },
    cut: OrchestrationV2Run,
    current: Effect.Success<typeof serverSettings.getSettings>,
    followUps: FiberMap.FiberMap<ThreadId>,
  ) {
    if (!resolveProjectSettings(current, entry.projectId).settings.continueThreadsAfterServerUpdate)
      return;
    const records = yield* projections.getThreadRecords(
      entry.id,
      ["runtimeRequests", "providerTurns", "turnItems", "messages"],
      { turnItemTypes: ["secret_request"], messageIds: [cut.userMessageId] },
    );
    const blocked =
      restartContinuationBlocked(records, cut, yield* DateTime.now, false) ||
      (yield* restartStopRequested(projections.getThreadRecords, records.thread, cut));
    const handoff = parseHandoffMessageId(entry.id, cut.userMessageId);
    if (!blocked && handoff !== null) {
      const retryId = `${cut.userMessageId}${HANDOFF_RETRY_SUFFIX}`;
      yield* FiberMap.run(
        followUps,
        entry.id,
        handoffRunEnded(cut, handoff, true).pipe(
          Effect.andThen(projections.getThreadRecords(entry.id, ["runs"], {})),
          Effect.flatMap(({ runs }) =>
            runs.some((run) => run.userMessageId === retryId)
              ? Effect.void
              : resumeRecoveryHold(entry.id, cut.id),
          ),
        ),
      );
      return yield* Effect.logInfo("handoff a restart cancelled before it started sent again", {
        threadId: entry.id,
        runId: cut.id,
      });
    }
    const write = parseHandoffWrite(entry.id, cut.userMessageId);
    const message = records.messages.find((candidate) => candidate.id === cut.userMessageId);
    if (!blocked && write !== null && message !== undefined) {
      const ids = handoffWriteIds(entry.id, write.runId, {
        loud: write.loud,
        fallback: write.fallback,
        account: write.account,
        resend: true,
      });
      const outcome = yield* withStores(
        dispatchHandoff({
          type: "message.dispatch",
          commandId: CommandId.make(ids.commandId),
          messageId: MessageId.make(ids.messageId),
          threadId: entry.id,
          text: message.text,
          attachments: [],
          createdBy: "agent",
          creationSource: "server",
          dispatchMode: { type: "start_immediately" },
        }),
      );
      // Its end leads to the handoff as the first send's would (the turn end's loop).
      if (outcome === "sent") {
        return yield* Effect.logInfo(
          "handoff write turn a restart cancelled before it started sent again",
          { threadId: entry.id, runId: cut.id },
        );
      }
    }
    yield* resumeRecoveryHold(entry.id, cut.id);
  });

  /** Notes too old to hand off now: one notice, unless the handoff already left one. */
  const noticeOldNotes = Effect.fn("HandoffService.noticeOldNotes")(function* (
    threadId: ThreadId,
    notes: NonNullable<ReturnType<typeof unsentNotes>>,
  ) {
    yield* withStores(dropBehindWrite(threadId, notes.sourceRunId));
    const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
      turnItemRunIds: [notes.run.id, notes.sourceRunId],
      turnItemTypes: ["system_notice"],
    });
    if (turnItems.some((item) => item.title === HANDOFF_NOT_SENT_TITLE)) return;
    yield* withStores(
      noticeHandoffNotSent({
        threadId,
        messageId: `${HANDOFF_MESSAGE_PREFIX}${threadId}:${notes.sourceRunId}`,
        runId: notes.run.id,
        message: `Handoff not sent: the server stopped before it went out, and its notes are over ${Duration.toHours(HANDOFF_REARM_NOTES_LOOKBACK)} hours old. This session carries on; the next turn end decides again.`,
      }),
    );
  });

  /** At a start: a queued handoff the thread has passed, or that was taken back, does not wait on. */
  const dropPassed = Effect.fn("HandoffService.dropPassed")(function* (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const queued = handoffBehindWrite(threadId, runs);
    if (queued === undefined) return;
    const latest = latestStartedRun(withoutQueued({ runs }).runs);
    // A write turn still under way, or continued after the restart, leads to its handoff.
    if (
      latest === undefined ||
      handoffWriteChain(threadId, latest, runs) === null ||
      (yield* takenBackNow(threadId, queued.userMessageId))
    ) {
      yield* withStores(dropBehindWrite(threadId));
    }
  });

  /**
   * After a restart: each handoff thread's idle timer, if its prompt cache is warm. Not a turn end, so
   * the size backstop waits for the next one, except past the hard line, where the turn was cut short
   * for its handoff. `unsentNotes` go on to their handoff. A thread that has a loop by now keeps it.
   */
  const rearm = Effect.fn("HandoffService.rearm")(function* (
    followUps: FiberMap.FiberMap<ThreadId>,
  ) {
    const startMs = DateTime.toEpochMillis(yield* DateTime.now);
    const threads = yield* orchestrator.listActiveThreads();
    const lookbackMs = Duration.toMillis(HANDOFF_REARM_LOOKBACK);
    // Read once: a thread that never hands off reads its queue only. `readThread` reads the settings
    // again for each thread it reads.
    const current = yield* serverSettings.getSettings;
    for (const entry of threads) {
      const touchedAgoMs = startMs - DateTime.toEpochMillis(entry.updatedAt);
      if (touchedAgoMs > Duration.toMillis(HANDOFF_REARM_NOTICE_LOOKBACK)) continue;
      const { mode } = threadHandoffSettings(current, entry.projectId, entry.id);
      const rearmed = Effect.gen(function* () {
        // Queued before the restart, and off or blocked since: it must not start later.
        if (handoffWhen(mode) === "never") return yield* withStores(dropBehindWrite(entry.id));
        const { runs } = yield* projections.getThreadRecords(entry.id, ["runs"], {});
        const unstarted = unstartedCut(entry.id, runs, startMs);
        if (
          unstarted !== undefined &&
          Option.isSome(recoveryCancels) &&
          (yield* recoveryCancels.value.lastChangedByRecovery(entry.id, unstarted.id))
        ) {
          return yield* sendCutAgain(entry, unstarted, current, followUps);
        }
        const unfinished =
          unsentNotes(entry.id, runs, startMs) !== undefined ||
          recoveryCancelledHandoff(entry.id, runs, startMs) !== undefined;
        if (touchedAgoMs > lookbackMs) {
          // A settled thread sends none, so one still queued goes too.
          if (entry.settledAt !== null) return yield* withStores(dropBehindWrite(entry.id));
          if (!unfinished) return yield* dropPassed(entry.id, runs);
        }
        if (!unfinished && (yield* farFromFull(entry.id))) return yield* dropPassed(entry.id, runs);
        const read = yield* readThread(entry.id);
        if (read === null) return yield* withStores(dropBehindWrite(entry.id));
        const notes = unsentNotes(entry.id, read.allRuns, startMs);
        if (notes !== undefined) {
          if (notes.endedAgoMs > Duration.toMillis(HANDOFF_REARM_NOTES_LOOKBACK)) {
            return yield* noticeOldNotes(entry.id, notes);
          }
          carrying.add(notes.run.id);
          yield* FiberMap.run(timers, entry.id, handOffWhenDue(entry.id, notes.sourceRunId), {
            onlyIfMissing: true,
          });
          yield* Effect.logInfo("handoff after its write turn carried on after a restart", {
            threadId: entry.id,
            runId: notes.run.id,
          });
          return;
        }
        const cut = recoveryCancelledHandoff(entry.id, read.records.runs, startMs);
        if (cut !== undefined) {
          const after = yield* continuationOf(entry.id, cut.run);
          if (after.kind !== "none") return;
          const { turnItems } = yield* projections.getThreadRecords(entry.id, ["turnItems"], {
            turnItemRunIds: [cut.run.id],
            turnItemTypes: ["run_interrupt_request"],
          });
          if (handoffWriteStopped(turnItems)) return;
          if (cut.kind === "handoff" && !cut.parsed.retry) {
            yield* FiberMap.run(followUps, entry.id, handoffRunEnded(cut.run, cut.parsed));
            yield* Effect.logInfo("handoff cancelled by recovery retried after a restart", {
              threadId: entry.id,
              runId: cut.run.id,
            });
            return;
          }
          return yield* resumeRecoveryHold(entry.id, cut.run.id);
        }
        if (read.queued !== undefined) {
          yield* dropPassed(entry.id, [...read.records.runs, read.queued]);
        }
        const facts = yield* factsFor(read.records);
        const last = facts.lastRun;
        if (last?.kind !== "turn" && last?.kind !== "handoff") return;
        const hardLine = handoffHardLine(facts.compactAtTokens, read.settings.refuseMarginTokens);
        // An ordinary thread has no idle handoff to fall back on: its one size decides again.
        const line = handoffWhen(mode) === "full" ? read.settings.sizeTokens : hardLine;
        const cutShort =
          last.state === "completed" &&
          line !== undefined &&
          facts.usedTokens !== undefined &&
          facts.usedTokens >= line;
        // A run that failed at the usage limit before the restart: its turn end decides again
        // (another account in the order may take the thread), with the same per-run ids.
        const limitHit = last.state === "failed" && read.limitHitRunId === last.id;
        if (last.state !== "completed" && !limitHit) return;
        yield* FiberMap.run(
          timers,
          entry.id,
          handOffWhenDue(
            entry.id,
            last.id as RunId,
            limitHit || cutShort ? "turn-end" : "idle-timer",
          ),
          {
            onlyIfMissing: true,
          },
        );
        yield* Effect.logInfo(
          limitHit
            ? "handoff for a run stopped at the usage limit read again after a restart"
            : cutShort
              ? "handoff for a turn cut short past the hard line read again after a restart"
              : "handoff idle timer set again after a restart",
          { threadId: entry.id },
        );
      });
      // One thread that cannot be read leaves the others' timers.
      yield* rearmed.pipe(
        Effect.catchCauseIf(
          (cause) => !Cause.hasInterruptsOnly(cause),
          (cause) =>
            Effect.logWarning("handoff idle timer not set again after a restart", {
              threadId: entry.id,
              cause: Cause.pretty(cause),
            }),
        ),
      );
    }
  });

  const start = Effect.fn("HandoffService.start")(function* () {
    // Claude's tool calls ask the clean pause through the gate (the adapter is built below this).
    const runCleanPause = Effect.runPromiseWith(yield* Effect.context<never>());
    const onCompact: CompactReport = ({ threadId, trigger }) => {
      void runCleanPause(
        compacted(threadId, trigger).pipe(
          Effect.catchCause((cause) =>
            Effect.logWarning("handoff: a compaction report was not read", {
              threadId,
              trigger,
              cause: Cause.pretty(cause),
            }),
          ),
        ),
      );
    };
    yield* registerCleanPauseCheck(
      ({ threadId, tool, readPath, subagent, startsBackground }) =>
        runCleanPause(
          Effect.gen(function* () {
            const pause = yield* cleanPause(threadId, tool);
            // A sub-agent's calls grow its own context, not the thread's.
            if (pause.kind !== "run" || subagent === true) return pause;
            return yield* sizeGuard(threadId, tool, readPath, startsBackground === true);
          }).pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning("clean pause unread; the tool call runs", {
                threadId,
                cause: Cause.pretty(cause),
              }).pipe(Effect.as(CLEAN_PAUSE_RUN)),
            ),
          ),
        ),
      onCompact,
    );
    // The queue gate asks at each turn end whether a handoff is due (threadQueueGate.ts).
    if (queueGate !== undefined) {
      yield* queueGate.setOwner({
        decide: dueAtTurnEnd,
        passes: isHandoffSend,
        onBlocked: Effect.fn("HandoffService.onBlocked")(function* (threadId, settles) {
          if (yield* FiberMap.has(timers, threadId)) return;
          yield* queueGate.release(threadId, { settles });
        }),
      });
    }
    // The `pause` waits a restart left: each waits on as before, its hold kept for its turn.
    if (Option.isSome(pauseWaits)) {
      for (const hold of yield* pauseWaits.value.all) {
        if (cleanPauseHolds.has(hold.threadId)) continue;
        cleanPauseHolds.set(hold.threadId, hold);
        yield* FiberMap.run(pausedWaits, hold.threadId, resumeWhenRoom(hold));
      }
    }
    yield* forkParked(
      Stream.runForEach(orchestrator.streamDomainEvents, (event) =>
        Effect.gen(function* () {
          // A restart continuation's write turn, read before the wake below: a read after it would
          // let the woken loop send and end first, and this event would then start a second loop
          // for the same write turn.
          const continued =
            event.type === "run.updated" && event.payload.restartContinuationOfRunId !== undefined
              ? yield* continuedWrite(event.threadId, event.payload)
              : null;
          // Read before the wake: the woken loop can end before this event goes on, and a second loop
          // would send its handoff again.
          const hadLoop = yield* FiberMap.has(timers, event.threadId);
          const wake = wakes.get(event.threadId);
          if (
            wake !== undefined &&
            (!writeWakes.has(wake) ||
              event.type.startsWith("run.") ||
              (event.type === "turn-item.updated" &&
                (event.payload.type === "user_message" ||
                  event.payload.type === "run_interrupt_request")))
          ) {
            wakes.delete(event.threadId);
            yield* Deferred.succeed(wake, undefined);
          }
          if (event.type === "runtime-request.updated" || event.type === "run.updated") {
            const changed = anyRequestOrRun;
            anyRequestOrRun = Deferred.makeUnsafe<void>();
            yield* Deferred.succeed(changed, undefined);
          }
          if (event.type === "provider-turn.updated") {
            noteSessionStartTokens(
              event.payload.providerThreadId,
              event.payload.tokenUsage?.usedTokens,
            );
            return;
          }
          if (event.type !== "run.updated") return;
          const run = event.payload;
          const handoff = parseHandoffMessageId(run.threadId, run.userMessageId);
          if (handoff !== null) {
            // A failed first-send handoff is retried once (`handoffRunEnded`): keep the queue held
            // across `:retry1` so queued runs cannot overtake and cancel it.
            const retryingFailed =
              run.status === "failed" && !handoff.retry && !(yield* endsWithItsTask(run, handoff));
            // The handoff run started, ended, or became unavailable in the queue: let go only of its
            // own hold (`handoff.runId`), never a newer run's. A cancelled-before-start or `queueHeld`
            // handoff keeps the hold while a live loop (e.g. a write turn) still owns the thread.
            if (!retryingFailed && queueGate !== undefined) {
              const startedOrEnded =
                run.status !== "queued" && !(run.status === "cancelled" && run.startedAt === null);
              const queuedUnavailable =
                (run.status === "cancelled" && run.startedAt === null) ||
                (run.status === "queued" && run.queueHeld === true);
              if (
                startedOrEnded ||
                (queuedUnavailable && !(yield* FiberMap.has(timers, run.threadId)))
              ) {
                yield* queueGate.release(run.threadId, {
                  heldFor: handoff.runId as RunId,
                });
              }
            }
            if (retryingFailed && queueGate !== undefined && !queueGate.isHeld(run.threadId)) {
              yield* queueGate.hold(run.threadId, handoff.runId as RunId);
            }
            if (
              run.status === "completed" ||
              run.status === "failed" ||
              run.status === "interrupted"
            ) {
              yield* runFollowUp(run, handoff, {
                onlyIfMissing: retryingFailed && followUpRun.get(run.threadId) === run.id,
              });
            }
            // A completed handoff run that did real work may itself be due for a handoff at turn end.
            if (run.status !== "completed") return;
          }
          // The write turn's update wakes its wait (above); it is no turn end of its own. With no
          // loop on the thread (a restart mid write turn, or a loop that gave up waiting for its
          // stop) it starts one, which carries the write turn on (`carriesOn`). Upstream's
          // continuation of a write turn after a restart is that write turn.
          const write =
            parseHandoffWriteMessageId(run.threadId, run.userMessageId) ??
            continued ??
            (carrying.has(run.id) ? run.id : null);
          if (write !== null) {
            if (hadLoop) return;
            yield* FiberMap.run(
              timers,
              event.threadId,
              handOffWhenDue(event.threadId, write as RunId),
              {
                onlyIfMissing: true,
              },
            );
            return;
          }
          // The end of a turn whose agent asked to hand off: the press's decision, waiting until the
          // thread is quiet. Failed or interrupted, the request goes with the run.
          if (requested.get(event.threadId) === run.id && RUN_ENDED.has(run.status)) {
            requested.delete(event.threadId);
            if (run.status === "completed") {
              yield* FiberMap.run(
                timers,
                event.threadId,
                handOffWhenDue(event.threadId, run.id, "requested"),
              );
              return;
            }
          }
          // A stopped turn drops its clean pause hold. A failed `pause` one keeps it: a full account
          // refuses the request after the held call too, and the turn end below arms its wait.
          if (
            run.status === "interrupted" ||
            (run.status === "failed" && cleanPauseHolds.get(event.threadId)?.next !== "wait")
          ) {
            yield* dropUnusedHold(event.threadId, run.id);
          }
          // A repeat of a run a loop hands off now (its checkpoint, a child's settlement) leaves that
          // loop: a new one would settle all over again, and skip what a person pressed for. The wake
          // above is enough for it. A newer run replaces it. A failed run counts too: one that stopped
          // at the usage limit may move to another account.
          if (
            (run.status === "completed" || run.status === "failed") &&
            !ownsRun(event.threadId, run.id)
          ) {
            yield* FiberMap.run(timers, event.threadId, handOffWhenDue(event.threadId, run.id));
          }
        }),
      ),
    );
    yield* forkParked(
      rearm(followUps).pipe(
        Effect.catchCauseIf(
          (cause) => !Cause.hasInterruptsOnly(cause),
          (cause) =>
            Effect.logWarning("handoff idle timers not set again after a restart", {
              cause: Cause.pretty(cause),
            }),
        ),
      ),
    );
  });
  return { start, ask, request, threadState, cleanPause, sizeGuard };
});

/** The running handoff service: a person's "Hand off now" and a thread's state (fork/handoff/handoffRoutes.ts). */
export class HandoffService extends Context.Service<
  HandoffService,
  {
    readonly ask: Effect.Success<typeof make>["ask"];
    readonly request: Effect.Success<typeof make>["request"];
    readonly threadState: Effect.Success<typeof make>["threadState"];
  }
>()("t3/fork/handoff/HandoffService") {}

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices` (fork/forkLayers.ts). */
export const layer = Layer.effect(
  HandoffService,
  make.pipe(
    Effect.tap((service) => service.start()),
    Effect.map(({ ask, request, threadState }) => HandoffService.of({ ask, request, threadState })),
  ),
).pipe(
  Layer.provide(HandoffCommand.layer),
  // Each thread's last move off an account, in the server's state folder.
  Layer.provide(HandoffAccountMoves.layer),
  // Whether restart recovery cancelled a run, from the event log.
  Layer.provide(RecoveryCancels.layer),
  // The clean pause's `pause` waits, in the server's state folder.
  Layer.provide(CleanPauseWaits.layer),
  Layer.provide(ProjectionStore.layer),
  // The runtime's own outbox (orchestration-v2/runtimeLayer.ts): layers memoize by reference, so
  // `awaitSettled` hears the effect worker settle a row.
  Layer.provide(EffectOutbox.layer),
  // Upstream's own lookup over the server's instance registry, as server.ts gives /mcp.
  Layer.provide(ProviderAdapterRegistry.layerFromProviderInstanceRegistry),
  // The server's one slot gate: layers memoize by reference.
  Layer.provide(SlotGate.layer),
  // The orchestrator's queue gate (runtimeLayer.ts), the same one by reference.
  Layer.provide(ThreadQueueGate.layer),
  // The account order's paces: the same pacer and history as /mcp's (forkLayers.ts), by reference.
  Layer.provide(UsagePacer.layer.pipe(Layer.provide(UsageReadingsHistory.layer))),
  // The notice a handoff that does not go leaves, as orchestratorEffortNotice.ts writes its own.
  Layer.provide(Layer.merge(RuntimeLayer.layerEventSink, IdAllocator.layer)),
);
