// Fork (account failover, fork issue 881): the thread menu's "Account rule" entry: which threads
// get it, which pick shows checked, the one settings patch each pick saves, and the entry module
// that both thread menus call before and after the app installs its runtime. Each test names the
// question it answers.
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ACCOUNT_THREAD_RULES_MAX } from "@t3tools/contracts/settings";
import { describe, expect, it, vi } from "vite-plus/test";

import {
  installAccountRuleMenuRuntime,
  readAccountRuleMenuState,
  runIfAccountRuleMenuAction,
} from "./threadAccountRuleMenu";
import {
  ACCOUNT_RULE_MENU,
  accountRuleMenuItems,
  accountRuleMenuPatch,
  accountRuleMenuState,
  FOLLOW_ORDER,
  PAUSE_INSTEAD,
  PIN_TO_ACCOUNT,
} from "./threadAccountRuleMenu.logic";

const topLevel = { parentThreadId: null, relationshipToParent: null, rootThreadId: "t" } as never;
const thread = (id: string, changes: object = {}) => ({
  id,
  lineage: topLevel,
  archivedAt: null,
  deletedAt: null,
  ...changes,
});
const state = (
  self: ReturnType<typeof thread> | null,
  rules: Record<string, "follow" | "pin" | "pause"> | null,
  canWriteSettings = true,
) => accountRuleMenuState({ thread: self, rules, canWriteSettings });
const picks = (value: ReturnType<typeof state>) =>
  accountRuleMenuItems(value)[0]?.children?.map((item) => [
    item.id,
    item.label,
    item.checked === true ? "checked" : (item.detail ?? null),
  ]);
const fullRules = Object.fromEntries(
  Array.from({ length: ACCOUNT_THREAD_RULES_MAX }, (_, i) => [`other-${i}`, "pin" as const]),
);

describe("thread menu Account rule entry", () => {
  it("no entry where no rule can be set: no settings right, settings not loaded, a child, a deleted thread, or an archived one without a rule", () => {
    expect(state(thread("a"), {}, false)).toBeUndefined();
    expect(state(thread("a"), null)).toBeUndefined();
    expect(state(null, {})).toBeUndefined();
    const subagent = { parentThreadId: "p", relationshipToParent: "subagent", rootThreadId: "p" };
    expect(state(thread("a", { lineage: subagent }), {})).toBeUndefined();
    expect(state(thread("a", { deletedAt: "x" }), { a: "pin" })).toBeUndefined();
    expect(state(thread("a", { archivedAt: "x" }), {})).toBeUndefined();
    // An archived thread with a rule keeps the entry, so the rule can be changed or removed.
    expect(state(thread("a", { archivedAt: "x" }), { a: "pause" })).toEqual({
      rule: "pause",
      full: false,
    });
    expect(accountRuleMenuItems(undefined)).toEqual([]);
  });

  it("the thread's rule shows checked: Follow the order without an entry, else its stored rule", () => {
    expect(accountRuleMenuItems(state(thread("a"), {}))[0]).toMatchObject({
      id: ACCOUNT_RULE_MENU,
      label: "Account rule",
    });
    expect(picks(state(thread("a"), { b: "pin" }))).toEqual([
      [FOLLOW_ORDER, "Follow the order", "checked"],
      [PIN_TO_ACCOUNT, "Pin to its account", null],
      [PAUSE_INSTEAD, "Pause instead of moving", null],
    ]);
    expect(picks(state(thread("a"), { a: "pause" }))?.map(([, , mark]) => mark)).toEqual([
      null,
      null,
      "checked",
    ]);
  });

  it("the server keeps no more rules: a thread without one cannot get one, a thread with one can still change it", () => {
    expect(picks(state(thread("a"), fullRules))).toEqual([
      [FOLLOW_ORDER, "Follow the order", "checked"],
      [PIN_TO_ACCOUNT, "Pin to its account", `at most ${ACCOUNT_THREAD_RULES_MAX} rules`],
      [PAUSE_INSTEAD, "Pause instead of moving", `at most ${ACCOUNT_THREAD_RULES_MAX} rules`],
    ]);
    expect(accountRuleMenuPatch(PIN_TO_ACCOUNT, "a", fullRules)).toBeNull();
    const withA = { ...fullRules, a: "pin" as const };
    expect(state(thread("a"), withA)?.full).toBe(false);
    expect(accountRuleMenuPatch(PAUSE_INSTEAD, "a", withA)).toEqual({
      accountThreadRules: { a: "pause" },
    });
  });

  it("a pick saves that one thread's entry; Follow the order removes it; the rule it has already saves nothing", () => {
    expect(accountRuleMenuPatch(PIN_TO_ACCOUNT, "a", { b: "pause" })).toEqual({
      accountThreadRules: { a: "pin" },
    });
    expect(accountRuleMenuPatch(FOLLOW_ORDER, "a", { a: "pin", b: "pause" })).toEqual({
      accountThreadRules: { a: null },
    });
    expect(accountRuleMenuPatch(PIN_TO_ACCOUNT, "a", { a: "pin" })).toBeNull();
    expect(accountRuleMenuPatch(FOLLOW_ORDER, "a", {})).toBeNull();
    expect(accountRuleMenuPatch(ACCOUNT_RULE_MENU, "a", {})).toBeNull();
  });

  it("the entry module: no entry before the app installs its runtime, then reads and picks go to it; other menu ids stay the caller's", () => {
    const ref = { environmentId: EnvironmentId.make("local"), threadId: ThreadId.make("a") };
    expect(readAccountRuleMenuState(ref)).toBeUndefined();
    expect(runIfAccountRuleMenuAction(ref, PIN_TO_ACCOUNT)).toBe(true);
    const run = vi.fn();
    const installed = { rule: "pin" as const, full: false };
    installAccountRuleMenuRuntime({ read: () => installed, run });
    expect(readAccountRuleMenuState(ref)).toBe(installed);
    expect(runIfAccountRuleMenuAction(ref, FOLLOW_ORDER)).toBe(true);
    expect(run).toHaveBeenCalledWith(ref, FOLLOW_ORDER);
    expect(runIfAccountRuleMenuAction(ref, "copy")).toBe(false);
    expect(run).toHaveBeenCalledTimes(1);
  });
});
