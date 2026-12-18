// The top orchestrator thread's banner shows the commands its sub-agents' guards refused.
import type { GuardApproval } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { approvalsForThread } from "./guardApprovals.logic";

const approval = (id: string, threadId: string, topThreadId: string): GuardApproval => ({
  id,
  guard: "actions-disable-guard",
  command: "git push origin HEAD",
  cwd: "/work/repo",
  reason: "disables a workflow",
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
});
