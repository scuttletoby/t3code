/**
 * Fork: the one way a handoff is sent, so `Orchestrator.ts` stays upstream's. It checks before the
 * send and cancels one queued behind another run right after, or later while it waits on its source
 * turn's capture. A handoff that does not go leaves a log line and a notice (docs/fork/handoff.md).
 */
import {
  CommandId,
  type MessageId,
  type OrchestrationV2Command,
  type OrchestrationV2Run,
  type RunId,
  type ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Semaphore from "effect/Semaphore";
import * as Stream from "effect/Stream";

import { isActiveRun } from "../../orchestration-v2/CommandPolicy.ts";
import * as EventSink from "../../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import { queuedRunsInDeliveryOrder } from "../../orchestration-v2/QueuedRunOrder.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import * as ThreadQueueGate from "../threadQueueGate.ts";
import { admitSend, leaveLine, reasonHere } from "../agentSlotRoutes.ts";
import { handoffWriteStopped } from "./handoffAgent.ts";
import type { HandoffBlocker } from "./handoffDecision.ts";
import type { EndBackgroundWork } from "./handoffEndWork.ts";
import {
  type HandoffRecords,
  handoffBehindWrite,
  handoffBlockers,
  handoffDispatchDropped,
  handoffWriteChain,
  handoffWriteItems,
  latestStartedRun,
  parseHandoffMessageId,
  parseHandoffWrite,
  parseHandoffWriteMessageId,
  recordsAtRunEnd,
  sameHandoffMessage,
  sessionStartRun,
  threadAvailable,
  withoutQueued,
} from "./handoffFacts.ts";
import { HOLDING_STATUSES, readHandoffRuns } from "./handoffRuns.ts";
import { handoffChainTakenBack, recordsAtTurnMove } from "./turnMove.ts";

export type HandoffDispatchCommand = Extract<
  OrchestrationV2Command,
  { readonly type: "message.dispatch" }
>;

/**
 * The message ids handoff facts and queue ordering inspect: latest started/active runs (for
 * `/compact`), queued runs (for delivery order), and open delegated completions waiting for their
 * message to land. Historical completed runs' messages are never needed.
 */
export function handoffRecordMessageIds(
  runs: ReadonlyArray<OrchestrationV2Run>,
): ReadonlyArray<MessageId> {
  const messageIdSet = new Set<MessageId>();
  const latest = latestStartedRun(runs);
  if (latest !== undefined) messageIdSet.add(latest.userMessageId);
  for (const run of runs) {
    if (run.status === "queued" || isActiveRun(run)) {
      messageIdSet.add(run.userMessageId);
    }
    if (
      run.delegatedCompletion?.disposition === "open" &&
      run.delegatedCompletion.delivery != null
    ) {
      messageIdSet.add(run.delegatedCompletion.delivery.messageId);
    }
  }
  return [...messageIdSet];
}

/** What the check reads: the runs that count, and only the pending work and the active session. */
export const readHandoffRecords = Effect.fn("HandoffDispatch.readRecords")(function* (
  threadId: ThreadId,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const thread = yield* projections.getThread(threadId);
  const active = thread.activeProviderThreadId === null ? [] : [thread.activeProviderThreadId];
  const records = yield* projections.getThreadRecords(
    threadId,
    ["providerThreads", "providerTurns", "runtimeRequests", "turnItems", "contextTransfers"],
    {
      turnItemStatuses: ["pending", "running", "waiting"],
      providerThreadIds: active,
      providerTurnThreadIds: active,
      latestProviderTurnUsageOnly: true,
      runtimeRequestStatuses: ["pending"],
      contextTransferStatuses: ["pending"],
    },
  );
  // Read last: a run queued or started meanwhile counts.
  const runs = yield* readHandoffRuns(threadId);
  // The fresh session's first turns (its handoff run's): their size is the session's start size.
  const startRun = sessionStartRun(runs);
  const startAttempt =
    thread.activeProviderThreadId !== null &&
    startRun?.providerThreadId === thread.activeProviderThreadId
      ? startRun.activeAttemptId
      : null;
  const startTurns =
    startAttempt === null
      ? []
      : (yield* projections.getThreadRecords(threadId, ["providerTurns"], {
          providerTurnAttemptIds: [startAttempt],
          providerTurnThreadIds: active,
        })).providerTurns;
  const messageIds = handoffRecordMessageIds(runs);
  const { messages } =
    messageIds.length === 0
      ? { messages: [] }
      : yield* projections.getThreadRecords(threadId, ["messages"], { messageIds });
  return {
    ...records,
    runs,
    providerTurns: [...records.providerTurns, ...startTurns],
    thread,
    messages,
  } satisfies HandoffRecords;
});

/** What `handoffChainTakenBack` asks about: the messages and the stops of a write turn's chain. */
export const readWriteItems = Effect.fn("HandoffDispatch.readWriteItems")(function* (
  threadId: ThreadId,
  chain: ReadonlyArray<OrchestrationV2Run>,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const { turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"], {
    turnItemRunIds: chain.map((member) => member.id),
    turnItemTypes: ["user_message", "run_interrupt_request"],
  });
  return handoffWriteItems(chain, turnItems);
});

