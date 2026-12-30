import type { HookCallbackMatcher, HookInput } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { T3_CODE_ORCHESTRATION_INSTRUCTIONS } from "@t3tools/provider-core/server/orchestrationInstructions";

import {
  CHILD_BACKGROUND_AGENT_REFUSAL,
  CLAUDE_BACKGROUND_AGENT_GUIDANCE,
  REPLACED_ORCHESTRATION_TEXT,
  withBackgroundAgentGuidance,
} from "./claudeBackgroundAgents.ts";
import type { ClaudeMcpProfilePlan, LineageThread } from "./claudeMcpProfile.ts";

const T3_SERVERS = { "t3-code": {} };
const plan = (options: ClaudeMcpProfilePlan["options"] = {}): ClaudeMcpProfilePlan => ({
  name: "all",
  options,
  servers: "all",
  t3Tools: "all",
});
/** A thread's lineage: top-level, or with a parent it is a `subagent` or `fork` of. */
const thread = (relationship: "subagent" | "fork" | null = null): LineageThread["lineage"] => ({
  parentThreadId: relationship === null ? null : ThreadId.make("parent"),
  relationshipToParent: relationship,
  rootThreadId: ThreadId.make("parent"),
});
const ROOT = { lineage: thread() };
const baseInput = (session: string) => ({
  session_id: session,
  transcript_path: "/dev/null",
  cwd: "/repo",
});
const signal = { signal: new AbortController().signal };

/** What each UserPromptSubmit hook of the options adds to one prompt's context. */
const promptContexts = async (options: ClaudeMcpProfilePlan["options"], session = "session") => {
  const contexts: Array<unknown> = [];
  const input = {
    ...baseInput(session),
    hook_event_name: "UserPromptSubmit",
    prompt: "Fix the flaky test.",
  } as HookInput;
  for (const matcher of options.hooks?.UserPromptSubmit ?? []) {
    for (const hook of matcher.hooks) {
      const answer = await hook(input, undefined, signal);
      contexts.push(
        (answer as { hookSpecificOutput?: { additionalContext?: unknown } }).hookSpecificOutput
          ?.additionalContext,
      );
    }
  }
  return contexts;
};
/** Each PreToolUse hook's decision on one tool call, as Claude Code runs them (its matcher first). */
const toolDecisions = async (
  options: ClaudeMcpProfilePlan["options"],
  toolName: string,
  toolInput: unknown,
) => {
  const decisions: Array<unknown> = [];
  const input = {
    ...baseInput("session"),
    hook_event_name: "PreToolUse",
    tool_name: toolName,
    tool_input: toolInput,
    tool_use_id: "call",
  } as HookInput;
  for (const matcher of options.hooks?.PreToolUse ?? []) {
    if (matcher.matcher !== undefined && !new RegExp(matcher.matcher).test(toolName)) continue;
    for (const hook of matcher.hooks) {
      const answer = await hook(input, "call", signal);
      const output = (
        answer as {
          hookSpecificOutput?: { permissionDecision?: unknown; permissionDecisionReason?: unknown };
        }
      ).hookSpecificOutput;
      decisions.push(
        output?.permissionDecision === undefined
          ? "none"
          : `${String(output.permissionDecision)}: ${String(output.permissionDecisionReason)}`,
      );
    }
  }
  return decisions;
};
const REFUSED = `deny: ${CHILD_BACKGROUND_AGENT_REFUSAL}`;
const REMOTE = {
  lineage: thread(),
  delegatedFrom: {
    environmentId: EnvironmentId.make("other"),
    threadId: ThreadId.make("theirs"),
    title: "Their task",
  },
};

/** Runs the options' PreCompact hooks, as Claude Code does before it compacts the session. */
const compact = async (options: ClaudeMcpProfilePlan["options"], session = "session") => {
  const input = { ...baseInput(session), hook_event_name: "PreCompact", trigger: "auto" };
  for (const matcher of options.hooks?.PreCompact ?? []) {
    for (const hook of matcher.hooks) await hook(input as HookInput, undefined, signal);
  }
};

