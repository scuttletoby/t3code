/**
 * Fork: the account order's clean pause. A tool call of a thread on a spent account is held before
 * it starts (`follow`: only when the plan moves the thread; `pause`: until its account has room;
 * `pin`: never). Pure: the caller asks before a call starts, keeps the hold, stops and resumes.
 */
import type { ProviderInstanceId, ThreadId, TurnId } from "@t3tools/contracts";

import { type AccountState, describeSpent } from "../usage/accountOrder.ts";
import type { HandoffAccountPlan } from "./handoff/handoffAccount.ts";

/** The owner's per-thread rule for the account order (`accountThreadRules`); none: `follow`. */
export type CleanPauseRule = "follow" | "pin" | "pause";

export interface CleanPauseToolCall {
  /** The provider's id for this call, so a replayed ask finds the same call. */
  readonly id: string;
  readonly name: string;
}

/** One held turn: what was held, why, and what comes next. */
export interface CleanPauseHold {
  /** One per thread and turn: a replayed ask finds the same hold. */
  readonly id: string;
  readonly threadId: ThreadId;
  readonly turnId: TurnId;
  /** The account the thread ran on when it was held. */
  readonly instanceId: ProviderInstanceId;
  /** The first call held; it did not run. */
  readonly tool: CleanPauseToolCall;
  /** Calls of the same turn asked after the first, in order; none of them ran either. */
  readonly alsoHeld: ReadonlyArray<CleanPauseToolCall>;
  readonly heldAt: string;
  /** `move`: the handoff moves the thread to `to`. `wait`: it stays until its account has room. */
  readonly next: "move" | "wait";
  readonly to: ProviderInstanceId | null;
  /** `wait`: the latest reset of the spent windows (ISO); null when one has no usable reset. */
  readonly until: string | null;
  readonly reason: string;
}

export interface CleanPauseInput {
  readonly threadId: ThreadId;
  readonly turnId: TurnId;
  /** The account the thread's session runs on now. */
  readonly instanceId: ProviderInstanceId;
  readonly rule: CleanPauseRule | undefined;
  /** That account's state (`accountStateOf`). */
  readonly state: AccountState;
  /** The thread's account plan (`handoffAccountPlan`); null when no order applies. */
  readonly plan: HandoffAccountPlan | null;
  /** The call about to start. */
  readonly tool: CleanPauseToolCall;
  /** The thread's kept hold, if any (of this turn or an earlier one). */
  readonly hold: CleanPauseHold | undefined;
  readonly now: string;
}

export type CleanPauseDecision =
  | { readonly kind: "run" }
  | {
      readonly kind: "hold";
      readonly hold: CleanPauseHold;
      /** True when `hold` is new or gained a call: the caller writes it before refusing. */
      readonly write: boolean;
      /** The refused call's result, for the agent. */
      readonly refusal: string;
    };

export const cleanPauseHoldId = (threadId: ThreadId, turnId: TurnId) =>
  `clean-pause:${threadId}:${turnId}`;

const RUN: CleanPauseDecision = { kind: "run" };

/** The latest reset of the spent windows; null when one has none that parses. */
function latestReset(state: AccountState & { readonly kind: "spent" }): string | null {
  let latest: { readonly iso: string; readonly ms: number } | null = null;
  for (const window of state.windows) {
    const iso = window.resetsAt;
    const ms = iso === null ? Number.NaN : Date.parse(iso);
    if (iso === null || !Number.isFinite(ms)) return null;
    if (latest === null || ms > latest.ms) latest = { iso, ms };
  }
  return latest?.iso ?? null;
}

function refusalOf(hold: CleanPauseHold): string {
  const next =
    hold.next === "move"
      ? `The thread moves to ${hold.to} and goes on there; run the call again there if it is still needed.`
      : `The thread waits until ${hold.instanceId} has room${hold.until === null ? "" : ` (it resets at ${hold.until})`}; run the call again then if it is still needed.`;
  return `T3 held this tool call before it started (clean pause): ${hold.reason}. It did not run. ${next}`;
}

/** Whether `tool` runs now, or is held before it starts. */
export function cleanPauseDecision(input: CleanPauseInput): CleanPauseDecision {
  const kept = input.hold;
  if (kept !== undefined && kept.threadId === input.threadId && kept.turnId === input.turnId) {
    // The turn is already held: every later call of it is held with the first, once each.
    const known =
      kept.tool.id === input.tool.id || kept.alsoHeld.some((call) => call.id === input.tool.id);
    const hold = known ? kept : { ...kept, alsoHeld: [...kept.alsoHeld, input.tool] };
    return { kind: "hold", hold, write: !known, refusal: refusalOf(hold) };
  }
  if (input.rule === "pin") return RUN;
  // Only a spent reading holds: a call is never stopped on a missing or stale one.
  if (input.state.kind !== "spent") return RUN;
  const spent = `${input.instanceId} is at its limit (${describeSpent(input.state.windows)})`;
  const base = {
    id: cleanPauseHoldId(input.threadId, input.turnId),
    threadId: input.threadId,
    turnId: input.turnId,
    instanceId: input.instanceId,
    tool: input.tool,
    alsoHeld: [],
    heldAt: input.now,
  };
  let hold: CleanPauseHold;
  if (input.rule === "pause") {
    hold = {
      ...base,
      next: "wait",
      to: null,
      until: latestReset(input.state),
      reason: `${spent} and the thread's rule is pause (accountThreadRules)`,
    };
  } else {
    // `follow`: hold only when the plan moves the thread now. With nowhere to go, holding gains
    // nothing; the turn runs on and a limit failure is handled as before.
    const plan = input.plan;
    if (plan === null || !plan.due) return RUN;
    const to = plan.selection.instanceId;
    if (to === input.instanceId) return RUN;
    hold = {
      ...base,
      next: "move",
      to,
      until: null,
      reason: `${spent}, so the thread moves to ${to}, which has room`,
    };
  }
  return { kind: "hold", hold, write: true, refusal: refusalOf(hold) };
}

/**
 * A `wait` hold resumes when its account reads open, or, with no current reading, once the reset
 * it waited for has passed. A spent reading keeps it. A `move` hold resumes with the handoff.
 */
export function cleanPauseResumeDue(
  hold: CleanPauseHold,
  state: AccountState,
  nowMs: number,
): boolean {
  if (hold.next === "move") return true;
  switch (state.kind) {
    case "open":
      return true;
    case "spent":
      return false;
    case "unknown": {
      if (hold.until === null) return false;
      const until = Date.parse(hold.until);
      return Number.isFinite(until) && nowMs >= until;
    }
  }
}

/** The first line of the turn that resumes a held thread, on `runsOn`. */
export function cleanPauseResumeMessage(hold: CleanPauseHold, runsOn: ProviderInstanceId): string {
  const later =
    hold.alsoHeld.length === 0
      ? ""
      : ` Nor did the ${hold.alsoHeld.length === 1 ? "call" : `${hold.alsoHeld.length} calls`} after it in that turn (${hold.alsoHeld.map((call) => call.name).join(", ")}).`;
  const where =
    runsOn === hold.instanceId
      ? `The thread waited, and runs on ${runsOn} again now that it has room.`
      : `The thread now runs on ${runsOn}.`;
  return `Paused before tool ${hold.tool.name}; it did not run.${later} Why: ${hold.reason}. ${where} Check where the work stands and run the call again if it is still needed.`;
}