/**
 * Nobody wants this handoff any more: its source run was stopped, its write turn was taken back
 * (`handoffChainTakenBack`), or the handoff itself was stopped. A person can stop the thread after
 * the source or write turn ended too, while the send waits; upstream stores that on the turn.
 * `sourceStoppedAfterMs`: for a manual "Hand off now" press, ignore stops recorded before the press.
 */
export const handoffTakenBack = Effect.fn("HandoffDispatch.takenBack")(function* (
  threadId: ThreadId,
  messageId: string,
  sourceStoppedAfterMs?: number,
) {
  const source =
    parseHandoffMessageId(threadId, messageId)?.runId ??
    parseHandoffWriteMessageId(threadId, messageId);
  if (source === null) return false;
  const runs = yield* readHandoffRuns(threadId);
  const started = withoutQueued({ runs }).runs;
  const sourceRun = started.find((run) => run.id === source);
  if (sourceRun !== undefined) {
    const sourceItems = yield* readWriteItems(threadId, [sourceRun]);
    const relevant =
      sourceStoppedAfterMs === undefined
        ? sourceItems
        : sourceItems.filter(
            (item) => DateTime.toEpochMillis(item.updatedAt) >= sourceStoppedAfterMs,
          );
    if (handoffWriteStopped(relevant)) return true;
  }
  const write = latestStartedRun(
    started.filter((run) => handoffWriteChain(threadId, run, runs)?.write.runId === source),
  );
  const chain = write === undefined ? null : handoffWriteChain(threadId, write, runs);
  if (
    chain !== null &&
    handoffChainTakenBack(chain, yield* readWriteItems(threadId, chain.chain))
  ) {
    return true;
  }
  const own = latestStartedRun(
    started.filter((run) => parseHandoffMessageId(threadId, run.userMessageId)?.runId === source),
  );
  return own !== undefined && handoffWriteStopped(yield* readWriteItems(threadId, [own]));
});

/**
 * Every send, edit and resume of a handoff goes out here, right after the look whether it was taken
 * back. False: it was, and nothing went out.
 */
const dispatchUnlessTakenBack = Effect.fn("HandoffDispatch.unlessTakenBack")(function* (
  messageId: string,
  command: Extract<
    OrchestrationV2Command,
    { readonly type: "message.dispatch" | "queued-run.edit" | "queue.resume" }
  >,
  sourceStoppedAfterMs?: number,
) {
  if (yield* handoffTakenBack(command.threadId, messageId, sourceStoppedAfterMs)) return false;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  yield* orchestrator.dispatch(command);
  return true;
});

/** Nothing was sent: the gate refused the run the handoff would start (`detail` says why). */
export interface HandoffWaitsForSlot {
  readonly type: "waitsForSlot";
  readonly detail: string;
}

/**
 * Nothing was sent: the orchestrator refused it (`detail` says why). `endedWork`: the old session and
 * its background work were ended before that.
 */
export interface HandoffRefused {
  readonly type: "refused";
  readonly detail: string;
  readonly endedWork: boolean;
}

/** The notice's turn item signal, per message: a repeat of the same handoff replaces it. */
const NOT_SENT_SIGNAL = "fork-handoff-not-sent";
export const HANDOFF_NOT_SENT_TITLE = "Handoff not sent";

/**
 * A handoff (or its write turn) that did not go: a log line, and one `system_notice` on `runId`
 * that the thread and `t3_thread_read` show. The notice needs the server's event sink; a server
 * without one (tests) logs only. A failed write is logged, never fails the handoff.
 */
export const noticeHandoffNotSent = Effect.fn("HandoffDispatch.noticeNotSent")(
  function* (input: {
    readonly threadId: ThreadId;
    readonly messageId: string;
    readonly runId: RunId | undefined;
    readonly message: string;
    readonly providerThreadId?: OrchestrationV2Run["providerThreadId"];
  }) {
    yield* Effect.logWarning(input.message, {
      threadId: input.threadId,
      messageId: input.messageId,
    });
    const sink = yield* Effect.serviceOption(EventSink.EventSinkV2);
    const ids = yield* Effect.serviceOption(IdAllocator.IdAllocatorV2);
    if (input.runId === undefined || Option.isNone(sink) || Option.isNone(ids)) return;
    const runId = input.runId;
    const now = yield* DateTime.now;
    yield* sink.value.write({
      events: [
        {
          id: yield* ids.value.allocate.event({ threadId: input.threadId }),
          type: "turn-item.updated",
          threadId: input.threadId,
          runId,
          occurredAt: now,
          payload: {
            id: ids.value.derive.runSignalTurnItem({
              runId,
              signal: `${NOT_SENT_SIGNAL}:${input.messageId}`,
            }),
            threadId: input.threadId,
            runId,
            nodeId: null,
            providerThreadId: input.providerThreadId ?? null,
            providerTurnId: null,
            nativeItemRef: null,
            parentItemId: null,
            // EventSink allocates the real position, after the run's existing items.
            ordinal: 0,
            status: "completed",
            title: HANDOFF_NOT_SENT_TITLE,
            startedAt: now,
            completedAt: now,
            updatedAt: now,
            type: "system_notice",
            level: "warning",
            message: input.message,
          },
        },
      ],
    });
  },
  Effect.catchCause((cause) => Effect.logWarning("handoff notice not written", { cause })),
);

