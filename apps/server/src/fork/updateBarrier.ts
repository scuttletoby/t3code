/**
 * Fork: the update pause barrier, kept in the work gate and its marker (workAdmission.ts)
 * so a restart boots behind it. `status` records the live runs; `lift` reports what became of each.
 * Only local programs with the home's token reach it, as it changes state; the app shows the pause
 * and a person may end it over the signed-in RPC (issue 886 S14, ownerViewsRpc.ts).
 */
import {
  type EndUpdatePauseAnswer,
  isOrchestrationV2WorkActive,
  type OrchestrationV2DomainEvent,
  ThreadId,
  type UpdatePause,
} from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { resolveT3McpToolId } from "@t3tools/shared/t3McpToolPresentation";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";
import * as Stream from "effect/Stream";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import { timingSafeEqualBase64Url } from "../auth/utils.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as TerminalManager from "../terminal/Manager.ts";
import {
  type BarrierRun,
  type UpdateBarrier,
  WorkAdmission,
  type WorkAdmissionGate,
} from "../workAdmission.ts";
import { isLocalProbeRequest, readInterfaceAddresses } from "./activityProbe.ts";
import { onlyInUse, type TerminalAtStop, type TerminalStop } from "./terminalStop.ts";
import {
  drainBackgroundCalls,
  heldAtUpdateBarrier,
  registerUpdateBarrierWait,
} from "./cleanPauseGate.ts";
import { codexHasSafePoint } from "./codexSafePoint.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";

export const UPDATE_BARRIER_PATH = "/api/fork/update-barrier";
export const UPDATE_BARRIER_RAISE_PATH = `${UPDATE_BARRIER_PATH}/raise`;
export const UPDATE_BARRIER_LIFT_PATH = `${UPDATE_BARRIER_PATH}/lift`;
export const UPDATE_BARRIER_ENDED_PATH = `${UPDATE_BARRIER_PATH}/ended`;
/** How long one `/ended` request waits for its answer; the caller asks again after a "not yet". */
const ENDED_ANSWER_WITHIN = "20 seconds";
/** `<stateDir>/secrets/update-barrier-token.bin`; the caller sends its bytes base64url-encoded. */
export const UPDATE_BARRIER_TOKEN_SECRET = "update-barrier-token";

const MINUTE_MS = 60_000;
/** How long after a person ended a pause no automatic update raises the barrier again. */
const UPDATE_PUT_OFF_MS = 60 * MINUTE_MS;
/** After "every run is paused" the raiser stops T3 within seconds. One that died in between leaves
 * T3 running: a person can end the pause again after this. */
export const UPDATE_STOP_WINDOW_MS = 2 * MINUTE_MS;
/** How long a T3 that booted behind the barrier is still being checked by whoever raised it. */
const UPDATE_FINISH_WINDOW_MS = 10 * MINUTE_MS;
/** A raiser asks every second; what it last heard is not shown once it stopped asking. */
const HEARD_FOR_MS = 30_000;
/** The way out every terminal that holds a stop is named with. */
const CLOSE_OR_UPDATE_BY_HAND = "close it, or update by hand";

export interface NotPausedThread {
  readonly threadId: string;
  readonly title: string;
  readonly why: string;
  /** When the oldest thing it waits on started, when known. */
  readonly since: string | null;
}

export interface UpdateBarrierStatus {
  readonly raised: boolean;
  readonly barrier: UpdateBarrier | null;
  /** Raised, nothing still starting through the gate, and every thread at a safe point. */
  readonly paused: boolean;
  /** Work the gate let in before it closed that is still starting (outbox claims, launches). */
  readonly startingWork: number;
  readonly notPaused: ReadonlyArray<NotPausedThread>;
  /** Nothing else is in the way, but T3 cannot tell whether a terminal is idle: names it and what to
   * do. Waiting does not help, so whoever raised the barrier lifts it and does not raise it again. */
  readonly cannotTell: string | null;
  /** Only terminals in use a moment ago are in the way. A redraw counts as use, so the last look
   * before the stop asks once more. */
  readonly onlyInUse: boolean;
}

type BarrierProjection = Pick<
  ProjectionStore.ProjectionRuntimeRecoveryState,
  "thread" | "runs" | "runtimeRequests" | "providerThreads" | "turnItems"
>;
type TurnItem = BarrierProjection["turnItems"][number];

// Kept by a stop as session work: a stop kills these. Text, plans and reasoning are model output.
const SESSION_WORK_TYPES = new Set<TurnItem["type"]>([
  "command_execution",
  "dynamic_tool",
  "subagent",
  "file_change",
  "file_search",
  "web_search",
  "compaction",
]);
// These outlive their turn (a build left running), so they count whatever the run does.
const BACKGROUND_TYPES = new Set<TurnItem["type"]>([
  "command_execution",
  "dynamic_tool",
  "subagent",
]);

const iso = (time: DateTime.Utc | null | undefined) =>
  time === null || time === undefined ? null : DateTime.formatIso(time);

/** How often a raised barrier is asked whether every run is paused. */
const PAUSE_LOOK = "1 second";

/**
 * Work that is not the thread's own session's: a delegated child is judged on its own thread (or
 * runs on a linked machine, which a stop here does not touch), and a wait or a persistent tool is
 * asked again after the restart.
 */
