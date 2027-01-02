/**
 * Fork (issue 1499 part 3): a person's message to a busy thread goes into the running turn at its
 * next step. Claude and Codex read a steer only between tool calls: T3's blocking waits end when
 * one arrives, and a steer parked for an earlier run joins the next steerable turn.
 */
import type {
  OrchestrationV2ConversationMessage,
  OrchestrationV2DomainEvent,
  OrchestrationV2ProviderCapabilities,
  OrchestrationV2Run,
  OrchestrationV2TurnItem,
  RunId,
  ThreadId,
} from "@t3tools/contracts";
import { CommandId, ORCHESTRATOR_MCP_RUNNING_TASK_NEXT } from "@t3tools/contracts";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { isNativeMaintenanceCommand } from "../orchestration-v2/CommandPolicy.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import { carriesMovedTurn, isHandoffSend } from "./handoff/handoffFacts.ts";
import { refuseOverseerWait } from "./overseerProviders.ts";

/**
 * The `next` of a wait a person's steer ended, when upstream's own read promised the completion
 * wake (its `ORCHESTRATOR_MCP_RUNNING_TASK_NEXT`: the caller's own open task, no question pending).
 */
export const STEER_ARRIVED_NEXT =
  "A message from the person arrived and is shown right after this result. Read it and act on it first. Nothing was stopped: the work keeps running, and its completion still wakes this thread. Wait again with the same ids only if you still need to.";

/** The same, for work whose end does not wake this thread (upstream set no wake `next`). */
export const STEER_ARRIVED_CHECK_AGAIN =
  "A message from the person arrived and is shown right after this result. Read it and act on it first. Nothing was stopped: the work keeps running, but its end does not wake this thread. Wait again with the same ids, or check its status, if you still need its result.";

/** The same, for work that waits on an answer: a question or approval shown in the same result. */
export const STEER_ARRIVED_ANSWER_NEEDED =
  "A message from the person arrived and is shown right after this result. Read it and act on it first. Nothing was stopped: the work is waiting for an answer to the question or approval in this result.";

const TERMINAL = new Set(["completed", "failed", "cancelled", "interrupted"]);

/** What a task read says that `steerNext` needs; a thread wait's snapshot has only the first two. */
interface CutRead {
  readonly status?: string | undefined;
  readonly next?: string | undefined;
  readonly hasPendingQuestion?: boolean | undefined;
  readonly pendingApproval?: unknown;
}

/**
 * The `next` after a wait a steer ended: unchanged when the work already ended (its result is in
 * the read), "answer it" when it waits on a question or approval (upstream sets no wake `next`
 * then), the wake promise only where upstream made it, else "check again".
 */
const steerNext = (read: CutRead): string | undefined => {
  if (read.status !== undefined && TERMINAL.has(read.status)) return read.next;
  if (read.hasPendingQuestion === true || (read.pendingApproval ?? null) !== null) {
    return STEER_ARRIVED_ANSWER_NEEDED;
  }
  return read.next === ORCHESTRATOR_MCP_RUNNING_TASK_NEXT
    ? STEER_ARRIVED_NEXT
    : STEER_ARRIVED_CHECK_AGAIN;
};

/** A message a scheduled task sent goes in as `createdBy: "user"`, but no person typed it. */
const fromPerson = (sent: {
  readonly createdBy: string;
  readonly scheduledTaskId?: unknown;
}): boolean => sent.createdBy === "user" && sent.scheduledTaskId === undefined;

type UserMessageItem = Extract<OrchestrationV2TurnItem, { readonly type: "user_message" }>;

/**
 * A person's steer the agent has not read: a steer from a person (not an agent's message or a
 * server notice) that the provider holds as unread (`pending`, Claude), or one that arrived since
 * `since` (a provider that marks its steers read at once, such as Codex).
 */
function isUnreadPersonSteer(
  item: OrchestrationV2TurnItem,
  since: DateTime.Utc | null,
): item is UserMessageItem {
  if (item.type !== "user_message") return false;
  if (item.inputIntent !== "steer" && item.inputIntent !== "promoted_queued_to_steer") return false;
  if (!fromPerson(item)) return false;
  if (item.status === "pending") return true;
  return (
    since !== null &&
    item.status === "completed" &&
    item.startedAt !== null &&
    DateTime.isGreaterThanOrEqualTo(item.startedAt, since)
  );
}