/** "Handoff" or "Handoff write turn", for the notice. */
const whatGoes = (threadId: ThreadId, messageId: string) =>
  parseHandoffMessageId(threadId, messageId) === null ? "Handoff write turn" : "Handoff";

/** A handoff's place in the gate's line, while it waits for a slot. */
export const handoffPlace = (commandId: string): SlotGate.SlotPlace => ({
  key: `handoff:${commandId}`,
  // A handoff that fails on a spent account goes on to the next one; held, it would never get there.
  ownAccountRule: true,
});

/** Why the orchestrator refused, in its own words for a person where it has them. */
const refusalDetail = (
  error: Orchestrator.OrchestratorV2Error | ProjectionStore.ProjectionStoreV2Error,
) => ("cause" in error && typeof error.cause === "string" ? error.cause : error.message);

const sending = new Map<ThreadId, { readonly lock: Semaphore.Semaphore; users: number }>();

/**
 * One send per thread at a time, from its check to its dispatch: after a refusal each try has a
 * command id of its own, so only the check stops a second handoff, and it must see the first one's
 * run. Held for one try only; the waits between tries are the caller's. Waiting for it may stop.
 */
const oneSendAtATime = <A, E, R>(threadId: ThreadId, send: Effect.Effect<A, E, R>) =>
  Effect.suspend(() => {
    const entry = sending.get(threadId) ?? { lock: Semaphore.makeUnsafe(1), users: 0 };
    entry.users += 1;
    sending.set(threadId, entry);
    return entry.lock.withPermit(send).pipe(
      Effect.ensuring(
        Effect.sync(() => {
          entry.users -= 1;
          if (entry.users === 0) sending.delete(threadId);
        }),
      ),
    );
  });

type HandoffSend<E, R> = Omit<HandoffDispatchCommand, "text"> & {
  readonly text: string | Effect.Effect<string, E, R>;
};

const OLD_SESSION_AT_WORK: HandoffRefused = {
  type: "refused",
  detail: "The old session is at work again.",
  endedWork: false,
};

/**
 * Ends the old session's background work, where `endWork` is given, the thread has not moved on and
 * the handoff was not taken back.
 */
const endOldWork = Effect.fn("HandoffDispatch.endOldWork")(function* (
  { threadId, messageId }: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
  throughRunOrdinal: number,
  movedOn: (records: HandoffRecords) => boolean,
  endWork: EndBackgroundWork | undefined,
  sourceStoppedAfterMs?: number,
) {
  if (endWork === undefined) return "none" as const;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  return yield* endWork(
    threadId,
    throughRunOrdinal,
    readHandoffRecords(threadId).pipe(
      Effect.flatMap((records) =>
        movedOn(records)
          ? Effect.succeed(true)
          : handoffTakenBack(threadId, messageId, sourceStoppedAfterMs),
      ),
      // Unread: the thread may have moved on, so the session stays.
      Effect.orElseSucceed(() => true),
      Effect.provideService(ProjectionStore.ProjectionStoreV2, projections),
    ),
  ).pipe(
    Effect.catch((cause) =>
      Effect.logWarning("handoff could not end the old session", { threadId, cause }).pipe(
        Effect.as("none" as const),
      ),
    ),
  );
});

/** A command id of its own per try: upstream answers a repeated one with its first receipt. */
const freshCommandId = (what: string, messageId: string) =>
  Effect.map(DateTime.now, (now) =>
    CommandId.make(`server:${what}:${messageId}:${DateTime.toEpochMillis(now)}`),
  );

/** False: the handoff was taken back, and the queue stays as it was held. */
const resumeQueue = Effect.fn("HandoffDispatch.resumeQueue")(function* (
  threadId: ThreadId,
  messageId: string,
  sourceStoppedAfterMs?: number,
) {
  return yield* dispatchUnlessTakenBack(
    messageId,
    {
      type: "queue.resume",
      commandId: yield* freshCommandId("handoff-resume", messageId),
      threadId,
    },
    sourceStoppedAfterMs,
  );
});

/**
 * After a restart upstream holds the queue, and lets go of the handoff alone when the write turn
 * completes: a person's message behind it stays held. Where the handoff started that way, before the
 * send could resume the queue, this resumes it. A stopped or failed handoff keeps its hold.
 */
