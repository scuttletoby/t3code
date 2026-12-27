/**
 * Fork (account failover, fork issue 881): the "Account rule" entry both thread menus call. No app
 * graph here, so upstream's hook tests load it; threadAccountRuleMenuRuntime.ts installs the reads
 * and saves when the app loads it. Before that: no entry.
 */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";

import {
  type AccountRuleMenuId,
  type AccountRuleMenuState,
  isAccountRuleMenuId,
} from "./threadAccountRuleMenu.logic";

interface AccountRuleMenuRuntime {
  readonly read: (threadRef: ScopedThreadRef) => AccountRuleMenuState | undefined;
  readonly run: (threadRef: ScopedThreadRef, id: AccountRuleMenuId) => void;
}

let runtime: AccountRuleMenuRuntime | null = null;

export function installAccountRuleMenuRuntime(next: AccountRuleMenuRuntime): void {
  runtime = next;
}

/** The entry's state for the thread menu, or none. Synchronous, so the menu opens at once. */
export function readAccountRuleMenuState(
  threadRef: ScopedThreadRef,
): AccountRuleMenuState | undefined {
  return runtime?.read(threadRef);
}

/** Runs an "Account rule" pick and answers true; any other menu id answers false (the caller's). */
export function runIfAccountRuleMenuAction(threadRef: ScopedThreadRef, id: string): boolean {
  if (!isAccountRuleMenuId(id)) return false;
  runtime?.run(threadRef, id);
  return true;
}
