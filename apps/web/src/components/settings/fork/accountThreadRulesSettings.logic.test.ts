import { ACCOUNT_THREAD_RULES_MAX, type AccountThreadRule } from "@t3tools/contracts/settings";
import { describe, expect, it } from "vite-plus/test";

import {
  accountThreadRuleAddProblem,
  accountThreadRuleCandidates,
  accountThreadRulePatch,
  accountThreadRuleRows,
  accountThreadRulesSummary,
} from "./accountThreadRulesSettings.logic";

type Shell = Parameters<typeof accountThreadRuleRows>[1][number];

const top = { rootThreadId: "x", parentThreadId: null, relationshipToParent: null } as const;
const shell = (id: string, title: string, extra: Partial<Shell> = {}): Shell =>
  ({
    id,
    title,
    archivedAt: null,
    lineage: top,
    updatedAt: "2026-11-29T10:00:00.000Z",
    ...extra,
  }) as Shell;

describe("account thread rules in Settings", () => {
  it("lists each pinned or paused thread by title, unknown threads last by id, and no follow entry", () => {
    const rules: Record<string, AccountThreadRule> = {
      "t-gone": "pin",
      "t-b": "pause",
      "t-a": "pin",
      "t-follow": "follow",
      "t-arch": "pin",
    };
    const rows = accountThreadRuleRows(rules, [
      shell("t-a", "Alpha"),
      shell("t-b", "Beta"),
      shell("t-follow", "Follows"),
      shell("t-arch", "Old", { archivedAt: "2026-11-01T00:00:00.000Z" }),
    ]);
    expect(rows).toEqual([
      { threadId: "t-a", title: "Alpha", archived: false, rule: "pin" },
      { threadId: "t-b", title: "Beta", archived: false, rule: "pause" },
      { threadId: "t-arch", title: "Old", archived: true, rule: "pin" },
      { threadId: "t-gone", title: null, archived: false, rule: "pin" },
    ]);
    expect(accountThreadRulesSummary(rows)).toBe("3 pinned, 1 paused");
    expect(accountThreadRulesSummary([])).toBe("Every thread follows the order");
  });

  it("offers only listed, unarchived threads without a rule, newest first", () => {
    const candidates = accountThreadRuleCandidates({ "t-pinned": "pin", "t-follow": "follow" }, [
      shell("t-old", "Old one", { updatedAt: "2026-11-01T00:00:00.000Z" }),
      shell("t-new", "New one", { updatedAt: "2026-11-29T12:00:00.000Z" }),
      shell("t-pinned", "Pinned"),
      shell("t-follow", "Stored follow"),
      shell("t-arch", "Archived", { archivedAt: "2026-11-02T00:00:00.000Z" }),
      shell("t-sub", "Sub-agent", {
        lineage: {
          rootThreadId: "t-new",
          parentThreadId: "t-new",
          relationshipToParent: "subagent",
        } as unknown as Shell["lineage"],
      }),
    ]);
    expect(candidates).toEqual([
      { threadId: "t-new", title: "New one" },
      { threadId: "t-follow", title: "Stored follow" },
      { threadId: "t-old", title: "Old one" },
    ]);
  });

  it("saves one thread's key: a rule, or null to follow the order again", () => {
    expect(accountThreadRulePatch("t-a", "pause")).toEqual({
      accountThreadRules: { "t-a": "pause" },
    });
    expect(accountThreadRulePatch("t-a", null)).toEqual({ accountThreadRules: { "t-a": null } });
  });

  it("refuses a new thread at the cap, but not a change to a thread that has a rule", () => {
    const full = Object.fromEntries(
      Array.from({ length: ACCOUNT_THREAD_RULES_MAX }, (_, index) => [`t-${index}`, "pin"]),
    ) as Record<string, AccountThreadRule>;
    expect(accountThreadRuleAddProblem(full, "t-new")).toBe(
      `At most ${ACCOUNT_THREAD_RULES_MAX} threads can have a rule. Remove one first.`,
    );
    expect(accountThreadRuleAddProblem(full, "t-0")).toBeNull();
    expect(accountThreadRuleAddProblem({}, "t-new")).toBeNull();
  });
});
