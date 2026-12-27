/**
 * Fork (calm sidebar): the `threadRoles` save check. Only pointers a save sets anew are checked.
 * Threads come from {@link ThreadRoleTargets} (threadRoleTargetsLayer.ts); this file imports no
 * orchestration code. Without that service a new pointer is refused: fail closed.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ServerSettings, ThreadRoles } from "@t3tools/contracts/settings";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Option from "effect/Option";

/** What the check needs to know about a thread. */
export interface ThreadRoleTarget {
  readonly projectId: string;
  /** False for a sub-agent or side chat (upstream's `isListedThreadLineage`). */
  readonly listed: boolean;
  /** True for a task a linked machine delegated here. */
  readonly delegated: boolean;
  /** True for a thread a linked machine paired below full access started (link fencing). */
  readonly fenced: boolean;
  readonly archived: boolean;
}

export interface ThreadRoleTargetsShape {
  /** The thread, or `null` when it does not exist or is deleted. Fails when it cannot be read. */
  readonly find: (threadId: ThreadId) => Effect.Effect<ThreadRoleTarget | null, Error>;
}

export class ThreadRoleTargets extends Context.Service<ThreadRoleTargets, ThreadRoleTargetsShape>()(
  "t3/fork/threadRoleTargets",
) {}

/** A role pointer a save sets anew. */
export type NewThreadRolePointer =
  | { readonly role: "assistant"; readonly threadId: ThreadId }
  | { readonly role: "orchestrator"; readonly projectId: string; readonly threadId: ThreadId }
  | {
      readonly role: "subOrchestrator";
      readonly threadId: ThreadId;
      readonly parentId: ThreadId;
      /** The project `parentId` is the orchestrator of in the saved value; `null`: none. */
      readonly projectId: string | null;
      /** The thread is itself an orchestrator in the saved value. */
      readonly isOrchestrator: boolean;
      /** The thread is also a gardener in the saved value. */
      readonly isGardener: boolean;
    }
  | {
      readonly role: "gardener";
      readonly threadId: ThreadId;
      readonly parentId: ThreadId;
      /** The project `parentId` is the orchestrator of in the saved value; `null`: none. */
      readonly projectId: string | null;
      /** The thread is itself an orchestrator in the saved value. */
      readonly isOrchestrator: boolean;
      /** The thread is also a sub-orchestrator in the saved value. */
      readonly isSubOrchestrator: boolean;
      /** Another gardener entry of the saved value names the same orchestrator. */
      readonly sharesOrchestrator: boolean;
    };

/** The pointers `next` sets that `current` did not hold (a removal sets none). */
export function newThreadRolePointers(
  current: ThreadRoles,
  next: ThreadRoles,
): ReadonlyArray<NewThreadRolePointer> {
  const pointers: Array<NewThreadRolePointer> = [];
  if (next.assistant !== null && next.assistant !== current.assistant) {
    pointers.push({ role: "assistant", threadId: next.assistant });
  }
  for (const [projectId, threadId] of Object.entries(next.orchestrators)) {
    const before = Object.hasOwn(current.orchestrators, projectId)
      ? current.orchestrators[projectId as keyof ThreadRoles["orchestrators"]]
      : undefined;
    if (threadId !== before) pointers.push({ role: "orchestrator", projectId, threadId });
  }
  const orchestrators = Object.entries(next.orchestrators);
  const currentSubs: Readonly<Record<string, ThreadId>> = current.subOrchestrators ?? {};
  const nextSubs: Readonly<Record<string, ThreadId>> = next.subOrchestrators ?? {};
  const currentGardeners: Readonly<Record<string, ThreadId>> = current.gardeners ?? {};
  const nextGardeners: Readonly<Record<string, ThreadId>> = next.gardeners ?? {};
  for (const [threadId, parentId] of Object.entries(nextSubs)) {
    const before = Object.hasOwn(currentSubs, threadId) ? currentSubs[threadId] : undefined;
    if (parentId === before) continue;
    pointers.push({
      role: "subOrchestrator",
      threadId: threadId as ThreadId,
      parentId,
      projectId: orchestrators.find((entry) => entry[1] === parentId)?.[0] ?? null,
      isOrchestrator: orchestrators.some((entry) => entry[1] === threadId),
      isGardener: Object.hasOwn(nextGardeners, threadId),
    });
  }
  for (const [threadId, parentId] of Object.entries(nextGardeners)) {
    const before = Object.hasOwn(currentGardeners, threadId)
      ? currentGardeners[threadId]
      : undefined;
    if (parentId === before) continue;
    pointers.push({
      role: "gardener",
      threadId: threadId as ThreadId,
      parentId,
      projectId: orchestrators.find((entry) => entry[1] === parentId)?.[0] ?? null,
      isOrchestrator: orchestrators.some((entry) => entry[1] === threadId),
      isSubOrchestrator: Object.hasOwn(nextSubs, threadId),
      sharesOrchestrator: Object.entries(nextGardeners).some(
        ([other, otherParent]) => other !== threadId && otherParent === parentId,
      ),
    });
  }
  return pointers;
}