export const resumeBehindStarted = Effect.fn("HandoffDispatch.resumeBehindStarted")(function* (
  handoff: OrchestrationV2Run,
  runs: ReadonlyArray<OrchestrationV2Run>,
) {
  const { threadId } = handoff;
  if (
    (handoff.status !== "completed" && !isActiveRun(handoff)) ||
    latestStartedRun(withoutQueued({ runs }).runs)?.id !== handoff.id ||
    !runs.some((run) => run.status === "queued" && run.queueHeld === true)
  ) {
    return;
  }
  yield* resumeQueue(threadId, handoff.userMessageId).pipe(
    Effect.catch((cause) =>
      Effect.logWarning("handoff started; the messages behind it stay held", { threadId, cause }),
    ),
  );
});

/**
 * The send of a handoff that waits queued behind its write turn: its run gets the text with the
 * notes and the model decided now. Upstream starts it when the turn's capture commits; a queue held
 * since (T3 stopped the write turn, it failed, or a restart) is resumed. The messages behind it stay
 * the runs they are and follow in the new session.
 */
const fillQueued = Effect.fn("HandoffDispatch.fillQueued")(function* <E = never, R = never>(
  command: HandoffSend<E, R>,
  records: HandoffRecords,
  queued: OrchestrationV2Run,
  holds: ((blocker: HandoffBlocker) => boolean) | undefined,
  endWork: EndBackgroundWork | undefined,
  sourceStoppedAfterMs?: number,
) {
  const { threadId } = command;
  // The queued run's own ids, whatever `:loud` this try has.
  const own = { threadId, messageId: queued.userMessageId };
  const started = withoutQueued(records);
  const latest = latestStartedRun(started.runs);
  const movedOn = (now: HandoffRecords) => handoffDispatchDropped(own, withoutQueued(now), holds);
  if (movedOn(records)) {
    const blockers = handoffBlockers(started).map((blocker) => blocker.kind);
    return yield* cancelQueued(
      own,
      queued,
      latest === undefined
        ? "its thread has no run"
        : `the thread moved on (${blockers.length > 0 ? blockers.join(", ") : `run ${latest.id}`})`,
    );
  }
  const first = queuedRunsInDeliveryOrder(records)[0];
  if (first !== undefined && first.id !== queued.id && !(yield* queueHeld(threadId))) {
    return yield* cancelQueued(own, queued, `queued run ${first.id} goes first`);
  }
  const text = typeof command.text === "string" ? command.text : yield* command.text;
  const work = yield* endOldWork(own, latest?.ordinal ?? 0, movedOn, endWork, sourceStoppedAfterMs);
  // "kept" is also what a handoff that started meanwhile reads as: looked at below.
  const fill = Effect.gen(function* () {
    const edited = yield* dispatchUnlessTakenBack(
      queued.userMessageId,
      {
        type: "queued-run.edit",
        commandId: yield* freshCommandId("handoff-notes", queued.userMessageId),
        threadId,
        runId: queued.id,
        text,
        ...(command.modelSelection === undefined ? {} : { modelSelection: command.modelSelection }),
      },
      sourceStoppedAfterMs,
    );
    // Its notes are in: the queue may start it.
    const gate = yield* Effect.serviceOption(ThreadQueueGate.ThreadQueueGate);
    if (edited && Option.isSome(gate)) yield* gate.value.unpark(threadId);
    const resumes = latest?.status !== "completed" || queued.queueHeld === true;
    return edited &&
      (!resumes || (yield* resumeQueue(threadId, queued.userMessageId, sourceStoppedAfterMs)))
      ? null
      : ("takenBack" as const);
  }).pipe(
    Effect.catch((error) =>
      Effect.succeed<HandoffRefused>({
        type: "refused",
        detail: refusalDetail(error),
        endedWork: work === "ended",
      }),
    ),
  );
  const refusal = work === "kept" ? OLD_SESSION_AT_WORK : yield* fill;
  if (refusal === null) return "sent" as const;
  if (refusal === "takenBack") return yield* dropTakenBack(own);
  const runs = yield* readHandoffRuns(threadId);
  const now = runs.find((run) => run.id === queued.id);
  if (now?.status === "queued") return refusal;
  if (now === undefined || (now.status === "cancelled" && now.startedAt === null)) {
    yield* Effect.logInfo("handoff removed from the queue; not sent", { threadId });
    return "dropped" as const;
  }
  // Its first text names the notes as the thread's last reply, so nothing is lost.
  yield* Effect.logInfo("handoff started before its notes were put in; it reads them itself", {
    threadId,
    runId: queued.id,
  });
  yield* resumeBehindStarted(now, runs);
  return "sent" as const;
});

