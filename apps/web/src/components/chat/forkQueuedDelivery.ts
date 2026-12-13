/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own note is English only; upstream's translation catalogs hold no fork keys. */
// Fork (issue 1499 part 3): what a queued row in the composer waits for, and why. A person's
// steer parked for the turn's next step (upstream's `steerWhenReadyRunId`) is not queued for the
// turn's end: the server sends it into the next step (server fork/steerIn.ts). A row of a held
// queue says it is paused, why, and what starts it (issue 1499 S5).
import type { OrchestrationV2ProviderCapabilities, RunId } from "@t3tools/contracts";
import type { ThreadStructure } from "@t3tools/client-runtime/state/shell";
import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";
import {
  latestExecutedRun,
  latestRootProviderFailure,
} from "@t3tools/shared/orchestrationV2ThreadError";

export interface QueuedDelivery {
  readonly kind: "steering_in" | "queued" | "paused";
  readonly label: string;
  /** Why it waits, for the row's tooltip. */
  readonly why: string;
}

/** What the thread shows of its running turn (`null` when its projection is not at hand). */
export interface QueuedDeliveryContext {
  readonly activeRunId: RunId | null;
  readonly turns: OrchestrationV2ProviderCapabilities["turns"] | null;
  /**
   * The active run is one the server steers earlier rows into: preparing, starting or running,
   * and not a compaction or sign-out (`/compact`, `/logout`), which takes no steer.
   */
  readonly takesEarlierSteers: boolean;
  /** Why the thread's queue is held, from `heldQueueReason`. */
  readonly heldWhy: string;
}

const UNTIL_TURN_ENDS = "Runs when the current turn ends.";
const HELD_UNSEEN =
  "The queue was paused before this started: a Stop, a server restart or a provider switch.";
const RESUMES_HELD = "Resume thread or Send now starts it.";

/**
 * Why the server holds the queue, read from the turn before it (the server holds a queue after a
 * failed turn, a Stop, a restart or a provider switch, Orchestrator.ts and
 * ProviderRuntimeRecoveryService.ts). The projection carries no hold reason, so a cause the turn
 * does not show reads as the general one.
 */
export function heldQueueReason(
  projection: Pick<ThreadStructure, "runs" | "turnItems" | "thread">,
): string {
  const last = latestExecutedRun(projection.runs);
  if (last?.status === "failed") {
    if (
      last.startedAt === null &&
      last.workspacePreparation?.type === "worktree" &&
      projection.thread.worktreePath === null
    ) {
      return "The thread's worktree is missing, so nothing starts in the wrong folder.";
    }
    return latestRootProviderFailure(last, projection.turnItems)?.class === "usage_limit"
      ? "The last turn hit the provider's usage limit."
      : "The last turn failed.";
  }
  if (last?.status === "interrupted" || last?.status === "cancelled") {
    return "The last turn was stopped.";
  }
  return HELD_UNSEEN;
}

type Entry = Pick<QueuedThreadRun, "run" | "text" | "attachments" | "message">;

/**
 * Whether the server steers this parked row in: upstream delivers a row parked for the running
 * run itself; one parked for an earlier run joins only if the server's fork/steerIn.ts takes it
 * (a person's message, not a scheduled task's, into a run that takes it, on a provider seen to
 * steer without stopping tools). Unseen (no projection or session) counts as not.
 */
function steersIn(entry: Entry, context: QueuedDeliveryContext | null): boolean {
  const { run, message } = entry;
  if (run.freshContext === true || run.outputSchema !== undefined) return false;
  if (context !== null && run.steerWhenReadyRunId === context.activeRunId) return true;
  return (
    message !== undefined &&
    message.createdBy === "user" &&
    message.scheduledTaskId === undefined &&
    message.notification === undefined &&
    message.delegatedCompletion === undefined &&
    !isSlashCommand(message) &&
    context !== null &&
    context.takesEarlierSteers &&
    context.turns !== null &&
    context.turns.supportsActiveSteering &&
    context.turns.activeSteeringInterruptsTools !== true
  );
}

export function queuedDelivery(
  entry: Entry,
  context: QueuedDeliveryContext | null = null,
): QueuedDelivery | null {
  const { run } = entry;
  if (run.status !== "queued") return null;
  if (run.queueHeld === true) {
    return {
      kind: "paused",
      label: "Paused",
      why: `${context?.heldWhy ?? HELD_UNSEEN} ${RESUMES_HELD}`,
    };
  }
  if (run.steerWhenReadyRunId !== undefined && steersIn(entry, context)) {
    return {
      kind: "steering_in",
      label: "Steering in · arrives at the agent's next step",
      why: "The agent is between steps. This goes into the running turn as soon as its next step starts. Nothing is stopped.",
    };
  }
  const queued = (why: string): QueuedDelivery => ({ kind: "queued", label: "Queued", why });
  if (isSlashCommand(entry.message ?? entry)) {
    return queued(`A command runs as its own turn. ${UNTIL_TURN_ENDS}`);
  }
  if (run.freshContext === true) {
    return queued(`A fresh session starts its own turn. ${UNTIL_TURN_ENDS}`);
  }
  if (run.outputSchema !== undefined) {
    return queued(`It asks for a result, so it runs as its own turn. ${UNTIL_TURN_ENDS}`);
  }
  if (
    entry.message !== undefined &&
    (entry.message.createdBy !== "user" || entry.message.scheduledTaskId !== undefined)
  ) {
    return queued(`It was sent as its own turn. ${UNTIL_TURN_ENDS}`);
  }
  if (run.steerWhenReadyRunId !== undefined) {
    return queued(
      `It was sent into the turn, but the running turn cannot be seen to take it now. It goes in at the agent's next step if it can; otherwise it ${UNTIL_TURN_ENDS.toLowerCase()}`,
    );
  }
  return queued(
    `${UNTIL_TURN_ENDS} It was sent as Queue, or the agent cannot take a message mid-turn. Send into the current turn to steer it in now.`,
  );
}
