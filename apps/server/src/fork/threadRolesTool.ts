/**
 * Fork (assistant, issue 879): `t3_thread_roles` lists the `threadRoles` pointers, each marked by
 * the calm sidebar's reader rule (calmSidebarSettings.logic.ts), so the assistant finds each
 * project's orchestrator. Read only. Docs: docs/fork/assistant.md.
 */
import {
  isListedThreadLineage,
  type OrchestrationV2ThreadShell,
  ProjectId,
  ThreadId,
  type ThreadRoles,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { readCaller, unavailable } from "../mcp/threadAccess.ts";
import * as Project from "../project/ProjectService.ts";
import * as ServerSettings from "../serverSettings.ts";

/** Why a pointer gives no role now (the Settings list's marks); `null`: it does. */
export const ThreadRoleProblem = Schema.Literals([
  "missing",
  "deleted",
  "archived",
  "child",
  "moved",
]);
export type ThreadRoleProblem = typeof ThreadRoleProblem.Type;

export const ThreadRoleRow = Schema.Struct({
  role: Schema.Literals(["assistant", "orchestrator"]),
  /** The project an orchestrator pointer is for; `null` for the assistant (it has no project). */
  projectId: Schema.NullOr(ProjectId),
  /** That project's title, or `null` when this server has no such project. */
  projectTitle: Schema.NullOr(Schema.String),
  threadId: ThreadId,
  /** The thread's title, or `null` when this server has no such thread. */
  threadTitle: Schema.NullOr(Schema.String),
  problem: Schema.NullOr(ThreadRoleProblem),
});
export type ThreadRoleRow = typeof ThreadRoleRow.Type;

export const ThreadRolesToolResult = Schema.Struct({
  roles: Schema.Array(ThreadRoleRow),
  note: Schema.String,
});
export type ThreadRolesToolResult = typeof ThreadRolesToolResult.Type;

/** What the rule reads of a thread: its live shell. */
export type ThreadRoleThread = Pick<
  OrchestrationV2ThreadShell,
  "projectId" | "title" | "lineage" | "delegatedFrom" | "archivedAt" | "deletedAt"
>;

/** One pointer of the setting, in the file's order: the assistant first. */
export interface ThreadRolePointer {
  readonly role: ThreadRoleRow["role"];
  readonly projectId: ProjectId | null;
  readonly threadId: ThreadId;
}

const NOTE =
  "A row whose problem is not null holds no role now (missing, deleted, archived, a sub-agent or delegated task, or moved to another project). Only the person sets roles, in a thread's menu (Role) or Settings.";

/** The pointers `roles` holds; none for a missing value. */
export function threadRolePointers(
  roles: ThreadRoles | null | undefined,
): ReadonlyArray<ThreadRolePointer> {
  if (roles == null) return [];
  return [
    ...(roles.assistant == null
      ? []
      : [{ role: "assistant" as const, projectId: null, threadId: roles.assistant }]),
    ...Object.entries(roles.orchestrators ?? {}).map(([projectId, threadId]) => ({
      role: "orchestrator" as const,
      projectId: ProjectId.make(projectId),
      threadId,
    })),
  ];
}

/** The Settings list's order of checks, so both say the same about one pointer. */
export function threadRoleProblem(
  thread: ThreadRoleThread | null | undefined,
  projectId: ProjectId | null,
): ThreadRoleProblem | null {
  if (thread == null) return "missing";
  if (thread.deletedAt != null) return "deleted";
  if (!isListedThreadLineage(thread.lineage) || thread.delegatedFrom != null) return "child";
  if (projectId !== null && thread.projectId !== projectId) return "moved";
  if (thread.archivedAt != null) return "archived";
  return null;
}

/** One row per pointer, from the threads and project titles this server has. */
export function threadRoleRows(
  pointers: ReadonlyArray<ThreadRolePointer>,
  threads: ReadonlyMap<ThreadId, ThreadRoleThread | null>,
  projectTitles: ReadonlyMap<ProjectId, string>,
): ReadonlyArray<ThreadRoleRow> {
  return pointers.map((pointer) => {
    const thread = threads.get(pointer.threadId) ?? null;
    return {
      role: pointer.role,
      projectId: pointer.projectId,
      projectTitle:
        pointer.projectId === null ? null : (projectTitles.get(pointer.projectId) ?? null),
      threadId: pointer.threadId,
      threadTitle: thread === null || thread.deletedAt != null ? null : thread.title,
      problem: threadRoleProblem(thread, pointer.projectId),
    };
  });
}

/** The tool: this server's role pointers, each checked against its thread now. */
export const threadRolesCall = Effect.fn("fork.threadRolesCall")(function* () {
  const caller = yield* readCaller();
  const settings = yield* ServerSettings.ServerSettingsService.pipe(
    Effect.flatMap((service) => service.getSettings),
    Effect.mapError(unavailable),
  );
  const pointers = threadRolePointers(settings.threadRoles);
  const threads = new Map<ThreadId, ThreadRoleThread | null>();
  for (const { threadId } of pointers) {
    if (threads.has(threadId)) continue;
    threads.set(
      threadId,
      yield* caller.threads.getThreadShell(threadId).pipe(Effect.mapError(unavailable)),
    );
  }
  const projects = yield* Project.ProjectService;
  const projectTitles = new Map<ProjectId, string>();
  for (const { projectId } of pointers) {
    if (projectId === null || projectTitles.has(projectId)) continue;
    const project = yield* projects.getById(projectId).pipe(Effect.mapError(unavailable));
    if (Option.isSome(project)) projectTitles.set(projectId, project.value.title);
  }
  return {
    roles: threadRoleRows(pointers, threads, projectTitles),
    note: NOTE,
  } satisfies ThreadRolesToolResult;
});