/**
 * Queues a handoff behind its running write turn, so what queues later runs in the new session. A
 * run queued before it is passed by a reorder; where upstream refuses that (a child result), the
 * queue gate, while it holds the queue, starts the handoff first; else the handoff gives way. Anything but "sent" leaves the send after the write turn as it was.
 */
const dispatchBehindWrite = Effect.fn("HandoffDispatch.behindWrite")(function* <
  E = never,
  R = never,
>(
  command: HandoffSend<E, R>,
  holds?: (blocker: HandoffBlocker) => boolean,
  sourceStoppedAfterMs?: number,
) {
  const { threadId } = command;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const moves = parseHandoffMessageId(threadId, command.messageId);
  /** The thread while its write turn, or the turn it moves, still runs; else null. */
  const writing = Effect.gen(function* () {
    const records = yield* readHandoffRecords(threadId);
    const started = withoutQueued(records);
    const write = latestStartedRun(started.runs);
    if (
      write === undefined ||
      !isActiveRun(write) ||
      records.runs.some((run) =>
        sameHandoffMessage(threadId, command.messageId, run.userMessageId),
      ) ||
      (moves?.turn === true
        ? write.id !== moves.runId ||
          handoffDispatchDropped(command, recordsAtTurnMove(started, write.id), holds)
        : handoffDispatchDropped(command, recordsAtRunEnd(started, write.id), holds) ||
          handoffWriteChain(threadId, write, records.runs) === null)
    ) {
      return null;
    }
    return records;
  });
  const records = yield* writing;
  if (records === null) return "dropped" as const;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const place = handoffPlace(command.commandId);
  const slot = yield* admitSend(gate, {
    callerThreadId: threadId,
    threadId,
    instanceId: (command.modelSelection ?? records.thread.modelSelection).instanceId,
    keepsHeld: true,
    place,
  });
  if (slot.type === "refuse") {
    // The send after the write turn asks again, and waits in the line then.
    yield* leaveLine(gate, [place.key]);
    return "dropped" as const;
  }
  const text = typeof command.text === "string" ? command.text : yield* command.text;
  // The text takes up to seconds. With no turn left to wait behind, upstream would start the handoff
  // at once, without notes.
  if ((yield* writing) === null) return "dropped" as const;
  const refusal = yield* dispatchUnlessTakenBack(
    command.messageId,
    { ...command, text },
    sourceStoppedAfterMs,
  ).pipe(
    // A long turn asks again; upstream would answer that with its first refusal (`dispatchOne`).
    Effect.catchTags({
      OrchestratorCommandPreviouslyRejectedError: () =>
        Effect.flatMap(freshCommandId("handoff-again", command.messageId), (commandId) =>
          dispatchUnlessTakenBack(
            command.messageId,
            { ...command, text, commandId },
            sourceStoppedAfterMs,
          ),
        ),
    }),
    Effect.map((went) => (went ? null : ("takenBack" as const))),
    Effect.catch((error) => Effect.succeed(error)),
  );
  if (refusal === "takenBack") return "dropped" as const;
  if (refusal !== null) {
    yield* Effect.logInfo("handoff not queued behind its write turn; it is sent after it", {
      threadId,
      detail: refusalDetail(refusal),
    });
    return "dropped" as const;
  }
  const order = Effect.map(readHandoffRecords(threadId), (now) => {
    const queue = queuedRunsInDeliveryOrder(now);
    return { first: queue[0], own: queue.find((run) => run.userMessageId === command.messageId) };
  });
  const { first, own } = yield* order;
  // Not queued: the write turn ended meanwhile, and the handoff runs.
  if (own === undefined || first === undefined || first.id === own.id) return "sent" as const;
  yield* orchestrator
    .dispatch({
      type: "queued-run.reorder",
      commandId: yield* freshCommandId("handoff-first", command.messageId),
      threadId,
      runId: own.id,
      beforeRunId: first.id,
    })
    .pipe(
      Effect.catch((cause) =>
        Effect.logInfo("handoff could not go before a queued run", { threadId, cause }),
      ),
    );
  const after = yield* order;
  // Upstream refuses some reorders (a queued child result). While the queue gate holds the queue
  // for this handoff it stays queued: the gate starts it first when the write turn ends. Cancelling it would waste the notes
  // and, at the next turn end, start the same refused try again.
  return after.own === undefined || after.first?.id === after.own.id || (yield* queueHeld(threadId))
    ? ("sent" as const)
    : yield* cancelQueued(command, after.own, `queued run ${after.first?.id} goes first`);
}, Effect.uninterruptible);

/**
 * Takes a handoff that waits behind its write turn out of the queue: the old session carries on.
 * `sourceRunId`: only that run's.
 */