const survivesStop = (item: TurnItem) => {
  if (item.type === "subagent") return item.origin === "app_owned";
  if (item.type !== "dynamic_tool") return false;
  if (Predicate.isObject(item.input) && Reflect.get(item.input, "persistent") === true) return true;
  const tool = resolveT3McpToolId(item.toolName);
  return (
    tool === "t3_thread_wait" ||
    (tool === "delegate_task" &&
      Predicate.isObject(item.input) &&
      Reflect.get(item.input, "mode") === "wait")
  );
};

type BarrierProviderThread = BarrierProjection["providerThreads"][number];

/**
 * A thread's provider session whose next tool call waits at the barrier before it starts: Claude's
 * PreToolUse hook (cleanPauseGate.ts), and Codex's once its current load has proven it.
 * Antigravity and the other providers have none T3 can give a session.
 */
const holdsAtSafePoint = (providerThread: BarrierProviderThread | undefined, threadId: string) =>
  providerThread?.driver === "claudeAgent" ||
  (providerThread?.driver === "codex" &&
    codexHasSafePoint(threadId, providerThread.nativeThreadRef?.nativeId ?? undefined));

/**
 * Why a stop now would cut this thread's work, or null at a safe point. `holds`: a live turn's next call is held.
 * `asksBlock`: for a caller that holds no answer back; else an open question is asked again after the restart.
 * `startsHeld`: the gate is closed and nothing it let in still starts, so a turn not begun yet starts at the lift.
 */
export function whyNotPaused(
  projection: BarrierProjection,
  heldNativeIds: ReadonlySet<string> = new Set(),
  holds: (
    providerThread: BarrierProviderThread | undefined,
    threadId: string,
  ) => boolean = holdsAtSafePoint,
  asksBlock = false,
  startsHeld = false,
): { readonly why: string; readonly since: string | null } | null {
  const runs = projection.runs.filter((run) => run.status !== "rolled_back");
  const starting = runs.find(
    (run) =>
      (run.status === "preparing" || run.status === "starting") &&
      !(startsHeld && run.startedAt === null),
  );
  if (starting !== undefined) return { why: "turn starting", since: iso(starting.requestedAt) };
  const requests = projection.runtimeRequests.filter((entry) => entry.status === "pending");
  const request = requests[0];
  if (request !== undefined && asksBlock) {
    return { why: "waiting for an approval or answer", since: iso(request.createdAt) };
  }
  const liveRunIds = new Set(
    runs
      .filter((run) => run.status === "running" || run.status === "waiting")
      .map((run) => String(run.id)),
  );
  const rolledBack = new Set(
    projection.runs.filter((run) => run.status === "rolled_back").map((run) => String(run.id)),
  );
  // A call whose approval or answer is still open has not started. The barrier holds the answer too.
  const asking = new Set(requests.map((entry) => entry.nativeRequestRef?.nativeId));
  const onLiveRun = (item: TurnItem) => item.runId != null && liveRunIds.has(String(item.runId));
  const working = projection.turnItems.filter(
    (item) =>
      SESSION_WORK_TYPES.has(item.type) &&
      isOrchestrationV2WorkActive(item.status) &&
      !(item.runId != null && rolledBack.has(String(item.runId))) &&
      (BACKGROUND_TYPES.has(item.type) || onLiveRun(item)) &&
      !survivesStop(item) &&
      !(
        onLiveRun(item) &&
        item.nativeItemRef?.nativeId != null &&
        (heldNativeIds.has(item.nativeItemRef.nativeId) || asking.has(item.nativeItemRef.nativeId))
      ),
  );
  const itemIds = new Set(
    projection.turnItems.flatMap((item) => [String(item.id), item.nativeItemRef?.nativeId ?? ""]),
  );
  // Every provider thread's roster: an older session's build still runs after a hand-off.
  const roster = projection.providerThreads.flatMap((providerThread) =>
    (providerThread.pendingBackgroundTasks ?? []).filter(
      (task) =>
        !itemIds.has(task.taskId) &&
        !(task.itemId !== undefined && itemIds.has(String(task.itemId))) &&
        !(task.kind === "subagent" && task.childThreadId !== undefined),
    ),
  );
  const count = working.length + roster.length;
  if (count === 0) {
    const unheld = runs
      .filter((run) => liveRunIds.has(String(run.id)))
      .map((run) => ({
        run,
        providerThread: projection.providerThreads.find(
          (candidate) => candidate.id === run.providerThreadId,
        ),
      }))
      .find(({ providerThread }) => !holds(providerThread, String(projection.thread.id)));
    if (unheld === undefined) return null;
    const provider = unheld.providerThread?.driver ?? "its provider";
    return {
      why: `turn running: ${provider} has no safe-point hook, so it pauses only when its turn ends`,
      since: iso(unheld.run.startedAt ?? unheld.run.requestedAt),
    };
  }
  const more = count > 1 ? ` (+${count - 1} more)` : "";
  const first = working[0];
  if (first !== undefined) {
    const label = first.title?.trim() || first.type.replace(/_/g, " ");
    const kind = onLiveRun(first) ? "tool call" : "background work";
    const since = working
      .map((item) => item.startedAt)
      .filter(Predicate.isNotNull)
      .reduce<DateTime.Utc | null>(
        (oldest, time) => (oldest === null || DateTime.isLessThan(time, oldest) ? time : oldest),
        null,
      );
    return { why: `${kind} running: ${label}${more}`, since: iso(since) };
  }
  const task = roster[0]!;
  return {
    why: `background work running: ${task.description ?? task.command ?? task.taskId}${more}`,
    since: null,
  };
}

