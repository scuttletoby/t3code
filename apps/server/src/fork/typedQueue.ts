import type {
  OrchestrationV2ConversationMessage as Message,
  OrchestrationV2Run as Run,
  OrchestrationV2ServerCommand,
  OrchestrationV2ThreadProjection,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import {
  handoffWriteChain,
  isHandoffSend,
  parseHandoffWriteMessageId,
} from "./handoff/handoffFacts.ts";
import type { ProviderAdapterRegistryV2Shape } from "../orchestration-v2/ProviderAdapterRegistry.ts";
import type { ProjectionRecordFilter } from "../orchestration-v2/ProjectionStore.ts";
import { isActiveRun, providerTurnCapabilities } from "../orchestration-v2/CommandPolicy.ts";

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