export const dropBehindWrite = Effect.fn("HandoffDispatch.dropBehindWrite")(function* (
  threadId: ThreadId,
  sourceRunId?: string,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  // The queue alone first: threads with handoff off ask this too, at each turn end.
  const waiting = yield* projections.getThreadRecords(threadId, ["runs"], {
    runStatuses: ["queued"],
  });
  if (!waiting.runs.some((run) => parseHandoffMessageId(threadId, run.userMessageId) !== null)) {
    return;
  }
  const runs = yield* readHandoffRuns(threadId);
  const queued = handoffBehindWrite(threadId, runs, sourceRunId);
  if (queued === undefined) return;
  yield* orchestrator
    .dispatch({
      type: "queued-run.cancel",
      commandId: CommandId.make(`server:handoff-cancel:${queued.userMessageId}`),
      threadId,
      runId: queued.id,
    })
    .pipe(
      Effect.andThen(
        Effect.logInfo("handoff taken out of the queue; the old session carries on", {
          threadId,
          runId: queued.id,
        }),
      ),
      Effect.catch((cause) =>
        Effect.logWarning("handoff started before its cancel", { threadId, cause }),
      ),
    );
});

/** The old session stays: the handoff leaves the queue, if it waits there, and the line for a slot. */
const dropTakenBack = Effect.fn("HandoffDispatch.dropTakenBack")(function* (
  { threadId, messageId }: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
  placeKey?: string,
) {
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  if (placeKey !== undefined) yield* leaveLine(gate, [placeKey]);
  yield* Effect.logInfo("handoff not sent: its write turn was taken back", { threadId, messageId });
  yield* dropBehindWrite(threadId, parseHandoffMessageId(threadId, messageId)?.runId);
  return "dropped" as const;
});

/** Whether a due handoff holds the thread's queue (threadQueueGate.ts): what queued waits behind it. */
const queueHeld = (threadId: ThreadId) =>
  Effect.map(Effect.serviceOption(ThreadQueueGate.ThreadQueueGate), (queueGate) =>
    Option.isSome(queueGate) ? queueGate.value.isHeld(threadId) : false,
  );

