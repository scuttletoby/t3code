/**
 * Fork (MCP profiles, fork issue 875): what only the server knows of a thread's MCP profile, the
 * starters' picks and the assistant's marks, so the app's own `resolveMcpProfile` shows what the
 * server applies. A part the server cannot read is `unknown` with its refusal as `reason`.
 */
import * as Rpc from "effect/rpc/Rpc";
import * as Schema from "effect/Schema";

import { EnvironmentAuthorizationError } from "./auth.ts";
import { ThreadId, TrimmedNonEmptyString } from "./baseSchemas.ts";
import { MCP_PROFILE_MAX_LINEAGE } from "./mcpProfileResolve.ts";

/** The method name. Not in upstream's `WS_METHODS`: it is the fork's own. */
export const FORK_MCP_PROFILE_FACTS_METHOD = "fork.mcpProfileFacts" as const;

/**
 * The most threads one read asks about: a lineage one past the resolver's limit (which it then
 * refuses), for each of the threads a Settings panel shows a pick for.
 */
export const FORK_MCP_PROFILE_FACTS_MAX_THREADS = (MCP_PROFILE_MAX_LINEAGE + 1) * 16;

/** The threads asked about: a thread and its parents, as the app walks them. */
export const ForkMcpProfileFactsInput = Schema.Struct({
  threadIds: Schema.Array(ThreadId).check(Schema.isMaxLength(FORK_MCP_PROFILE_FACTS_MAX_THREADS)),
});
export type ForkMcpProfileFactsInput = typeof ForkMcpProfileFactsInput.Type;

export const ForkMcpProfileFactsPartState = Schema.Literals(["answered", "unknown"]);
export type ForkMcpProfileFactsPartState = typeof ForkMcpProfileFactsPartState.Type;

/** A starter's pick for one of the threads asked about. */
export const ForkMcpProfileStarterPick = Schema.Struct({
  threadId: ThreadId,
  profile: TrimmedNonEmptyString,
});
export type ForkMcpProfileStarterPick = typeof ForkMcpProfileStarterPick.Type;

export const ForkMcpProfileFactsAnswer = Schema.Struct({
  /**
   * The starters' picks of the threads asked about. `unknown` only when one of them is a
   * `delegate_task` child and the record cannot be read: the server then refuses that thread
   * unless the owner picked a profile for it; `reason` is the server's refusal.
   */
  starterPicks: Schema.Struct({
    state: ForkMcpProfileFactsPartState,
    reason: Schema.optionalKey(Schema.String),
    picks: Schema.optionalKey(Schema.Array(ForkMcpProfileStarterPick)),
  }),
  /**
   * The threads asked about that are marked as started by the assistant. `unknown` when the list
   * cannot be read: the server then refuses every thread; `reason` is its refusal.
   */
  assistantMarks: Schema.Struct({
    state: ForkMcpProfileFactsPartState,
    reason: Schema.optionalKey(Schema.String),
    threadIds: Schema.optionalKey(Schema.Array(ThreadId)),
  }),
});
export type ForkMcpProfileFactsAnswer = typeof ForkMcpProfileFactsAnswer.Type;

/** Spread into upstream's `WsRpcGroup` (one seam line in rpc.ts). */
export const WsForkMcpProfileFactsRpc = Rpc.make(FORK_MCP_PROFILE_FACTS_METHOD, {
  payload: ForkMcpProfileFactsInput,
  success: ForkMcpProfileFactsAnswer,
  error: EnvironmentAuthorizationError,
});