type QueuedRunFields = Pick<
  OrchestrationV2Run,
  | "id"
  | "ordinal"
  | "status"
  | "queuePosition"
  | "queueHeld"
  | "steerWhenReadyRunId"
  | "freshContext"
  | "outputSchema"
  | "userMessageId"
>;
type MessageFields = Pick<
  OrchestrationV2ConversationMessage,
  | "id"
  | "createdBy"
  | "scheduledTaskId"
  | "text"
  | "attachments"
  | "notification"
  | "delegatedCompletion"
>;

/** No message joins a handoff's turns, but for a moved turn's own run: it is ordinary work. */
const waitsBehindHandoff = (...[threadId, target, runs]: Parameters<typeof isHandoffSend>) =>
  isHandoffSend(threadId, target, runs) && !carriesMovedTurn(threadId, target);

/**
 * The person steers parked for an earlier run that join `target`'s turn, in queue order.
 * Upstream delivers the ones parked for `target` itself.
 */
function steersToPromote(input: {
  readonly threadId: ThreadId;
  readonly runs: ReadonlyArray<QueuedRunFields>;
  readonly allRuns: ReadonlyArray<OrchestrationV2Run>;
  readonly messages: ReadonlyArray<MessageFields>;
  readonly target: Pick<OrchestrationV2Run, "id" | "userMessageId" | "restartContinuationOfRunId">;
  readonly turns: OrchestrationV2ProviderCapabilities["turns"] | undefined;
}): ReadonlyArray<RunId> {
  const { turns } = input;
  if (turns?.supportsActiveSteering !== true || turns.activeSteeringInterruptsTools === true) {
    return [];
  }
  // Never promote parked steers into a handoff write turn (or its restart continuation) or a
  // handoff run: they wait cleanly behind the fresh-context handoff turn.
  if (waitsBehindHandoff(input.threadId, input.target, input.allRuns)) return [];
  const messageOf = (id: OrchestrationV2Run["userMessageId"]) =>
    input.messages.find((message) => message.id === id);
  // A compaction or sign-out takes no steer: promoting into it would skip the compaction.
  const targetMessage = messageOf(input.target.userMessageId);
  if (targetMessage === undefined || isNativeMaintenanceCommand(targetMessage)) return [];
  return input.runs
    .filter((run) => {
      if (
        run.status !== "queued" ||
        run.steerWhenReadyRunId === undefined ||
        run.steerWhenReadyRunId === input.target.id ||
        run.queueHeld === true ||
        run.freshContext === true ||
        run.outputSchema !== undefined
      ) {
        return false;
      }
      const message = messageOf(run.userMessageId);
      return (
        message !== undefined &&
        fromPerson(message) &&
        message.notification === undefined &&
        message.delegatedCompletion === undefined &&
        !isSlashCommand(message)
      );
    })
    .toSorted(
      (left, right) =>
        (left.queuePosition ?? left.ordinal) - (right.queuePosition ?? right.ordinal) ||
        left.ordinal - right.ordinal,
    )
    .map((run) => run.id);
}

/** The person steers of `threadId`'s running runs the agent has not read (`since`: see above). */
const unreadSteers = Effect.fn("SteerIn.unreadSteers")(function* (
  threads: ThreadManagement.ThreadManagementServiceShape,
  threadId: ThreadId,
  since: DateTime.Utc | null,
) {
  const { runs } = yield* threads.getThreadRecords(threadId, ["runs"], {
    runStatuses: ["running"],
  });
  const running = runs.filter((run) => run.status === "running").map((run) => run.id);
  if (running.length === 0) return [];
  const { turnItems } = yield* threads.getThreadRecords(threadId, ["turnItems"], {
    turnItemRunIds: running,
    turnItemTypes: ["user_message"],
    turnItemStatuses: since === null ? ["pending"] : ["pending", "completed"],
  });
  return turnItems.filter((item) => isUnreadPersonSteer(item, since));
});

/**
 * The steers that already ended a wait, per thread: steer item id -> the wait keys it ended. A
 * steer the provider drops stays `pending` for its run (Claude): without this every later wait
 * ends at once on it. In memory, for the threads that waited last; a restart or a forgotten
 * thread costs one more early return.
 */
const endedWaits = new Map<ThreadId, Map<string, Set<string>>>();
export const MAX_WAITING_THREADS = 256;

