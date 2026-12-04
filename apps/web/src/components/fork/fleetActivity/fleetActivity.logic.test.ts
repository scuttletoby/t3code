// Fork (fleet activity): what an orchestrator's side panel shows in place of the lineage panel.
// Each test names the question it answers.
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  type FleetMachineInput,
  type FleetThread,
  fleetActivityView,
  fleetCountsText,
} from "./fleetActivity.logic";

const here = EnvironmentId.make("env-here");
const far = EnvironmentId.make("env-far");
const game = ProjectId.make("project-game");

const thread = (
  id: string,
  changes: Partial<Omit<FleetThread, "lineage">> & { readonly parent?: string } = {},
): FleetThread => ({
  environmentId: here,
  id: ThreadId.make(id),
  projectId: game,
  title: id,
  delegatedFrom: null,
  running: false,
  ...changes,
  lineage: { parentThreadId: changes.parent === undefined ? null : ThreadId.make(changes.parent) },
});
const ROLES: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map([
  [
    here,
    {
      assistant: null,
      orchestrators: new Map([[game, ThreadId.make("lead")]]),
      subOrchestrators: new Map([
        [ThreadId.make("sub-a"), ThreadId.make("lead")],
        [ThreadId.make("sub-gone"), ThreadId.make("lead")],
      ]),
    },
  ],
]);
const SHELLS = [
  thread("lead", { running: true }),
  thread("sub-a", { running: true }),
  // Under sub-a: a writer here, its own sub-agent, and a delegate on the far machine.
  thread("writer", { parent: "sub-a", running: true }),
  thread("writer-helper", { parent: "writer", running: true }),
  thread("far-lens", {
    environmentId: far,
    running: true,
    delegatedFrom: { environmentId: here, threadId: ThreadId.make("sub-a") },
  }),
  // Under the lead directly, and one that finished.
  thread("ops", { parent: "lead", running: true }),
  thread("done", { parent: "lead", running: false }),
  // Not under the lead: another tree, and a loop that must not hang.
  thread("stranger", { parent: "elsewhere", running: true }),
  thread("loop-a", { parent: "loop-b", running: true }),
  thread("loop-b", { parent: "loop-a", running: true }),
];
const queue = (items: Array<[string, string | null, string | null]>) => ({
  notesAt: 1,
  more: 0,
  items: items.map(([id, parent, why]) => ({
    id,
    source: "queue" as const,
    parentThreadId: parent === null ? null : ThreadId.make(parent),
    why,
  })),
});
const MACHINES: ReadonlyArray<FleetMachineInput> = [
  {
    environmentId: here,
    label: "home",
    online: true,
    slotQueue: queue([
      ["lens-1", "sub-a", "PR #1 not green yet"],
      ["w-2", "lead", null],
      ["w-other", "someone-else", "no room"],
    ]),
  },
  { environmentId: far, label: "far", online: true },
  { environmentId: EnvironmentId.make("env-off"), label: "laptop", online: false },
];
const ref = (id: string, environmentId = here) => ({
  environmentId,
  threadId: ThreadId.make(id),
  title: id,
});
const view = (open: string) =>
  fleetActivityView({
    open: { environmentId: here, threadId: ThreadId.make(open) },
    shells: SHELLS,
    roles: ROLES,
    machines: MACHINES,
  });

describe("fleetActivityView", () => {
  it("an orchestrator: its sub-orchestrators, then running threads per machine under the nearest lead, and the filler's queue for them", () => {
    const shown = view("lead");
    expect(shown).toEqual({
      subOrchestrators: [{ ...ref("sub-a"), running: true, runningUnder: 3 }],
      machines: [
        {
          environmentId: far,
          label: "far",
          running: 1,
          groups: [{ lead: ref("sub-a"), threads: [ref("far-lens", far)] }],
          queued: [],
        },
        {
          environmentId: here,
          label: "home",
          running: 3,
          groups: [
            { lead: ref("sub-a"), threads: [ref("writer"), ref("writer-helper")] },
            { lead: ref("lead"), threads: [ref("ops")] },
          ],
          queued: [
            { id: "lens-1", why: "PR #1 not green yet", lead: ref("sub-a") },
            { id: "w-2", why: null, lead: ref("lead") },
          ],
        },
      ],
      offline: ["laptop"],
      running: 4,
      queued: 2,
    });
    expect(fleetCountsText(shown!)).toBe("1 sub-orchestrator · 4 running · 2 queued");
  });

  it("a sub-orchestrator: only what works under it; any other thread: none", () => {
    const shown = view("sub-a");
    expect(shown?.subOrchestrators).toEqual([]);
    expect(shown?.machines.flatMap((m) => m.groups.flatMap((g) => g.threads))).toEqual([
      ref("far-lens", far),
      ref("writer"),
      ref("writer-helper"),
    ]);
    expect(shown?.queued).toBe(1);
    expect(fleetCountsText(shown!)).toBe("3 running · 1 queued");
    expect(view("writer")).toBeNull();
    expect(view("missing")).toBeNull();
  });

  it("says what the queue read left out: the server's caps and items past the list", () => {
    const withQueue = (slotQueue: FleetMachineInput["slotQueue"]) =>
      fleetActivityView({
        open: { environmentId: here, threadId: ThreadId.make("lead") },
        shells: SHELLS,
        roles: ROLES,
        machines: [{ environmentId: here, label: "home", online: true, slotQueue }],
      })?.machines[0]?.queueNote;
    expect(withQueue(queue([]))).toBeUndefined();
    expect(withQueue({ ...queue([]), more: 4, note: "2 item files over 64 KB left out." })).toBe(
      "2 item files over 64 KB left out. 4 more queued, not listed.",
    );
  });
});
