/**
 * Fork (account failover, fork issue 881): the thread menu's "Account rule" entry: Follow the order,
 * Pin to its account or Pause instead of moving, the thread's rule checked. A pick saves that one
 * thread's `accountThreadRules` entry, as the Settings list does, so saves for different threads
 * keep both. Docs: docs/fork/settings/server.accountThreadRules.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { type ContextMenuItem } from "@t3tools/contracts/ipc";
import { isListedThreadLineage } from "@t3tools/contracts/orchestrationV2";
import {
  ACCOUNT_THREAD_RULES_MAX,
  type AccountThreadRule,
  type ServerSettingsPatch,
} from "@t3tools/contracts/settings";

import {
  accountThreadRulePatch,
  ruleLabel,
  type StoredAccountThreadRule,
} from "../../settings/fork/accountThreadRulesSettings.logic";

export const ACCOUNT_RULE_MENU = "fork-account-rule";
export const FOLLOW_ORDER = "fork-account-rule:follow";
export const PIN_TO_ACCOUNT = "fork-account-rule:pin";
export const PAUSE_INSTEAD = "fork-account-rule:pause";

export type AccountRuleMenuId =
  | typeof ACCOUNT_RULE_MENU
  | typeof FOLLOW_ORDER
  | typeof PIN_TO_ACCOUNT
  | typeof PAUSE_INSTEAD;

/** What the entry shows for one thread; `undefined` (no entry) where no rule can be set. */
export interface AccountRuleMenuState {
  readonly rule: AccountThreadRule;
  /** The server holds the most rules it keeps and this thread has none, so it refuses a new one. */
  readonly full: boolean;
}

/** A thread as the entry reads it. */
export interface AccountRuleMenuThread {
  readonly id: string;
  readonly lineage: Parameters<typeof isListedThreadLineage>[0];
  readonly archivedAt?: string | null;
  readonly deletedAt?: string | null;
}

type Rules = { readonly [threadId: string]: AccountThreadRule };

const PICKS: ReadonlyArray<readonly [AccountRuleMenuId, StoredAccountThreadRule | null]> = [
  [FOLLOW_ORDER, null],
  [PIN_TO_ACCOUNT, "pin"],
  [PAUSE_INSTEAD, "pause"],
];

const ruleOf = (rules: Rules, threadId: string): AccountThreadRule =>
  Object.hasOwn(rules, threadId) ? rules[threadId]! : "follow";

/**
 * The entry's state, or `undefined` for no entry: the client may not change settings, the server's
 * settings are not loaded (or predate the rules), or the thread is a sub-agent, side chat or
 * workflow step, or deleted (the threads the Settings list offers). An archived thread shows the
 * entry only while it has a rule, so the rule can still be changed or removed.
 */
export function accountRuleMenuState(input: {
  readonly thread: AccountRuleMenuThread | null;
  readonly rules: Rules | null | undefined;
  readonly canWriteSettings: boolean;
}): AccountRuleMenuState | undefined {
  const { thread, rules } = input;
  if (!input.canWriteSettings || thread === null || rules == null) return undefined;
  if (!isListedThreadLineage(thread.lineage) || thread.deletedAt != null) return undefined;
  const rule = ruleOf(rules, thread.id);
  if (thread.archivedAt != null && rule === "follow") return undefined;
  return {
    rule,
    full: !Object.hasOwn(rules, thread.id) && Object.keys(rules).length >= ACCOUNT_THREAD_RULES_MAX,
  };
}

/** The "Account rule" entry with its three picks, the thread's rule checked, or none. */
export function accountRuleMenuItems(
  state: AccountRuleMenuState | undefined,
): ReadonlyArray<ContextMenuItem<AccountRuleMenuId>> {
  if (state === undefined) return [];
  const children = PICKS.map(([id, rule]): ContextMenuItem<AccountRuleMenuId> => {
    const checked = (rule ?? "follow") === state.rule;
    return {
      id,
      label: rule === null ? "Follow the order" : ruleLabel(rule),
      checked,
      ...(rule !== null && state.full && !checked
        ? { disabled: true, detail: `at most ${ACCOUNT_THREAD_RULES_MAX} rules` }
        : {}),
    };
  });
  return [{ id: ACCOUNT_RULE_MENU, label: "Account rule", icon: "clock", children }];
}

export function isAccountRuleMenuId(id: string): id is AccountRuleMenuId {
  return id === ACCOUNT_RULE_MENU || id.startsWith(`${ACCOUNT_RULE_MENU}:`);
}

/**
 * The settings patch of one pick: that one thread's entry (`null` removes it, back to the order).
 * None when the pick is the thread's rule already, or a new rule the server would refuse as full.
 */
export function accountRuleMenuPatch(
  pick: AccountRuleMenuId,
  threadId: string,
  rules: Rules,
): ServerSettingsPatch | null {
  const found = PICKS.find(([id]) => id === pick);
  if (found === undefined) return null;
  const next = found[1];
  if ((next ?? "follow") === ruleOf(rules, threadId)) return null;
  if (
    next !== null &&
    !Object.hasOwn(rules, threadId) &&
    Object.keys(rules).length >= ACCOUNT_THREAD_RULES_MAX
  ) {
    return null;
  }
  return accountThreadRulePatch(threadId, next);
}
