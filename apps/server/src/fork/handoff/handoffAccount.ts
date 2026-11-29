/**
 * Fork: a handoff follows the account order. A spent new-session account moves to the first one
 * in the order with room that lists the model; a spent thread account with such a move hands off
 * now (`due`). Pure: the caller reads the paces, the providers and the blocked instances.
 */
import type {
  AccountThreadRule,
  ModelSelection,
  ProviderInstanceId,
  ServerProvider,
} from "@t3tools/contracts";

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
}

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
const listsModel = (provider: ServerProvider, model: string) =>
  provider.models.some(
    (candidate) =>
      candidate.slug === model ||
      candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()) === true,
  );

/** Null when no order applies: the handoff runs as it did before the order. */
export function handoffAccountPlan(input: HandoffAccountInput): HandoffAccountPlan | null {
  if (input.order === undefined || input.order.length === 0) return null;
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
  const from = input.selection.instanceId;
  const fromState = input.stateOf(from);
  if (fromState.kind !== "spent") {
    // The new session's account is not spent: it stays. A thread whose own account is spent and
    // whose handoff already names another account with room (the model setting) moves now.
    const due =
      threadSpent &&
      fromState.kind === "open" &&
      !input.blocked.has(from) &&
      leavesThreadAccount(from);
    if (!due) return { selection: input.selection, due };
    const spent = input.stateOf(input.threadInstanceId);
    return {
      selection: input.selection,
      due,
      note: `${input.threadInstanceId} is at its limit (${spent.kind === "spent" ? describeSpent(spent.windows) : "spent"}), so the new session runs on ${from}, the handoff's model setting, which has room.`,
    };
  }
  const current = providerOf(from);
  const full = `${from} is at its limit (${describeSpent(fromState.windows)})`;
  if (current === undefined) {
    return { selection: input.selection, due: false, note: `${full}; T3 does not list it now` };
  }
  const skipped: Array<string> = [];
  for (const id of orderCandidateIds({
    order: input.order,
    current,
    providers: input.providers,
  })) {
    const state = input.stateOf(id);
    if (state.kind !== "open") {
      skipped.push(describeSkipped({ instanceId: id, state }));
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
  const full = `${spent} is at its limit (${state.kind === "spent" ? describeSpent(state.windows) : "spent"})`;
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