function barrierStatus(input: {
  readonly barrier: UpdateBarrier | undefined;
  readonly startingWork: number;
  readonly notPaused: ReadonlyArray<NotPausedThread>;
  readonly cannotTell: string | null;
  readonly onlyInUse: boolean;
}): UpdateBarrierStatus {
  const raised = input.barrier !== undefined;
  return {
    raised,
    barrier: input.barrier ?? null,
    paused: raised && input.startingWork === 0 && input.notPaused.length === 0,
    startingWork: input.startingWork,
    notPaused: input.notPaused,
    cannotTell: input.cannotTell,
    onlyInUse: raised && input.startingWork === 0 && input.onlyInUse,
  };
}

export type RaiseAnswer =
  | { readonly state: "raised"; readonly alreadyRaised: boolean; readonly barrier: UpdateBarrier }
  | { readonly state: "refused"; readonly reason: string };
/** What became of a run the status saw live while the barrier was up. */
export interface ResumedRun extends BarrierRun {
  /** `continues`: its restart continuation starts now (or already ran). `running`: no stop cut it.
   * `ended`: it ended by itself. `not-continued`: the stop cut it and nothing continues it. */
  readonly outcome: "continues" | "running" | "ended" | "not-continued";
  readonly why?: string;
}

export type LiftAnswer =
  | {
      readonly state: "lifted";
      /** Runs saved while work was held: they start now (or once the update commits). */
      readonly heldRuns: ReadonlyArray<string>;
      readonly runs: ReadonlyArray<ResumedRun>;
    }
  | { readonly state: "none" }
  | { readonly state: "refused"; readonly reason: string };

const LIVE_RUN_STATUSES = new Set(["preparing", "starting", "running", "waiting"]);

/** The resume check for one run, from its restart continuation (if one was saved) and its status. */
function resumedRun(
  run: BarrierRun,
  continuation: EffectOutbox.OrchestrationEffectStatusV2 | undefined,
  status: string | undefined,
): ResumedRun {
  if (continuation === "pending" || continuation === "running" || continuation === "succeeded") {
    return { ...run, outcome: "continues" };
  }
  if (continuation !== undefined) {
    return { ...run, outcome: "not-continued", why: `its restart continuation ${continuation}` };
  }
  if (status === undefined) return { ...run, outcome: "not-continued", why: "run not found" };
  if (LIVE_RUN_STATUSES.has(status)) return { ...run, outcome: "running" };
  if (status === "completed") return { ...run, outcome: "ended" };
  return {
    ...run,
    outcome: "not-continued",
    why: `${status} and no continuation was saved (continuing after an update is off for its project, or its turn could not resume in the same session)`,
  };
}

/**
 * Each thread with work a stop now would cut (`whyNotPaused`), and its live runs. `holds`: whose next
 * call waits, which only the barrier gives; a caller without one (the machine drain) passes its own.
 */
export const readThreadsAtStop = Effect.fn("fork.updateBarrier.readThreadsAtStop")(function* (
  projections: Pick<
    ProjectionStore.ProjectionStoreV2["Service"],
    "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
  >,
  holds: Parameters<typeof whyNotPaused>[2] = holdsAtSafePoint,
  asksBlock = false,
  startsHeld = false,
) {
  const threadIds = yield* projections.getRecoveryThreadIds("runtime");
  const held = heldAtUpdateBarrier();
  return yield* Effect.forEach(
    threadIds,
    (threadId) =>
      projections.getRuntimeRecoveryProjection(threadId).pipe(
        Effect.map((projection) => {
          const live = projection.runs.filter((run) => LIVE_RUN_STATUSES.has(run.status));
          const nativeIds = held.nativeIdsFor(threadId);
          if (nativeIds.size > 0) {
            const liveIds = new Set(live.map((run) => run.id));
            const background = new Set(
              projection.turnItems.flatMap((item) =>
                BACKGROUND_TYPES.has(item.type) &&
                isOrchestrationV2WorkActive(item.status) &&
                (item.runId == null || !liveIds.has(item.runId)) &&
                item.nativeItemRef?.nativeId != null
                  ? [item.nativeItemRef.nativeId]
                  : [],
              ),
            );
            drainBackgroundCalls(threadId, background);
          }
          const why = whyNotPaused(projection, nativeIds, holds, asksBlock, startsHeld);
          return {
            notPaused:
              why === null
                ? []
                : [{ threadId: String(threadId), title: projection.thread.title, ...why }],
            live: live.map((run) => ({ threadId: String(threadId), runId: String(run.id) })),
          };
        }),
      ),
    { concurrency: 2 },
  );
});

/** What a barrier that ran out of time waited for: these threads' work from before `before`. With no
 * thread it was only work still starting. */