/** Records that `itemId` ended the wait `waitKey`; false when it already ended that wait once. */
const firstCut = (threadId: ThreadId, itemId: string, waitKey: string): boolean => {
  // Re-inserted on each use, so the oldest entry is the thread that waited longest ago.
  const byItem = endedWaits.get(threadId) ?? new Map<string, Set<string>>();
  endedWaits.delete(threadId);
  endedWaits.set(threadId, byItem);
  for (const oldest of endedWaits.keys()) {
    if (endedWaits.size <= MAX_WAITING_THREADS) break;
    endedWaits.delete(oldest);
  }
  let keys = byItem.get(itemId);
  if (keys === undefined) byItem.set(itemId, (keys = new Set()));
  if (keys.has(waitKey)) return false;
  keys.add(waitKey);
  return true;
};

/** Forgets the steers no longer pending: only a pending steer can end a later wait again. */
const keepOnly = (threadId: ThreadId, pendingIds: ReadonlySet<string>) => {
  const byItem = endedWaits.get(threadId);
  if (byItem === undefined) return;
  for (const itemId of byItem.keys()) if (!pendingIds.has(itemId)) byItem.delete(itemId);
  if (byItem.size === 0) endedWaits.delete(threadId);
};

/**
 * Succeeds once a person's unread steer is there for `threadId`'s running run: one already there,
 * or one that arrives later, each steer once per `waitKey` (the task or thread waited on). A read
 * that fails never ends the wait.
 */
const untilPersonSteer = Effect.fn("SteerIn.untilPersonSteer")(
  function* (
    threads: ThreadManagement.ThreadManagementServiceShape,
    threadId: ThreadId,
    waitKey: string,
  ) {
    // One cursor before the read, so a steer between the two still arrives on the stream.
    const afterSequence = yield* threads.getThreadEventSequence(threadId);
    const since = yield* DateTime.now;
    const pending = yield* unreadSteers(threads, threadId, null);
    keepOnly(threadId, new Set(pending.map((item) => item.id)));
    const fresh = pending.filter((item) => firstCut(threadId, item.id, waitKey));
    if (fresh.length > 0) return;
    const arrived = yield* threads
      .streamStoredEventsFrom({ threadId, afterSequence, eventType: "turn-item.updated" })
      .pipe(
        Stream.filter(
          ({ event }) =>
            event.type === "turn-item.updated" &&
            isUnreadPersonSteer(event.payload, since) &&
            firstCut(threadId, event.payload.id, waitKey),
        ),
        Stream.runHead,
      );
    if (Option.isNone(arrived)) return yield* Effect.never;
  },
  (effect): Effect.Effect<void> => effect.pipe(Effect.catchCause(() => Effect.never)),
);

/** Waits a steer ended, until their read; a stale one never outlives the next wait or this cap. */
const MAX_OPEN_CUTS = 256;

/**
 * `delegate_task`'s blocking wait (upstream's `waitForTask`, through `DelegateChecks`): `ends`
 * makes the wait return `none`, as on a timeout, once a person's steer arrives for the waiting
 * thread. Upstream then upgrades the task's completion wake and reads the task, as after a
 * timeout: `note` (a local task's read) and `remoteNote` (a linked machine's) say why in `next`.
 */
export const makeTaskWaitCuts = (threads: ThreadManagement.ThreadManagementServiceShape) => {
  // In memory, as the wait itself is: entry -> the fiber (the tool call) that waited. Every new
  // wait of the same task first drops its old entry, so a read that failed after a cut never
  // marks a later, ordinary timeout.
  const cut = new Map<string, number>();
  const key = (threadId: ThreadId, taskId: string) => `${threadId}\u0000${taskId}`;
  const mark = (entry: string, waiter: number) => {
    cut.set(entry, waiter);
    for (const oldest of cut.keys()) {
      if (cut.size <= MAX_OPEN_CUTS) break;
      cut.delete(oldest);
    }
  };
  return {
    ends: <A, E, R>(
      threadId: ThreadId,
      taskId: string,
      wait: Effect.Effect<Option.Option<A>, E, R>,
    ): Effect.Effect<Option.Option<A>, E, R> =>
      Effect.flatMap(Effect.fiberId, (waiter) => {
        cut.delete(key(threadId, taskId));
        return Effect.raceFirst(
          wait,
          untilPersonSteer(threads, threadId, `task:${taskId}`).pipe(
            Effect.andThen(Effect.sync(() => mark(key(threadId, taskId), waiter))),
            Effect.as(Option.none<A>()),
          ),
        );
      }),
    note: <A extends CutRead>(threadId: ThreadId, taskId: string, read: A): Effect.Effect<A> =>
      Effect.sync(() => {
        if (!cut.delete(key(threadId, taskId))) return read;
        const next = steerNext(read);
        return next === undefined ? read : { ...read, next };
      }),
    /**
     * A linked machine's task: upstream's read sets no `next` of its own, and reads there on every
     * status call. Each read takes the entry; only one in the call that waited says why, so a
     * status call after a failed read drops it unsaid. `prompts`: what that machine waits on.
     */
    remoteNote: (
      threadId: ThreadId,
      taskId: string,
      status: string,
      prompts: Pick<CutRead, "hasPendingQuestion" | "pendingApproval">,
    ): Effect.Effect<{ readonly next?: string }> =>
      Effect.map(Effect.fiberId, (reader) => {
        const waiter = cut.get(key(threadId, taskId));
        cut.delete(key(threadId, taskId));
        if (waiter !== reader) return {};
        const next = steerNext({ ...prompts, status });
        return next === undefined ? {} : { next };
      }),
  };
};