const dispatchOne = Effect.fn("HandoffDispatch.dispatch")(function* <E = never, R = never>(
  command: HandoffSend<E, R>,
  holds?: (blocker: HandoffBlocker) => boolean,
  endWork?: EndBackgroundWork,
  sourceStoppedAfterMs?: number,
) {
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const place = handoffPlace(command.commandId);
  // Before the slot too: a handoff taken back leaves the line at once.
  if (yield* handoffTakenBack(command.threadId, command.messageId, sourceStoppedAfterMs)) {
    return yield* dropTakenBack(command, place.key);
  }
  const read = yield* readHandoffRecords(command.threadId);
  // Queued while its write turn ran: the send gives that run its notes instead of a second run. What
  // queued behind it since runs after it, so only what started counts as the thread moving on.
  const handoff = parseHandoffMessageId(command.threadId, command.messageId);
  const queued =
    handoff === null || handoff.retry
      ? undefined
      : handoffBehindWrite(command.threadId, read.runs, handoff.runId);
  if (queued !== undefined)
    return yield* fillQueued(command, read, queued, holds, endWork, sourceStoppedAfterMs);
  // The retry starts at once, before the messages that wait behind the failed first send (a write
  // turn's `:resend` too, behind the one a restart cut); so does a handoff that holds the queue,
  // before what queued since its source run ended.
  const ownView: (now: HandoffRecords) => HandoffRecords =
    handoff?.retry === true ||
    parseHandoffWrite(command.threadId, command.messageId)?.resend === true ||
    (yield* queueHeld(command.threadId))
      ? withoutQueued
      : (now) => now;
  const records = ownView(read);
  const isThisSend = (run: OrchestrationV2Run) =>
    sameHandoffMessage(command.threadId, command.messageId, run.userMessageId);
  if (handoffDispatchDropped(command, records, holds)) {
    yield* leaveLine(gate, [place.key]);
    if (!threadAvailable(records.thread)) {
      yield* Effect.logInfo("handoff not sent: its thread is archived or deleted", {
        threadId: command.threadId,
      });
      return "dropped" as const;
    }
    // A repeat of a send that already made its run (a restart's carry-on, a second trigger):
    // nothing new to tell.
    if (records.runs.some(isThisSend)) {
      yield* Effect.logInfo("handoff already sent", {
        threadId: command.threadId,
        messageId: command.messageId,
      });
      return "dropped" as const;
    }
    const blockers = handoffBlockers(records).map((blocker) => blocker.kind);
    yield* noticeHandoffNotSent({
      threadId: command.threadId,
      messageId: command.messageId,
      runId: latestStartedRun(records.runs)?.id,
      message: `${whatGoes(command.threadId, command.messageId)} not sent: the thread moved on (${
        blockers.length > 0 ? blockers.join(", ") : "a newer run since its source run"
      }). This session carries on; the next turn end decides again.`,
    });
    return "dropped" as const;
  }
  // A resend with the ids of a handoff cancelled before it started: upstream keeps the first
  // command's receipt and makes no new run, and the cancel already wrote the notice.
  if (
    records.runs.some(
      (run) => isThisSend(run) && run.status === "cancelled" && run.startedAt === null,
    )
  ) {
    yield* leaveLine(gate, [place.key]);
    yield* Effect.logInfo("handoff cancelled earlier; not sent again", {
      threadId: command.threadId,
      messageId: command.messageId,
    });
    return "dropped" as const;
  }
  const slot = yield* admitSend(gate, {
    callerThreadId: command.threadId,
    threadId: command.threadId,
    instanceId: (command.modelSelection ?? records.thread.modelSelection).instanceId,
    keepsHeld: true,
    place,
  });
  if (slot.type === "refuse")
    return { type: "waitsForSlot", detail: reasonHere(slot.refusal) } satisfies HandoffWaitsForSlot;
  const text = typeof command.text === "string" ? command.text : yield* command.text;
  const work = yield* endOldWork(
    command,
    latestStartedRun(records.runs)?.ordinal ?? 0,
    // The same view as the check above: what queued behind a held queue is no move on.
    (now) => handoffDispatchDropped(command, ownView(now), holds),
    endWork,
    sourceStoppedAfterMs,
  );
  if (work === "kept") return OLD_SESSION_AT_WORK;
  const refusal = yield* dispatchUnlessTakenBack(
    command.messageId,
    { ...command, text },
    sourceStoppedAfterMs,
  ).pipe(
    // Upstream keeps a refusal under its command id and answers every repeat with it. A refused
    // command made nothing, so a later try goes under an id of its own; the check above still
    // allows one handoff for the source run.
    Effect.catchTags({
      OrchestratorCommandPreviouslyRejectedError: () =>
        Effect.flatMap(DateTime.now, (now) =>
          dispatchUnlessTakenBack(
            command.messageId,
            {
              ...command,
              text,
              commandId: CommandId.make(`${command.commandId}:${DateTime.toEpochMillis(now)}`),
            },
            sourceStoppedAfterMs,
          ),
        ),
    }),
    Effect.map((went) => (went ? null : ("takenBack" as const))),
    Effect.catch((error) => Effect.succeed(error)),
  );
  if (refusal === "takenBack") return yield* dropTakenBack(command, place.key);
  if (refusal !== null) {
    return {
      type: "refused",
      detail: refusalDetail(refusal),
      endedWork: work === "ended",
    } satisfies HandoffRefused;
  }
  // Events from here on wake the watch below; the check that follows sees all before.
  const sink = yield* Effect.serviceOption(EventSink.EventSinkV2);
  const afterSequence = Option.isNone(sink)
    ? undefined
    : yield* sink.value
        .latestSequence({ threadId: command.threadId })
        .pipe(Effect.orElseSucceed(() => undefined));
  const check = yield* checkQueued(command);
  if (check.type === "notQueued") {
    // Upstream held them when the first send failed; they follow the retry only (never unhold a
    // user-stopped queue on a non-retry send).
    if (handoff?.retry === true && records.runs.length < read.runs.length) {
      yield* resumeQueue(command.threadId, command.messageId, sourceStoppedAfterMs).pipe(
        Effect.catch((cause) =>
          Effect.logWarning("handoff sent again; the messages behind it stay held", {
            threadId: command.threadId,
            cause,
          }),
        ),
      );
    }
    return "sent" as const;
  }
  if (check.type === "ahead") {
    return yield* cancelQueued(command, check.queued, othersHold(check.others));
  }
  // A queued send marked `queueHeld` (e.g. missing worktree or concurrent Stop) will not start when
  // capture commits; cancel it so it neither strands a write turn nor holds the queue gate.
  if (check.queued.queueHeld === true) {
    return yield* cancelQueued(command, check.queued, "the thread's queue is held");
  }
  // Upstream queues a send also behind a run that completed but whose turn-end checkpoint capture
  // has not committed (`holdRunAwaitingCapture`), and starts it when the capture commits. Only a
  // run that really holds the thread makes the handoff give way: one that queues before it starts
  // too, or the new session would act on its notes before it reads a newer message.
  yield* Effect.logInfo("handoff queued behind its source turn's capture; it starts after it", {
    threadId: command.threadId,
    runId: check.queued.id,
  });
  if (Option.isNone(sink) || afterSequence === undefined) {
    yield* Effect.logWarning("handoff queued behind a capture, unwatched: no event stream here", {
      threadId: command.threadId,
      runId: check.queued.id,
    });
    return "sent" as const;
  }
  yield* Effect.forkDetach(
    Effect.interruptible(watchQueuedHandoff(command, sink.value, afterSequence)),
  );
  return "sent" as const;
}, Effect.uninterruptible);

/**
 * Sends a handoff message only to a quiet thread at its source run; uninterruptible between the send
 * and the cancel. A text given as an effect is built only once the gate gave a slot. `holds`: the
 * blockers that drop it. `endWork`: ends the old session's background work before the send.
 * `behindWrite`: queues it while its write turn runs; the send after that turn puts the notes in.
 */
