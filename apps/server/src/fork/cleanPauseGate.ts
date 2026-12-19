/**
 * Fork: where a Claude tool call meets the account order's clean pause (cleanPause.ts, issue 881).
 * The handoff service owns the decision but is built above the provider adapters, so it registers
 * its check here when it starts and the adapter's hook (claudeMcpProfile.ts) asks through it. No
 * check registered (a server or test without the handoff service): every call runs.
 */
import type { HookCallbackMatcher } from "@anthropic-ai/claude-agent-sdk";
import type { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import type * as Scope from "effect/Scope";

import type { CleanPauseToolCall } from "./cleanPause.ts";
import { startsSessionBackgroundWork } from "./handoff/handoffDecision.ts";

/**
 * What the gate answers: the call runs, runs with a `note` for the agent (the handoff's wrap-up,
 * issue 877), or it is held and refused with `refusal`.
 */
export type CleanPauseGateAnswer =
  | { readonly kind: "run" }
  | { readonly kind: "note"; readonly note: string }
  | { readonly kind: "hold"; readonly refusal: string };

export type CleanPauseCheck = (ask: {
  readonly threadId: ThreadId;
  readonly tool: CleanPauseToolCall;
  /** A `Read` call's file, so a small read can run past the handoff's hard line. */
  readonly readPath?: string | undefined;
  /** A Claude sub-agent's call: its own context, not the thread's, grows. */
  readonly subagent?: boolean | undefined;
  /** The call starts or wakes the session's background work (`startsSessionBackgroundWork`). */
  readonly startsBackground?: boolean | undefined;
}) => Promise<CleanPauseGateAnswer>;

/** Claude is about to compact the thread's session (its PreCompact hook). */
export type CompactReport = (report: {
  readonly threadId: ThreadId;
  readonly trigger: string;
}) => void;

const RUN: CleanPauseGateAnswer = { kind: "run" };

let registered: CleanPauseCheck | undefined;
let compactReport: CompactReport | undefined;

/**
 * Registers `check` (and `onCompact`) for the scope's life; a later registration replaces it, its
 * close leaves a newer one.
 */
export const registerCleanPauseCheck = (
  check: CleanPauseCheck,
  onCompact?: CompactReport,
): Effect.Effect<void, never, Scope.Scope> =>
  Effect.acquireRelease(
    Effect.sync(() => {
      registered = check;
      compactReport = onCompact;
    }),
    () =>
      Effect.sync(() => {
        if (registered !== check) return;
        registered = undefined;
        compactReport = undefined;
      }),
  );

/**
 * The registered check's answer. Fails open: no check, an error or a non-answer runs the call, as a
 * clean pause never stops a call on a reading it could not make.
 */
export async function askCleanPause(ask: Parameters<CleanPauseCheck>[0]) {
  const check = registered;
  if (check === undefined) return RUN;
  try {
    const answer = await check(ask);
    if (answer.kind === "hold" && typeof answer.refusal === "string") return answer;
    return answer.kind === "note" && typeof answer.note === "string" ? answer : RUN;
  } catch {
    return RUN;
  }
}

/**
 * The PreToolUse matcher for one thread's Claude queries: every tool, a sub-agent's calls too (they
 * spend the same account). A held call is refused before it starts; its refusal tells the agent to
 * end the turn, whose end hands the thread off.
 */
export const cleanPauseHook = (threadId: ThreadId): HookCallbackMatcher => ({
  hooks: [
    async (input) => {
      let ask: Parameters<CleanPauseCheck>[0];
      try {
        if (input.hook_event_name !== "PreToolUse") return {};
        const { tool_use_id: id, tool_name: name, tool_input: toolInput } = input;
        // A call it cannot name runs: other hooks refuse what they cannot read.
        if (typeof id !== "string" || typeof name !== "string") return {};
        const readPath =
          name === "Read" && typeof toolInput === "object" && toolInput !== null
            ? (toolInput as { readonly file_path?: unknown }).file_path
            : undefined;
        ask = {
          threadId,
          tool: { id, name },
          ...(typeof readPath === "string" ? { readPath } : {}),
          ...(typeof input.agent_id === "string" ? { subagent: true } : {}),
          ...(startsSessionBackgroundWork(name, toolInput) ? { startsBackground: true } : {}),
        };
      } catch {
        return {};
      }
      const answer = await askCleanPause(ask);
      if (answer.kind === "run") return {};
      if (answer.kind === "note") {
        return {
          hookSpecificOutput: {
            hookEventName: "PreToolUse" as const,
            additionalContext: answer.note,
          },
        };
      }
      return {
        hookSpecificOutput: {
          hookEventName: "PreToolUse" as const,
          permissionDecision: "deny" as const,
          permissionDecisionReason: answer.refusal,
        },
      };
    },
  ],
});

/**
 * The PreCompact matcher for one thread's Claude queries: Claude is about to compact the session.
 * It only reports (a handoff thread compacting is a slip the handoff service logs, issue 877) and
 * never blocks: a context past its window has no other way on. A sub-agent compacting its own
 * context (`agent_id` set) is not the thread's session, so it is not reported.
 */
export const compactReportHook = (threadId: ThreadId): HookCallbackMatcher => ({
  hooks: [
    async (input) => {
      try {
        if (input.hook_event_name === "PreCompact" && typeof input.agent_id !== "string") {
          compactReport?.({ threadId, trigger: String(input.trigger) });
        }
      } catch {
        // A report that fails changes nothing.
      }
      return {};
    },
  ],
});
