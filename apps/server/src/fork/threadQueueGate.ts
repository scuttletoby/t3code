/**
 * Fork: an owner (the handoff service) may hold a thread's queue at a turn's end, so only its own
 * sends start until it lets go; the rest keeps its order. Asked under the thread's lock before any
 * queued run starts. In memory: a restart forgets holds, the first ask decides again.
 */
import type { OrchestrationV2Run, RunId, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

/** A run or message as the gate sees it: a restart continuation counts as the send it continues. */
export interface ThreadQueueSend {
  readonly userMessageId: string;
  readonly restartContinuationOfRunId?: RunId | undefined;
}

export interface ThreadQueueOwner<E> {
  /** At the first ask after `runId` ended: does its end hold the queue? The owner arms its work. */
  readonly decide: (threadId: ThreadId, runId: RunId) => Effect.Effect<boolean, E>;
  /** The owner's own sends: never held. `runs`: the thread's runs, for a continuation's source. */
  readonly passes: (
    threadId: ThreadId,
    send: ThreadQueueSend,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) => boolean;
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
  /** The orchestrator's start of the thread's next queued run, set once at its make. */
  readonly setStartQueue: <E>(
    start: (threadId: ThreadId) => Effect.Effect<void, E>,
  ) => Effect.Effect<void>;
  /** Set once at the owner's start. Unset, nothing is held. */
  readonly setOwner: <E>(owner: ThreadQueueOwner<E>) => Effect.Effect<void>;
  /** The owner holds the thread's queue for `runId`'s end. */
  readonly hold: (threadId: ThreadId, runId: RunId) => Effect.Effect<void>;
  /**
   * Lets go of the thread's hold, if any (only `runId`'s, when given), and starts its next queued
   * run. What ended before it is settled: a later ask does not decide those ends again.
   */
  readonly release: (threadId: ThreadId, runId?: RunId) => Effect.Effect<void>;
  readonly isHeld: (threadId: ThreadId) => boolean;
}

export const make = Effect.sync((): ThreadQueueGateShape => {
  /** Held threads and the ended run whose end holds them. */
  const held = new Map<ThreadId, RunId>();
  /** The run each thread's last decision was for: one decision per ended run. */
  const decided = new Map<ThreadId, RunId>();
  /** When each thread's hold last ended: runs that ended by then were the owner's to judge. */
  const releasedAtMs = new Map<ThreadId, number>();
  let owner: ThreadQueueOwner<never> | undefined;
  let startQueue: ((threadId: ThreadId) => Effect.Effect<void>) | undefined;

  const passes: ThreadQueueGateShape["passes"] = (threadId, send, runs) =>
    owner?.passes(threadId, send, runs) === true;

  const holds = Effect.fn("ThreadQueueGate.holds")(function* (
    threadId: ThreadId,
    send: ThreadQueueSend,
    runs: ReadonlyArray<OrchestrationV2Run>,
    latest: OrchestrationV2Run | undefined,
  ) {
    const current = owner;
    if (current === undefined || current.passes(threadId, send, runs)) return false;
    if (held.has(threadId)) return true;
    if (latest === undefined || (latest.status !== "completed" && latest.status !== "failed")) {
      return false;
    }
    if (decided.get(threadId) === latest.id) return false;
    decided.set(threadId, latest.id);
    // Ended before the last hold let go (the owner's own write turn, say): judged already.
    const releasedAt = releasedAtMs.get(threadId);
    if (
      releasedAt !== undefined &&
      latest.completedAt !== null &&
      DateTime.toEpochMillis(latest.completedAt) <= releasedAt
    ) {
      return false;
    }
    const due = yield* current.decide(threadId, latest.id);
    if (due) held.set(threadId, latest.id);
    return due;
  });

  const release = Effect.fn("ThreadQueueGate.release")(function* (
    threadId: ThreadId,
    runId?: RunId,
  ) {
    const heldFor = held.get(threadId);
    if (heldFor === undefined || (runId !== undefined && heldFor !== runId)) return;
    held.delete(threadId);
    releasedAtMs.set(threadId, DateTime.toEpochMillis(yield* DateTime.now));
    const start = startQueue;
    // Off the caller: the start takes the thread's lock, and the caller may be an event handler.
    if (start !== undefined) yield* Effect.forkDetach(start(threadId));
  });

  return {
    holds,
    passes,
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
                }).pipe(Effect.as(false)),
              ),
            ),
        };
      }),
    hold: (threadId, runId) =>
      Effect.sync(() => {
        held.set(threadId, runId);
        decided.set(threadId, runId);
      }),
    release,
    isHeld: (threadId) => held.has(threadId),
  };
});

export class ThreadQueueGate extends Context.Service<ThreadQueueGate, ThreadQueueGateShape>()(
  "t3/fork/threadQueueGate",
) {}

/** One constant: runtimeLayer.ts (the orchestrator) and HandoffService share one gate by reference. */
export const layer = Layer.effect(ThreadQueueGate, make);
