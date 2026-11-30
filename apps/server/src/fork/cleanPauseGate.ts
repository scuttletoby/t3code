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

/** What the gate answers: the call runs, or it is held and refused with `refusal`. */
export type CleanPauseGateAnswer =
  | { readonly kind: "run" }
  | { readonly kind: "hold"; readonly refusal: string };

export type CleanPauseCheck = (ask: {
  readonly threadId: ThreadId;
  readonly tool: CleanPauseToolCall;
}) => Promise<CleanPauseGateAnswer>;

const RUN: CleanPauseGateAnswer = { kind: "run" };

let registered: CleanPauseCheck | undefined;

/** Registers `check` for the scope's life; a later registration replaces it, its close leaves a newer one. */
export const registerCleanPauseCheck = (
  check: CleanPauseCheck,
): Effect.Effect<void, never, Scope.Scope> =>
  Effect.acquireRelease(
    Effect.sync(() => {
      registered = check;
    }),
    () =>
      Effect.sync(() => {
        if (registered === check) registered = undefined;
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
    return answer.kind === "hold" && typeof answer.refusal === "string" ? answer : RUN;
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
      let tool: CleanPauseToolCall;
      try {
        if (input.hook_event_name !== "PreToolUse") return {};
        const { tool_use_id: id, tool_name: name } = input;
        // A call it cannot name runs: other hooks refuse what they cannot read.
        if (typeof id !== "string" || typeof name !== "string") return {};
        tool = { id, name };
      } catch {
        return {};
      }
      const answer = await askCleanPause({ threadId, tool });
      if (answer.kind === "run") return {};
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
