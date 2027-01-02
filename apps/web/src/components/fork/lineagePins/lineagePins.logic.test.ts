// Fork (lineage pins, issue 2098): which threads an orchestrator's Lineage pins on top.
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { ProjectId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { lineagePins, pinnedUnder, type PinnableThread } from "./lineagePins.logic";

const game = ProjectId.make("project-game");
const thread = (id: string, projectId = game): PinnableThread => ({
  id: ThreadId.make(id),
  projectId,
  title: id,
});
const ORCH = thread("orch");
const threads = new Map(
  [
    ORCH,
    thread("gardener"),
    thread("sub-b"),
    thread("sub-a"),
    thread("elsewhere", ProjectId.make("p2")),
  ].map((entry) => [entry.id, entry]),
);
const id = ThreadId.make;
const roles: ResolvedThreadRoles = {
  assistant: null,
  orchestrators: new Map([[game, ORCH.id]]),
  subOrchestrators: new Map([
    [id("sub-b"), ORCH.id],
    [id("sub-a"), ORCH.id],
    [id("elsewhere"), ORCH.id],
    [id("not-loaded"), ORCH.id],
    [id("other-lead"), id("someone-else")],
  ]),
  gardeners: new Map([[id("gardener"), ORCH.id]]),
};

describe("lineagePins", () => {
  it("pins the orchestrator's gardener, then its loaded sub-orchestrators of any project by title", () => {
    expect(
      lineagePins({ open: ORCH, threads, roles }).map((pin) => [pin.role, pin.thread.id]),
    ).toEqual([
      ["gardener", "gardener"],
      ["subOrchestrator", "elsewhere"],
      ["subOrchestrator", "sub-a"],
      ["subOrchestrator", "sub-b"],
    ]);
  });

  it("pins nothing for a thread that is not its project's orchestrator, or without roles", () => {
    expect(lineagePins({ open: thread("sub-a"), threads, roles })).toEqual([]);
    expect(lineagePins({ open: ORCH, threads, roles: undefined })).toEqual([]);
  });

  it("leads a sub-orchestrator and a gardener back to their orchestrator, and nothing else anywhere", () => {
    expect(pinnedUnder(id("sub-a"), roles)).toEqual({ role: "subOrchestrator", leader: ORCH.id });
    expect(pinnedUnder(id("gardener"), roles)).toEqual({ role: "gardener", leader: ORCH.id });
    expect(pinnedUnder(ORCH.id, roles)).toBeNull();
    expect(pinnedUnder(id("sub-a"), undefined)).toBeNull();
  });
});