describe("CLAUDE_BACKGROUND_AGENT_GUIDANCE", () => {
  // Does the fork's override still name words upstream's orchestration text has? If upstream
  // rewords its Subagents line, this fails so the override is rewritten with it, not left stale.
  it("quotes only text upstream's T3 Code orchestration line still contains", () => {
    // The whole Claude clause, not the bare `run_in_background:false` token another line could keep.
    assert.include(REPLACED_ORCHESTRATION_TEXT, "(Claude `Agent`, `run_in_background:false`;");
    for (const quoted of REPLACED_ORCHESTRATION_TEXT) {
      assert.include(T3_CODE_ORCHESTRATION_INSTRUCTIONS, quoted);
      assert.include(CLAUDE_BACKGROUND_AGENT_GUIDANCE, quoted);
    }
  });

  // Does the text let a long native child run in the background, and still keep the cases
  // delegate_task owns (another provider, user-asked settings, a separate checkout)?
  it("starts long native children in the background and keeps delegate_task's cases", () => {
    assert.include(CLAUDE_BACKGROUND_AGENT_GUIDANCE, "`run_in_background:true`");
    assert.include(CLAUDE_BACKGROUND_AGENT_GUIDANCE, "wakes this thread");
    assert.include(CLAUDE_BACKGROUND_AGENT_GUIDANCE, "`delegate_task`");
    assert.include(CLAUDE_BACKGROUND_AGENT_GUIDANCE, "another provider");
  });
});

describe("withBackgroundAgentGuidance", () => {
  // Does a top-level thread with T3's MCP server (the only one given T3's orchestration text) get
  // the guidance with its first prompt, next to the hooks it already had?
  it("adds the guidance to a top-level thread with T3's tools, keeping its hooks", async () => {
    const preToolUse: HookCallbackMatcher = { matcher: "^Agent$", hooks: [async () => ({})] };
    const result = withBackgroundAgentGuidance(
      plan({ hooks: { PreToolUse: [preToolUse] } }),
      ROOT,
      { mcpServers: T3_SERVERS },
    );
    assert.deepStrictEqual(result.options.hooks?.PreToolUse, [preToolUse]);
    assert.deepStrictEqual(await promptContexts(result.options), [
      CLAUDE_BACKGROUND_AGENT_GUIDANCE,
    ]);
  });

  // Does the text stay once in a long thread? It is added to a session's first prompt in a
  // process, not again, and again only after a compaction may have summarised it away. A new
  // session (a /clear, a retry under a new id) or a new process (a resume or rollback opens one,
  // with a new plan) starts with nothing added.
  it("adds the guidance once per session and process, and again after a compaction", async () => {
    const options = withBackgroundAgentGuidance(plan(), ROOT, { mcpServers: T3_SERVERS }).options;
    assert.deepStrictEqual(await promptContexts(options), [CLAUDE_BACKGROUND_AGENT_GUIDANCE]);
    assert.deepStrictEqual(await promptContexts(options), [undefined]);
    await compact(options, "other session");
    assert.deepStrictEqual(await promptContexts(options), [undefined]);
    await compact(options);
    assert.deepStrictEqual(await promptContexts(options), [CLAUDE_BACKGROUND_AGENT_GUIDANCE]);
    assert.deepStrictEqual(await promptContexts(options), [undefined]);
    assert.deepStrictEqual(await promptContexts(options, "cleared"), [
      CLAUDE_BACKGROUND_AGENT_GUIDANCE,
    ]);
    const reopened = withBackgroundAgentGuidance(plan(), ROOT, { mcpServers: T3_SERVERS }).options;
    assert.deepStrictEqual(await promptContexts(reopened), [CLAUDE_BACKGROUND_AGENT_GUIDANCE]);
  });

  // Is the guidance left out where it does not apply: no T3 tools (no orchestration text to
  // override), a profile with no built-in tools (no Agent tool to start), or a delegated child,
  // local or from another machine, whose woken run would never report to its parent?
  // A thread the user forked stays top-level and gets it.
  it("adds no guidance without T3's tools, with no built-in tools, or to a delegated child", async () => {
    const bare: ClaudeMcpProfilePlan = { ...plan(), builtinTools: "none" };
    const noT3 = plan();
    const t3 = { mcpServers: T3_SERVERS };
    assert.strictEqual(withBackgroundAgentGuidance(noT3, ROOT, {}), noT3);
    assert.strictEqual(withBackgroundAgentGuidance(noT3, ROOT, t3, true), noT3);
    assert.strictEqual(withBackgroundAgentGuidance(bare, ROOT, t3), bare);
    const all = plan();
    const child = withBackgroundAgentGuidance(all, { lineage: thread("subagent") }, t3);
    assert.isUndefined(child.options.hooks?.UserPromptSubmit);
    assert.deepStrictEqual(await promptContexts(child.options), []);
    const remote = withBackgroundAgentGuidance(all, REMOTE, t3);
    assert.isUndefined(remote.options.hooks?.UserPromptSubmit);
    const forked = withBackgroundAgentGuidance(all, { lineage: thread("fork") }, t3);
    assert.lengthOf(forked.options.hooks?.UserPromptSubmit ?? [], 1);
  });
});

