import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { ProjectId, ServerSettingsError, ThreadId, type ThreadRoles } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type { ClaudeMcpProfilePlan, LineageThread } from "./claudeMcpProfile.ts";
import {
  overseerSessionNote,
  overseerWaitRefusal,
  withOverseerThreads,
} from "./overseerThreads.ts";

const PROJECT = ProjectId.make("project:a");
const OTHER = ProjectId.make("project:b");
const ME = ThreadId.make("thread:me");
const ROOT_LINEAGE = { parentThreadId: null, relationshipToParent: null, rootThreadId: ME };
const TOP: LineageThread = { id: ME, projectId: PROJECT, lineage: ROOT_LINEAGE };
const SUBAGENT: LineageThread = {
  ...TOP,
  lineage: {
    parentThreadId: ThreadId.make("thread:parent"),
    relationshipToParent: "subagent",
    rootThreadId: ThreadId.make("thread:parent"),
  },
};
const NONE: ThreadRoles = { assistant: null, orchestrators: {} };
const ASSISTANT: ThreadRoles = { assistant: ME, orchestrators: {} };
const ORCHESTRATOR: ThreadRoles = { assistant: null, orchestrators: { [PROJECT]: ME } };
const OTHER_PROJECTS: ThreadRoles = { assistant: null, orchestrators: { [OTHER]: ME } };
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
) => {
  const input = {
    ...base,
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

type Roles = ThreadRoles | "unreadable";
interface Row {
  readonly name: string;
  readonly thread?: LineageThread;
  /** `threadRoles` as the process opens, then at the call. */
  readonly opened: Roles;
  readonly now?: Roles;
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
    opened: ASSISTANT,
    tool: `${T3}t3_thread_wait`,
    input: { threadId: "t" },
    note: "assistant",
    refused: "assistant",
  },
  {
    name: "orchestrator: delegate in wait mode",
    opened: ORCHESTRATOR,
    tool: `${T3}delegate_task`,
    input: { task: "x", mode: "wait" },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "orchestrator: async delegate",
    opened: ORCHESTRATOR,
    tool: `${T3}delegate_task`,
    input: { task: "x" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator: background wait",
    opened: ORCHESTRATOR,
    tool: `${T3}t3_background_wait`,
    input: { taskIds: ["b1"] },
    note: "orchestrator",
    refused: "orchestrator",
  },
  {
    name: "orchestrator: background wait cleared (text)",
    opened: ORCHESTRATOR,
    tool: `${T3}t3_background_wait`,
    input: { taskIds: ["b1"], waiting: "false" },
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator: other tools",
    opened: ORCHESTRATOR,
    tool: `${T3}t3_thread_read`,
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "another server's tool of the same name",
    opened: ORCHESTRATOR,
    tool: "mcp__other__t3_thread_wait",
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "orchestrator of another project only",
    opened: OTHER_PROJECTS,
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "no role",
    opened: NONE,
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "a sub-agent never holds a role",
    thread: SUBAGENT,
    opened: ORCHESTRATOR,
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: null,
  },
  {
    name: "role set after the session opened: refused at once, no note",
    opened: NONE,
    now: ORCHESTRATOR,
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: null,
    refused: "orchestrator",
  },
  {
    name: "role removed after the session opened: the wait runs",
    opened: ORCHESTRATOR,
    now: NONE,
    tool: `${T3}t3_thread_wait`,
    input: {},
    note: "orchestrator",
    refused: null,
  },
  {
    name: "roles unreadable at the call: the opened role stands",
    opened: ASSISTANT,
    now: "unreadable",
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
];

describe("withOverseerThreads", () => {
  // Does the session's role follow threadRoles at open, and are T3's blocking waits refused at
  // once while the thread holds a role now (and only then)?
  it.effect.each(rows)("$name", (row) =>
    Effect.gen(function* () {
      let roles: Roles = row.opened;
      const rolesNow = Effect.suspend(() =>
        roles === "unreadable"
          ? Effect.fail(
              new ServerSettingsError({ settingsPath: "settings.json", operation: "read-file" }),
            )
          : Effect.succeed(roles),
      );
      const empty: ClaudeMcpProfilePlan = {
        name: "all",
        options: {},
        servers: "all",
        t3Tools: "all",
      };
      const plan = yield* withOverseerThreads(empty, row.thread ?? TOP, [T3], rolesNow);
      roles = row.now ?? row.opened;
      const added = yield* Effect.promise(() => firstPromptContext(plan.options));
      assert.deepStrictEqual(added, row.note === null ? [] : [overseerSessionNote(row.note)]);
      const found = yield* Effect.promise(() => decisions(plan.options, row.tool, row.input));
      const refusal =
        row.refused === null
          ? null
          : overseerWaitRefusal(
              row.refused,
              row.tool.slice(row.tool.lastIndexOf("__") + 2),
              row.input,
            );
      assert.deepStrictEqual(found, refusal === null ? [] : [`deny: ${refusal}`]);
      if (row.refused !== null) assert.include(refusal ?? "", "delegate the wait");
    }),
  );
});