export const dispatchHandoff = <E = never, R = never>(
  command: HandoffSend<E, R>,
  holds?: (blocker: HandoffBlocker) => boolean,
  endWork?: EndBackgroundWork,
  when: "now" | "behindWrite" = "now",
  sourceStoppedAfterMs?: number,
) =>
  oneSendAtATime(
    command.threadId,
    when === "now"
      ? dispatchOne(command, holds, endWork, sourceStoppedAfterMs)
      : dispatchBehindWrite(command, holds, sourceStoppedAfterMs),
  );

/** A handoff queued behind a capture is watched this long at most; then upstream's queue decides. */
const HANDOFF_QUEUED_WATCH_LIMIT = Duration.hours(1);

/**
 * Until the queued handoff starts: at each new or changed run of its thread, the same check as right
 * after the send. Another run queued or under way cancels it. Runs on its own fiber, never holding
 * the send's slot; a restart ends it, and upstream then starts the handoff as before.
 */
const watchQueuedHandoff = (
  command: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
  sink: EventSink.EventSinkV2["Service"],
  afterSequence: number,
) =>
  sink.stream({ threadId: command.threadId, afterSequence }).pipe(
    // A new run comes as `run.created`, a change of one as `run.updated`.
    Stream.filter(
      (stored) => stored.event.type === "run.created" || stored.event.type === "run.updated",
    ),
    Stream.mapEffect(() => checkQueued(command)),
    Stream.filter((check) => check.type !== "captureOnly"),
    Stream.runHead,
    // Decided off the stream: the cancel's own events must not wait on this subscription.
    Effect.flatMap((decided) =>
      Option.isSome(decided) && decided.value.type === "ahead"
        ? cancelQueued(command, decided.value.queued, othersHold(decided.value.others))
        : Effect.void,
    ),
    Effect.timeoutOrElse({
      duration: HANDOFF_QUEUED_WATCH_LIMIT,
      orElse: () =>
        Effect.logWarning("handoff still queued after its watch limit; upstream's queue decides", {
          threadId: command.threadId,
          messageId: command.messageId,
        }),
    }),
    Effect.catchCause((cause) =>
      Effect.logWarning("handoff queue watch stopped", { threadId: command.threadId, cause }),
    ),
  );

type QueuedCheck =
  | { readonly type: "notQueued" }
  | { readonly type: "captureOnly"; readonly queued: OrchestrationV2Run }
  | {
      readonly type: "ahead";
      readonly queued: OrchestrationV2Run;
      readonly others: ReadonlyArray<OrchestrationV2Run>;
    };

/** Whether the handoff run waits queued, and which other runs hold the thread meanwhile. */
const checkQueued = Effect.fn("HandoffDispatch.checkQueued")(function* (
  command: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const { runs } = yield* projections.getThreadRecords(command.threadId, ["runs"], {
    runStatuses: HOLDING_STATUSES,
  });
  const queued = runs.find(
    (run) => run.status === "queued" && run.userMessageId === command.messageId,
  );
  if (queued === undefined) return { type: "notQueued" } satisfies QueuedCheck;
  // The projection keeps a source run awaiting its capture `completed`: it is not counted. While the
  // handoff holds the queue (or retries a failed first send), what queued waits behind it: only a
  // run under way counts.
  const retry = parseHandoffMessageId(command.threadId, command.messageId)?.retry === true;
  const held = retry || (yield* queueHeld(command.threadId));
  const others = runs.filter(
    (run) => run.id !== queued.id && ((!held && run.status === "queued") || isActiveRun(run)),
  );
  return (
    others.length === 0 ? { type: "captureOnly", queued } : { type: "ahead", queued, others }
  ) satisfies QueuedCheck;
});

const othersHold = (others: ReadonlyArray<OrchestrationV2Run>) =>
  `run ${others.map((run) => run.id).join(", ")} is queued or running on the thread`;

/** Cancels the queued handoff, with the notice why; upstream refuses once it started. */
const cancelQueued = (
  command: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
  queued: OrchestrationV2Run,
  why: string,
) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.dispatch({
      type: "queued-run.cancel",
      commandId: CommandId.make(`server:handoff-cancel:${command.messageId}`),
      threadId: command.threadId,
      runId: queued.id,
    }),
  ).pipe(
    Effect.tap(() =>
      noticeHandoffNotSent({
        threadId: command.threadId,
        messageId: command.messageId,
        runId: queued.id,
        message: `${whatGoes(command.threadId, command.messageId)} not started: ${why}. This session carries on; the next turn end decides again.`,
      }),
    ),
    Effect.as("cancelled" as const),
    // Refused when the handoff started meanwhile: it runs first, and nothing is lost.
    Effect.catch((cause) =>
      Effect.logWarning("handoff started before its cancel", {
        threadId: command.threadId,
        cause,
      }).pipe(Effect.as("sent" as const)),
    ),
  );
