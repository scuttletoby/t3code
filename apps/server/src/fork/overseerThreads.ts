/**
 * Fork: overseer threads. A thread holding a role now (`roleHeldBy`) never blocks on T3's waits; its
 * Claude session is told the role it opened with. The roles are the server's: these hooks run in
 * the server, not in the session.
 */
import type { HookCallbackMatcher } from "@anthropic-ai/claude-agent-sdk";
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ServerSettingsError, ThreadRoles } from "@t3tools/contracts/settings";
import * as Cause from "effect/Cause";
import * as Effect from "effect/Effect";

import { firstPromptContextHooks } from "./claudeBackgroundAgents.ts";
import type { ClaudeMcpProfilePlan, LineageThread } from "./claudeMcpProfile.ts";
import { MAX_T3_TOOL_SETS } from "./mcpT3ToolSets.ts";
import { roleHeldBy, type RoleQuestionRole } from "./roleQuestion.ts";

/** The settings a role is read from: who holds one, and whether the assistant is on at all. */
export interface OverseerSettings {
  readonly threadRoles: ThreadRoles;
  readonly assistant: { readonly enabled: boolean };
}

/** The env marker of a Claude process opened by a thread holding a role; agent-guards reads it. */
export const THREAD_ROLE_ENV = "T3CODE_THREAD_ROLE";

/** The threads whose live Claude process opened holding a role (bounded like the T3 tool sets). */
const openedOverseers = new Set<ThreadId>();

/** Records the role the thread's new process opens with; called as its options are read. */
export const keepOpenedRole = (threadId: ThreadId, role: RoleQuestionRole | undefined) => {
  openedOverseers.delete(threadId);
  if (role === undefined) return;
  openedOverseers.add(threadId);
  for (const oldest of openedOverseers) {
    if (openedOverseers.size <= MAX_T3_TOOL_SETS) break;
    openedOverseers.delete(oldest);
  }
};

/**
 * The marker for the env of the thread's opening process: `overseer`, or unset, so a server that
 * inherited the marker never passes it to a thread without a role.
 */
export const threadRoleEnv = (threadId: ThreadId): Record<string, string | undefined> => ({
  [THREAD_ROLE_ENV]: openedOverseers.has(threadId) ? "overseer" : undefined,
});

/** T3's tools that can hold a turn, and what an overseer does instead of each. */
const INSTEAD = {
  t3_thread_wait:
    "For a task you delegated, end your turn: its completion wakes you. For another thread, read it once with `t3_thread_read`, or delegate the wait to a child (`delegate_task`) and end your turn.",
  delegate_task:
    'Call `delegate_task` again without `mode: "wait"` (the default is "async"): its completion wakes this thread.',
  t3_background_wait:
    "End your turn: the task's notification wakes this thread without the mark. In a sub-agent, run the command in the foreground instead.",
  watch_pull_request:
    'Watch it with `until: "checks"` and end your turn: the watch stays on after the checks and still wakes this thread on the merge or close. `until` only sets how long the thread stays Working.',
} as const;
type WaitTool = keyof typeof INSTEAD;
/**
 * The waits that hold only their caller. A native sub-agent shares the overseer's process and MCP
 * session but has its own run, so it may use these; the other two act on the overseer's thread.
 */
const HOLDS_ONLY_CALLER: ReadonlySet<string> = new Set<WaitTool>([
  "t3_thread_wait",
  "delegate_task",
]);
const isWaitTool = (tool: string): tool is WaitTool => Object.hasOwn(INSTEAD, tool);

const ROLE_NAMES: Record<RoleQuestionRole, string> = {
  assistant: "the assistant",
  orchestrator: "this project's orchestrator",
};

/** The context a session that opens holding `role` gets with its first prompt. */
export const overseerSessionNote = (role: RoleQuestionRole) =>
  `T3 role for this session: this thread is ${ROLE_NAMES[role]}, an overseer (set by T3 from its thread roles when this session started). Read results, decide, delegate or queue work, and reply. Never run long work yourself (builds, test runs, installs, long waits, history digging, big edits): delegate it to a child or a sub-orchestrator. When a child start is refused for usage or reserve, re-route it to a listed available provider or queue it for the reset; never do that work inline (only a one-line edit without tests is allowed). T3's blocking waits return at once here.`;

/**
 * The role `threadId` holds by the pointers in `roles`, or `null`. Read by the pointer alone: the
 * file and the MCP check have only the thread id. A pointer to an archived or deleted thread names
 * a thread that runs no session, so it changes nothing.
 */
export function roleByPointer(
  roles: ThreadRoles | null | undefined,
  threadId: ThreadId,
  assistantEnabled: boolean,
): RoleQuestionRole | null {
  if (roles == null) return null;
  if (assistantEnabled && roles.assistant === threadId) return "assistant";
  return Object.values(roles.orchestrators ?? {}).includes(threadId) ? "orchestrator" : null;
}

/**
 * The refusal of a T3 tool call (`tool`: its name without the server prefix) from a thread holding
 * `role`, or `null` when the call does not hold the turn. Some providers send booleans as text.
 */
