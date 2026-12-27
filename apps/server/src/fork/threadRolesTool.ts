/**
 * Fork (assistant, issue 879): `t3_thread_roles` lists the `threadRoles` pointers, each marked by
 * the contracts threadRolesRule.ts rule, and an orchestrator thread that names no effort (issue 876).
 * A sub-orchestrator mark is listed too (issue 2714): the one link from it to its orchestrator.
 * Read only. Docs: docs/fork/assistant.md.
 */
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ThreadRoleProblem, threadRoleProblem, threadRoleTitle } from "@t3tools/contracts/rpc";
import { type ServerProvider } from "@t3tools/contracts/server";
import { type ThreadRoles } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { readCaller, unavailable } from "../mcp/threadAccess.ts";
import * as Project from "../project/ProjectService.ts";
import * as ServerSettings from "../serverSettings.ts";
import { currentProviders } from "./modelPolicyCheck.ts";
import { orchestratorEffortProblem } from "./orchestratorEffort.ts";

export const ThreadRoleRow = Schema.Struct({
  role: Schema.Literals(["assistant", "orchestrator", "subOrchestrator"]),
  /**
   * The project an orchestrator pointer is for, or a sub-orchestrator's orchestrator's; `null` for
   * the assistant (it has no project) and a sub-orchestrator whose orchestrator leads none.
   */
  projectId: Schema.NullOr(ProjectId),
  /** That project's title, or `null` when this server has no such project. */
  projectTitle: Schema.NullOr(Schema.String),
  threadId: ThreadId,
  /** The thread's title, or `null` when this server has no such thread. */
  threadTitle: Schema.NullOr(Schema.String),
  problem: Schema.NullOr(ThreadRoleProblem),
  /**
   * For an orchestrator that holds its role: why its thread leaves its effort to the provider
   * (issue 876), else `null`. Always `null` for the assistant and for a row with a problem.
   */
  modelProblem: Schema.NullOr(Schema.String),
  /** A sub-orchestrator's orchestrator thread (`role_pass` marks it); absent on other rows. */
  orchestratorThreadId: Schema.optionalKey(ThreadId),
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
  | "projectId"
  | "title"
  | "lineage"
  | "delegatedFrom"
  | "archivedAt"
  | "deletedAt"
  | "modelSelection"
>;

/** One pointer of the setting, in the file's order: the assistant first. */
export interface ThreadRolePointer {
  readonly role: ThreadRoleRow["role"];
  readonly projectId: ProjectId | null;
  readonly threadId: ThreadId;
  /** A sub-orchestrator's orchestrator thread. */
  readonly orchestratorThreadId?: ThreadId;
}

const NOTE =
  "A row whose problem is not null holds no role now (missing, deleted, archived, a sub-agent or delegated task, or moved to another project; a subOrchestrator row also when the thread it names no longer leads a project). The person sets the assistant and orchestrators, in a thread's menu (Role) or Settings; an orchestrator marks a top thread of its project as its sub-orchestrator with role_pass, which links that thread's cards and back button to it. An orchestrator row whose modelProblem is not null runs at its provider's default effort: orchestrators always name an effort, so tell the person to pick one in that thread's model picker.";

/** The pointers `roles` holds; none for a missing value. Omits the assistant while disabled. */
export function threadRolePointers(
  roles: ThreadRoles | null | undefined,
  assistantEnabled = true,
): ReadonlyArray<ThreadRolePointer> {
  if (roles == null) return [];
  return [
    ...(!assistantEnabled || roles.assistant == null
      ? []
      : [{ role: "assistant" as const, projectId: null, threadId: roles.assistant }]),
    ...Object.entries(roles.orchestrators ?? {}).map(([projectId, threadId]) => ({
      role: "orchestrator" as const,
      projectId: ProjectId.make(projectId),
      threadId,
    })),
    ...Object.entries(roles.subOrchestrators ?? {}).map(([threadId, orchestratorThreadId]) => ({
      role: "subOrchestrator" as const,
      projectId:
        Object.entries(roles.orchestrators ?? {})
          .filter(([, lead]) => lead === orchestratorThreadId)
          .map(([projectId]) => ProjectId.make(projectId))[0] ?? null,
      threadId: ThreadId.make(threadId),
      orchestratorThreadId,
    })),
  ];
}

/**
 * One row per pointer, from the threads, project titles and providers this server has (no
 * providers: no orchestrator's effort can be read, so none is reported).
 */
export function threadRoleRows(
  pointers: ReadonlyArray<ThreadRolePointer>,
  threads: ReadonlyMap<ThreadId, ThreadRoleThread | null>,
  projectTitles: ReadonlyMap<ProjectId, string>,
  providers: ReadonlyArray<ServerProvider> = [],
): ReadonlyArray<ThreadRoleRow> {
  return pointers.map((pointer) => {
    const thread = threads.get(pointer.threadId) ?? null;
    const leaderless = pointer.role === "subOrchestrator" && pointer.projectId === null;
    const problem =
      leaderless && thread !== null ? "moved" : threadRoleProblem(thread, pointer.projectId);
    return {
      role: pointer.role,
      projectId: pointer.projectId,
      projectTitle:
        pointer.projectId === null ? null : (projectTitles.get(pointer.projectId) ?? null),
      threadId: pointer.threadId,
      threadTitle: threadRoleTitle(thread),
      problem,
      modelProblem:
        pointer.role === "orchestrator" && problem === null && thread !== null
          ? orchestratorEffortProblem(providers, thread.modelSelection)
          : null,
      ...(pointer.orchestratorThreadId === undefined
        ? {}
        : { orchestratorThreadId: pointer.orchestratorThreadId }),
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
  const pointers = threadRolePointers(settings.threadRoles, settings.assistant.enabled);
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
  const providers = pointers.some((pointer) => pointer.role === "orchestrator")
    ? yield* currentProviders
    : [];
  return {
    roles: threadRoleRows(pointers, threads, projectTitles, providers),
    note: NOTE,
  } satisfies ThreadRolesToolResult;
});
