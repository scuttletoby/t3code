/**
 * Fork (calm sidebar CAL6, issue 2098): `role_pass` passes a project's orchestrator role (never the
 * assistant's) or marks a thread as its sub-orchestrator or gardener. Saves are compare-and-set
 * ({@link threadRolePassSaveProblem}): a person's change made meanwhile wins.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ServerSettings, ThreadRoles } from "@t3tools/contracts/settings";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Option from "effect/Option";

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
  | {
      readonly type: "mark";
      readonly projectId: ProjectId;
      readonly from: ThreadId;
      readonly to: ThreadId;
      readonly role: RoleMark;
    }
  | { readonly type: "already"; readonly projectId: ProjectId; readonly to: ThreadId }
  | { readonly type: "refused"; readonly reason: string };

/** A mark the orchestrator gives one of its threads; `none` clears either. */
export type RoleMark = "subOrchestrator" | "gardener" | "none";

/**
 * One change `role_pass` saves. `role` left out (or `orchestrator`): `from` passes its project's
 * orchestrator role to `to`, and its sub-orchestrators and gardener move along, except `drop` (threads
 * that can no longer hold a role), whose marks are removed. A mark: `to` works under `from`.
 */
export interface RoleChange {
  readonly projectId: ProjectId;
  readonly from: ThreadId;
  readonly to: ThreadId;
  readonly role?: "orchestrator" | RoleMark;
  readonly drop?: ReadonlyArray<ThreadId>;
}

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
  const problem = targetProblem(projectId, targetId, target);
  if (problem !== undefined) return problem;
  if (activeAssistant === targetId) {
    return {
      type: "refused",
      reason: `thread ${targetId} is the assistant: a thread that is both shows as the assistant, so the project would show no orchestrator`,
    };
  }
  return { type: "pass", projectId, from: caller.id, to: targetId };
}

/** Why `target` cannot hold a role in `projectId`, or `undefined`. */
function targetProblem(
  projectId: ProjectId,
  targetId: ThreadId,
  target: RolePassThread | null,
): RolePassDecision | undefined {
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
  return undefined;
}

/**
 * What marking `targetId` as the caller's sub-orchestrator or gardener (or clearing its mark, `none`)
 * does. Only the project's orchestrator marks. A repeat is `already`. Clearing never reads the
 * target, so a mark on a deleted thread can be cleared.
 */
export function roleMarkDecision(
  roles: ThreadRoles,
  caller: RolePassThread,
  targetId: ThreadId,
  target: RolePassThread | null,
  role: RoleMark,
  assistantEnabled = true,
): RolePassDecision {
  const projectId = caller.projectId;
  const activeAssistant = assistantEnabled ? roles.assistant : null;
  if (
    !canHoldRole(caller) ||
    orchestratorOf(roles, projectId) !== caller.id ||
    activeAssistant === caller.id
  ) {
    return {
      type: "refused",
      reason:
        "this thread is not its project's orchestrator: only the thread that holds the role marks its sub-orchestrators and gardener",
    };
  }
  if (targetId === caller.id) {
    return {
      type: "refused",
      reason: "this thread is the orchestrator: it cannot also work under itself",
    };
  }
  const change: RoleChange = { projectId, from: caller.id, to: targetId, role };
  const already: RolePassDecision = { type: "already", projectId, to: targetId };
  if (role === "none") {
    return sameRoles(roles, rolesAfter(roles, change))
      ? already
      : { type: "mark", ...change, role };
  }
  const problem = targetProblem(projectId, targetId, target);
  if (problem !== undefined) return problem;
  if (activeAssistant === targetId) {
    return {
      type: "refused",
      reason: `thread ${targetId} is the assistant: a thread holds one role`,
    };
  }
  if (Object.values(roles.orchestrators).includes(targetId)) {
    return {
      type: "refused",
      reason: `thread ${targetId} is a project orchestrator: a thread holds one role`,
    };
  }
  return sameRoles(roles, rolesAfter(roles, change)) ? already : { type: "mark", ...change, role };
}