const callerThreadId = Effect.map(
  McpInvocationContext.McpInvocationContext,
  (scope) => scope.thread?.threadId,
);

/**
 * Upstream's `t3_thread_wait` handler: the wait ends when a person's steer arrives for the
 * calling thread, and answers as a timed-out wait does, from a 1 ms wait on the same input
 * (read only, so the cut wait leaves nothing behind).
 */
export const threadWait = Effect.fn("SteerIn.threadWait")(function* <
  I extends { readonly timeoutMs?: number | undefined; readonly threadId?: string | undefined },
  A extends {
    readonly timedOut: boolean;
    readonly status?: string | undefined;
    readonly next?: string | undefined;
  },
  E,
  R,
>(input: I, wait: (input: I) => Effect.Effect<A, E, R>) {
  // An overseer thread on Codex or Antigravity never blocks on a wait (issue 1510 S4).
  yield* refuseOverseerWait(
    (yield* McpInvocationContext.McpInvocationContext).thread,
    "t3_thread_wait",
    input,
  );
  const threadId = yield* callerThreadId;
  if (threadId === undefined) return yield* wait(input);
  const threads = yield* ThreadManagement.ThreadManagementService;
  const waited = yield* Effect.raceFirst(
    Effect.asSome(wait(input)),
    untilPersonSteer(threads, threadId, `thread:${input.threadId ?? ""}`).pipe(
      Effect.as(Option.none<A>()),
    ),
  );
  if (Option.isSome(waited)) return waited.value;
  const snapshot = yield* wait({ ...input, timeoutMs: 1 });
  // It ended in the meantime: its own answer, which holds the result.
  if (!snapshot.timedOut) return snapshot;
  const next = steerNext(snapshot);
  return next === undefined ? snapshot : { ...snapshot, next };
});

const ACTIVE_RUN_STATUSES = ["preparing", "starting", "running", "waiting"] as const;

/**
 * Moves person steers parked for an earlier run into the new run, in queue order with its own.
 * Run starting: promote each so upstream parks it for this run and its locked pass delivers all.
 * Turn already running: deliver earlier and own steers in one ordered pass, the own ones under
 * upstream's command ids, so the second pass only replays receipts (ids make events idempotent).
 */