describe("a delegated child's background Agent call (issue 1050)", () => {
  // Is a delegated child's background Agent call refused, local or from another machine, with or
  // without T3's server, under both of Claude's names for the tool? Its finished-notification
  // run ends without a report, so the parent gets an empty result and the task stalls.
  it("refuses a delegated child's Agent or Task call with run_in_background: true", async () => {
    for (const child of [{ lineage: thread("subagent") }, REMOTE]) {
      for (const overrides of [{ mcpServers: T3_SERVERS }, {}]) {
        const options = withBackgroundAgentGuidance(plan(), child, overrides).options;
        for (const tool of ["Agent", "Task"]) {
          assert.deepStrictEqual(
            await toolDecisions(options, tool, { prompt: "Look", run_in_background: true }),
            [REFUSED],
          );
        }
        assert.deepStrictEqual(
          await toolDecisions(options, "Agent", { prompt: "Look", run_in_background: "true" }),
          [REFUSED],
        );
      }
    }
  });

  // Does the refusal say the two ways that work, so the child can go on in the same turn?
  it("names the foreground Agent and delegate_task as the ways that work", () => {
    assert.include(CHILD_BACKGROUND_AGENT_REFUSAL, "`run_in_background:false`");
    assert.include(CHILD_BACKGROUND_AGENT_REFUSAL, "`delegate_task`");
  });

  // Are a foreground Agent call, other tools and the hooks the plan had all left alone?
  it("lets a foreground Agent call and other tools through, keeping the plan's hooks", async () => {
    const own: HookCallbackMatcher = { matcher: "^Agent$", hooks: [async () => ({})] };
    const child = withBackgroundAgentGuidance(
      plan({ hooks: { PreToolUse: [own] } }),
      { lineage: thread("subagent") },
      { mcpServers: T3_SERVERS },
    );
    assert.strictEqual(child.options.hooks?.PreToolUse?.[0], own);
    assert.lengthOf(child.options.hooks?.PreToolUse ?? [], 2);
    for (const toolInput of [
      { prompt: "Look" },
      { prompt: "Look", run_in_background: false },
      null,
    ]) {
      assert.deepStrictEqual(await toolDecisions(child.options, "Agent", toolInput), [
        "none",
        "none",
      ]);
    }
    assert.deepStrictEqual(
      await toolDecisions(child.options, "Bash", { command: "ls", run_in_background: true }),
      [],
    );
  });

  // Does a top-level thread keep its background Agent calls (the guidance asks for them), and a
  // child whose profile has no built-in tools get nothing (it has no Agent tool)?
  it("adds no refusal to a top-level thread or to a child with no built-in tools", async () => {
    for (const overrides of [{ mcpServers: T3_SERVERS }, {}]) {
      const root = withBackgroundAgentGuidance(plan(), ROOT, overrides).options;
      assert.deepStrictEqual(
        await toolDecisions(root, "Agent", { prompt: "Look", run_in_background: true }),
        [],
      );
    }
    const bare: ClaudeMcpProfilePlan = { ...plan(), builtinTools: "none" };
    assert.strictEqual(
      withBackgroundAgentGuidance(
        bare,
        { lineage: thread("subagent") },
        { mcpServers: T3_SERVERS },
      ),
      bare,
    );
  });
});
