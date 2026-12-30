/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  OrchestrationV2ProviderCapabilities,
  OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import * as DateTime from "effect/DateTime";

/**
 * Fork (issue 2931): whether the provider reads a typed message between two steps. One that would
 * stop a tool or restart its turn for it gets the message when the turn ends, as the server decides
 * too (apps/server/src/fork/typedQueue.ts, `waitsForTurn`).
 */
export function steersWithoutStopping(
  turns: OrchestrationV2ProviderCapabilities["turns"],
): boolean {
  return turns.supportsActiveSteering && turns.activeSteeringInterruptsTools !== true;
}

/** The same answer from a queue workflow; an unknown one does not wait. */
export function typedWaitsForTurnEnd(workflow: object | null | undefined): boolean {
  return (
    !!workflow && "steersWithoutStopping" in workflow && workflow.steersWithoutStopping === false
  );
}

/**
 * Whether the provider reported that the agent read this steer. One without such reports marks the
 * item completed at the moment it was sent, so equal times say only that it was delivered.
 */
export function steerWasRead(
  item: Pick<OrchestrationV2TurnItem, "status" | "startedAt" | "completedAt"> | undefined,
): boolean {
  return (
    item?.status === "completed" &&
    item.startedAt !== null &&
    item.completedAt !== null &&
    DateTime.isGreaterThan(item.completedAt, item.startedAt)
  );
}

/** The phone's send menu while a turn runs, in the words of the web composer's button. */
export function forkFollowUpText(action: "queue" | "steer" | "restart"): {
  readonly title?: string;
  readonly subtitle?: string;
} {
  if (action === "restart") return {};
  return action === "queue"
    ? { title: "Wait until done", subtitle: "Not urgent: the agent gets it as its next turn" }
    : { title: "Send now", subtitle: "The agent reads it at its next step. Nothing is stopped" };
}

/** Follows the "Steer" mark on a message the agent read. */
export const STEER_READ_SUFFIX = " · read";