export const make = Effect.fn("SteerIn.make")(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;

  /** The target run and the earlier steers that join it; empty when there is nothing to do. */
  const plan = Effect.fn("SteerIn.plan")(function* (
    threadId: ThreadId,
    isTarget: (run: OrchestrationV2Run) => boolean,
  ) {
    const { runs } = yield* threads.getThreadRecords(threadId, ["runs"], {
      runStatuses: ["queued", ...ACTIVE_RUN_STATUSES],
    });
    const target = runs.find(isTarget);
    if (target === undefined) return undefined;
    // A restart continuation of a write turn references a cancelled/interrupted prior run; load
    // all runs only then so `isHandoffSend` can trace the chain.
    const allRuns =
      target.restartContinuationOfRunId === undefined
        ? runs
        : (yield* threads.getThreadRecords(threadId, ["runs"])).runs;
    if (waitsBehindHandoff(threadId, target, allRuns)) return undefined;
    const active = new Set(runs.filter((run) => run.status !== "queued").map((run) => run.id));
    const parked = runs.filter(
      (run) =>
        run.status === "queued" &&
        run.steerWhenReadyRunId !== undefined &&
        run.steerWhenReadyRunId !== target.id &&
        // Still that run's own: upstream delivers it when that run's turn starts.
        !active.has(run.steerWhenReadyRunId),
    );
    if (parked.length === 0) return undefined;
    const { messages } = yield* threads.getThreadRecords(threadId, ["messages"], {
      messageIds: [target.userMessageId, ...parked.map((run) => run.userMessageId)],
    });
    // The target's provider, as upstream's decider reads it.
    const turns = yield* adapters.get(target.providerInstanceId).pipe(
      Effect.flatMap((adapter) => adapter.getCapabilities()),
      Effect.map((capabilities) => capabilities.turns),
      Effect.orElseSucceed(() => undefined),
    );
    const promoted = steersToPromote({ threadId, runs: parked, allRuns, messages, target, turns });
    return promoted.length === 0 ? undefined : { target, runs, promoted };
  });

  const promote = (threadId: ThreadId, queuedRunId: RunId, targetRunId: RunId, id: string) =>
    threads
      .dispatch({
        type: "queued-message.promote-to-steer",
        commandId: CommandId.make(id),
        threadId,
        queuedRunId,
        targetRunId,
      })
      .pipe(
        Effect.asVoid,
        // Still queued: the next pass or the idle drain takes it.
        Effect.catchCause((cause) =>
          Effect.logWarning("steer in: promoting a parked steer failed", {
            threadId,
            queuedRunId,
            cause,
          }),
        ),
      );

  /** A new run is preparing or starting: park the earlier steers for it, in queue order. */
  const onRunStarting = Effect.fn("SteerIn.onRunStarting")(function* (
    event: Extract<OrchestrationV2DomainEvent, { readonly type: "run.updated" }>,
  ) {
    const found = yield* plan(
      event.threadId,
      (run) =>
        run.id === event.payload.id && (run.status === "preparing" || run.status === "starting"),
    );
    if (found === undefined) return [];
    for (const queuedRunId of found.promoted) {
      yield* promote(
        event.threadId,
        queuedRunId,
        found.target.id,
        `command:fork-steer-in:${queuedRunId}:${found.target.id}:park`,
      );
    }
    return found.promoted;
  });

  /** A turn is running: the earlier steers and the run's own, in one queue-ordered pass. */
  const onTurnRunning = Effect.fn("SteerIn.onTurnRunning")(function* (
    event: Extract<OrchestrationV2DomainEvent, { readonly type: "provider-turn.updated" }>,
  ) {
    const turn = event.payload;
    const found = yield* plan(
      event.threadId,
      (run) => run.status === "running" && run.activeAttemptId === turn.runAttemptId,
    );
    if (found === undefined) return [];
    const earlier = new Set<RunId>(found.promoted);
    const own = found.runs.filter(
      (run) => run.status === "queued" && run.steerWhenReadyRunId === found.target.id,
    );
    const ordered = [...found.runs.filter((run) => earlier.has(run.id)), ...own].toSorted(
      (left, right) =>
        (left.queuePosition ?? left.ordinal) - (right.queuePosition ?? right.ordinal) ||
        left.ordinal - right.ordinal,
    );
    for (const queued of ordered) {
      yield* promote(
        event.threadId,
        queued.id,
        found.target.id,
        earlier.has(queued.id)
          ? `command:fork-steer-in:${queued.id}:${turn.runAttemptId}`
          : // Upstream's own id (Orchestrator.deliverDeferredSteers): one delivery between us.
            `command:deferred-steer:${queued.id}:${found.target.id}:${turn.runAttemptId}`,
      );
    }
    return ordered.map((run) => run.id);
  });

  const start = Effect.suspend(() =>
    forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) => {
        const handled =
          event.type === "provider-turn.updated" && event.payload.status === "running"
            ? onTurnRunning(event)
            : event.type === "run.updated" &&
                (event.payload.status === "preparing" || event.payload.status === "starting")
              ? onRunStarting(event)
              : undefined;
        return handled === undefined
          ? Effect.void
          : handled.pipe(
              Effect.catchCause((cause) =>
                Effect.logWarning("steer in: reading a thread failed", {
                  threadId: event.threadId,
                  cause,
                }),
              ),
            );
      }),
    ),
  );

  return { onRunStarting, onTurnRunning, start };
});

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(
  make().pipe(Effect.flatMap((service) => service.start)),
).pipe(Layer.provide(ProviderAdapterRegistry.layerFromProviderInstanceRegistry));
