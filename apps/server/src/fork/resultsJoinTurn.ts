/**
 * Fork: a child result that waits for a turn of its own joins the turn that starts first.
 * Upstream steers a result into a running turn only at the moment it arrives. One that arrived
 * between turns waited behind every message queued before it. Each result keeps its own wake
 * message, so reading, acknowledging and re-delivering it stay per originating run.
 */
import {
  CommandId,
  type MessageId,
  type OrchestrationV2ConversationMessage,
  type OrchestrationV2ProviderCapabilities,
  type OrchestrationV2Run,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2ThreadProjection,
  type OrchestrationV2TurnItem,
  type RunId,
  type ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import { isActiveRun } from "../orchestration-v2/CommandPolicy.ts";
import type { ProviderAdapterRegistryV2Shape } from "../orchestration-v2/ProviderAdapterRegistry.ts";
import type { ProjectionStoreV2Shape } from "../orchestration-v2/ProjectionStore.ts";
import type { ProviderSessionManagerV2 } from "../orchestration-v2/ProviderSessionManager.ts";
import type { ThreadCommandExecutor } from "../orchestration-v2/ThreadCommandExecutor.ts";
import { typed } from "./typedQueue.ts";

type Run = OrchestrationV2Run;
type Message = OrchestrationV2ConversationMessage;
type Command<T> = Extract<OrchestrationV2ServerCommand, { type: T }>;
type Promote<E, R> = (
  command: Command<"queued-message.promote-to-steer">,
) => Effect.Effect<unknown, E, R>;

export const steersBetweenSteps = (turns: OrchestrationV2ProviderCapabilities["turns"]) =>
  turns.supportsActiveSteering && turns.activeSteeringInterruptsTools !== true;

/** The queued results `target`'s turn can take now, in queue order. */
const waiting = Effect.fn("ResultsJoinTurn.waiting")(function* (
  store: ProjectionStoreV2Shape,
  adapters: ProviderAdapterRegistryV2Shape,
  target: Run,
  runs: ReadonlyArray<Run>,
) {
  const queued = runs.filter(
    (run) => run.status === "queued" && run.steerWhenReadyRunId !== target.id,
  );
  // A held queue belongs to a stopped or failed thread: a person decides what goes on.
  if (queued.length === 0 || queued.some((run) => run.queueHeld === true)) return [];
  const messages = yield* store.getMessagesById(target.threadId, [
    target.userMessageId,
    ...queued.map((run) => run.userMessageId),
  ]);
  // More work in this turn would hold back a person's message. Its own turn takes the results.
  if (queued.some((run) => typed(messages.get(run.userMessageId)))) return [];
  // A scheduled fresh run is a side conversation the parent's own conversation never sees.
  if (
    target.freshContext === true &&
    messages.get(target.userMessageId)?.scheduledTaskId !== undefined
  )
    return [];
  const results = queued.filter(
    (run) => messages.get(run.userMessageId)?.delegatedCompletion !== undefined,
  );
  if (results.length === 0) return [];
  const steers = yield* adapters.get(target.providerInstanceId).pipe(
    Effect.flatMap((adapter) => adapter.getCapabilities()),
    Effect.map(({ turns }) => steersBetweenSteps(turns)),
    Effect.orElseSucceed(() => false),
  );
  return steers ? results : [];
});

/** Steers every waiting result into `target`'s running turn. True when there was one to try. */
const offer = Effect.fn("ResultsJoinTurn.offer")(function* <E, R>(
  store: ProjectionStoreV2Shape,
  adapters: ProviderAdapterRegistryV2Shape,
  target: Run,
  runs: ReadonlyArray<Run>,
  dispatch: Promote<E, R>,
) {
  const results = yield* waiting(store, adapters, target, runs);
  for (const queued of results) {
    yield* dispatch({
      type: "queued-message.promote-to-steer",
      commandId: CommandId.make(`command:result-joins-turn:${queued.id}:${target.activeAttemptId}`),
      threadId: target.threadId,
      queuedRunId: queued.id,
      targetRunId: target.id,
      unattended: true,
    }).pipe(
      Effect.catchCause((cause) =>
        Effect.logInfo("A child result keeps its own turn", {
          threadId: target.threadId,
          runId: queued.id,
          cause,
        }),
      ),
    );
  }
  return results.length > 0;
});

/**
 * Whether a queued result may leave its own turn for `target`'s. Only a steer receipt proves the
 * agent read it; without one a dropped result would be lost, so it keeps its turn. So does one
 * whose state can't be read.
 */
const mayJoin = Effect.fn("ResultsJoinTurn.mayJoin")(
  function* (
    store: ProjectionStoreV2Shape,
    sessions: ProviderSessionManagerV2["Service"],
    projection: Pick<OrchestrationV2ThreadProjection, "runs" | "providerThreads">,
    message: Message,
    command: Command<"queued-message.promote-to-steer">,
  ) {
    const wake = command.unattended === true ? message.delegatedCompletion : undefined;
    const target = projection.runs.find((run) => run.id === command.targetRunId);
    const sessionId = projection.providerThreads.find(
      (row) => row.id === target?.providerThreadId,
    )?.providerSessionId;
    if (wake === undefined || sessionId == null) return false;
    const session = yield* sessions.get(sessionId);
    if (Option.isNone(session) || session.value.reportsSteerAcceptance !== true) return false;
    // Command reads omit settled tasks and older runs, so the wake's own rows are read by id.
    const { runs, subagents } = yield* store.getThreadRecords(
      message.threadId,
      ["runs", "subagents"],
      { runIds: [wake.parentRunId], subagentIds: wake.taskIds },
    );
    const cohort = runs.find((run) => run.id === wake.parentRunId)?.delegatedCompletion;
    return (
      cohort?.disposition === "open" &&
      cohort.delivery?.messageId === message.id &&
      cohort.delivery.generation === wake.generation &&
      wake.taskIds.every(
        (id) => subagents.find((task) => task.id === id)?.completionWake === "always",
      )
    );
  },
  Effect.orElseSucceed(() => false),
);

/** Queue lanes interleave by request time, so a declined result keeps its first one. */
export const keptRequestTime = (
  runs: ReadonlyArray<Run>,
  command: Command<"message.dispatch">,
  delegatedCompletion: Message["delegatedCompletion"],
) => {
  const earlier =
    delegatedCompletion === undefined || command.steerFollowUpOfRunId === undefined
      ? undefined
      : runs.find((run) => run.userMessageId === command.messageId);
  return earlier === undefined ? {} : { requestedAt: earlier.requestedAt };
};

/**
 * For an interrupted run: the thread's wake messages that had a queued turn of their own before
 * they joined one. Undefined when nobody interrupted it.
 */
const joinedInterrupted = Effect.fn("ResultsJoinTurn.joinedInterrupted")(function* (
  store: ProjectionStoreV2Shape,
  threadId: ThreadId,
  runId: RunId,
) {
  if (!(yield* store.hasRunInterruptRequest(threadId, runId))) return undefined;
  const { runs } = yield* store.getThreadRecords(threadId, ["runs"], {
    runStatuses: ["cancelled"],
  });
  return new Set(runs.map((run) => run.userMessageId));
});

/** The runs whose result joined an interrupted turn that never accepted it. */
export const unaccepted = (
  joined: ReadonlySet<MessageId> | undefined,
  delegated: ReadonlyArray<Message>,
  accepted: ReadonlyArray<{ readonly message: Message }>,
) =>
  delegated.flatMap(({ id, delegatedCompletion }) =>
    joined?.has(id) === true && !accepted.some(({ message }) => message.id === id)
      ? (delegatedCompletion?.parentRunId ?? [])
      : [],
  );

/**
 * A steer refused late, for a result an interrupt already gave a run of its own. That run delivers
 * it, so the refusal queues nothing. A steer never opens the run it was sent into.
 */
export const hasOwnRun = (source: Run, command: Command<"message.dispatch">) =>
  command.delegatedCompletion !== undefined && source.userMessageId === command.messageId;

/** The runs whose children's results are in the running turn: Stop closes their delivery too. */
const inTurn = Effect.fn("ResultsJoinTurn.inTurn")(function* (
  store: ProjectionStoreV2Shape,
  threadId: ThreadId,
  runs: ReadonlyArray<Run>,
) {
  const active = runs.filter(isActiveRun).map((run) => run.id);
  if (active.length === 0) return [];
  const { messages } = yield* store.getThreadRecords(threadId, ["messages"], {
    messageRunIds: active,
    messageRoles: ["user"],
  });
  return messages.flatMap((message) => message.delegatedCompletion?.parentRunId ?? []);
});

/**
 * A child result the provider took but never reported read. A question or approval notice of a
 * task has the outcome `updated` and is no result.
 */
export const isUnreadResultItem = (item: OrchestrationV2TurnItem) =>
  item.type === "notification" &&
  item.status === "pending" &&
  item.source.kind === "delegated_task" &&
  item.outcome !== "updated";

/** The ended runs that took a result nobody reported read. */
const runsWithUnreadResults = Effect.fn("ResultsJoinTurn.runsWithUnreadResults")(function* (
  store: ProjectionStoreV2Shape,
  threadId: ThreadId,
) {
  const { turnItems } = yield* store.getThreadRecords(threadId, ["turnItems"], {
    turnItemTypes: ["notification"],
    turnItemStatuses: ["pending"],
  });
  const runIds = new Set(turnItems.filter(isUnreadResultItem).flatMap((item) => item.runId ?? []));
  if (runIds.size === 0) return [];
  const { runs } = yield* store.getThreadRecords(threadId, ["runs"], { runIds: [...runIds] });
  return runs.filter((run) => run.status !== "queued" && !isActiveRun(run)).map((run) => run.id);
});

/** After the server stopped: hands every ended run with a result nobody reported read to `reopen`. */
const reopenAtStart = <E, R>(
  store: ProjectionStoreV2Shape,
  withLock: ThreadCommandExecutor["Service"]["withLock"],
  reopen: (threadId: ThreadId, runId: RunId) => Effect.Effect<unknown, E, R>,
) =>
  store.getRecoveryThreadIds("unread-steers").pipe(
    Effect.flatMap(
      Effect.forEach(
        (threadId) =>
          withLock(
            threadId,
            runsWithUnreadResults(store, threadId).pipe(
              Effect.flatMap(Effect.forEach((runId) => reopen(threadId, runId))),
            ),
          ).pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning("Failed to reopen an unread child result", { threadId, cause }),
            ),
          ),
        { discard: true },
      ),
    ),
    Effect.catchCause((cause) =>
      Effect.logWarning("Failed to inspect unread child results", { cause }),
    ),
  );

/** The orchestrator's calls, one line each: a line upstream also has cannot be a seam line. */
export const make = (
  store: ProjectionStoreV2Shape,
  sessions: ProviderSessionManagerV2["Service"],
  adapters: ProviderAdapterRegistryV2Shape,
) => ({
  offer: <E, R>(target: Run, runs: ReadonlyArray<Run>, dispatch: Promote<E, R>) =>
    offer(store, adapters, target, runs, dispatch),
  mayJoin: (
    projection: Pick<OrchestrationV2ThreadProjection, "runs" | "providerThreads">,
    message: Message,
    command: Command<"queued-message.promote-to-steer">,
  ) => mayJoin(store, sessions, projection, message, command),
  joinedInterrupted: (threadId: ThreadId, runId: RunId) =>
    joinedInterrupted(store, threadId, runId),
  inTurn: (threadId: ThreadId, runs: ReadonlyArray<Run>) => inTurn(store, threadId, runs),
  reopenAtStart: <E, R>(
    withLock: ThreadCommandExecutor["Service"]["withLock"],
    reopen: (threadId: ThreadId, runId: RunId) => Effect.Effect<unknown, E, R>,
  ) => reopenAtStart(store, withLock, reopen),
});
