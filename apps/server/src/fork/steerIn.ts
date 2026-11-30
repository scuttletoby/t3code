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
import { CommandId } from "@t3tools/contracts";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { isNativeMaintenanceCommand } from "../orchestration-v2/CommandPolicy.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";

/** The `next` of a wait a person's steer ended. */
export const STEER_ARRIVED_NEXT =
  "A message from the person arrived and is shown right after this result. Read it and act on it first. Nothing was stopped: the work keeps running, and its completion still wakes this thread. Wait again with the same ids only if you still need to.";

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
  if (item.createdBy !== "user") return false;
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
  "id" | "createdBy" | "text" | "attachments" | "notification" | "delegatedCompletion"
>;

/**
 * The parked person steers that join `target`'s running turn, in queue order. Upstream delivers
 * the ones parked for `target` itself; these were parked for an earlier run.
 */
function steersToPromote(input: {
  readonly runs: ReadonlyArray<QueuedRunFields>;
  readonly messages: ReadonlyArray<MessageFields>;
  readonly target: Pick<OrchestrationV2Run, "id" | "userMessageId">;
  readonly turns: OrchestrationV2ProviderCapabilities["turns"] | undefined;
}): ReadonlyArray<RunId> {
  const { turns } = input;
  if (turns?.supportsActiveSteering !== true || turns.activeSteeringInterruptsTools === true) {
    return [];
  }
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
        message.createdBy === "user" &&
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

/**
 * Succeeds once a person's unread steer is there for `threadId`'s active run: one already there,
 * or one that arrives later. A read that fails never ends the wait.
 */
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
 * Succeeds once a person's unread steer is there for `threadId`'s running run: one already there,
 * or one that arrives later. A read that fails never ends the wait.
 */
const untilPersonSteer = Effect.fn("SteerIn.untilPersonSteer")(
  function* (threads: ThreadManagement.ThreadManagementServiceShape, threadId: ThreadId) {
    // One cursor before the read, so a steer between the two still arrives on the stream.
    const afterSequence = yield* threads.getThreadEventSequence(threadId);
    const since = yield* DateTime.now;
    if ((yield* unreadSteers(threads, threadId, null)).length > 0) return;
    const arrived = yield* threads
      .streamStoredEventsFrom({ threadId, afterSequence, eventType: "turn-item.updated" })
      .pipe(
        Stream.filter(
          ({ event }) =>
            event.type === "turn-item.updated" && isUnreadPersonSteer(event.payload, since),
        ),
        Stream.runHead,
      );
    if (Option.isNone(arrived)) return yield* Effect.never;
  },
  (effect): Effect.Effect<void> => effect.pipe(Effect.catchCause(() => Effect.never)),
);

/**
 * `delegate_task`'s blocking wait (upstream's `waitForTask`, through `DelegateChecks`): `ends`
 * makes the wait return `none`, as on a timeout, once a person's steer arrives for the waiting
 * thread. Upstream then upgrades the task's completion wake and reads the task, as after a
 * timeout, and `note` puts {@link STEER_ARRIVED_NEXT} on that read.
 */
export const makeTaskWaitCuts = (threads: ThreadManagement.ThreadManagementServiceShape) => {
  // Waits a steer ended, until their read: in memory, as the wait itself is.
  const cut = new Set<string>();
  const key = (threadId: ThreadId, taskId: string) => `${threadId}\u0000${taskId}`;
  return {
    ends: <A, E, R>(
      threadId: ThreadId,
      taskId: string,
      wait: Effect.Effect<Option.Option<A>, E, R>,
    ): Effect.Effect<Option.Option<A>, E, R> =>
      Effect.raceFirst(
        wait,
        untilPersonSteer(threads, threadId).pipe(
          Effect.andThen(Effect.sync(() => cut.add(key(threadId, taskId)))),
          Effect.as(Option.none<A>()),
        ),
      ),
    note: <A extends { readonly next?: string | undefined }>(
      threadId: ThreadId,
      taskId: string,
      read: A,
    ): Effect.Effect<A> =>
      Effect.sync(() =>
        cut.delete(key(threadId, taskId)) ? { ...read, next: STEER_ARRIVED_NEXT } : read,
      ),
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
  I extends { readonly timeoutMs?: number | undefined },
  A extends { readonly timedOut: boolean; readonly next?: string | undefined },
  E,
  R,
>(input: I, wait: (input: I) => Effect.Effect<A, E, R>) {
  const threadId = yield* callerThreadId;
  if (threadId === undefined) return yield* wait(input);
  const threads = yield* ThreadManagement.ThreadManagementService;
  const waited = yield* Effect.raceFirst(
    Effect.asSome(wait(input)),
    untilPersonSteer(threads, threadId).pipe(Effect.as(Option.none<A>())),
  );
  if (Option.isSome(waited)) return waited.value;
  const snapshot = yield* wait({ ...input, timeoutMs: 1 });
  return snapshot.timedOut ? { ...snapshot, next: STEER_ARRIVED_NEXT } : snapshot;
});

/**
 * Promotes the person steers parked for an earlier run into `event`'s turn, when that turn of a
 * steerable run starts. Its command id is the steer's and the turn's, so a repeated event
 * delivers it once.
 */
export const make = Effect.fn("SteerIn.make")(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;

  const onTurnRunning = Effect.fn("SteerIn.onTurnRunning")(function* (
    event: Extract<OrchestrationV2DomainEvent, { readonly type: "provider-turn.updated" }>,
  ) {
    const threadId = event.threadId;
    const turn = event.payload;
    const { runs } = yield* threads.getThreadRecords(threadId, ["runs"], {
      runStatuses: ["queued", "running"],
    });
    const target = runs.find(
      (run) => run.status === "running" && run.activeAttemptId === turn.runAttemptId,
    );
    if (target === undefined) return [];
    const parked = runs.filter(
      (run) =>
        run.status === "queued" &&
        run.steerWhenReadyRunId !== undefined &&
        run.steerWhenReadyRunId !== target.id,
    );
    if (parked.length === 0) return [];
    const records = yield* threads.getThreadRecords(
      threadId,
      ["messages", "providerThreads", "providerSessions"],
      { messageIds: [target.userMessageId, ...parked.map((run) => run.userMessageId)] },
    );
    // The running session's own capabilities, as upstream's dispatch reads them.
    const sessionId = records.providerThreads.find(
      (providerThread) => providerThread.id === target.providerThreadId,
    )?.providerSessionId;
    const promoted = steersToPromote({
      runs: parked,
      messages: records.messages,
      target,
      turns: records.providerSessions.find((session) => session.id === sessionId)?.capabilities
        .turns,
    });
    for (const queuedRunId of promoted) {
      yield* threads
        .dispatch({
          type: "queued-message.promote-to-steer",
          commandId: CommandId.make(`command:fork-steer-in:${queuedRunId}:${turn.runAttemptId}`),
          threadId,
          queuedRunId,
          targetRunId: target.id,
        })
        .pipe(
          // Still queued: it starts as its own turn when the thread goes idle.
          Effect.catchCause((cause) =>
            Effect.logWarning("steer in: promoting a parked steer failed", {
              threadId,
              queuedRunId,
              cause,
            }),
          ),
        );
    }
    return promoted;
  });

  const start = Effect.suspend(() =>
    forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        event.type === "provider-turn.updated" && event.payload.status === "running"
          ? onTurnRunning(event).pipe(
              Effect.catchCause((cause) =>
                Effect.logWarning("steer in: reading a thread failed", {
                  threadId: event.threadId,
                  cause,
                }),
              ),
            )
          : Effect.void,
      ),
    ),
  );

  return { onTurnRunning, start };
});

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(make().pipe(Effect.flatMap((service) => service.start)));
