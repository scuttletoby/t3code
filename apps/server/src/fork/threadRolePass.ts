/**
 * Fork (calm sidebar CAL6, owner decision #140): a project's orchestrator passes its own role to
 * another thread of its project without a person's click, through the `role_pass` T3 tool
 * (threadRolePassTool.ts). Only the thread the pointer names can pass it, and only the orchestrator
 * role: the assistant role also sets the assistant's tool limits (contracts mcpProfileResolve.ts),
 * so passing it would lift them from the old thread. That one stays a person's.
 *
 * The save is compare-and-set. The tool saves under {@link ThreadRolePassSave}, and the settings
 * write check ({@link threadRolePassSaveProblem}, called from serverSettingsWriteCheck.ts) refuses
 * it unless the settings it writes over, read inside the settings writer's lock, still name the
 * caller. A person who moved the role a moment earlier keeps their choice. The new pointer still
 * goes through the `threadRoles` save check (threadRoleTargets.ts) like a person's.
 */
import type { ProjectId, ServerSettings, ThreadId, ThreadRoles } from "@t3tools/contracts";
import { Context, Effect } from "effect";

/** What the tool needs to know about a thread, read from the server's record of it. */
export interface RolePassThread {
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  /** False for a sub-agent or side chat (upstream's `isListedThreadLineage`). */
  readonly listed: boolean;
  /** True for a task a linked machine delegated here. */
  readonly delegated: boolean;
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
const canHoldRole = (thread: RolePassThread): boolean =>
  thread.listed && !thread.delegated && !thread.archived;

/**
 * What passing the caller's orchestrator role to `targetId` does. `target` is that thread, or
 * `null` when it does not exist or is deleted. A repeat after a pass is `already`, not refused.
 */
export function rolePassDecision(
  roles: ThreadRoles,
  caller: RolePassThread,
  targetId: ThreadId,
  target: RolePassThread | null,
): RolePassDecision {
  const projectId = caller.projectId;
  const holder = orchestratorOf(roles, projectId);
  if (
    holder === targetId &&
    target !== null &&
    target.projectId === projectId &&
    canHoldRole(target)
  ) {
    return { type: "already", projectId, to: targetId };
  }
  if (holder !== caller.id || !canHoldRole(caller)) {
    return {
      type: "refused",
      reason:
        "this thread is not its project's orchestrator: only the thread that holds the role can pass it",
    };
  }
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
  if (target.archived) {
    return {
      type: "refused",
      reason: `thread ${targetId} is archived: an archived thread holds no role`,
    };
  }
  if (roles.assistant === targetId) {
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
 * Why this save must be refused as a role pass, or `undefined`. Not a pass: `undefined`. A pass:
 * `current` (the settings read inside the writer's lock) must still name `from`, and `next` must
 * change the roles in nothing but that one entry, now `to`.
 */
export const threadRolePassSaveProblem = Effect.fn("ThreadRolePass.saveProblem")(function* (
  current: Pick<ServerSettings, "threadRoles">,
  next: Pick<ServerSettings, "threadRoles">,
) {
  const pass = yield* ThreadRolePassSave;
  if (pass === null) return undefined;
  if (orchestratorOf(current.threadRoles, pass.projectId) !== pass.from) {
    return `the orchestrator role of project ${pass.projectId} moved before this pass was saved (thread ${pass.from} no longer holds it): nothing was changed.`;
  }
  const expected: ThreadRoles = {
    assistant: current.threadRoles.assistant,
    orchestrators: { ...current.threadRoles.orchestrators, [pass.projectId]: pass.to },
  };
  if (!sameRoles(expected, next.threadRoles)) {
    return "a role pass may change only its project's orchestrator: nothing was changed.";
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
