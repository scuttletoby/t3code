/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own note is English only; upstream's translation catalogs hold no fork keys. */
// Fork (issue 1499 part 3): what a queued row in the composer waits for, and why. A person's
// steer parked for the turn's next step (upstream's `steerWhenReadyRunId`) is not queued for the
// turn's end: the server sends it into the next step (server fork/steerIn.ts). A row of a held
// queue, or of one a usage limit stops, says it is paused, why, and what starts it (issue 1499 S5).
import type { RunId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2ProviderCapabilities } from "@t3tools/contracts/orchestrationV2";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { deriveResumableRunId } from "@t3tools/client-runtime/state/thread-execution";
import type { ThreadStructure } from "@t3tools/client-runtime/state/shell";
import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";
import { isSlashCommand } from "@t3tools/shared/composerTrigger";
import {
  latestExecutedRun,
  latestRootProviderFailure,
  usageLimitBlockedRun,
} from "@t3tools/shared/orchestrationV2ThreadError";
import * as DateTime from "effect/DateTime";

export interface QueuedDelivery {
  readonly kind: "steering_in" | "queued" | "paused" | "after_update";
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
  /** Why this row waits although no turn runs, from `queuePauseReason`. */
  readonly pausedWhy: string | null;
  /** The machine pauses its agents for an update (fork issue 886 S14). */
  readonly updatePaused?: boolean;
}

export const sendNowAvailable = "Send now available";

export const awaitingDelivery = (sending: boolean) =>
  sending
    ? "Waiting for the server to confirm. If the turn ends first, your message keeps its place ahead of automatic updates."
    : "Saving your message. Send now is available once the server confirms.";

const UNTIL_TURN_ENDS = "Runs when the current turn ends.";
const STARTS_HELD = "Resume thread or Send now starts it.";
/** The state does not show why: the server also holds for a provider disabled in this project. */
const HELD_UNSEEN =
  "The queue was paused before this could start. Resume thread or Send now starts it, unless its provider is turned off for this project.";
/** The notice ProviderRuntimeRecoveryService.ts leaves on a turn the server cut off. */
const RESTART_NOTICE_TITLES = new Set(["Server restarted", "Server shut down"]);
/** The failure `failQueuedRunStart` in Orchestrator.ts gives a queued run it could not start. */
const QUEUED_START_FAILED = "queued_start_failed";

export interface QueuedStartFailure {
  readonly run: ThreadStructure["runs"][number];
  readonly message: ThreadStructure["messages"][number];
  readonly reason: string;
}

/**
 * A person's queued message the server could not start, while nothing has run since; `null`
 * otherwise. Its run is failed for good and the rest of the queue is held, so only a new send
 * retries it; an agent's or automation's message is theirs to send again, not the person's.
 */
export function queuedStartFailure(
  projection: Pick<ThreadStructure, "runs" | "turnItems" | "messages">,
): QueuedStartFailure | null {
  const run = latestExecutedRun(projection.runs);
  const failure = latestRootProviderFailure(run, projection.turnItems);
  if (run === null || failure?.code !== QUEUED_START_FAILED) return null;
  const message = projection.messages.find((candidate) => candidate.id === run.userMessageId);
  if (
    message === undefined ||
    message.createdBy !== "user" ||
    message.scheduledTaskId !== undefined ||
    message.notification !== undefined ||
    message.delegatedCompletion !== undefined
  ) {
    return null;
  }
  return { run, message, reason: failure.message };
}

/**
 * Why a queued row waits although no turn runs, and what starts it; `null` when it does not.
 * The projection carries no hold reason, so this names only a cause its runs show. The server
 * refuses Resume and Send now behind an unfinished worktree setup, and Send now behind a usage
 * limit (`queue.resume` in Orchestrator.ts). A usage limit stops the queue without holding it.
 */
export function queuePauseReason(
  projection: Pick<
    ThreadStructure,
    | "runs"
    | "turnItems"
    | "thread"
    | "attempts"
    | "providerTurns"
    | "providerThreads"
    | "providerSessions"
  >,
  run: QueuedThreadRun["run"],
): string | null {
  const { runs, turnItems } = projection;
  const held = run.queueHeld === true;
  if (
    held &&
    projection.thread.worktreePath === null &&
    runs.some(
      (candidate) =>
        (candidate.status === "failed" || candidate.status === "interrupted") &&
        candidate.startedAt === null &&
        candidate.workspacePreparation?.type === "worktree",
    )
  ) {
    return "The thread's worktree was not set up, so nothing starts in the wrong folder. Retry the worktree setup or choose a workspace for the thread. Resume thread and Send now work only after that.";
  }
  const last = latestExecutedRun(runs);
  const limitedRun = (instanceId: ProviderInstanceId) => {
    const session = projection.providerSessions
      .filter((candidate) => candidate.providerInstanceId === instanceId)
      .reduce<ThreadStructure["providerSessions"][number] | null>(
        (latest, candidate) =>
          latest === null || DateTime.isGreaterThan(candidate.updatedAt, latest.updatedAt)
            ? candidate
            : latest,
        null,
      );
    return usageLimitBlockedRun(
      runs.filter((candidate) => candidate.providerInstanceId === instanceId),
      turnItems,
      session?.lastError ?? null,
    );
  };
  if (last !== null && limitedRun(last.providerInstanceId)?.id === last.id) {
    const resumes = deriveResumableRunId(projection, { lastErrorClass: "usage_limit" }) !== null;
    return `The last turn hit the provider's usage limit. ${
      resumes
        ? "Resume thread continues that turn, and this runs after it."
        : "Send a new message to go on, and this runs after it."
    }`;
  }
  if (!held) {
    if (last === null || last.completedAt === null) return null;
    const limited = limitedRun(run.providerInstanceId);
    return latestRootProviderFailure(limited, turnItems)?.resetAt == null
      ? null
      : "Its provider hit a usage limit on an earlier turn. Send now starts it without waiting for the reset.";
  }
  if (latestRootProviderFailure(last, turnItems)?.code === QUEUED_START_FAILED) {
    return `The queued message before this could not start, so the queue stopped. ${STARTS_HELD}`;
  }
  if (last?.status === "failed" && last.providerInstanceId === run.providerInstanceId) {
    const failure = latestRootProviderFailure(last, turnItems);
    if (failure !== null && failure.class !== "validation_error") {
      return `The last turn failed. ${STARTS_HELD}`;
    }
  }
  if (last?.status === "interrupted") return `The last turn was stopped. ${STARTS_HELD}`;
  if (
    last?.status === "cancelled" &&
    turnItems.some(
      (item) =>
        item.type === "system_notice" &&
        item.runId === last.id &&
        RESTART_NOTICE_TITLES.has(item.title ?? ""),
    )
  ) {
    return `A server restart cut off the last turn. ${STARTS_HELD}`;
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
  const pausedWhy = context?.pausedWhy ?? (run.queueHeld === true ? HELD_UNSEEN : null);
  if (pausedWhy !== null) return { kind: "paused", label: "Paused", why: pausedWhy };
  if (context?.updatePaused === true) {
    return {
      kind: "after_update",
      label: "Goes out after the update",
      why: "An update is being installed. This is saved, and goes out by itself once the update is done.",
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