export interface BusyAtTimeout {
  readonly threadIds: ReadonlyArray<string>;
  readonly before: DateTime.Utc;
}

/** Whether `event` can end work a stop waits for; a running call's output, and text, cannot. */
const mayEndWork = (event: OrchestrationV2DomainEvent) =>
  event.type !== "turn-item.updated" || !isOrchestrationV2WorkActive(event.payload.status);

const eventThreads = (event: OrchestrationV2DomainEvent) =>
  event.type === "provider-thread.updated" && event.payload.appThreadId !== null
    ? [String(event.threadId), String(event.payload.appThreadId)]
    : [String(event.threadId)];

export class UpdateBarrierService extends Context.Service<
  UpdateBarrierService,
  {
    /** `automatic`: an update nobody asked for just now; refused while a person put those off. */
    readonly raise: (input: {
      readonly by: string;
      readonly targetVersion: string;
      readonly automatic?: boolean | undefined;
    }) => Effect.Effect<RaiseAnswer>;
    /** For whoever raised it, who stops T3 once it reads paused: from then on no person can end the
     * pause (`endPause`). Fails when thread state cannot be read: a reader must never take that for
     * paused. */
    readonly status: Effect.Effect<UpdateBarrierStatus, ProjectionStore.ProjectionStoreV2Error>;
    /** The built-in updater inspects the same terminals before staging. */
    readonly terminalReason: Effect.Effect<string | null>;
    readonly lift: Effect.Effect<LiftAnswer>;
    /** Returns once none of that work runs any more, woken by its own events: when an update that ran
     * out of time tries again. Work the threads start later does not count. Their terminals count by
     * the stop check's own rule. Not null: T3 cannot tell (`cannotTell`), so do not try again. */
    readonly whenEnded: (
      busy: BusyAtTimeout,
    ) => Effect.Effect<
      string | null,
      ProjectionStore.ProjectionStoreV2Error | EventSink.EventSinkV2Error
    >;
    /** The restart is still coming: keeps a person from ending the pause for a while longer. */
    readonly stopIsComing: Effect.Effect<void>;
    /** Why automatic updates wait, after a person ended a pause; null when they may go on. */
    readonly putOff: Effect.Effect<string | null>;
    /** The pause as the app shows it: now, then each change; null while no barrier is up. */
    readonly watchPause: Stream.Stream<UpdatePause | null>;
    /** A person's "Not now" for the pause raised at `raisedAt`. */
    readonly endPause: (raisedAt: string) => Effect.Effect<EndUpdatePauseAnswer>;
  }
>()("t3/fork/updateBarrier/UpdateBarrierService") {}

