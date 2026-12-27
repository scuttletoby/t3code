// The top orchestrator thread's banner shows the commands its sub-agents' guards refused.
import type { GuardApproval } from "@t3tools/contracts/settings";
import { describe, expect, it } from "vite-plus/test";

import { approvalsForThread, commandSize, shownParts } from "./guardApprovals.logic";

const approval = (id: string, threadId: string, topThreadId: string): GuardApproval => ({
  id,
  guard: "actions-disable-guard",
  command: "git push origin HEAD",
  cwd: "/work/repo",
  reason: "disables a workflow",
  scripts: [],
  commandSha256: "0".repeat(64),
  createdAt: 1,
  threadId,
  threadTitle: null,
  topThreadId,
  topThreadTitle: "Root",
});

describe("approvalsForThread", () => {
  it("shows a grandchild's request in the root thread, not in the child or the grandchild", () => {
    const approvals = [approval("aaaaaaaaaaaaaaaa", "grandchild", "root")];
    expect(approvalsForThread(approvals, "root").map((each) => each.id)).toEqual([
      "aaaaaaaaaaaaaaaa",
    ]);
    expect(approvalsForThread(approvals, "child")).toEqual([]);
    expect(approvalsForThread(approvals, "grandchild")).toEqual([]);
  });

  it("shows a one-time override request in both its requesting thread and its top thread", () => {
    const override: GuardApproval = {
      ...approval("bbbbbbbbbbbbbbbb", "child", "root"),
      guard: "usage-guard",
      kind: "override",
      title: "Fix #2382",
      toolName: "mcp__t3-code__delegate_task",
    };
    expect(approvalsForThread([override], "child").map((each) => each.id)).toEqual([
      "bbbbbbbbbbbbbbbb",
    ]);
    expect(approvalsForThread([override], "root").map((each) => each.id)).toEqual([
      "bbbbbbbbbbbbbbbb",
    ]);
    expect(approvalsForThread([override], "other")).toEqual([]);
  });
});

describe("shownParts", () => {
  it("shows hidden, reordering and odd characters as marked escapes, keeping newlines", () => {
    const command = "rm -rf build\u202E\u200B\t\u00A0x\u2028\ny";
    const parts = shownParts(command);
    expect(parts.filter((part) => part.escaped).map((part) => part.text)).toEqual([
      "\\u{202E}",
      "\\u{200B}",
      "\\u{0009}",
      "\\u{00A0}",
      "\\u{2028}",
    ]);
    expect(parts.map((part) => part.text).join("")).toContain("x\\u{2028}\ny");
    expect(commandSize(command).text).toBe("2 lines, 20 characters");
  });
});
