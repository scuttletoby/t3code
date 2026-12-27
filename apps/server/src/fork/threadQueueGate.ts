/**
 * Fork: an owner (the handoff service) may hold a thread's queue at a turn's end, so only its own
 * sends start until it lets go; the rest keeps its order. Asked under the thread's lock before any
 * queued run starts. In memory: a restart forgets holds, the first ask decides again.
 */
import type { RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2Run } from "@t3tools/contracts/orchestrationV2";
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

export interface ThreadQueueGateShape {
  /** Whether `send`'s run waits now; `latest`: the thread's latest started run. */
  readonly holds: (
    threadId: ThreadId,
    send: ThreadQueueSend,
    runs: ReadonlyArray<OrchestrationV2Run>,
    latest: OrchestrationV2Run | undefined,
  ) => Effect.Effect<boolean>;
  /** Whether `send` is the owner's own, which starts while the queue is held. */
  readonly passes: (
    threadId: ThreadId,
    send: ThreadQueueSend,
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
  let startQueue: ((threadId: ThreadId) => Effect.Effect<void>) | undefined;

  const parked = new Map<ThreadId, string>();

  const bump = (threadId: ThreadId) => {
    generation.set(threadId, (generation.get(threadId) ?? 0) + 1);
  };

  const passes: ThreadQueueGateShape["passes"] = (threadId, send, runs) =>
    parked.get(threadId) !== send.userMessageId && owner?.passes(threadId, send, runs) === true;

  const holds = Effect.fn("ThreadQueueGate.holds")(function* (
    threadId: ThreadId,
    send: ThreadQueueSend,
    runs: ReadonlyArray<OrchestrationV2Run>,
    latest: OrchestrationV2Run | undefined,
  ) {
    const current = owner;
    if (current === undefined || passes(threadId, send, runs)) return false;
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
