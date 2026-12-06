/**
 * Fork: the one way a handoff is sent, so `Orchestrator.ts` stays upstream's. It checks before the
 * send and cancels one queued behind another run right after, or later while it waits on its source
 * turn's capture. A handoff that does not go leaves a log line and a notice (docs/fork/handoff.md).
 */
import {
  CommandId,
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
import * as Stream from "effect/Stream";

import { isActiveRun } from "../../orchestration-v2/CommandPolicy.ts";
import * as EventSink from "../../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import { admitSend, leaveLine, reasonHere } from "../agentSlotRoutes.ts";
import type { HandoffBlocker } from "./handoffDecision.ts";
import {
  type HandoffRecords,
  handoffBlockers,
  handoffDispatchDropped,
  latestStartedRun,
  parseHandoffMessageId,
  sessionStartRun,
} from "./handoffFacts.ts";

export type HandoffDispatchCommand = Extract<
  OrchestrationV2Command,
  { readonly type: "message.dispatch" }
>;

/** What the check reads: every run, and only the pending work and the active session. */
export const readHandoffRecords = Effect.fn("HandoffDispatch.readRecords")(function* (
  threadId: ThreadId,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const thread = yield* projections.getThread(threadId);
  const active = thread.activeProviderThreadId === null ? [] : [thread.activeProviderThreadId];
  const records = yield* projections.getThreadRecords(
    threadId,
    [
      "runs",
      "providerThreads",
      "providerTurns",
      "runtimeRequests",
      "turnItems",
      "contextTransfers",
    ],
    {
      turnItemStatuses: ["pending", "running", "waiting"],
      providerThreadIds: active,
      providerTurnThreadIds: active,
      latestProviderTurnUsageOnly: true,
      runtimeRequestStatuses: ["pending"],
      contextTransferStatuses: ["pending"],
    },
  );
  // The fresh session's first turns (its handoff run's): their size is the session's start size.
  const startRun = sessionStartRun(records.runs);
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
  // The messages the facts look at: each run's own (for `/compact`) and child results due.
  const { messages } = yield* projections.getThreadRecords(threadId, ["messages"], {
    messageIds: records.runs.flatMap((run) => [
      run.userMessageId,
      ...(run.delegatedCompletion?.delivery ? [run.delegatedCompletion.delivery.messageId] : []),
    ]),
  });
  return {
    ...records,
    providerTurns: [...records.providerTurns, ...startTurns],
    thread,
    messages,
  } satisfies HandoffRecords;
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
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            parentItemId: null,
            // EventSink allocates the real position, after the run's existing items.
            ordinal: 0,
            status: "completed",
            title: "Handoff not sent",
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

/** Runs that hold the thread: queued or under way. */
const HOLDING_STATUSES: ReadonlyArray<OrchestrationV2Run["status"]> = [
  "queued",
  "preparing",
  "starting",
  "running",
  "waiting",
];

/** A handoff's place in the gate's line, while it waits for a slot. */
export const handoffPlace = (commandId: string): SlotGate.SlotPlace => ({
  key: `handoff:${commandId}`,
});

const OLD_SESSION_ENDED = "Handed off to a fresh session; its wait for background work was over.";

/**
 * Ends the old session with the background work it still runs, as upstream's Stop does: the
 * orchestrator refuses a fresh start beside such a session. `kept`: a turn began on it, or the thread
 * moved on, checked in one step with the removal. A session without such work, or a process shared
 * with other threads (never refused), is left as it is.
 */
const endBackgroundWork = Effect.fn("HandoffDispatch.endBackgroundWork")(function* (
  threadId: ThreadId,
  movedOn: Effect.Effect<boolean>,
) {
  const sessions = yield* Effect.serviceOption(ProviderSessionManager.ProviderSessionManagerV2);
  if (Option.isNone(sessions)) return "none" as const;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const { thread, runs, providerSessions, providerThreads } = yield* projections.getThreadRecords(
    threadId,
    ["runs", "providerSessions", "providerThreads"],
  );
  const active = providerThreads.find((one) => one.id === thread.activeProviderThreadId);
  const session = providerSessions.find(
    (one) =>
      one.id === active?.providerSessionId &&
      !one.capabilities.sessions.supportsMultipleProviderThreadsPerSession,
  );
  if (active === undefined || session === undefined) return "none" as const;
  const runtime = yield* sessions.value
    .get(session.id)
    .pipe(Effect.orElseSucceed(() => Option.none()));
  const pending = Option.isSome(runtime) ? runtime.value.hasPendingBackgroundWork : undefined;
  if (pending === undefined) return "none" as const;
  // As the orchestrator's own check: a failed probe cannot confirm that the work ended.
  if (!(yield* pending.pipe(Effect.catchCause(() => Effect.succeed(true))))) return "none" as const;
  const released = yield* sessions.value.releaseUnlessBusy({
    providerSessionId: session.id,
    ownProviderThreadIds: [active.id],
    throughRunOrdinal: latestStartedRun(runs)?.ordinal ?? 0,
    keepIf: movedOn,
    reason: "manual_shutdown",
    detail: OLD_SESSION_ENDED,
  });
  if (!released) return "kept" as const;
  yield* Effect.logInfo("handoff ended the old session with its background work", {
    threadId,
    providerSessionId: session.id,
  });
  return "ended" as const;
});

/** Why the orchestrator refused, in its own words for a person where it has them. */
const refusalDetail = (error: Orchestrator.OrchestratorV2Error) =>
  "cause" in error && typeof error.cause === "string" ? error.cause : error.message;

/**
 * Sends a handoff message only to a quiet thread at its source run, with an agent slot when the
 * server has a gate; uninterruptible between the send and the cancel. A text given as an effect is
 * built only once the gate gave a slot. `holds`: the blockers that drop it (`handoffDispatchDropped`).
 * `endsWork`: background work the old session still runs is ended first (`endBackgroundWork`).
 */
export const dispatchHandoff = Effect.fn("HandoffDispatch.dispatch")(function* <
  E = never,
  R = never,
>(
  command: Omit<HandoffDispatchCommand, "text"> & {
    readonly text: string | Effect.Effect<string, E, R>;
  },
  holds?: (blocker: HandoffBlocker) => boolean,
  endsWork = false,
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const place = handoffPlace(command.commandId);
  const records = yield* readHandoffRecords(command.threadId);
  if (handoffDispatchDropped(command, records, holds)) {
    yield* leaveLine(gate, [place.key]);
    // A repeat of a send that already made its run (a restart's carry-on): nothing new to tell.
    if (records.runs.some((run) => run.userMessageId === command.messageId)) {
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
      (run) =>
        run.userMessageId === command.messageId &&
        run.status === "cancelled" &&
        run.startedAt === null,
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
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const work = endsWork
    ? yield* endBackgroundWork(
        command.threadId,
        readHandoffRecords(command.threadId).pipe(
          Effect.map((now) => handoffDispatchDropped(command, now, holds)),
          // Unread: the thread may have moved on, so the session stays.
          Effect.orElseSucceed(() => true),
          Effect.provideService(ProjectionStore.ProjectionStoreV2, projections),
        ),
      ).pipe(
        Effect.catch((cause) =>
          Effect.logWarning("handoff could not end the old session", {
            threadId: command.threadId,
            cause,
          }).pipe(Effect.as("none" as const)),
        ),
      )
    : ("none" as const);
  if (work === "kept") {
    return {
      type: "refused",
      detail: "The old session is at work again.",
      endedWork: false,
    } satisfies HandoffRefused;
  }
  const refusal = yield* orchestrator.dispatch({ ...command, text }).pipe(
    // Upstream keeps a refusal under its command id and answers every repeat with it. A refused
    // command made nothing, so a later try goes under an id of its own; the check above still
    // allows one handoff for the source run.
    Effect.catchTags({
      OrchestratorCommandPreviouslyRejectedError: () =>
        Effect.flatMap(DateTime.now, (now) =>
          orchestrator.dispatch({
            ...command,
            text,
            commandId: CommandId.make(`${command.commandId}:${DateTime.toEpochMillis(now)}`),
          }),
        ),
    }),
    Effect.as(null),
    Effect.catch((error) => Effect.succeed(error)),
  );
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
  if (check.type === "notQueued") return "sent" as const;
  if (check.type === "ahead") return yield* cancelQueued(command, check);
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
        ? cancelQueued(command, decided.value)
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
  // The projection keeps a source run awaiting its capture `completed`: it is not counted.
  const others = runs.filter(
    (run) => run.id !== queued.id && (run.status === "queued" || isActiveRun(run)),
  );
  return (
    others.length === 0 ? { type: "captureOnly", queued } : { type: "ahead", queued, others }
  ) satisfies QueuedCheck;
});

/** Cancels the queued handoff for the other runs on its thread; upstream refuses once it started. */
const cancelQueued = (
  command: Pick<HandoffDispatchCommand, "threadId" | "messageId">,
  check: Extract<QueuedCheck, { readonly type: "ahead" }>,
) =>
  Orchestrator.OrchestratorV2.use((orchestrator) =>
    orchestrator.dispatch({
      type: "queued-run.cancel",
      commandId: CommandId.make(`server:handoff-cancel:${command.messageId}`),
      threadId: command.threadId,
      runId: check.queued.id,
    }),
  ).pipe(
    Effect.tap(() =>
      noticeHandoffNotSent({
        threadId: command.threadId,
        messageId: command.messageId,
        runId: check.queued.id,
        message: `${whatGoes(command.threadId, command.messageId)} not started: run ${check.others
          .map((run) => run.id)
          .join(
            ", ",
          )} is queued or running on the thread. This session carries on; that run's turn end decides again.`,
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
