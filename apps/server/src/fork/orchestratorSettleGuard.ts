/**
 * Fork: an agent's tool does not settle or archive a thread that holds the orchestrator role, works
 * under it (a sub-orchestrator or the gardener, fork issue 2098), or still has open children
 * (delegated tasks not finished). The owner's client and the server's own work may: the backstop
 * (modelPolicyBackstop.ts) asks only for an agent's call.
 */
import type {
  OrchestrationV2ServerCommand,
  OrchestrationV2Subagent,
  OrchestrationV2ThreadProjection,
} from "@t3tools/contracts/orchestrationV2";
import type { ThreadRoles } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";

import type { OrchestratorV2, OrchestratorV2Error } from "../orchestration-v2/Orchestrator.ts";

/** The commands judged here; the backstop reads nothing for any other. */
export const SETTLE_GUARD_TYPES: ReadonlySet<string> = new Set(["thread.settle", "thread.archive"]);

const FINISHED: ReadonlySet<OrchestrationV2Subagent["status"]> = new Set([
  "completed",
  "failed",
  "cancelled",
  "interrupted",
]);

/** What the rule reads of the thread: its settle and archive state and its subagents. */
export interface SettleTarget {
  readonly thread: Pick<
    OrchestrationV2ThreadProjection["thread"],
    "settledOverride" | "archivedAt"
  >;
  readonly subagents: ReadonlyArray<
    Pick<OrchestrationV2Subagent, "id" | "origin" | "status" | "title" | "childThreadId">
  >;
}

const holdsOrchestratorRole = (roles: ThreadRoles, threadId: string): boolean =>
  Object.values(roles.orchestrators).includes(threadId as never) ||
  Object.hasOwn(roles.subOrchestrators ?? {}, threadId) ||
  Object.hasOwn(roles.gardeners ?? {}, threadId);

/**
 * Why an agent's `command` must be refused, or `undefined`. A command that changes nothing (settling
 * a settled thread, archiving an archived one) passes. Children are the tasks the thread delegated
 * (app-owned subagents); a provider's own subagents end with the thread's turn.
 */
export function orchestratorSettleProblem(
  command: OrchestrationV2ServerCommand,
  roles: ThreadRoles,
  target: SettleTarget,
): string | undefined {
  if (!SETTLE_GUARD_TYPES.has(command.type) || !("threadId" in command)) return undefined;
  const settle = command.type === "thread.settle";
  if (settle ? target.thread.settledOverride === "settled" : target.thread.archivedAt !== null) {
    return undefined;
  }
  const verb = settle ? "settle" : "archive";
  if (holdsOrchestratorRole(roles, command.threadId)) {
    return `Thread ${command.threadId} holds the orchestrator role: an agent cannot ${verb} it. The owner settles or archives the orchestrator from the app; keep working, or end your turn and say what is done.`;
  }
  const open = target.subagents.filter(
    (subagent) => subagent.origin === "app_owned" && !FINISHED.has(subagent.status),
  );
  if (open.length === 0) return undefined;
  const names = open
    .slice(0, 5)
    .map(
      (subagent) =>
        `${subagent.title ?? subagent.childThreadId ?? subagent.id} (${subagent.status})`,
    )
    .join(", ");
  return `Thread ${command.threadId} has ${open.length} open ${open.length === 1 ? "child" : "children"}: ${names}${open.length > 5 ? ", ..." : ""}. An agent cannot ${verb} it until they finish; wait for them (their results wake you), or stop them first, or leave it to the owner in the app.`;
}

/** The rule on the thread's own records: one read, only for the commands judged here. */
export const settleProblemOf = Effect.fn("OrchestratorSettleGuard.problemOf")(function* (
  command: OrchestrationV2ServerCommand,
  roles: ThreadRoles,
  orchestrator: Pick<OrchestratorV2["Service"], "getThreadRecords">,
): Effect.fn.Return<string | undefined, OrchestratorV2Error> {
  if (!SETTLE_GUARD_TYPES.has(command.type) || !("threadId" in command)) return undefined;
  const records = yield* orchestrator.getThreadRecords(command.threadId, ["subagents"]);
  return orchestratorSettleProblem(command, roles, records);
});