const describe = (pointer: NewThreadRolePointer): string =>
  pointer.role === "assistant"
    ? "threadRoles.assistant"
    : pointer.role === "orchestrator"
      ? `threadRoles.orchestrators["${pointer.projectId}"]`
      : pointer.role === "subOrchestrator"
        ? `threadRoles.subOrchestrators["${pointer.threadId}"]`
        : `threadRoles.gardeners["${pointer.threadId}"]`;

/** Why a sub-orchestrator or gardener pointer is wrong before any thread is read, or `undefined`. */
function subOrchestratorShapeProblem(pointer: NewThreadRolePointer): string | undefined {
  if (pointer.role !== "subOrchestrator" && pointer.role !== "gardener") return undefined;
  const where = describe(pointer);
  if (pointer.projectId === null) {
    return `${where} names thread ${pointer.parentId} as its orchestrator, which is no project's orchestrator: pick a project orchestrator.`;
  }
  if (pointer.isOrchestrator || pointer.threadId === pointer.parentId) {
    return `${where}: thread ${pointer.threadId} is a project orchestrator itself, so it cannot also work under one.`;
  }
  if (pointer.role === "subOrchestrator" ? pointer.isGardener : pointer.isSubOrchestrator) {
    return `${where}: thread ${pointer.threadId} is both a sub-orchestrator and a gardener: a thread holds one role, so remove the other entry in the same save.`;
  }
  if (pointer.role === "gardener" && pointer.sharesOrchestrator) {
    return `${where}: another gardener already works under thread ${pointer.parentId}: a project has one gardener, so remove the old entry in the same save.`;
  }
  return undefined;
}

/** Why `target` cannot hold the role `pointer` gives it, or `undefined`. */
function threadRolePointerProblem(
  pointer: NewThreadRolePointer,
  target: ThreadRoleTarget | null,
): string | undefined {
  const where = describe(pointer);
  if (target === null) {
    return `${where} names thread ${pointer.threadId}, which does not exist or is deleted: pick a thread that exists.`;
  }
  if (!target.listed) {
    return `${where} names thread ${pointer.threadId}, which is a sub-agent or side chat: only a top-level thread can hold a role.`;
  }
  if (target.delegated) {
    return `${where} names thread ${pointer.threadId}, which is a task delegated from a linked machine: only a top-level thread can hold a role.`;
  }
  if (pointer.role === "orchestrator" && target.projectId !== pointer.projectId) {
    return `${where} names thread ${pointer.threadId}, which belongs to project ${target.projectId}: a project's orchestrator must be one of its own threads.`;
  }
  if (
    (pointer.role === "subOrchestrator" || pointer.role === "gardener") &&
    target.projectId !== pointer.projectId
  ) {
    const name = pointer.role === "gardener" ? "a gardener" : "a sub-orchestrator";
    return `${where} names thread ${pointer.threadId}, which belongs to project ${target.projectId}: ${name} must be a thread of its orchestrator's project.`;
  }
  return undefined;
}

/**
 * Why this save of `threadRoles` must be refused, or `undefined`. Reads only the threads the save
 * points at anew; a save that sets no new pointer reads nothing.
 */
export function threadRolesSaveProblem(
  current: Pick<ServerSettings, "threadRoles">,
  next: Pick<ServerSettings, "threadRoles">,
): Effect.Effect<string | undefined> {
  const pointers = newThreadRolePointers(current.threadRoles, next.threadRoles);
  if (pointers.length === 0) return Effect.undefined;
  for (const pointer of pointers) {
    const problem = subOrchestratorShapeProblem(pointer);
    if (problem !== undefined) return Effect.succeed(problem);
  }
  return Effect.gen(function* () {
    const targets = yield* Effect.serviceOption(ThreadRoleTargets);
    if (Option.isNone(targets)) {
      return `${describe(pointers[0]!)} cannot be checked here (this server path cannot read threads): set roles from the app's settings.`;
    }
    for (const pointer of pointers) {
      // `Effect.exit`, not `Effect.option`: an unexpected crash in the lookup (a defect) also gives
      // "try again" instead of failing the save as an internal error. Nothing is written either way.
      const target = yield* Effect.exit(targets.value.find(pointer.threadId));
      if (Exit.isFailure(target)) {
        return `${describe(pointer)}: thread ${pointer.threadId} could not be read, so the role was not saved: try again.`;
      }
      const problem = threadRolePointerProblem(pointer, target.value);
      if (problem !== undefined) return problem;
    }
    return undefined;
  });
}
