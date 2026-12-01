/**
 * Fork (calm sidebar CAL6): `role_pass` lets a project's orchestrator pass that role, never the
 * assistant's (it sets tool limits, mcpProfileResolve.ts). The save is compare-and-set: the write
 * check ({@link threadRolePassSaveProblem}) refuses it unless, inside the writer's lock, the
 * settings still name the caller, so a person's change made meanwhile wins.
 */
import type { ProjectId, ServerSettings, ThreadId, ThreadRoles } from "@t3tools/contracts";
import { Context, Effect, Exit, Option } from "effect";

import { ThreadRoleTargets } from "./threadRoleTargets.ts";

/** What the tool needs to know about a thread, read from the server's record of it. */
export interface RolePassThread {
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  /** False for a sub-agent or side chat (upstream's `isListedThreadLineage`). */
  readonly listed: boolean;
  /** True for a task a linked machine delegated here. */
  readonly delegated: boolean;
  /** True for a thread a linked machine paired below full access started here (link fencing). */
  readonly fenced: boolean;
  readonly archived: boolean;
}

export type RolePassDecision =
  | {
      readonly type: "pass";
      readonly projectId: ProjectId;
      readonly from: ThreadId;
      readonly to: ThreadId;
    }
  | { readonly type: "already"; readonly projectId: ProjectId; readonly to: ThreadId }
  | { readonly type: "refused"; readonly reason: string };

const orchestratorOf = (roles: ThreadRoles, projectId: ProjectId): ThreadId | undefined =>
  Object.hasOwn(roles.orchestrators, projectId) ? roles.orchestrators[projectId] : undefined;

/** The calm sidebar's reader rule: a pointer to a thread that fails it is no role. */
const canHoldRole = (
  thread: Pick<RolePassThread, "listed" | "delegated" | "fenced" | "archived">,
): boolean => thread.listed && !thread.delegated && !thread.fenced && !thread.archived;

const notHolder: RolePassDecision = {
  type: "refused",
  reason:
    "this thread is not its project's orchestrator: only the thread that holds the role can pass it",
};

/**
 * What passing the caller's orchestrator role to `targetId` does. `target` is that thread, or
 * `null` when it does not exist or is deleted. A repeat after a pass is `already`, not refused.
 */
export function rolePassDecision(
  roles: ThreadRoles,
  caller: RolePassThread,
  targetId: ThreadId,
  target: RolePassThread | null,
  assistantEnabled = true,
): RolePassDecision {
  const projectId = caller.projectId;
  const holder = orchestratorOf(roles, projectId);
  const activeAssistant = assistantEnabled ? roles.assistant : null;
  // A caller that cannot hold a role is refused first, so it cannot learn who holds it.
  if (!canHoldRole(caller)) return notHolder;
  if (
    holder === targetId &&
    target !== null &&
    target.projectId === projectId &&
    canHoldRole(target) &&
    activeAssistant !== targetId
  ) {
    return { type: "already", projectId, to: targetId };
  }
  if (holder !== caller.id || activeAssistant === caller.id) return notHolder;
  if (target === null) {
    return { type: "refused", reason: `thread ${targetId} does not exist or is deleted` };
  }
  if (target.projectId !== projectId) {
    return {
      type: "refused",
      reason: `thread ${targetId} belongs to another project: a project's orchestrator must be one of its own threads`,
    };
  }
  if (!target.listed) {
    return {
      type: "refused",
      reason: `thread ${targetId} is a sub-agent or side chat: only a top-level thread can hold a role`,
    };
  }
  if (target.delegated) {
    return {
      type: "refused",
      reason: `thread ${targetId} is a task delegated from a linked machine: only a top-level thread can hold a role`,
    };
  }
  if (target.fenced) {
    return {
      type: "refused",
      reason: `thread ${targetId} was started from a linked machine paired below full access: such work cannot hold a role here`,
    };
  }
  if (target.archived) {
    return {
      type: "refused",
      reason: `thread ${targetId} is archived: an archived thread holds no role`,
    };
  }
  if (activeAssistant === targetId) {
    return {
      type: "refused",
      reason: `thread ${targetId} is the assistant: a thread that is both shows as the assistant, so the project would show no orchestrator`,
    };
  }
  return { type: "pass", projectId, from: caller.id, to: targetId };
}

/** The settings patch a pass saves: only the project's orchestrator entry. */
export const rolePassPatch = (pass: { readonly projectId: ProjectId; readonly to: ThreadId }) => ({
  threadRoles: { orchestrators: { [pass.projectId]: pass.to } },
});

/** Set while `role_pass` saves: the pass the save makes. Unset (`null`) for every other save. */
export const ThreadRolePassSave = Context.Reference<{
  readonly projectId: ProjectId;
  readonly from: ThreadId;
  readonly to: ThreadId;
} | null>("t3/fork/threadRolePassSave", { defaultValue: () => null });

/**
 * Why this role pass must be refused, or `undefined` (also for any other save). `current`, read in
 * the writer's lock, must still name `from` and make neither thread the assistant; `next` may change
 * only that entry, to `to`; both threads, read again, must still hold a role. A person's change made
 * while the tool ran wins.
 */
export const threadRolePassSaveProblem = Effect.fn("ThreadRolePass.saveProblem")(function* (
  current: Pick<ServerSettings, "assistant" | "threadRoles">,
  next: Pick<ServerSettings, "threadRoles">,
) {
  const pass = yield* ThreadRolePassSave;
  if (pass === null) return undefined;
  if (orchestratorOf(current.threadRoles, pass.projectId) !== pass.from) {
    return `the orchestrator role of project ${pass.projectId} moved before this pass was saved (thread ${pass.from} no longer holds it): nothing was changed.`;
  }
  const assistant = current.threadRoles.assistant;
  if (current.assistant.enabled && (assistant === pass.to || assistant === pass.from)) {
    return `thread ${assistant} was made the assistant before this pass was saved: nothing was changed.`;
  }
  const expected: ThreadRoles = {
    assistant,
    orchestrators: { ...current.threadRoles.orchestrators, [pass.projectId]: pass.to },
  };
  if (!sameRoles(expected, next.threadRoles)) {
    return "a role pass may change only its project's orchestrator: nothing was changed.";
  }
  const targets = yield* Effect.serviceOption(ThreadRoleTargets);
  if (Option.isNone(targets)) {
    return `threadRoles.orchestrators["${pass.projectId}"] cannot be checked here (this server path cannot read threads): nothing was changed.`;
  }
  for (const threadId of [pass.from, pass.to]) {
    const thread = yield* Effect.exit(targets.value.find(threadId));
    if (Exit.isFailure(thread)) {
      return `thread ${threadId} could not be read, so the role was not passed: try again.`;
    }
    if (
      thread.value === null ||
      thread.value.projectId !== pass.projectId ||
      !canHoldRole(thread.value)
    ) {
      return `thread ${threadId} can no longer hold the role (archived, deleted or moved before this pass was saved): nothing was changed.`;
    }
  }
  return undefined;
});

function sameRoles(a: ThreadRoles, b: ThreadRoles): boolean {
  if (a.assistant !== b.assistant) return false;
  const aKeys = Object.keys(a.orchestrators);
  const bKeys = Object.keys(b.orchestrators);
  if (aKeys.length !== bKeys.length) return false;
  return aKeys.every(
    (key) =>
      Object.hasOwn(b.orchestrators, key) &&
      a.orchestrators[key as ProjectId] === b.orchestrators[key as ProjectId],
  );
}