export const makeUpdateBarrier = (deps: {
  readonly gate: WorkAdmissionGate;
  readonly terminals?: TerminalStop;
  readonly projections: Pick<
    ProjectionStore.ProjectionStoreV2["Service"],
    "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
  >;
  readonly outbox: Pick<EffectOutbox.EffectOutboxV2["Service"], "get">;
  readonly events: Pick<EventSink.EventSinkV2["Service"], "latestSequence" | "stream">;
  /** The barrier this process booted behind, and when it did. */
  readonly bootedBehind?: { readonly raisedAt: string; readonly atMs: number } | undefined;
}) => {
  const { gate, terminals, projections, outbox, events, bootedBehind } = deps;
  /** The barrier whose raiser is about to stop T3. */
  const stopping = Ref.makeUnsafe<{ readonly raisedAt: string; readonly untilMs: number } | null>(
    null,
  );
  /** What the raiser last heard it waits for, so showing it reads no thread state again. */
  const heard = Ref.makeUnsafe<{
    readonly raisedAt: string;
    readonly atMs: number;
    readonly notPaused: ReadonlyArray<NotPausedThread>;
  } | null>(null);
  const putOffUntilMs = Ref.makeUnsafe(0);
  /** "Every run is paused" and a person's "Not now" take turns, so only one of them is answered yes. */
  const turns = Semaphore.makeUnsafe(1);
  const nowMs = Effect.map(DateTime.now, DateTime.toEpochMillis);
  const putOff = Effect.gen(function* () {
    const untilMs = yield* Ref.get(putOffUntilMs);
    return (yield* nowMs) < untilMs
      ? `a person put automatic updates off until ${DateTime.formatIso(DateTime.makeUnsafe(untilMs))}`
      : null;
  });
  const phaseOf = Effect.fn("fork.updateBarrier.phaseOf")(function* (barrier: UpdateBarrier) {
    const now = yield* nowMs;
    const stop = yield* Ref.get(stopping);
    if (stop?.raisedAt === barrier.raisedAt && now < stop.untilMs) return "stopping" as const;
    return bootedBehind?.raisedAt === barrier.raisedAt &&
      now < bootedBehind.atMs + UPDATE_FINISH_WINDOW_MS
      ? ("finishing" as const)
      : ("pausing" as const);
  });
  const raise = Effect.fn("fork.updateBarrier.raise")(function* (input: {
    readonly by: string;
    readonly targetVersion: string;
    readonly automatic?: boolean | undefined;
  }) {
    const waits = input.automatic === true ? yield* putOff : null;
    if (waits !== null) return { state: "refused", reason: waits } satisfies RaiseAnswer;
    // A gate that some consumer does not use would let that work start and be cut by the stop.
    const missing = gate.enforced ? yield* gate.missingConsumers : ["shared gate"];
    if (missing.length > 0) {
      return {
        state: "refused",
        reason: `new work cannot be held: ${missing.join(", ")} not using the work gate`,
      } satisfies RaiseAnswer;
    }
    return yield* gate.raiseBarrier(input).pipe(
      Effect.tap(({ raised, barrier, inFlight }) =>
        raised
          ? Effect.logInfo("Update barrier raised: new work waits until it is lifted.", {
              ...barrier,
              startingWork: inFlight,
            })
          : Effect.void,
      ),
      Effect.map(({ raised, barrier }): RaiseAnswer => ({
        state: "raised",
        alreadyRaised: !raised,
        barrier,
      })),
      Effect.catchTags({
        UpdateHoldMarkerError: (error) =>
          Effect.succeed<RaiseAnswer>({ state: "refused", reason: error.reason }),
      }),
    );
  }, turns.withPermit);
  const stopIsComing = Effect.gen(function* () {
    const barrier = yield* gate.barrier;
    if (barrier === undefined) return;
    const untilMs = (yield* nowMs) + UPDATE_STOP_WINDOW_MS;
    yield* Ref.set(stopping, { raisedAt: barrier.raisedAt, untilMs });
  });
  /** `in thread "..."`, or nothing when its title cannot be read. */
  const inThread = ({ threadId }: TerminalAtStop) =>
    projections.getRuntimeRecoveryProjection(ThreadId.make(threadId)).pipe(
      Effect.map(({ thread }) => `in thread "${thread.title}"`),
      Effect.orElseSucceed(() => ""),
    );
  /** Why a terminal holds the stop, with its thread and the way out. The caller names the terminal. */
  const terminalWhy = (terminal: TerminalAtStop) =>
    Effect.map(
      inThread(terminal),
      (thread) => `${thread && `${thread}; `}${CLOSE_OR_UPDATE_BY_HAND}: ${terminal.why}`,
    );
  /** Names the terminals T3 cannot judge, with their threads, and what to do; null without any. */
  const cannotTell = Effect.fn("fork.updateBarrier.cannotTell")(function* (
    terminals: ReadonlyArray<TerminalAtStop>,
  ) {
    const unknown = terminals.filter((terminal) => terminal.unknown);
    if (!unknown.length) return null;
    const named = yield* Effect.forEach(unknown.slice(0, 3), (terminal) =>
      Effect.map(inThread(terminal), (thread) => `"${terminal.label}" ${thread}`.trimEnd()),
    );
    const more = unknown.length > named.length ? ` and ${unknown.length - named.length} more` : "";
    return `T3 cannot tell whether the terminal ${named.join(", ")}${more} is idle: ${CLOSE_OR_UPDATE_BY_HAND}`;
  });
  const readStatus = Effect.gen(function* () {
    const barrier = yield* gate.barrier;
    const startingWork = yield* gate.inFlight;
    const startsHeld = barrier !== undefined && startingWork === 0;
    const threads = yield* readThreadsAtStop(projections, holdsAtSafePoint, false, startsHeld);
    // The runs a stop now would cut: the lift's resume check reports on each.
    if (barrier !== undefined) {
      yield* gate.noteBarrierRuns(threads.flatMap((thread) => thread.live)).pipe(
        Effect.catchTags({
          UpdateHoldMarkerError: (error) =>
            Effect.logWarning("The update barrier could not record its live runs.", {
              reason: error.reason,
            }),
        }),
      );
    }
    const notPaused = threads.flatMap((thread) => thread.notPaused);
    const stop = yield* gate.barrier;
    const same = stop?.raisedAt === barrier?.raisedAt;
    const terminal = yield* terminals
      ? same && startsHeld && !notPaused.length
        ? terminals.check({ close: { gate, raisedAt: barrier.raisedAt } })
        : terminals.running
      : Effect.undefined;
    const inUse =
      terminal !== undefined &&
      terminal.named.length > 0 &&
      notPaused.length === 0 &&
      terminal.named.every(onlyInUse);
    if (terminal) {
      const named = new Set(notPaused.map((thread) => thread.threadId));
      for (const found of terminal.named) {
        const { threadId, label, since } = found;
        if (named.has(threadId)) continue;
        named.add(threadId);
        notPaused.push({
          threadId,
          title: label,
          why: yield* terminalWhy(found),
          since: since === null ? null : iso(DateTime.makeUnsafe(since)),
        });
      }
    }
    const current = yield* gate.barrier;
    return barrierStatus({
      barrier: current,
      startingWork:
        startingWork +
        (terminal?.writing || !same || current?.raisedAt !== barrier?.raisedAt ? 1 : 0),
      notPaused,
      cannotTell: yield* cannotTell(terminal?.named ?? []),
      onlyInUse: inUse,
    });
  });
  const status = readStatus.pipe(
    Effect.tap((read) =>
      Effect.gen(function* () {
        if (read.barrier === null) return;
        const { raisedAt } = read.barrier;
        yield* Ref.set(heard, { raisedAt, atMs: yield* nowMs, notPaused: read.notPaused });
        // Booted behind it, the stop is over: a T3 that is being checked stays "finishing".
        if (read.paused && bootedBehind?.raisedAt !== raisedAt) yield* stopIsComing;
      }),
    ),
    turns.withPermit,
    Effect.withSpan("fork.updateBarrier.status"),
  );
  /** Read before the gate opens, so a continuation still reads as saved, not as started. */
  const resumeCheck = (runs: ReadonlyArray<BarrierRun>) =>
    Effect.forEach(
      runs,
      (run) =>
        Effect.gen(function* () {
          const continuation = yield* outbox.get(`effect:restart-continuation:${run.runId}`);
          const projection = yield* projections.getRuntimeRecoveryProjection(
            ThreadId.make(run.threadId),
          );
          return resumedRun(
            run,
            Option.getOrUndefined(continuation)?.status,
            projection.runs.find((candidate) => String(candidate.id) === run.runId)?.status,
          );
        }).pipe(
          Effect.catchCause(() =>
            Effect.succeed<ResumedRun>({
              ...run,
              outcome: "not-continued",
              why: "its state could not be read",
            }),
          ),
        ),
      { concurrency: 2 },
    );
  const lift = Effect.gen(function* () {
    const runs = yield* resumeCheck((yield* gate.barrier)?.runs ?? []);
    const lifted = yield* gate.liftBarrier;
    if (!lifted.lifted) return { state: "none" } satisfies LiftAnswer;
    terminals?.release(lifted.barrier);
    const answer: LiftAnswer = { state: "lifted", heldRuns: lifted.heldRuns, runs };
    yield* Effect.logInfo("Update barrier lifted: held work and continuations start.", {
      ...lifted.barrier,
      heldRuns: lifted.heldRuns.length,
      runs,
    });
    return answer;
  }).pipe(
    Effect.catchTags({
      UpdateHoldMarkerError: (error) =>
        Effect.succeed<LiftAnswer>({ state: "refused", reason: error.reason }),
    }),
    Effect.withSpan("fork.updateBarrier.lift"),
  );
  const endPause = Effect.fn("fork.updateBarrier.endPause")(function* (raisedAt: string) {
    const barrier = yield* gate.barrier;
    if (barrier?.raisedAt !== raisedAt) return { state: "none" } satisfies EndUpdatePauseAnswer;
    if ((yield* phaseOf(barrier)) !== "pausing") {
      return { state: "tooLate" } satisfies EndUpdatePauseAnswer;
    }
    const answer = yield* lift;
    if (answer.state !== "lifted") return answer;
    const untilMs = (yield* nowMs) + UPDATE_PUT_OFF_MS;
    yield* Ref.set(putOffUntilMs, untilMs);
    const automaticAgainAt = DateTime.formatIso(DateTime.makeUnsafe(untilMs));
    yield* Effect.logInfo("A person ended the update pause; automatic updates wait.", {
      by: barrier.by,
      targetVersion: barrier.targetVersion,
      automaticAgainAt,
    });
    return { state: "ended", automaticAgainAt } satisfies EndUpdatePauseAnswer;
  }, turns.withPermit);
  const pause = Effect.gen(function* () {
    const barrier = yield* gate.barrier;
    if (barrier === undefined) return null;
    const { raisedAt } = barrier;
    const phase = yield* phaseOf(barrier);
    const last = yield* Ref.get(heard);
    const waits =
      phase === "pausing" &&
      last?.raisedAt === raisedAt &&
      (yield* nowMs) - last.atMs < HEARD_FOR_MS;
    return {
      raisedAt,
      phase,
      waitingFor: waits ? last.notPaused.map(({ threadId, title }) => ({ threadId, title })) : [],
    } satisfies UpdatePause;
  });
  // Asleep while no barrier is up; then each viewer looks once a second at what is in memory.
  const nextPause = Effect.gen(function* () {
    if ((yield* gate.barrier) === undefined) yield* gate.waitForBarrierRaise;
    else yield* Effect.race(Effect.sleep(PAUSE_LOOK), gate.waitForBarrierLift);
    return yield* pause;
  });
  const watchPause: Stream.Stream<UpdatePause | null> = Stream.concat(
    Stream.fromEffect(pause),
    Stream.fromEffectRepeat(nextPause),
  ).pipe(Stream.changesWith((left, right) => JSON.stringify(left) === JSON.stringify(right)));
  const stillRuns = (threadId: string, before: DateTime.Utc) =>
    projections.getRuntimeRecoveryProjection(ThreadId.make(threadId)).pipe(
      Effect.map((projection) => {
        const busy = whyNotPaused(projection);
        // `since` is its oldest work's start; background work a provider only lists has none.
        return (
          busy !== null &&
          (busy.since === null ||
            DateTime.isLessThanOrEqualTo(DateTime.makeUnsafe(busy.since), before))
        );
      }),
      Effect.catchTags({ ProjectionStoreThreadNotFoundError: () => Effect.succeed(false) }),
    );
  const whenEnded = Effect.fn("fork.updateBarrier.whenEnded")(function* (busy: BusyAtTimeout) {
    const ended =
      busy.threadIds.length === 0
        ? gate.inFlight.pipe(Effect.map((starting) => starting === 0))
        : Effect.forEach(busy.threadIds, (threadId) => stillRuns(threadId, busy.before)).pipe(
            Effect.map((running) => !running.includes(true)),
          );
    const named = new Set(busy.threadIds);
    // The event number first: an end between the look and the stream is replayed, never missed.
    const afterSequence = yield* events.latestSequence();
    if (!(yield* ended)) {
      yield* events.stream({ afterSequence, reactor: "withTurnItems" }).pipe(
        Stream.filter(
          ({ event }) =>
            mayEndWork(event) &&
            (named.size === 0 || eventThreads(event).some((threadId) => named.has(threadId))),
        ),
        Stream.mapEffect(() => ended),
        Stream.takeUntil((done) => done),
        Stream.runDrain,
      );
    }
    return terminals ? yield* cannotTell(yield* terminals.whenEnded(named)) : null;
  });
  return UpdateBarrierService.of({
    raise,
    status,
    terminalReason: terminals
      ? Effect.gen(function* () {
          const { named, writing } = yield* terminals.check();
          const unknown = yield* cannotTell(named);
          if (unknown !== null) return unknown;
          if (named[0]) return `"${named[0].label}" (${yield* terminalWhy(named[0])})`;
          return writing ? "terminal input is being written" : null;
        })
      : Effect.succeed(null),
    lift: turns.withPermit(lift),
    whenEnded,
    stopIsComing,
    putOff,
    watchPause,
    endPause,
  });
};

