/**
 * Fork (issue 3229): T3's own tools for an agent whose project is set to "Only the project". They run
 * in the server, outside the agent's sandbox, so one global rule on T3's MCP server keeps each call
 * to this project's threads, tasks, pull requests and files. A tool not listed here is refused.
 */
import { ScheduledTaskId, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Schema from "effect/Schema";
// oxlint-disable-next-line t3code/no-raw-mcp-registration -- It registers no tool: it only narrows what McpHttpServer registered.
import { McpSchema, McpServer } from "effect/ai";

import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ScheduledTaskService from "../scheduledTasks/ScheduledTaskService.ts";
import * as ServerSettings from "../serverSettings.ts";
import { projectFolderLimit, resolveLimit } from "./folderLimit.ts";
import { filePlace } from "./folderLimitPaths.ts";

/** What an agent may still call. Each call's ids, files and repositories are checked too. */
const FOLDER_LIMIT_TOOLS: ReadonlySet<string> = new Set([
  "tool_search",
  // Checked again as the call it makes.
  "tool_call",
  "t3_attachment_prepare_upload",
  "t3_attachment_discard",
  "t3_thread_send_attachments",
  "t3_thread_receive_attachments",
  "t3_thread_launch",
  "create_threads",
  "delegate_task",
  "task_status",
  "task_cancel",
  "task_list",
  "orchestrator_capabilities",
  "t3_thread_list",
  "t3_thread_search",
  "t3_thread_read",
  "t3_thread_update",
  "t3_thread_send",
  "t3_thread_wait",
  "t3_thread_interrupt",
  "t3_thread_force_stop",
  "t3_thread_configure",
  "t3_thread_organize",
  "t3_thread_group",
  "t3_thread_transfer",
  "t3_thread_roles",
  "t3_pending_request",
  "t3_queue",
  "t3_submit_output",
  "t3_workflow_stop",
  "t3_background_wait",
  "schedule_task",
  "list_scheduled_tasks",
  "delete_scheduled_task",
  "run_scheduled_task_now",
  "request_secret",
  "send_to_user",
  "needs_you_step",
  "t3_preview_list",
  "t3_preview_close",
  "preview_snapshot",
  "preview_dialog",
  "preview_status",
  "preview_open",
  "preview_navigate",
  "preview_resize",
  "preview_set_appearance",
  "preview_act",
  "preview_evaluate",
  "preview_wait_for",
  "preview_recording_start",
  "preview_recording_stop",
  "html_preview",
  "html_render",
  "t3_worktree_status",
  "t3_worktree_list",
  "link_pull_request",
  "link_pull_requests",
  "unlink_pull_request",
  "unlink_pull_requests",
  "list_thread_pull_requests",
  "watch_pull_request",
  "unwatch_pull_request",
  "write_pull_request_guides",
  "read_pull_request_guide",
  "pull_request_read",
  "pull_request_list",
  "pull_request_create",
  "pull_request_update",
  "pull_request_respond",
  "pull_request_review",
  "pull_request_merge",
  "ci_logs",
  "ci_rerun",
  "list_issues",
  "read_issue",
  "create_issue",
  "comment_on_issue",
  "set_issue_state",
  "link_issue",
  "unlink_issue",
  "list_thread_issues",
  "wait_for",
  "wait_list",
  "wait_cancel",
  "lens_start",
  "lens_report",
  "lens_arm",
  "role_pass",
  "handoff_now",
  "state_now",
  "update_barrier_safe_point",
]);

/** Its web addresses name a pull request or an issue. */
const OF_A_REPOSITORY = /pull_request|issue|^ci_/;
/** Its `path` is part of a web address or of a repository, not a file here. */
const PATH_IS_NO_FILE = /^(preview_open|preview_navigate|pull_request_review)$/;

const THREAD = /^(?!review)\w*thread_?ids?$/i;
const PROJECT = /^\w*projectids?$/i;
const ENVIRONMENT = /^\w*environmentids?$/i;
const FILE = /^(path|paths|file|files|cwd|folder|directory|worktreePath|workspaceRoot)$/;

/** The JSON-RPC error a refused call gets; its message is the plain reason. */
class T3ToolOutsideProject extends Schema.Error<T3ToolOutsideProject>("T3ToolOutsideProject")({
  ...McpSchema.McpErrorBase.fields,
  _tag: Schema.tag("T3ToolOutsideProject"),
  code: Schema.tag(-32001),
}) {}

type Named = { readonly key: string; readonly value: unknown; readonly within: object };

/** Every value of a call with the key that names it; a list's items have the list's key. */
function* named(value: unknown, key = "", within: object = {}): Generator<Named> {
  if (Array.isArray(value)) for (const item of value) yield* named(item, key, within);
  else if (Predicate.isObject(value))
    for (const [name, item] of Object.entries(value)) yield* named(item, name, value);
  else if (value !== undefined) yield { key, value, within };
}

/** Whether a pull request or issue of these repositories (`host/owner/name`) is meant. */
const inRepository = (repositories: ReadonlyArray<string>, { value, within }: Named) => {
  const text = String(value).toLowerCase();
  if (!text.includes("://")) {
    const host = "host" in within && typeof within.host === "string" ? within.host : undefined;
    return repositories.some(
      (own) =>
        own.endsWith(`/${text}`) &&
        text.includes("/") &&
        (host === undefined || own.startsWith(`${host.toLowerCase()}/`)),
    );
  }
  const url = URL.canParse(text) ? new URL(text) : undefined;
  return repositories.some((own) => `${url?.host}${url?.pathname}/`.startsWith(`${own}/`));
};

/** The project a call must stay in, and what the server knows about what a call names. */
export interface LimitedProject {
  readonly projectId: string;
  readonly environmentId: Effect.Effect<string>;
  readonly projectOfThread: (id: string) => Effect.Effect<string | undefined>;
  readonly projectOfTask: (id: string) => Effect.Effect<string | undefined>;
  /** `host/owner/name`, in lower case. */
  readonly repositories: Effect.Effect<ReadonlyArray<string>>;
  /** Real folders whose files may be named; a relative path counts from the first. */
  readonly roots: Effect.Effect<ReadonlyArray<string>>;
}

/** Why this call is refused; nothing: it stays in the project. */
export const outsideProject = Effect.fn("mcpFolderLimit.outsideProject")(function* (
  project: LimitedProject,
  tool: string,
  args: unknown,
) {
  if (!FOLDER_LIMIT_TOOLS.has(tool)) return "This tool works outside the project.";
  const { projectId } = project;
  for (const entry of named(args)) {
    const { key, value } = entry;
    const text = String(value);
    if (THREAD.test(key)) {
      if ((yield* project.projectOfThread(text)) !== projectId)
        return `Thread ${text} is not in this project.`;
    } else if (PROJECT.test(key)) {
      if (value !== projectId) return `Only project ${projectId} is open here.`;
    } else if (ENVIRONMENT.test(key)) {
      if (value !== (yield* project.environmentId)) return "Other machines are closed.";
    } else if (key === "allProjects") {
      if (value !== false) return "Only this project's threads are open here.";
    } else if (key === "scheduledTaskId" || (key === "taskId" && /scheduled/.test(tool))) {
      if ((yield* project.projectOfTask(text)) !== projectId)
        return `Task ${text} is not in this project.`;
    } else if (key === "repository" || (OF_A_REPOSITORY.test(tool) && /^urls?$/.test(key))) {
      if (!inRepository(yield* project.repositories, entry))
        return `${text} is not in this project's repository.`;
    } else if (key === "url" && /^\s*file:/i.test(text)) {
      return "Open files of the project through a local web server.";
    } else if (FILE.test(key) && !PATH_IS_NO_FILE.test(tool)) {
      const roots = yield* project.roots;
      const place = yield* Effect.promise(() => filePlace(text, roots[0] ?? "", roots));
      if (place.place === "outside") return `${text} is outside the project.`;
    }
  }
  return undefined;
});

const make = Effect.gen(function* () {
  const server = yield* ServerSettings.ServerSettingsService;
  const config = yield* ServerConfig.ServerConfig;
  const environment = yield* ServerEnvironment.ServerEnvironment;
  const threads = yield* ProjectionStore.ProjectionStoreV2;
  const projects = yield* ProjectStore.ProjectStoreV2;
  const identities = yield* RepositoryIdentityResolver.RepositoryIdentityResolver;
  const tasks = yield* ScheduledTaskService.ScheduledTaskService;

  const refusalOf = Effect.fn("mcpFolderLimit.refusalOf")(function* (
    caller: ThreadId,
    tool: string,
    args: unknown,
  ) {
    if (server.folderLimitLost !== undefined && (yield* server.folderLimitLost))
      return "T3 Code cannot read its settings file.";
    const settings = yield* server.getSettings;
    const limits = Object.values(settings.projectSettingsOverrides);
    if (!limits.some((project) => project.folderLimit === "only")) return undefined;
    const thread = yield* threads.getThread(caller);
    const { projectId, runtimeMode, worktreePath } = thread;
    if (projectFolderLimit(settings, projectId) === "anywhere") return undefined;
    const project = Option.getOrUndefined(yield* projects.get(projectId));
    const cwd = worktreePath ?? project?.workspaceRoot ?? null;
    return yield* outsideProject(
      {
        projectId,
        environmentId: environment.getEnvironmentId,
        projectOfThread: (id) =>
          Effect.map(threads.findThread(ThreadId.make(id)), (found) => found?.projectId).pipe(
            Effect.orDie,
          ),
        projectOfTask: (id) =>
          Effect.map(tasks.find(ScheduledTaskId.make(id)), (found) => found?.projectId).pipe(
            Effect.orDie,
          ),
        repositories: Effect.gen(function* () {
          const identity = cwd === null ? null : yield* identities.resolve(cwd);
          const keys = [identity?.canonicalKey, identity?.origin?.canonicalKey];
          return keys.flatMap((key) => (key === undefined ? [] : [key.toLowerCase()]));
        }).pipe(Effect.orDie),
        roots: Effect.promise(async () => {
          const limit = await resolveLimit({ runtimeMode, cwd }, projectId, config);
          return limit.scratch === undefined ? limit.roots : [...limit.roots, limit.scratch];
        }),
      },
      tool,
      args,
    );
  });

  const rule: McpServer.middleware.Fn<never, McpSchema.McpErrorBase, never> = Effect.fn(
    "mcpFolderLimit.rule",
  )(function* (effect, call) {
    if (call.method !== "tools/call") return yield* effect;
    const scope = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
    const thread = Option.getOrUndefined(scope)?.thread;
    if (thread === undefined) return yield* effect;
    const args = Predicate.hasProperty(call.payload, "arguments")
      ? call.payload.arguments
      : undefined;
    const reason = yield* refusalOf(thread.threadId, call.target, args).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("could not check a T3 tool call against the folder limit", cause).pipe(
          Effect.as("T3 Code could not check this call."),
        ),
      ),
    );
    if (reason === undefined) return yield* effect;
    return yield* new T3ToolOutsideProject({
      message: `T3 refused "${call.target}": this project is set to "Only the project". ${reason} Do not try another way; tell the user what you needed.`,
    });
  });
  return rule;
});

export const layer = McpServer.middleware(make, { global: true });
