/**
 * Fork: the one way a handoff is sent, so `Orchestrator.ts` stays upstream's. It checks just before
 * the send, and right after cancels a handoff that landed queued behind a newer run; upstream's
 * lock orders the send and refuses to cancel a run that already started (docs/fork/handoff.md).
 */
import { CommandId, type OrchestrationV2Command, type ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import { admitSend, leaveLine, reasonHere } from "../agentSlotRoutes.ts";
import type { HandoffBlocker } from "./handoffDecision.ts";
import { type HandoffRecords, handoffDispatchDropped, sessionStartRun } from "./handoffFacts.ts";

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

/** A handoff's place in the gate's line, while it waits for a slot. */
export const handoffPlace = (commandId: string): SlotGate.SlotPlace => ({
  key: `handoff:${commandId}`,
});

/**
 * Sends a handoff message only to a quiet thread at its source run, with an agent slot when the
 * server has a gate; uninterruptible between the send and the cancel. A text given as an effect is
 * built only once the gate gave a slot. `holds`: the blockers that drop it (`handoffDispatchDropped`).
 */
export const dispatchHandoff = Effect.fn("HandoffDispatch.dispatch")(function* <
  E = never,
  R = never,
>(
  command: Omit<HandoffDispatchCommand, "text"> & {
    readonly text: string | Effect.Effect<string, E, R>;
  },
  holds?: (blocker: HandoffBlocker) => boolean,
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const place = handoffPlace(command.commandId);
  const records = yield* readHandoffRecords(command.threadId);
  if (handoffDispatchDropped(command, records, holds)) {
    yield* leaveLine(gate, [place.key]);
    yield* Effect.logInfo("handoff dropped: the thread moved on", { threadId: command.threadId });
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
  yield* orchestrator.dispatch({ ...command, text });
  const { runs } = yield* projections.getThreadRecords(command.threadId, ["runs"], {
    runStatuses: ["queued"],
  });
  const queued = runs.find(
    (run) => run.status === "queued" && run.userMessageId === command.messageId,
  );
  if (queued === undefined) return "sent" as const;
  return yield* orchestrator
    .dispatch({
      type: "queued-run.cancel",
      commandId: CommandId.make(`server:handoff-cancel:${command.messageId}`),
      threadId: command.threadId,
      runId: queued.id,
    })
    .pipe(
      Effect.as("cancelled" as const),
      // Refused when the run started meanwhile: the newer run ended first, and nothing is lost.
      Effect.catch((cause) =>
        Effect.logWarning("handoff started after a newer run", {
          threadId: command.threadId,
          cause,
        }).pipe(Effect.as("sent" as const)),
      ),
    );
}, Effect.uninterruptible);
