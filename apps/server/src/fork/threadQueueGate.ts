/**
 * Fork: an owner (the handoff service) may hold a thread's queue at a turn's end, so only its own
 * sends start until it lets go; the rest keeps its order. Asked under the thread's lock before any
 * queued run starts. In memory: a restart forgets holds, the first ask decides again.
 */
import type {
  OrchestrationV2Run,
  OrchestrationV2ServerCommand,
  RunId,
  ThreadId,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

/** A run or message as the gate sees it: a restart continuation counts as the send it continues. */
export interface ThreadQueueSend {
  readonly userMessageId: string;
  readonly restartContinuationOfRunId?: RunId | undefined;
}

export interface ThreadQueueOwner<E> {
  /**
   * At the first ask after `runId` ended: the run whose handoff holds the queue (a write turn's:
   * its source), or undefined for none. The owner arms its work.
   */
  readonly decide: (threadId: ThreadId, runId: RunId) => Effect.Effect<RunId | undefined, E>;
  /** The owner's own sends: never held. `runs`: the thread's runs, for a continuation's source. */
  readonly passes: (
    threadId: ThreadId,
    send: ThreadQueueSend,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) => boolean;
  /**
   * Called when an owner send queued behind the gate cannot start (usage limit, runtime mode
   * ceiling, missing worktree, disabled instance, provider failure, or `queueHeld`). Lets the
   * owner release the gate if no live loop still owns the thread.
   */
  readonly onBlocked?: (threadId: ThreadId, settles: RunId | undefined) => Effect.Effect<void, E>;
}

/** Typed messages that wait for their account's usage (usageHold.ts). */
export interface ThreadAccountHold {
  /** Whether `send`, a queued run or a message being sent, waits now. */
  readonly holds: (
    threadId: ThreadId,
    send: ThreadQueueSend | OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) => Effect.Effect<boolean>;
  /** A queued message that waited and now starts ahead of automatic ones. */
  readonly goesFirst: (run: OrchestrationV2Run) => boolean;
  /** The usage limit on the thread's last run does not stop this one: `holds` just let it go. */
  readonly startsPastLimit: (run: OrchestrationV2Run) => boolean;
  /** A person just pressed Send now or Send anyway on this waiting message. */
  readonly sentAnyway: (run: OrchestrationV2Run) => boolean;
  /** `dispatch`, with what the command says about a waiting message known while it runs. */
  readonly around: <A, E, R>(
    command: Pick<OrchestrationV2ServerCommand, "type">,
    dispatch: Effect.Effect<A, E, R>,
  ) => Effect.Effect<A, E, R>;
  /** Whether a typed message whose usage is back is about to start on one of these instances. */
  readonly typedFirst: (instanceIds: ReadonlySet<string>) => Effect.Effect<boolean>;
}

export interface ThreadQueueGateShape extends Omit<ThreadAccountHold, "holds" | "goesFirst"> {
  /** Set once at its start. Unset, no message waits for its account. */
  readonly setAccountHold: (hold: ThreadAccountHold) => Effect.Effect<void>;
  /** Asks the thread's queue again, off the caller. */
  readonly ask: (threadId: ThreadId) => Effect.Effect<void>;
  /** Whether `send`'s run waits now; `latest`: the thread's latest started run. */
  readonly holds: (
    threadId: ThreadId,
    send: ThreadQueueSend | OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
    latest: OrchestrationV2Run | undefined,
  ) => Effect.Effect<boolean>;
  /** Whether `send` is the owner's own, which starts while the queue is held. */
  readonly passes: (
    threadId: ThreadId,
    send: ThreadQueueSend | OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) => boolean;
  /** Called by the orchestrator when a held gate's queued owner send cannot start. */
  readonly onBlocked: (threadId: ThreadId, settles?: RunId | undefined) => Effect.Effect<void>;
  /** The orchestrator's start of the thread's next queued run, set once at its make. */
  readonly setStartQueue: <E>(
    start: (threadId: ThreadId) => Effect.Effect<void, E>,
  ) => Effect.Effect<void>;
  /** Set once at the owner's start. Unset, nothing is held. */
  readonly setOwner: <E>(owner: ThreadQueueOwner<E>) => Effect.Effect<void>;
  /** The owner holds the thread's queue for `runId`'s end. */
  readonly hold: (threadId: ThreadId, runId: RunId) => Effect.Effect<void>;
  /**
   * Lets go of the thread's hold, if any (only `heldFor`'s, when given), and starts its next queued
   * run. `settles`: the ended run the owner judged last, which a later ask does not decide again.
   */
  readonly release: (
    threadId: ThreadId,
    options?: { readonly heldFor?: RunId | undefined; readonly settles?: RunId | undefined },
  ) => Effect.Effect<void>;
  readonly isHeld: (threadId: ThreadId) => boolean;
  /**
   * The owner's queued send `messageId` is not ready: a held queue does not start it yet. One per
   * thread, in memory: a restart forgets it, and the send then starts as it is.
   */
  readonly park: (threadId: ThreadId, messageId: string) => Effect.Effect<void>;
  /** The parked send, if any, may start: the queue is asked again. */
  readonly unpark: (threadId: ThreadId) => Effect.Effect<void>;
}

export const make = Effect.sync((): ThreadQueueGateShape => {
  /** Held threads and the ended run whose end holds them. */
  const held = new Map<ThreadId, RunId>();
  /** The run each thread's last decision was for: one decision per ended run. */
  const decided = new Map<ThreadId, RunId>();
  /** Monotonic per-thread counter bumped on every hold or release so async `decide()` never resurrects a released hold. */
  const generation = new Map<ThreadId, number>();
  /** In-flight `decide()` calls, so a concurrent `release()` before `decide()` returns is never lost. */
  const pending = new Map<ThreadId, { readonly runId: RunId; readonly released: Set<RunId> }>();
  let owner: ThreadQueueOwner<never> | undefined;
  let account: ThreadAccountHold | undefined;
  let startQueue: ((threadId: ThreadId) => Effect.Effect<void>) | undefined;

  const parked = new Map<ThreadId, string>();

  const bump = (threadId: ThreadId) => {
    generation.set(threadId, (generation.get(threadId) ?? 0) + 1);
  };

  const ownerPasses: ThreadQueueGateShape["passes"] = (threadId, send, runs) =>
    parked.get(threadId) !== send.userMessageId && owner?.passes(threadId, send, runs) === true;

  const passes: ThreadQueueGateShape["passes"] = (threadId, send, runs) =>
    ownerPasses(threadId, send, runs) ||
    (!held.has(threadId) &&
      "status" in send &&
      send.status === "queued" &&
      account?.goesFirst(send) === true);

  const ownerHolds = Effect.fn("ThreadQueueGate.ownerHolds")(function* (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
    latest: OrchestrationV2Run | undefined,
  ) {
    const current = owner;
    if (current === undefined) return false;
    if (held.has(threadId)) return true;
    const ended =
      latest !== undefined &&
      (latest.status === "completed" ||
        latest.status === "failed" ||
        ((latest.status === "interrupted" || latest.status === "cancelled") &&
          current.passes(threadId, latest, runs)));
    if (!ended) return false;
    if (decided.get(threadId) === latest.id) return false;
    decided.set(threadId, latest.id);
    const before = generation.get(threadId) ?? 0;
    const entry = { runId: latest.id, released: new Set<RunId>() };
    pending.set(threadId, entry);
    const heldFor = yield* current.decide(threadId, latest.id).pipe(
      Effect.ensuring(
        Effect.sync(() => {
          if (pending.get(threadId) === entry) pending.delete(threadId);
        }),
      ),
    );
    // If `hold()` or `release()` ran during `decide()`, `held` already reflects the authoritative state.
    if (
      heldFor !== undefined &&
      (generation.get(threadId) ?? 0) === before &&
      !entry.released.has(heldFor)
    ) {
      held.set(threadId, heldFor);
      bump(threadId);
    }
    return held.has(threadId);
  });

  const holds: ThreadQueueGateShape["holds"] = Effect.fn("ThreadQueueGate.holds")(
    function* (threadId, send, runs, latest) {
      if (ownerPasses(threadId, send, runs)) return false;
      if (yield* ownerHolds(threadId, runs, latest)) return true;
      return account !== undefined && (yield* account.holds(threadId, send, runs));
    },
  );

  // Off the caller: the start takes the thread's lock, and the caller may be an event handler.
  const askQueue = (threadId: ThreadId) =>
    Effect.suspend(() =>
      startQueue === undefined
        ? Effect.void
        : Effect.asVoid(Effect.forkDetach(startQueue(threadId))),
    );

  const release = Effect.fn("ThreadQueueGate.release")(function* (
    threadId: ThreadId,
    options?: { readonly heldFor?: RunId | undefined; readonly settles?: RunId | undefined },
  ) {
    const heldFor = held.get(threadId);
    if (heldFor === undefined) {
      const active = pending.get(threadId);
      if (active !== undefined) {
        if (options?.heldFor === undefined) bump(threadId);
        else active.released.add(options.heldFor);
      }
      if (options?.settles !== undefined) decided.set(threadId, options.settles);
      return;
    }
    if (options?.heldFor !== undefined && heldFor !== options.heldFor) return;
    held.delete(threadId);
    bump(threadId);
    if (options?.settles !== undefined) decided.set(threadId, options.settles);
    yield* askQueue(threadId);
  });

  const onBlocked = Effect.fn("ThreadQueueGate.onBlocked")(function* (
    threadId: ThreadId,
    settles?: RunId | undefined,
  ) {
    if (!held.has(threadId)) return;
    const current = owner;
    if (current?.onBlocked !== undefined) {
      yield* current.onBlocked(threadId, settles);
      return;
    }
    yield* release(threadId, { settles });
  });

  return {
    holds,
    passes,
    onBlocked,
    setAccountHold: (hold) => Effect.sync(() => void (account = hold)),
    ask: askQueue,
    startsPastLimit: (run) => account?.startsPastLimit(run) === true,
    sentAnyway: (run) => account?.sentAnyway(run) === true,
    around: (command, dispatch) => account?.around(command, dispatch) ?? dispatch,
    typedFirst: (instanceIds) => account?.typedFirst(instanceIds) ?? Effect.succeed(false),
    setStartQueue: (start) =>
      Effect.sync(() => {
        startQueue = (threadId) =>
          start(threadId).pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning("thread queue hold ended; the queue did not start", {
                threadId,
                cause,
              }),
            ),
          );
      }),
    setOwner: (next) =>
      Effect.sync(() => {
        owner = {
          passes: next.passes,
          // An unread decision holds nothing: the queue goes on as before.
          decide: (threadId, runId) =>
            next.decide(threadId, runId).pipe(
              Effect.catchCause((cause) =>
                Effect.logWarning("thread queue hold not decided; the queue goes on", {
                  threadId,
                  cause,
                }).pipe(Effect.as(undefined)),
              ),
            ),
          ...(next.onBlocked === undefined
            ? {}
            : {
                onBlocked: (threadId, settles) =>
                  next.onBlocked!(threadId, settles).pipe(
                    Effect.catchCause((cause) =>
                      Effect.logWarning("thread queue blocked check failed; releasing hold", {
                        threadId,
                        cause,
                      }).pipe(Effect.andThen(release(threadId, { settles }))),
                    ),
                  ),
              }),
        };
      }),
    hold: (threadId, runId) =>
      Effect.sync(() => {
        held.set(threadId, runId);
        // Inside an in-flight `holds()` (e.g. a write turn's end), keep `decided` on that ended run.
        if (!pending.has(threadId)) decided.set(threadId, runId);
        bump(threadId);
      }),
    release,
    isHeld: (threadId) => held.has(threadId),
    park: (threadId, messageId) => Effect.sync(() => void parked.set(threadId, messageId)),
    unpark: (threadId) =>
      Effect.suspend(() => (parked.delete(threadId) ? askQueue(threadId) : Effect.void)),
  };
});

export class ThreadQueueGate extends Context.Service<ThreadQueueGate, ThreadQueueGateShape>()(
  "t3/fork/threadQueueGate",
) {}

/** One constant: runtimeLayer.ts (the orchestrator) and HandoffService share one gate by reference. */
export const layer = Layer.effect(ThreadQueueGate, make);
