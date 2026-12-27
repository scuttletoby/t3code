/**
 * Fork: a handoff follows the account order. A spent new-session account moves to the first one
 * in the order with room that lists the model; a spent thread account with such a move hands off
 * now (`due`). A thread moves off its account once per reset window (`lastMove`). Pure.
 */
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { ServerProvider } from "@t3tools/contracts/server";
import type { AccountThreadRule } from "@t3tools/contracts/settings";
import * as DateTime from "effect/DateTime";
import * as Option from "effect/Option";

import {
  type AccountState,
  describeSkipped,
  describeSpent,
  orderCandidateIds,
} from "../../usage/accountOrder.ts";
import { sameAccount } from "../../usage/UsagePacingGate.ts";

export interface HandoffAccountInput {
  /** The order that applies to the thread's project (`orderThatApplies`); empty or absent: none. */
  readonly order: ReadonlyArray<ProviderInstanceId> | undefined;
  /** The instance the thread's session runs on now. */
  readonly threadInstanceId: ProviderInstanceId;
  /** What the new session would run on without the order: the handoff's model setting, else the thread's. */
  readonly selection: ModelSelection;
  readonly providers: ReadonlyArray<ServerProvider>;
  /** Each account's state; an id it has no entry for counts as unread. */
  readonly stateOf: (instanceId: ProviderInstanceId) => AccountState;
  /** Instances a handoff cannot run on here (off for the project, or not registered). */
  readonly blocked: ReadonlySet<ProviderInstanceId>;
  /**
   * The owner's rule for this thread (`accountThreadRules`); not set: `follow`. `pin` and `pause`
   * never move it by the order.
   */
  readonly rule?: AccountThreadRule;
  /** The thread's last move off an account (`accountMoveOf`, kept when its handoff was sent), and now. */
  readonly lastMove?: { readonly move: AccountMove; readonly nowMs: number };
  /**
   * The thread's last run failed at its usage limit: its account counts as spent whatever its
   * usage reading says (stale, not read yet, or a window the reading does not show).
   */
  readonly threadLimitHit?: boolean | undefined;
  /**
   * The limit error's reset time (`failure.resetAt`), with `threadLimitHit`: a move it causes
   * holds until then (`accountMoveOf`), so a later failure elsewhere does not send the thread
   * back to this account before it resets. Unset or null: none given.
   */
  readonly threadLimitResetAt?: string | null | undefined;
}

/**
 * Whether a run that failed at the usage limit still counts its account as spent at `nowMs`:
 * until the error's reset time. No reset time (or one that does not parse): it counts.
 */
export const limitFailureCounts = (resetAt: string | null | undefined, nowMs: number): boolean => {
  const resetMs = resetAt == null ? Number.NaN : Date.parse(resetAt);
  return Number.isNaN(resetMs) || nowMs < resetMs;
};

/** The thread's account after its last run failed at the limit, when no reading says spent. */
const LIMIT_HIT: AccountState = { kind: "spent", windows: [] };

/** "Weekly 100% used", or the failed run when no window shows it. */
const spentWhy = (state: AccountState) =>
  state.kind === "spent" && state.windows.length > 0
    ? describeSpent(state.windows)
    : "its last run stopped at the usage limit";

/** The input with the thread's account read as spent when its last run failed at the limit. */
const withLimitHit = (raw: HandoffAccountInput): HandoffAccountInput =>
  raw.threadLimitHit === true
    ? {
        ...raw,
        stateOf: (id) => {
          const state = raw.stateOf(id);
          return id === raw.threadInstanceId && state.kind !== "spent" ? LIMIT_HIT : state;
        },
      }
    : raw;

/** A thread's move off its account by the order, kept so it moves once per reset window. */
export interface AccountMove {
  /** The account the thread ran on. */
  readonly from: ProviderInstanceId;
  /** The account its new session runs on. */
  readonly to: ProviderInstanceId;
  /** When the move was planned (ISO). */
  readonly at: string;
  /**
   * When the spent account that caused the move resets (the latest reset among its full
   * windows); null when none gives one. Until then (at most a week from `at`) the thread does
   * not move again.
   */
  readonly until: string | null;
}

/** No window is longer than a week: a move with no reset time holds at most that long. */
const LONGEST_WINDOW_MS = 7 * 24 * 60 * 60_000;

/**
 * The thread moved in the window that is still running: never a week or more after the move,
 * and before `until`, or with no reset time (or one that does not parse) while the account it
 * left is not open again. A move time that does not parse counts as ended: at worst one extra
 * move, never a thread stuck on a spent account.
 */
