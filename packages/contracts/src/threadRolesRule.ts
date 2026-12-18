/**
 * Fork (calm sidebar): the role rule, whether a thread holds the role its `threadRoles` pointer
 * (threadRoles.ts) gives. Apart from the pointers because it reads orchestrationV2.ts: settings
 * modules may not import it (see forkContracts.ts). Docs: docs/fork/README.md.
 */
import * as Schema from "effect/Schema";

import { isListedThreadLineage, type OrchestrationV2AppThreadLineage } from "./orchestrationV2.ts";

/** Why a pointer gives no role now; `null` (from {@link threadRoleProblem}): it does. */
export const ThreadRoleProblem = Schema.Literals([
  "missing",
  "deleted",
  "archived",
  "child",
  "moved",
]);
export type ThreadRoleProblem = typeof ThreadRoleProblem.Type;

/** What the role rule reads of a thread: a live shell (dates) or a client row (text) both fit. */
export interface ThreadRoleSubject {
  readonly projectId: string;
  readonly lineage: OrchestrationV2AppThreadLineage;
  readonly delegatedFrom?: unknown;
  readonly archivedAt?: unknown;
  readonly deletedAt?: unknown;
}

/**
 * Whether `thread` holds the role its pointer gives (`projectId`: an orchestrator's project, `null`
 * for the assistant): the one rule of the calm sidebar, its Settings list and `t3_thread_roles`.
 * One mark per pointer, checked in this order; archive only pauses a role. `null`: it holds it.
 */
export function threadRoleProblem(
  thread: ThreadRoleSubject | null | undefined,
  projectId: string | null,
): ThreadRoleProblem | null {
  if (thread == null) return "missing";
  if (thread.deletedAt != null) return "deleted";
  if (!isListedThreadLineage(thread.lineage) || thread.delegatedFrom != null) return "child";
  if (projectId !== null && thread.projectId !== projectId) return "moved";
  if (thread.archivedAt != null) return "archived";
  return null;
}

/** The title a role list shows for a pointer's thread: none for a missing or deleted thread. */
export function threadRoleTitle(
  thread: (ThreadRoleSubject & { readonly title: string }) | null | undefined,
): string | null {
  return thread == null || thread.deletedAt != null ? null : thread.title;
}
