import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ServerSettingsError } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import type { ClaudeMcpProfilePlan, LineageThread } from "./claudeMcpProfile.ts";
import * as McpT3ToolRule from "./mcpT3ToolRule.ts";
import * as T3ToolSets from "./mcpT3ToolSets.ts";
import { overseerThreadsContents, refuseOverseerWait } from "./overseerProviders.ts";
import {
  keepOpenedRole,
  overseerSessionNote,
  type OverseerSettings,
  overseerWaitRefusal,
  THREAD_ROLE_ENV,
  threadRoleEnv,
  withOverseerThreads,
} from "./overseerThreads.ts";

const PROJECT = ProjectId.make("project:a");
const OTHER = ProjectId.make("project:b");
type Kind =
  | "none"
  | "assistant"
  | "assistantOff"
  | "orchestrator"
  | "otherProject"
  | "unreadable"
  | "throws";
const roles = (
  threadRoles: OverseerSettings["threadRoles"],
  enabled = true,
): Effect.Effect<OverseerSettings> => Effect.succeed({ threadRoles, assistant: { enabled } });
/** The settings with the roles of the thread `me`, or a read that fails or throws. */
const settingsFor = (
  kind: Kind,
  me: ThreadId,
): Effect.Effect<OverseerSettings, ServerSettingsError> => {
  switch (kind) {
    case "none":
      return roles({ assistant: null, orchestrators: {} });
    case "assistant":
      return roles({ assistant: me, orchestrators: {} });
    case "assistantOff":
      return roles({ assistant: me, orchestrators: {} }, false);
    case "orchestrator":
      return roles({ assistant: null, orchestrators: { [PROJECT]: me } });
    case "otherProject":
      return roles({ assistant: null, orchestrators: { [OTHER]: me } });
    case "unreadable":
      return Effect.fail(
        new ServerSettingsError({ settingsPath: "settings.json", operation: "read-file" }),
      );
    case "throws":
      return Effect.die(new Error("settings service threw"));
  }
};
const PARENT = ThreadId.make("thread:parent");
const T3 = "mcp__t3-code__";
const signal = { signal: new AbortController().signal };
const base = { session_id: "session", transcript_path: "/dev/null", cwd: "/repo" };

/** What the plan's UserPromptSubmit hooks add to the first prompt. */
const firstPromptContext = async (options: ClaudeMcpProfilePlan["options"]) => {
  const input = { ...base, hook_event_name: "UserPromptSubmit", prompt: "hi" } as HookInput;
  const added: Array<unknown> = [];
  for (const matcher of options.hooks?.UserPromptSubmit ?? []) {
    for (const hook of matcher.hooks) {
      const answer = (await hook(input, undefined, signal)) as {
        hookSpecificOutput?: { additionalContext?: unknown };
      };
      added.push(answer.hookSpecificOutput?.additionalContext);
    }
  }
  return added;
};

/** The PreToolUse decisions on one call, each matcher read as Claude Code reads it. */
const decisions = async (
  options: ClaudeMcpProfilePlan["options"],
  tool: string,
  toolInput: unknown,
  nativeSubagent: boolean,
) => {
  const input = {
    ...base,
    ...(nativeSubagent ? { agent_id: "agent" } : {}),
    hook_event_name: "PreToolUse",
    tool_name: tool,
    tool_input: toolInput,
    tool_use_id: "call",
  } as HookInput;
  const found: Array<string> = [];
  for (const matcher of options.hooks?.PreToolUse ?? []) {
    if (matcher.matcher !== undefined && !new RegExp(matcher.matcher).test(tool)) continue;
    for (const hook of matcher.hooks) {
      const answer = (await hook(input, "call", signal)) as {
        hookSpecificOutput?: { permissionDecision?: string; permissionDecisionReason?: string };
      };
      const output = answer.hookSpecificOutput;
      if (output?.permissionDecision !== undefined) {
        found.push(`${output.permissionDecision}: ${output.permissionDecisionReason}`);
      }
    }
  }
  return found;
};

interface Row {
  readonly name: string;
  readonly subagent?: true;
  /** The call comes from a native sub-agent inside the thread's own Claude process. */
  readonly native?: true;
  /** A plan made for the thread earlier (the role this server last read for it). */
  readonly earlier?: Kind;
  /** `threadRoles` as the process opens, then at the call. */
  readonly opened: Kind;
  readonly now?: Kind;
  readonly tool: string;
  readonly input?: unknown;
  /** The role the session is told it opened with, if any. */
  readonly note: "assistant" | "orchestrator" | null;
  /** The refusal's role, or `null` when the call goes on. */
  readonly refused: "assistant" | "orchestrator" | null;
}

