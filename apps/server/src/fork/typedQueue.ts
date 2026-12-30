import type {
  OrchestrationV2ConversationMessage as Message,
  OrchestrationV2Run as Run,
  OrchestrationV2ServerCommand,
  OrchestrationV2ThreadProjection,
} from "@t3tools/contracts";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";
import * as Effect from "effect/Effect";
import {
  handoffWriteChain,
  isHandoffSend,
  parseHandoffMessageId,
  parseHandoffWriteMessageId,
} from "./handoff/handoffFacts.ts";
import type { ProviderAdapterRegistryV2Shape } from "../orchestration-v2/ProviderAdapterRegistry.ts";
import type {
  ProjectionRecordFilter,
  ProjectionStoreV2Shape,
} from "../orchestration-v2/ProjectionStore.ts";
import {
  isActiveRun,
  providerTurnCapabilities,
  unattendedSteerAllowed,
} from "../orchestration-v2/CommandPolicy.ts";

type Send = Extract<OrchestrationV2ServerCommand, { type: "message.dispatch" }>;

export function typed(message: Send | Message | undefined) {
  return (
    message?.createdBy === "user" &&
    (message.creationSource === "web" || message.creationSource === "mobile") &&
    message.scheduledTaskId === undefined &&
    message.delegatedCompletion === undefined &&
    message.notification === undefined &&
    message.idleCompaction === undefined
  );
}

// A plain send may race the end of the last turn. Let only an earlier person start before it.
export function typedSend(command: OrchestrationV2ServerCommand) {
  return (
    command.type === "message.dispatch" &&
    typed(command) &&
    command.steerFollowUpOfRunId === undefined &&
    command.restartContinuationOfRunId === undefined &&
    command.manualContinuationOfRunId === undefined &&
    command.usageLimitContinuationOfRunId === undefined &&
    (command.dispatchMode.type === "start_immediately" ||
      command.dispatchMode.type === "queue_after_active")
  );
}

export const beforeSend = { latestRunEnded: true, beforeTypedSend: true };

export function automatic(
  projection: Pick<OrchestrationV2ThreadProjection, "messages" | "runs">,
  run: Run | undefined,
) {
  return (
    run !== undefined &&
    // The handoff owns the gate and must be allowed to finish or release it on failure.
    !isHandoffSend(run.threadId, run, projection.runs) &&
    !typed(projection.messages.find((message) => message.id === run.userMessageId))
  );
}

// Auto deliberately queues while no provider turn is attached. For a person in that window,
// reuse Steer's validation and durable steerWhenReadyRunId instead of waiting for turn end.
export const parkOnStart = Effect.fn("TypedQueue.parkOnStart")(function* (
  adapters: ProviderAdapterRegistryV2Shape,
  command: Send,
  mode: Send["dispatchMode"],
  projection: OrchestrationV2ThreadProjection,
) {
  if (
    mode.type !== "queue_after_active" ||
    command.deliveryIntent !== "auto" ||
    !typedSend(command)
  )
    return false;
  const target = projection.runs.findLast(isActiveRun);
  if (!target || target.status === "waiting") return false;
  const turns = providerTurnCapabilities(projection, target);
  if (turns) return turns.supportsActiveSteering;
  // A starting run need not have a session yet. Never turn a safe queue into an
  // unsupported steer or an interrupt/restart just because the session is missing.
  return yield* adapters.get(target.providerInstanceId).pipe(
    Effect.flatMap((adapter) => adapter.getCapabilities()),
    Effect.map(
      ({ turns }) => turns.supportsActiveSteering && turns.activeSteeringInterruptsTools !== true,
    ),
    Effect.orElseSucceed(() => false),
  );
});