export function overseerWaitRefusal(
  role: RoleQuestionRole,
  tool: string,
  input: unknown,
): string | null {
  if (!isWaitTool(tool)) return null;
  const fields: Readonly<Record<string, unknown>> =
    typeof input === "object" && input !== null ? (input as Record<string, unknown>) : {};
  if (tool === "delegate_task" && fields.mode !== "wait") return null;
  // A watch ends the turn; only one held until the merge keeps the thread Working for days.
  if (tool === "watch_pull_request" && fields.until !== "merged") return null;
  if (tool === "t3_background_wait" && (fields.waiting === false || fields.waiting === "false")) {
    return null;
  }
  return `T3 refused this call: this thread is ${ROLE_NAMES[role]}, an overseer, and never blocks on a wait. ${INSTEAD[tool]}`;
}

/**
 * The role each thread was last read to hold, bounded like the T3 tool sets: what a process opens
 * with when the roles cannot be read then, so a failed read never turns the guards off.
 */
const lastRoles = new Map<ThreadId, RoleQuestionRole | null>();

const rememberRole = (threadId: ThreadId, role: RoleQuestionRole | null) => {
  lastRoles.delete(threadId);
  lastRoles.set(threadId, role);
  for (const oldest of lastRoles.keys()) {
    if (lastRoles.size <= MAX_T3_TOOL_SETS) break;
    lastRoles.delete(oldest);
  }
};

/** Refuses a blocking T3 call while the thread holds a role now; any other call goes on. */
const waitGuard = (
  t3ToolPrefixes: ReadonlyArray<string>,
  roleNow: Effect.Effect<RoleQuestionRole | null>,
): HookCallbackMatcher => ({
  matcher: `^mcp__.+__(${Object.keys(INSTEAD).join("|")})$`,
  hooks: [
    async (input) => {
      if (input.hook_event_name !== "PreToolUse") return {};
      const prefix = t3ToolPrefixes.find((candidate) => input.tool_name.startsWith(candidate));
      if (prefix === undefined) return {};
      const tool = input.tool_name.slice(prefix.length);
      if (typeof input.agent_id === "string" && HOLDS_ONLY_CALLER.has(tool)) return {};
      const role = await Effect.runPromise(roleNow);
      const refusal = role === null ? null : overseerWaitRefusal(role, tool, input.tool_input);
      if (refusal === null) return {};
      return {
        hookSpecificOutput: {
          hookEventName: "PreToolUse" as const,
          permissionDecision: "deny" as const,
          permissionDecisionReason: refusal,
        },
      };
    },
  ],
});

/**
 * The plan with the overseer hooks, for a session with T3's tools (`t3ToolPrefixes`: each T3
 * server's `mcp__<name>__`); without them there is nothing to refuse and the plan is unchanged.
 * `settingsNow` reads the server's settings (`null`: none here).
 */
export const withOverseerThreads = Effect.fnUntraced(function* (
  plan: ClaudeMcpProfilePlan,
  thread: LineageThread,
  t3ToolPrefixes: ReadonlyArray<string>,
  settingsNow: Effect.Effect<OverseerSettings | null, ServerSettingsError>,
) {
  if (t3ToolPrefixes.length === 0) return plan;
  const readRole = settingsNow.pipe(
    Effect.map((settings) =>
      roleHeldBy(settings?.threadRoles, thread, settings?.assistant.enabled),
    ),
    Effect.tap((role) => Effect.sync(() => rememberRole(thread.id, role))),
  );
  // Read again once; then the role last read for the thread, so a failed read keeps its guards.
  const opened = yield* readRole.pipe(
    Effect.retry({ times: 1 }),
    Effect.catchCause((cause) => {
      const last = lastRoles.get(thread.id) ?? null;
      return Effect.logError(
        "Overseer threads: thread roles not read; a session opened for this turn gets the role last read for the thread, a running one keeps its own",
        { threadId: thread.id, role: last, cause: Cause.pretty(cause) },
      ).pipe(Effect.as(last));
    }),
  );
  // A failed read or a defect at a call keeps the role the process opened with.
  const roleNow = readRole.pipe(Effect.catchCause(() => Effect.succeed(opened)));
  const hooks = plan.options.hooks;
  const note = opened === null ? undefined : firstPromptContextHooks(overseerSessionNote(opened));
  return {
    ...plan,
    ...(opened === null ? {} : { overseer: opened }),
    options: {
      ...plan.options,
      hooks: {
        ...hooks,
        PreToolUse: [...(hooks?.PreToolUse ?? []), waitGuard(t3ToolPrefixes, roleNow)],
        ...(note === undefined
          ? {}
          : {
              UserPromptSubmit: [...(hooks?.UserPromptSubmit ?? []), note.onPrompt],
              PreCompact: [...(hooks?.PreCompact ?? []), note.onCompact],
            }),
      },
    },
  } satisfies ClaudeMcpProfilePlan;
});