export const accountMoveHeld = (
  lastMove: HandoffAccountInput["lastMove"],
  stateOf: HandoffAccountInput["stateOf"],
): boolean => {
  if (lastMove === undefined) return false;
  const { move, nowMs } = lastMove;
  const atMs = Date.parse(move.at);
  if (Number.isNaN(atMs) || !(nowMs < atMs + LONGEST_WINDOW_MS)) return false;
  const untilMs = move.until === null ? Number.NaN : Date.parse(move.until);
  if (!Number.isNaN(untilMs)) return nowMs < untilMs;
  return stateOf(move.from).kind !== "open";
};

const moveHeld = (input: HandoffAccountInput): boolean =>
  accountMoveHeld(input.lastMove, input.stateOf);

export const heldNote = (move: AccountMove) =>
  `this thread moved from ${move.from} to ${move.to} at ${move.at} and moves once per reset window (again after ${move.until ?? `${move.from} has room again`})`;

export interface HandoffAccountPlan {
  /** What the new session runs on: `selection`, or the same model on the account it moves to. */
  readonly selection: ModelSelection;
  /** Set when the new session moves to another account. */
  readonly moved?: { readonly from: ProviderInstanceId; readonly to: ProviderInstanceId };
  /** For the handoff message and the log: why it moved, or why it could not. */
  readonly note?: string;
  /**
   * The thread's own account is spent and the new session would start on another account with
   * room: a turn end hands off now, whatever the thread's size.
   */
  readonly due: boolean;
}

/** The provider lists the model (its slug, or an alias as the pickers accept it). */
export const listsModel = (provider: ServerProvider, model: string) =>
  provider.models.some(
    (candidate) =>
      candidate.slug === model ||
      candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()) === true,
  );

/** Null when no order applies: the handoff runs as it did before the order. */
export function handoffAccountPlan(raw: HandoffAccountInput): HandoffAccountPlan | null {
  const order = raw.order;
  if (order === undefined || order.length === 0) return null;
  const input = withLimitHit(raw);
  if (input.rule === "pin" || input.rule === "pause") return keptOnAccount(input, input.rule);
  const providerOf = (id: ProviderInstanceId) =>
    input.providers.find((provider) => provider.instanceId === id);
  const thread = providerOf(input.threadInstanceId);
  const threadSpent = input.stateOf(input.threadInstanceId).kind === "spent";
  /** Whether a new session on `id` leaves the thread's spent account (not the same login). */
  const leavesThreadAccount = (id: ProviderInstanceId) => {
    if (id === input.threadInstanceId) return false;
    const target = providerOf(id);
    return target !== undefined && (thread === undefined || !sameAccount(target, thread));
  };
  const held = moveHeld(input);
  const from = input.selection.instanceId;
  const fromState = input.stateOf(from);
  if (fromState.kind !== "spent") {
    // The new session's account is not spent: it stays. A thread whose own account is spent and
    // whose handoff already names another account with room (the model setting) moves now.
    const wouldBeDue =
      threadSpent &&
      fromState.kind === "open" &&
      !input.blocked.has(from) &&
      leavesThreadAccount(from);
    if (wouldBeDue && held) {
      // The new session keeps the thread's account, so a handoff sent anyway (size, by hand)
      // does not move it a second time in the window.
      return {
        selection: { ...input.selection, instanceId: input.threadInstanceId },
        due: false,
        note: `${input.threadInstanceId} is at its limit, but ${heldNote(input.lastMove!.move)}, so it stays on ${input.threadInstanceId} and no handoff is due for it.`,
      };
    }
    const due = wouldBeDue;
    if (!due) return { selection: input.selection, due };
    return {
      selection: input.selection,
      due,
      note: `${input.threadInstanceId} is at its limit (${spentWhy(input.stateOf(input.threadInstanceId))}), so the new session runs on ${from}, the handoff's model setting, which has room.`,
    };
  }
  const current = providerOf(from);
  const full = `${from} is at its limit (${spentWhy(fromState)})`;
  if (current === undefined) {
    return { selection: input.selection, due: false, note: `${full}; T3 does not list it now` };
  }
  const skipped: Array<string> = [];
  let heldBack = false;
  for (const id of orderCandidateIds({
    order,
    current,
    providers: input.providers,
  })) {
    // Held: only the thread's own account may take the new session (that is no move).
    if (held && leavesThreadAccount(id)) {
      heldBack = true;
      continue;
    }
    const state = input.stateOf(id);
    if (state.kind !== "open") {
      skipped.push(
        state === LIMIT_HIT
          ? `${id} is at its limit (${spentWhy(state)})`
          : describeSkipped({ instanceId: id, state }),
      );
      continue;
    }
    if (input.blocked.has(id)) {
      skipped.push(`${id} has room, but it cannot run here`);
      continue;
    }
    // A provider is never undefined here: the candidates are the providers the server has.
    if (!listsModel(providerOf(id)!, input.selection.model)) {
      skipped.push(`${id} has room, but it does not list ${input.selection.model}`);
      continue;
    }
    const passed = skipped.length === 0 ? "" : ` (passed over: ${skipped.join("; ")})`;
    return {
      selection: { ...input.selection, instanceId: id },
      moved: { from, to: id },
      note: `${full}, so the new session runs on ${id}, the first account in the order with room${passed}.`,
      due: threadSpent && leavesThreadAccount(id),
    };
  }
  if (heldBack) {
    // The new session keeps the thread's own account (when T3 lists it), so a handoff sent
    // anyway does not move it a second time in the window, as in the setting-with-room case.
    const stay = thread === undefined ? from : input.threadInstanceId;
    return {
      selection: { ...input.selection, instanceId: stay },
      due: false,
      note: `${full}, but ${heldNote(input.lastMove!.move)}, so it stays on ${stay}.`,
    };
  }
  return {
    selection: input.selection,
    due: false,
    note: `${full} and no account in the order can take the new session${skipped.length === 0 ? "" : ` (${skipped.join("; ")})`}, so it stays on ${from}.`,
  };
}