export const layer = Layer.effect(
  UpdateBarrierService,
  Effect.gen(function* () {
    const gate = yield* WorkAdmission;
    const booted = yield* gate.barrier;
    const atMs = DateTime.toEpochMillis(yield* DateTime.now);
    return makeUpdateBarrier({
      gate,
      terminals: (yield* TerminalManager.TerminalManager).updateStop,
      bootedBehind: booted === undefined ? undefined : { raisedAt: booted.raisedAt, atMs },
      projections: yield* ProjectionStore.ProjectionStoreV2,
      outbox: yield* EffectOutbox.EffectOutboxV2,
      events: yield* EventSink.EventSinkV2,
    });
  }),
);

/** Lifted again: nothing was cut. `busy`: it ran out of time waiting for this. */
export interface NotPaused {
  readonly paused: false;
  readonly reason: string;
  readonly busy?: BusyAtTimeout;
}
export type PauseAnswer = { readonly paused: true } | NotPaused;
const notPaused = (reason: string, busy?: BusyAtTimeout): PauseAnswer => ({
  paused: false,
  reason,
  ...(busy === undefined ? {} : { busy }),
});

/**
 * Raises the barrier for an automatic update T3 installs itself and waits until every run is paused, at most
 * `waitMs`. Up when it answers paused; down again on every other end, an interruption included.
 */