// A typed message never stops or restarts a turn by itself. A provider that cannot read it between
// steps (no steering, a steer that interrupts tools, or attachments it would restart for) gets it as
// the next turn, ahead of automatic work. "Send now" and "Restart" stay the person's own choice.
export const waitsForTurn = Effect.fn("TypedQueue.waitsForTurn")(function* (
  adapters: ProviderAdapterRegistryV2Shape,
  command: Send,
  mode: Send["dispatchMode"],
  projection: OrchestrationV2ThreadProjection,
) {
  if (mode.type !== "steer_active" || !typedSend(command)) return false;
  const target = projection.runs.find((run) => run.id === mode.targetRunId);
  if (target === undefined || !isActiveRun(target)) return false;
  // A handoff's write turn ends the old session: the new one gets the message (docs/fork/handoff.md).
  if (
    parseHandoffWriteMessageId(command.threadId, target.userMessageId) !== null ||
    handoffWriteChain(command.threadId, target, projection.runs) !== null
  )
    return true;
  const turns =
    providerTurnCapabilities(projection, target) ??
    (yield* adapters.get(target.providerInstanceId).pipe(
      Effect.flatMap((adapter) => adapter.getCapabilities()),
      Effect.map((capabilities) => capabilities.turns),
      Effect.orElseSucceed(() => undefined),
    ));
  return (
    turns !== undefined &&
    (!turns.supportsActiveSteering ||
      turns.activeSteeringInterruptsTools === true ||
      (command.attachments.length > 0 && turns.activeSteeringAcceptsAttachments === false))
  );
});

// Only the new session takes these. Its first running turn drains the original runs under
// the same lock, in the same order and with the same receipts as its own parked steers.
export const handoffSteers = Effect.fn("TypedQueue.handoffSteers")(function* (
  store: ProjectionStoreV2Shape,
  target: Run,
  runs: readonly Run[],
) {
  if (parseHandoffMessageId(target.threadId, target.userMessageId) === null) return [];
  const waiting = runs.filter(
    (run) =>
      run.status === "queued" &&
      run.steerWhenReadyRunId !== target.id &&
      !run.queueHeld &&
      !run.explicitQueue &&
      !run.freshContext &&
      run.outputSchema === undefined &&
      run.restartContinuationOfRunId === undefined &&
      run.manualContinuationOfRunId === undefined &&
      run.usageLimitContinuationOfRunId === undefined &&
      run.sourcePlanRef === undefined,
  );
  if (waiting.length === 0) return [];
  const messages = yield* store.getMessagesById(
    target.threadId,
    waiting.map((run) => run.userMessageId),
  );
  return waiting.filter((run) => {
    const message = messages.get(run.userMessageId);
    return message !== undefined && typed(message) && !isSlashCommand(message);
  });
});

export const handoffWait = (command: Pick<OrchestrationV2ServerCommand, "commandId" | "type">) => ({
  commandId: command.commandId,
  commandType: command.type,
  cause: "Starting a fresh session. Your message stays in the queue.",
});

// "Send now" can race the notes, startup, or Stop. It must never take back the write
// turn or restart the fresh session. Leave the original row for the next safe delivery.
export function keepForHandoff(
  projection: Parameters<typeof unattendedSteerAllowed>[0],
  target: Run | undefined,
  message: Message,
  model: Run["modelSelection"],
) {
  if (!target || !isHandoffSend(target.threadId, target, projection.runs)) return false;
  return (
    parseHandoffMessageId(target.threadId, target.userMessageId) === null ||
    !typed(message) ||
    isSlashCommand(message) ||
    !unattendedSteerAllowed(projection, target.id, model, message.attachments.length > 0)
  );
}

type Promotion = Extract<OrchestrationV2ServerCommand, { type: "queued-message.promote-to-steer" }>;

// The queued and target runs may be far apart. Keep both, along with live work and model anchors.
export const promotionRecords = (
  command: Promotion,
  base: ProjectionRecordFilter,
): ProjectionRecordFilter => ({
  ...base,
  recentCommandRuns: {
    keepRunIds: [command.queuedRunId, command.targetRunId],
    omitOlderCompletedRuns: "dispatch",
  },
  omitSettledSubagents: true,
  omitSettledSubagentRecords: true,
});