/**
 * A thread the owner pinned (or paused) is never moved by the order: the new session runs where it
 * would without one, and nothing hands off for the account. The note says so only when the order
 * would have acted (an account involved is at its limit).
 */
function keptOnAccount(input: HandoffAccountInput, rule: "pin" | "pause"): HandoffAccountPlan {
  const from = input.selection.instanceId;
  const spent = [from, input.threadInstanceId].find((id) => input.stateOf(id).kind === "spent");
  if (spent === undefined) return { selection: input.selection, due: false };
  const state = input.stateOf(spent);
  const full = `${spent} is at its limit (${spentWhy(state)})`;
  const why =
    rule === "pin"
      ? "the thread is pinned to its account (accountThreadRules)"
      : "the thread's rule is pause (accountThreadRules), which never moves it";
  return {
    selection: input.selection,
    due: false,
    note: `${full}, but ${why}, so the order moves nothing: the new session runs on ${from}.`,
  };
}

const isoAt = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));

/** The latest reset among a spent account's full windows; null when none gives one. */
const spentUntil = (state: AccountState): string | null => {
  if (state.kind !== "spent") return null;
  const times = state.windows.flatMap((window) => {
    const ms = window.resetsAt === null ? Number.NaN : Date.parse(window.resetsAt);
    return Number.isNaN(ms) ? [] : [ms];
  });
  return times.length === 0 ? null : isoAt(Math.max(...times));
};

/** The later of two reset times; one that is missing or does not parse is skipped. */
const laterOf = (a: string | null, b: string | null | undefined): string | null => {
  const times = [a, b].flatMap((one) => {
    const ms = one == null ? Number.NaN : Date.parse(one);
    return Number.isNaN(ms) ? [] : [ms];
  });
  return times.length === 0 ? null : isoAt(Math.max(...times));
};

/**
 * The move to keep when this plan's handoff is sent: its new session leaves the thread's account.
 * Null when it stays (or no order applies). `until` is the reset of the spent account that caused
 * the move: the thread's own, else the one the plan moved off.
 */
export function accountMoveOf(
  raw: HandoffAccountInput,
  plan: HandoffAccountPlan | null,
  nowMs: number,
): AccountMove | null {
  if (plan === null) return null;
  const input = withLimitHit(raw);
  const now = DateTime.make(nowMs);
  if (Option.isNone(now)) return null;
  const to = plan.selection.instanceId;
  if (to === input.threadInstanceId) return null;
  const thread = input.providers.find((one) => one.instanceId === input.threadInstanceId);
  const target = input.providers.find((one) => one.instanceId === to);
  if (target === undefined || (thread !== undefined && sameAccount(target, thread))) return null;
  const threadState = input.stateOf(input.threadInstanceId);
  const cause =
    threadState.kind === "spent"
      ? threadState
      : plan.moved === undefined
        ? undefined
        : input.stateOf(plan.moved.from);
  // Neither the thread's account nor the one moved off is spent: the setting moved it, not the order.
  if (cause === undefined || cause.kind !== "spent") return null;
  return {
    from: input.threadInstanceId,
    to,
    at: DateTime.formatIso(now.value),
    until: laterOf(
      spentUntil(cause),
      cause === threadState && input.threadLimitHit === true ? input.threadLimitResetAt : null,
    ),
  };
}