export const pauseRuns = Effect.fn("fork.updateBarrier.pauseRuns")(function* (
  barrier: Pick<UpdateBarrierService["Service"], "raise" | "status" | "lift">,
  input: { readonly by: string; readonly targetVersion: string; readonly waitMs: number },
) {
  const raised = yield* barrier.raise({
    by: input.by,
    targetVersion: input.targetVersion,
    automatic: true,
  });
  if (raised.state === "refused") return notPaused(raised.reason);
  const { raisedAt, by } = raised.barrier;
  if (raised.alreadyRaised) {
    return notPaused(`the update barrier is already up, raised by ${by}`);
  }
  return yield* Effect.gen(function* () {
    const until = DateTime.addDuration(DateTime.makeUnsafe(raisedAt), input.waitMs);
    while (true) {
      const status = Option.getOrUndefined(yield* barrier.status.pipe(Effect.option));
      if (status !== undefined && status.barrier?.raisedAt !== raisedAt) {
        return notPaused("the update barrier was lifted by something else");
      }
      if (status?.paused === true) return { paused: true } satisfies PauseAnswer;
      if (status !== undefined && status.cannotTell !== null) {
        yield* barrier.lift;
        return notPaused(status.cannotTell);
      }
      const now = yield* DateTime.now;
      if (DateTime.isGreaterThanOrEqualTo(now, until)) {
        yield* barrier.lift;
        if (status === undefined) return notPaused("thread state could not be read");
        const named = status.notPaused.map((thread) => `"${thread.title}" (${thread.why})`);
        return notPaused(
          `not every run paused in time: ${named.join("; ") || "work is still starting"}`,
          {
            threadIds: status.notPaused.map((thread) => thread.threadId),
            before: now,
          },
        );
      }
      yield* Effect.sleep(PAUSE_LOOK);
    }
  }).pipe(Effect.onError(() => barrier.lift));
});

/** Claude and Codex tool calls wait at their safe point while the barrier is up (cleanPauseGate.ts). */
export const layerSafePoint = Layer.effectDiscard(
  Effect.gen(function* () {
    const gate = yield* WorkAdmission;
    const run = Effect.runPromiseWith(yield* Effect.context<never>());
    yield* registerUpdateBarrierWait((signal) => run(gate.waitForBarrierLift, { signal }));
  }),
);