/** `roles` after `change` (see {@link RoleChange}). A thread holds one role, so `to` loses its old mark. */
function rolesAfter(roles: ThreadRoles, change: RoleChange): ThreadRoles {
  const role = change.role ?? "orchestrator";
  const subOrchestrators: Record<string, ThreadId> = { ...roles.subOrchestrators };
  const gardeners: Record<string, ThreadId> = { ...roles.gardeners };
  delete subOrchestrators[change.to];
  delete gardeners[change.to];
  let orchestrators = roles.orchestrators;
  if (role === "orchestrator") {
    orchestrators = { ...orchestrators, [change.projectId]: change.to };
    const drop = new Set<string>(change.drop ?? []);
    for (const marks of [subOrchestrators, gardeners]) {
      for (const [threadId, leader] of Object.entries(marks)) {
        if (leader !== change.from) continue;
        if (drop.has(threadId)) delete marks[threadId];
        else marks[threadId] = change.to;
      }
    }
  } else if (role === "subOrchestrator") {
    subOrchestrators[change.to] = change.from;
  } else if (role === "gardener") {
    // One gardener per orchestrator: the new one replaces the old.
    for (const [threadId, leader] of Object.entries(gardeners)) {
      if (leader === change.from) delete gardeners[threadId];
    }
    gardeners[change.to] = change.from;
  }
  return { ...roles, orchestrators, subOrchestrators, gardeners };
}

/** The entries of `after` that differ from `before`, a removed entry as `null`. */
function marksPatch(
  before: Readonly<Record<string, ThreadId>> = {},
  after: Readonly<Record<string, ThreadId>> = {},
): Record<string, ThreadId | null> {
  const patch: Record<string, ThreadId | null> = {};
  for (const [threadId, leader] of Object.entries(after)) {
    if (before[threadId] !== leader) patch[threadId] = leader;
  }
  for (const threadId of Object.keys(before)) {
    if (!Object.hasOwn(after, threadId)) patch[threadId] = null;
  }
  return patch;
}

/**
 * The settings patch `change` saves over `roles` (what the tool read): a pass sets the project's
 * orchestrator entry; every changed mark is set or (`null`) removed on its own.
 */
export function roleChangePatch(roles: ThreadRoles, change: RoleChange) {
  const after = rolesAfter(roles, change);
  const subOrchestrators = marksPatch(roles.subOrchestrators, after.subOrchestrators);
  const gardeners = marksPatch(roles.gardeners, after.gardeners);
  return {
    threadRoles: {
      ...((change.role ?? "orchestrator") === "orchestrator"
        ? { orchestrators: { [change.projectId]: change.to } }
        : {}),
      ...(Object.keys(subOrchestrators).length > 0 ? { subOrchestrators } : {}),
      ...(Object.keys(gardeners).length > 0 ? { gardeners } : {}),
    },
  };
}

/** Set while `role_pass` saves: the change the save makes. Unset (`null`) for every other save. */
export const ThreadRolePassSave = Context.Reference<RoleChange | null>(
  "t3/fork/threadRolePassSave",
  { defaultValue: () => null },
);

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
  if (!sameRoles(rolesAfter(current.threadRoles, pass), next.threadRoles)) {
    return (pass.role ?? "orchestrator") === "orchestrator"
      ? "a role pass may change only its project's orchestrator and move that orchestrator's marked threads with it (a mark changed meanwhile stops it): nothing was changed."
      : `the marks under thread ${pass.from} changed before this mark was saved, or the save changes more than thread ${pass.to}'s mark: nothing was changed.`;
  }
  const targets = yield* Effect.serviceOption(ThreadRoleTargets);
  if (Option.isNone(targets)) {
    return `threadRoles.orchestrators["${pass.projectId}"] cannot be checked here (this server path cannot read threads): nothing was changed.`;
  }
  // Clearing a mark reads only the caller: a cleared thread may be deleted.
  for (const threadId of pass.role === "none" ? [pass.from] : [pass.from, pass.to]) {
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

/** Same assistant, orchestrators, sub-orchestrators and gardeners (a missing map is empty). */
function sameRoles(a: ThreadRoles, b: ThreadRoles): boolean {
  return (
    a.assistant === b.assistant &&
    samePointers(a.orchestrators, b.orchestrators) &&
    samePointers(a.subOrchestrators ?? {}, b.subOrchestrators ?? {}) &&
    samePointers(a.gardeners ?? {}, b.gardeners ?? {})
  );
}

function samePointers(
  a: Readonly<Record<string, string>>,
  b: Readonly<Record<string, string>>,
): boolean {
  const aKeys = Object.keys(a);
  if (aKeys.length !== Object.keys(b).length) return false;
  return aKeys.every((key) => Object.hasOwn(b, key) && a[key] === b[key]);
}
