/**
 * Fork: Claude orchestrators start long native sub-agents in the background; their completion wakes
 * the thread (a UserPromptSubmit hook: Claude Code drops SessionStart context). A delegated child
 * keeps upstream's foreground-only rule, enforced by a PreToolUse refusal: its woken run never
 * reports to its parent (issue 1050).
 */ import type { HookCallbackMatcher } from "@anthropic-ai/claude-agent-sdk";
import { isDelegatedAppThread } from "@t3tools/contracts/orchestrationV2";

import { CLAUDE_AGENT_TOOLS } from "./claudeAgentModelPolicy.ts";

import type { ClaudeMcpProfilePlan, LineageThread } from "./claudeMcpProfile.ts";

/** Upstream's words this guidance replaces, quoted in it; a test checks upstream still has them. */
export const REPLACED_ORCHESTRATION_TEXT = [
  "(Claude `Agent`, `run_in_background:false`;",
  "Background agent: `delegate_task`, never a background `Agent`.",
] as const;

export const CLAUDE_BACKGROUND_AGENT_GUIDANCE = `T3 fork, replacing "${REPLACED_ORCHESTRATION_TEXT[0]}" and "${REPLACED_ORCHESTRATION_TEXT[1]}" in the T3 Code orchestration Subagents line: start a native \`Agent\` child that may take more than a few minutes with \`run_in_background:true\`. T3 wakes this thread with its result when it finishes, even after your turn ends, so keep working or end your turn instead of waiting; don't poll it, sleep, or call \`t3_background_wait\` for it. Use \`run_in_background:false\` only for a short child whose result your very next step needs. A child on another provider, with user-asked settings, or in its own checkout still goes through \`delegate_task\`.`;

/**
 * Hooks that add `text` to a session's first prompt in this Claude process, and again to the first
 * prompt after a compaction (which may summarise it away), so it does not pile up in a long thread.
 * One set per plan: the adapter reads a plan's options only to open a new process, so each process
 * (a resume or a rollback to an earlier turn opens one) starts with nothing added yet.
 */
export const firstPromptContextHooks = (text: string) => {
  const guided = new Set<string>();
  const onPrompt: HookCallbackMatcher = {
    hooks: [
      async (input) => {
        if (guided.has(input.session_id)) return {};
        guided.add(input.session_id);
        return {
          hookSpecificOutput: {
            hookEventName: "UserPromptSubmit" as const,
            additionalContext: text,
          },
        };
      },
    ],
  };
  const onCompact: HookCallbackMatcher = {
    hooks: [
      async (input) => {
        guided.delete(input.session_id);
        return {};
      },
    ],
  };
  return { onPrompt, onCompact };
};

/** Why a delegated child's background Agent call is refused; Claude reads it and tries again. */
export const CHILD_BACKGROUND_AGENT_REFUSAL =
  "T3 refused this background Agent call: in a delegated task, a background sub-agent's result never reaches the task's parent (the run its finish wakes ends without a report, so the task stalls). Start it again with `run_in_background:false` and wait for its result in this turn, or use `delegate_task` for a child that runs on its own.";

/** Refuses an Agent call with `run_in_background: true`; any other call goes on unchanged. */
const childForegroundAgents: HookCallbackMatcher = {
  matcher: `^(${CLAUDE_AGENT_TOOLS.join("|")})$`,
  hooks: [
    async (input) => {
      if (input.hook_event_name !== "PreToolUse") return {};
      const toolInput = input.tool_input as { readonly run_in_background?: unknown } | null;
      const background = toolInput?.run_in_background;
      if (background !== true && background !== "true") return {};
      return {
        hookSpecificOutput: {
          hookEventName: "PreToolUse" as const,
          permissionDecision: "deny" as const,
          permissionDecisionReason: CHILD_BACKGROUND_AGENT_REFUSAL,
        },
      };
    },
  ],
};

/**
 * The plan with the guidance added, when the query carries T3's MCP server (the adapter adds T3's
 * orchestration text only then), keeps Claude's built-in tools (its Agent) and is a top-level
 * thread. A local subagent or a task another machine delegated keeps upstream's rule instead, and
 * gets the hook that refuses its background Agent call.
 */
export const withBackgroundAgentGuidance = (
  plan: ClaudeMcpProfilePlan,
  thread: Pick<LineageThread, "lineage" | "delegatedFrom">,
  overrides: { readonly mcpServers?: Readonly<Record<string, unknown>> | undefined },
  handsOn = false,
): ClaudeMcpProfilePlan => {
  if (plan.builtinTools === "none") return plan;
  if (isDelegatedAppThread(thread)) {
    // With or without T3's server: the stall comes from the wake, not from T3's text.
    const hooks = plan.options.hooks;
    return {
      ...plan,
      options: {
        ...plan.options,
        hooks: { ...hooks, PreToolUse: [...(hooks?.PreToolUse ?? []), childForegroundAgents] },
      },
    };
  }
  if (handsOn || overrides.mcpServers === undefined) return plan;
  const { onPrompt, onCompact } = firstPromptContextHooks(CLAUDE_BACKGROUND_AGENT_GUIDANCE);
  const hooks = plan.options.hooks;
  return {
    ...plan,
    options: {
      ...plan.options,
      hooks: {
        ...hooks,
        UserPromptSubmit: [...(hooks?.UserPromptSubmit ?? []), onPrompt],
        PreCompact: [...(hooks?.PreCompact ?? []), onCompact],
      },
    },
  };
};