export const json = (body: unknown, status: number) =>
  HttpServerResponse.jsonUnsafe(body, { status, headers: { "cache-control": "no-store" } });
const RaiseBody = Schema.Struct({
  by: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(200)),
  targetVersion: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(100)),
  automatic: Schema.optional(Schema.Boolean),
});
const decodeRaiseBody = Schema.decodeUnknownOption(RaiseBody);
const EndedBody = Schema.Struct({
  threadIds: Schema.Array(Schema.String).check(Schema.isMaxLength(1000)),
  before: Schema.String,
});
const decodeEndedBody = Schema.decodeUnknownOption(EndedBody);

/**
 * Only a local program holding the token: anyone else on or off this machine gets the plain 404
 * (no proxy, browser or remote caller learns the route is here), a local one without it a 401.
 */
export const handleLocalWithToken = Effect.fn("fork.updateBarrier.handle")(function* <R>(
  name: "update barrier" | "machine drain",
  readToken: Effect.Effect<string, ServerSecretStore.SecretStoreError>,
  answer: Effect.Effect<HttpServerResponse.HttpServerResponse, never, R>,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  // The updater also connects over the server's own bound interface.
  const ownAddresses =
    name === "update barrier" ? readInterfaceAddresses(yield* HostProcess.NetworkInterfaces) : [];
  if (!isLocalProbeRequest(request.peerAddress, request.headers, ownAddresses)) {
    return HttpServerResponse.text("Not Found", { status: 404 });
  }
  const token = yield* readToken.pipe(Effect.option);
  if (token._tag === "None") {
    return json({ error: `the ${name} token could not be read` }, 503);
  }
  const sent = /^Bearer (\S+)$/.exec(request.headers.authorization ?? "")?.[1];
  if (sent === undefined || !timingSafeEqualBase64Url(sent, token.value)) {
    return json({ error: `${name} token missing or wrong` }, 401);
  }
  return yield* answer;
});

/** GET status, POST raise `{by, targetVersion, automatic?}`, POST lift, POST ended `{threadIds, before}`. */
export const layerRoute = Layer.unwrap(
  Effect.gen(function* () {
    const barrier = yield* UpdateBarrierService;
    const secrets = yield* ServerSecretStore.ServerSecretStore;
    // Made at start so a caller finds it; read again per request, so a failure refuses only that.
    const readToken = secrets
      .getOrCreateRandom(UPDATE_BARRIER_TOKEN_SECRET, 32)
      .pipe(Effect.map(Base64Url.encode));
    yield* readToken.pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("the update barrier token could not be made", { cause }),
      ),
    );
    yield* OwnerViews.register({
      updatePause: barrier.watchPause,
      endUpdatePause: barrier.endPause,
    });
    const status = barrier.status.pipe(
      Effect.map((current) => json(current, 200)),
      Effect.catchCause((cause) =>
        Effect.logWarning("update barrier could not read thread state", { cause }).pipe(
          Effect.as(json({ error: "thread state could not be read" }, 503)),
        ),
      ),
    );
    const raise = Effect.gen(function* () {
      const request = yield* HttpServerRequest.HttpServerRequest;
      const body = decodeRaiseBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
      if (body._tag === "None") {
        return json({ error: "body must be {by, targetVersion}, non-empty strings" }, 400);
      }
      const answer = yield* barrier.raise(body.value);
      return json(answer, answer.state === "raised" ? 200 : 409);
    });
    const lift = barrier.lift.pipe(
      Effect.map((answer) => json(answer, answer.state === "refused" ? 409 : 200)),
    );
    const ended = Effect.gen(function* () {
      const request = yield* HttpServerRequest.HttpServerRequest;
      const body = decodeEndedBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
      const before = body.pipe(Option.flatMap(({ before }) => DateTime.make(before)));
      if (body._tag === "None" || before._tag === "None") {
        return json({ error: "body must be {threadIds, before}, before a time" }, 400);
      }
      const done = yield* barrier
        .whenEnded({ threadIds: body.value.threadIds, before: before.value })
        .pipe(Effect.timeoutOption(ENDED_ANSWER_WITHIN));
      // Neither true nor false: a caller that does not know `cannotTell` stops asking too.
      if (Option.isSome(done) && done.value !== null) {
        return json({ ended: null, cannotTell: done.value }, 200);
      }
      return json({ ended: Option.isSome(done) }, 200);
    }).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("update barrier could not follow the busy runs", { cause }).pipe(
          Effect.as(json({ error: "thread state could not be read" }, 503)),
        ),
      ),
    );
    const handleBarrier = <R>(
      answer: Effect.Effect<HttpServerResponse.HttpServerResponse, never, R>,
    ) => handleLocalWithToken("update barrier", readToken, answer);
    return Layer.mergeAll(
      HttpRouter.add("GET", UPDATE_BARRIER_PATH, handleBarrier(status)),
      HttpRouter.add("POST", UPDATE_BARRIER_RAISE_PATH, handleBarrier(raise)),
      HttpRouter.add("POST", UPDATE_BARRIER_LIFT_PATH, handleBarrier(lift)),
      HttpRouter.add("POST", UPDATE_BARRIER_ENDED_PATH, handleBarrier(ended)),
    );
  }),
);