const rows: ReadonlyArray<Row> = [
  {
    name: "assistant: thread wait",
    opened: "assistant",
    tool: `${T3}t3_thread_wait`,
    input: { threadId: "t" },
    note: "assistant",
    refused: "assistant",
  },
  {
    name: "orchestrator: delegate in wait mode",
    opened: "orchestrator",
    tool: `${T3}delegate_task`,
    input: { task: "x", mode: "wait" },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "orchestrator: async delegate",
    opened: "orchestrator",
    tool: `${T3}delegate_task`,
    input: { task: "x" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator: background wait",
    opened: "orchestrator",
    tool: `${T3}t3_background_wait`,
    input: { taskIds: ["b1"] },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "orchestrator: background wait cleared (text)",
    opened: "orchestrator",
    tool: `${T3}t3_background_wait`,
    input: { taskIds: ["b1"], waiting: "false" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator: other tools",
    opened: "orchestrator",
    tool: `${T3}t3_thread_read`,
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "another server's tool of the same name",
    opened: "orchestrator",
    tool: "mcp__other__t3_thread_wait",
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator of another project only",
    opened: "otherProject",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "no role",
    opened: "none",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "a sub-agent never holds a role",
    subagent: true,
    opened: "orchestrator",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "role set after the session opened: refused at once, no note",
    opened: "none",
    now: "orchestrator",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: "orchestrator",
  },
  {
    name: "role removed after the session opened: the wait runs",
    opened: "orchestrator",
    now: "none",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator: a PR watch held until the merge",
    opened: "orchestrator",
    tool: `${T3}watch_pull_request`,
    input: { number: 1, until: "merged" },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "orchestrator: a PR watch until its checks",
    opened: "orchestrator",
    tool: `${T3}watch_pull_request`,
    input: { number: 1, until: "checks" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "native sub-agent: a thread wait holds only itself",
    native: true,
    opened: "orchestrator",
    tool: `${T3}t3_thread_wait`,
    input: { threadId: "t" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "native sub-agent: a delegate in wait mode holds only itself",
    native: true,
    opened: "orchestrator",
    tool: `${T3}delegate_task`,
    input: { task: "x", mode: "wait" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "native sub-agent: a background wait holds the overseer's thread",
    native: true,
    opened: "orchestrator",
    tool: `${T3}t3_background_wait`,
    input: { taskIds: ["b1"] },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "native sub-agent: a PR watch until the merge holds the overseer's thread",
    native: true,
    opened: "orchestrator",
    tool: `${T3}watch_pull_request`,
    input: { number: 1, until: "merged" },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "the assistant is switched off: its thread holds no role",
    opened: "assistantOff",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "a role read that throws at the call: the opened role stands",
    opened: "assistant",
    now: "throws",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: "assistant",
    refused: "assistant",
  },
  {
    name: "roles unreadable at open: no role",
    opened: "unreadable",
    now: "unreadable",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "roles unreadable at open: the role last read for the thread stands",
    earlier: "orchestrator",
    opened: "unreadable",
    now: "unreadable",
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: "orchestrator",
    refused: "orchestrator",
  },
];

describe("withOverseerThreads", () => {
  // Do the session's note and env marker follow threadRoles at open (or the role last read, when
  // the roles cannot be read then), and are T3's blocking waits refused at once while the thread
  // holds a role now?
  it.effect.each(rows)("$name", (row) =>
    Effect.gen(function* () {
      const me = ThreadId.make(`thread:${row.name}`);
      const top: LineageThread = {
        id: me,
        projectId: PROJECT,
        lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: me },
      };
      const thread: LineageThread =
        row.subagent === true
          ? {
              ...top,
              lineage: {
                parentThreadId: PARENT,
                relationshipToParent: "subagent",
                rootThreadId: PARENT,
              },
            }
          : top;
      let kind: Kind = row.earlier ?? row.opened;
      const settingsNow = Effect.suspend(() => settingsFor(kind, me));
      const empty: ClaudeMcpProfilePlan = {
        name: "all",
        options: {},
        servers: "all",
        t3Tools: "all",
      };
      if (row.earlier !== undefined) yield* withOverseerThreads(empty, thread, [T3], settingsNow);
      kind = row.opened;
      const plan = yield* withOverseerThreads(empty, thread, [T3], settingsNow);
      kind = row.now ?? row.opened;
      const added = yield* Effect.promise(() => firstPromptContext(plan.options));
      assert.deepStrictEqual(added, row.note === null ? [] : [overseerSessionNote(row.note)]);
      // The process opens with the plan: its env marker is the role at open, never a later one.
      keepOpenedRole(me, plan.overseer);
      assert.deepStrictEqual(threadRoleEnv(me), {
        [THREAD_ROLE_ENV]: row.note === null ? undefined : "overseer",
      });
      const found = yield* Effect.promise(() =>
        decisions(plan.options, row.tool, row.input, row.native === true),
      );
      const refusal =
        row.refused === null
          ? null
          : overseerWaitRefusal(
              row.refused,
              row.tool.slice(row.tool.lastIndexOf("__") + 2),
              row.input,
            );
      assert.deepStrictEqual(found, refusal === null ? [] : [`deny: ${refusal}`]);
    }),
  );
});

describe("overseer threads on other providers (issue 1510 S4)", () => {
  const ME = ThreadId.make("thread:me");
  const HELPER = ThreadId.make("thread:helper");
  const OFF = ThreadId.make("thread:assistant-off");

  // Does the file name the threads holding a role now, and only their Codex sessions?
  it("the overseer threads file follows threadRoles and keeps only role threads' sessions", () => {
    const sessions = new Map([
      ["codex-me", ME],
      ["codex-helper", HELPER],
      ["codex-off", OFF],
    ]);
    const contents = overseerThreadsContents(
      {
        threadRoles: { assistant: OFF, orchestrators: { [PROJECT]: ME } },
        assistant: { enabled: false },
      } as never,
      sessions,
      42,
    );
    assert.deepStrictEqual(contents, {
      version: 1,
      pid: 42,
      threads: { [ME]: "orchestrator" },
      sessions: { "codex-me": ME },
      notes: { orchestrator: overseerSessionNote("orchestrator") },
    });
    assert.deepStrictEqual(overseerThreadsContents(null, sessions, 42).threads, {});
  });

  // Is a blocking T3 call of a role thread refused at the call on Codex, and left to the
  // session hook on Claude (which tells its sub-agents apart)?
  it.effect.each([
    { name: "codex orchestrator: refused", driver: "codex", me: ME, refused: true },
    {
      name: "claude orchestrator: its hook decides",
      driver: "claudeAgent",
      me: ME,
      refused: false,
    },
    { name: "codex thread without a role", driver: "codex", me: HELPER, refused: false },
  ])("$name", ({ driver, me, refused }) =>
    Effect.gen(function* () {
      const instanceId = ProviderInstanceId.make(`instance-${driver}`);
      const caller = { threadId: me, providerSessionId: "s", providerInstanceId: instanceId };
      const exit = yield* refuseOverseerWait(caller, "t3_thread_wait", { threadId: HELPER }).pipe(
        Effect.exit,
        Effect.provide(
          Layer.mergeAll(
            ServerSettingsService.layerTest({
              threadRoles: { assistant: null, orchestrators: { [PROJECT]: ME } },
            }),
            Layer.succeed(ProviderInstanceRegistry.ProviderInstanceRegistry, {
              getInstance: () => Effect.succeed({ driverKind: driver } as never),
            } as never),
          ),
        ),
      );
      assert.strictEqual(exit._tag === "Failure", refused);
    }),
  );

  // Is a watch held until the merge refused at T3's MCP server for a role thread on Codex, while
  // a watch until the checks, a Claude thread (its hook decides) and a thread without a role pass?
  it.effect.each([
    { name: "codex orchestrator, until merged: refused", driver: "codex", me: ME, until: "merged" },
    { name: "codex orchestrator, until checks", driver: "codex", me: ME, until: "checks" },
    { name: "claude orchestrator, until merged", driver: "claudeAgent", me: ME, until: "merged" },
    {
      name: "codex thread without a role, until merged",
      driver: "codex",
      me: HELPER,
      until: "merged",
    },
  ])("watch_pull_request at the MCP rule: $name", ({ name, driver, me, until }) =>
    Effect.gen(function* () {
      T3ToolSets.__testing.clear();
      const all: T3ToolSets.T3ToolSet = { _tag: "Groups", name: "all", groups: "all" };
      T3ToolSets.fixT3ToolSet(me, all, T3ToolSets.nextT3ToolSetTurn());
      const visible = yield* McpT3ToolRule.__testing.makeVisible;
      const exit = yield* visible({
        method: "tools/call",
        target: "watch_pull_request",
        payload: { name: "watch_pull_request", arguments: { number: 7, until } },
      } as never).pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, {
          thread: {
            threadId: me,
            providerSessionId: "s",
            providerInstanceId: ProviderInstanceId.make(`instance-${driver}`),
          },
        } as never),
        Effect.exit,
      );
      const refused = name.endsWith("refused");
      assert.strictEqual(exit._tag === "Failure", refused);
      if (exit._tag === "Failure") assert.include(String(exit.cause), 'until: "checks"');
    }).pipe(
      Effect.provide(
        Layer.mergeAll(
          ServerSettingsService.layerTest({
            threadRoles: { assistant: null, orchestrators: { [PROJECT]: ME } },
          }),
          Layer.succeed(ProviderInstanceRegistry.ProviderInstanceRegistry, {
            getInstance: () => Effect.succeed({ driverKind: driver } as never),
          } as never),
        ),
      ),
    ),
  );
});
