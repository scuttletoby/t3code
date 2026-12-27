/**
 * Fork (account failover, fork issue 881): the Settings list of per-thread account rules
 * (`accountThreadRules`). A thread without a rule follows the account order, so the list holds only
 * pinned and paused threads; choosing "Follow the order" removes the thread's entry. Every save is
 * that one thread's key (`replaceEntries` on the server), so saves for different threads keep both.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { isListedThreadLineage } from "@t3tools/contracts/orchestrationV2";
import {
  ACCOUNT_THREAD_RULES_MAX,
  type AccountThreadRule,
  type ServerSettingsPatch,
} from "@t3tools/contracts/settings";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";

/** The rules a thread may be given here; `follow` is the default, so it is never stored. */
export type StoredAccountThreadRule = Exclude<AccountThreadRule, "follow">;

export const ACCOUNT_THREAD_RULE_OPTIONS: ReadonlyArray<{
  readonly value: StoredAccountThreadRule;
  readonly label: string;
  readonly description: string;
}> = [
  {
    value: "pin",
    label: "Pin to its account",
    description:
      "The account order never moves the thread: its handoff starts the new session on the thread's own account, and nothing hands off early because that account is spent.",
  },
  {
    value: "pause",
    label: "Pause instead of moving",
    description:
      "The account order never moves the thread. Holding its next tool call until its account has room comes with the clean pause; until then it stays on its account as Pin does.",
  },
];

export const ruleLabel = (rule: StoredAccountThreadRule): string =>
  ACCOUNT_THREAD_RULE_OPTIONS.find((option) => option.value === rule)?.label ?? rule;

export interface AccountThreadRuleRow {
  readonly threadId: string;
  /** Null when this environment lists no such thread (deleted, or not loaded yet). */
  readonly title: string | null;
  readonly archived: boolean;
  readonly rule: StoredAccountThreadRule;
}

type Rules = { readonly [threadId: string]: AccountThreadRule };
type Shell = Pick<EnvironmentThreadShell, "id" | "title" | "archivedAt" | "lineage" | "updatedAt">;

/**
 * One row per stored rule, known threads first by title, then unknown ones by id. A stored
 * `follow` (written by hand) is the default anyway, so it is not listed.
 */
export function accountThreadRuleRows(
  rules: Rules,
  shells: ReadonlyArray<Shell>,
): ReadonlyArray<AccountThreadRuleRow> {
  const byId = new Map(shells.map((shell) => [shell.id as string, shell]));
  return Object.entries(rules)
    .flatMap(([threadId, rule]) => {
      if (rule === "follow") return [];
      const shell = byId.get(threadId);
      return [
        {
          threadId,
          title: shell?.title ?? null,
          archived: shell?.archivedAt != null,
          rule,
        },
      ];
    })
    .toSorted(
      (a, b) =>
        Number(a.title === null) - Number(b.title === null) ||
        (a.title ?? "").localeCompare(b.title ?? "") ||
        a.threadId.localeCompare(b.threadId),
    );
}

/**
 * The threads a rule can be added for: this environment's listed threads (no sub-agents, side
 * chats or workflow steps, which start on a new thread anyway) that are not archived and have no
 * rule yet, most recently updated first.
 */
export function accountThreadRuleCandidates(
  rules: Rules,
  shells: ReadonlyArray<Shell>,
): ReadonlyArray<{ readonly threadId: string; readonly title: string }> {
  return shells
    .filter(
      (shell) =>
        shell.archivedAt === null &&
        isListedThreadLineage(shell.lineage) &&
        (!Object.hasOwn(rules, shell.id) || rules[shell.id] === "follow"),
    )
    .toSorted((a, b) => b.updatedAt.localeCompare(a.updatedAt) || a.id.localeCompare(b.id))
    .map((shell) => ({ threadId: shell.id as string, title: shell.title }));
}

/** One thread's save: its rule, or `null` (back to following the order) to remove its entry. */
export function accountThreadRulePatch(
  threadId: string,
  rule: StoredAccountThreadRule | null,
): ServerSettingsPatch {
  return { accountThreadRules: { [threadId]: rule } };
}

/** Why a new rule cannot be added, or null. The server refuses a save over the cap. */
export function accountThreadRuleAddProblem(rules: Rules, threadId: string): string | null {
  if (Object.hasOwn(rules, threadId)) return null;
  return Object.keys(rules).length >= ACCOUNT_THREAD_RULES_MAX
    ? `At most ${ACCOUNT_THREAD_RULES_MAX} threads can have a rule. Remove one first.`
    : null;
}

/** The row's status line: how many threads are pinned and paused. */
export function accountThreadRulesSummary(rows: ReadonlyArray<AccountThreadRuleRow>): string {
  const pinned = rows.filter((row) => row.rule === "pin").length;
  const paused = rows.filter((row) => row.rule === "pause").length;
  if (pinned === 0 && paused === 0) return "Every thread follows the order";
  return [pinned > 0 ? `${pinned} pinned` : null, paused > 0 ? `${paused} paused` : null]
    .filter((part) => part !== null)
    .join(", ");
}
