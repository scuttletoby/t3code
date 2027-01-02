/**
 * Fork: where a Claude tool call meets the account order's clean pause (issue 881) and the update
 * barrier (issue 886), and a Codex call meets the barrier (codexSafePoint.ts). The handoff service
 * and the work gate are built above the provider adapters, so they register here and the adapters'
 * hooks ask through them. None registered (a server or test without them): every call runs.
 */
import type { HookCallbackMatcher } from "@anthropic-ai/claude-agent-sdk";
import type { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import type * as Scope from "effect/Scope";

import { UPDATE_HOLD_MAX_AGE_MS } from "../workAdmission.ts";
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

/** Waits while the update barrier is up; resolves `true` once it lifted, `false` if none was up. */
export type UpdateBarrierWait = (signal: AbortSignal) => Promise<boolean>;

const RUN: CleanPauseGateAnswer = { kind: "run" };

let registered: CleanPauseCheck | undefined;
let compactReport: CompactReport | undefined;
let barrierWait: UpdateBarrierWait | undefined;

/** Calls waiting at the safe point: the barrier status and the supervisor read them. */
const heldCalls = new Set<HeldCall & { readonly drain: AbortController }>();

/**
 * A call held at the safe point. `nativeIds`: the turn items it shows as (a Claude call's tool use
 * id, and its sub-agent's agent id), which the barrier status reads as held, not running.
 */
export interface HeldCall {
  readonly threadId: ThreadId;
  readonly nativeIds: ReadonlyArray<string>;
}

/** What waits for the barrier now: the threads, and the native ids of their held calls. */
export const heldAtUpdateBarrier = () => {
  const calls = [...heldCalls];
  return {
    threadIds: new Set(calls.map((call) => String(call.threadId))),
    nativeIdsFor: (threadId: ThreadId) =>
      new Set(calls.flatMap((call) => (call.threadId === threadId ? call.nativeIds : []))),
  };
};

/** Background calls whose parent ended have to finish before the stop. Interrupt just
 * their gate waits, leaving the SDK signal and other calls alone. */
export const drainBackgroundCalls = (threadId: ThreadId, nativeIds: ReadonlySet<string>) => {
  for (const call of heldCalls) {
    if (call.threadId === threadId && call.nativeIds.some((id) => nativeIds.has(id))) {
      call.drain.abort();
    }
  }
};

/** Registers the work gate's barrier wait for the scope's life, like {@link registerCleanPauseCheck}. */
export const registerUpdateBarrierWait = (
  wait: UpdateBarrierWait,
): Effect.Effect<void, never, Scope.Scope> =>
  Effect.acquireRelease(
    Effect.sync(() => {
      barrierWait = wait;
    }),
    () =>
      Effect.sync(() => {
        if (barrierWait === wait) barrierWait = undefined;
      }),
  );

/**
 * Holds the call at the safe point while the barrier is up, so the run stays running and a stop
 * writes its continuation. Fails open: no wait registered or a wait that errs lets the call run.
 * `true` once a barrier it waited for lifted.
 */
export async function waitAtSafePoint(call: HeldCall, signal: AbortSignal) {
  const wait = barrierWait;
  if (wait === undefined || signal.aborted) return false;
  // Its own entry: two calls with one id each hold until their own wait ends.
  const held = { ...call, drain: new AbortController() };
  heldCalls.add(held);
  try {
    return await wait(AbortSignal.any([signal, held.drain.signal]));
  } catch {
    return false;
  } finally {
    heldCalls.delete(held);
  }
}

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

// Claude Code lets a call go ahead when its hook times out: past the barrier's own limit, as it
// lifts itself by then (UPDATE_HOLD_MAX_AGE_MS).
const HOOK_TIMEOUT_SECONDS = Math.ceil(UPDATE_HOLD_MAX_AGE_MS / 1000) + 300;

/**
 * The PreToolUse matcher for one thread's Claude queries: every tool, a sub-agent's calls too (they
 * spend the same account). A held call is refused before it starts; its refusal tells the agent to
 * end the turn, whose end hands the thread off. That refusal comes first; otherwise, while the
 * update barrier is up, the call waits here for the lift and is then asked again.
 */
export const cleanPauseHook = (threadId: ThreadId): HookCallbackMatcher => ({
  timeout: HOOK_TIMEOUT_SECONDS,
  hooks: [
    async (input, _toolUseId, { signal }) => {
      let ask: Parameters<CleanPauseCheck>[0];
      let agentId: string | undefined;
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
        agentId = typeof input.agent_id === "string" ? input.agent_id : undefined;
      } catch {
        return {};
      }
      let answer = await askCleanPause(ask);
      if (answer.kind !== "hold") {
        const nativeIds = agentId === undefined ? [ask.tool.id] : [ask.tool.id, agentId];
        if (await waitAtSafePoint({ threadId, nativeIds }, signal)) {
          // Stopped while it waited: the call never starts, whatever this answers.
          if (signal.aborted) return {};
          answer = await askCleanPause(ask);
        }
      }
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
