// Fork (fleet activity): what an orchestrator's side panel shows in place of the lineage panel.
// Each test names the question it answers.
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, ProviderDriverKind, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  type FleetMachineInput,
  type FleetThread,
  fleetActivityView,
  fleetCountsText,
  fleetRemoteTasks,
  gardenerRunText,
} from "./fleetActivity.logic";
import { fleetMachineStatus } from "../workPanel/capacity.logic";

const here = EnvironmentId.make("env-here");
const off = EnvironmentId.make("env-off");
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
      gardeners: new Map([[ThreadId.make("tend"), ThreadId.make("lead")]]),
    },
  ],
]);
const SHELLS = [
  thread("lead", { running: true }),
  thread("sub-a", { running: true }),
  thread("tend", { running: false }),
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
    gardeners: [
      {
        name: "game",
        threadId: ThreadId.make("tend"),
        lastRunAt: 1_000,
        result: "findings",
        findings: 4,
        why: null,
        reportUrl: "https://github.com/owner/repo/issues/7",
      },
    ],
  },
  { environmentId: far, label: "far", online: true },
  { environmentId: off, label: "laptop", online: false },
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
      gardener: {
        ...ref("tend"),
        running: false,
        name: "game",
        lastRunAt: 1_000,
        result: "findings",
        findings: 4,
        why: null,
        reportUrl: "https://github.com/owner/repo/issues/7",
      },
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
      offline: [{ environmentId: off, label: "laptop", tasks: [] }],
      running: 4,
      queued: 2,
    });
    expect(fleetCountsText(shown!)).toBe("1 sub-orchestrator · 4 running · 2 queued");
  });

  it("a sub-orchestrator: only what works under it; any other thread: none", () => {
    const shown = view("sub-a");
    expect(shown?.subOrchestrators).toEqual([]);
    expect(shown?.gardener).toBeNull();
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

  it("the gardener row: its result and last run, or why it has none", () => {
    const gardener = view("lead")!.gardener!;
    const hour = 60 * 60 * 1000;
    expect(gardenerRunText(gardener, 1_000 + 3 * hour)).toBe("4 findings · last run 3 h ago");
    expect(gardenerRunText({ ...gardener, result: "ok", findings: 0 }, 1_000 + hour)).toBe(
      "ok · last run 1 h ago",
    );
    expect(
      gardenerRunText({ ...gardener, result: "failed", why: "no run for over two days." }, 1_000),
    ).toBe("failed · last run less than a minute ago · no run for over two days.");
    expect(gardenerRunText({ ...gardener, result: null, lastRunAt: null }, 0)).toBe("no run yet");
    expect(
      gardenerRunText({ ...gardener, result: "failed", lastRunAt: null, why: "broken." }, 0),
    ).toBe("failed: broken.");
    // A gardener thread no machine-file project names: the row says how to link it.
    const unnamed = fleetActivityView({
      open: { environmentId: here, threadId: ThreadId.make("lead") },
      shells: SHELLS,
      roles: ROLES,
      machines: MACHINES.map((machine) => ({ ...machine, gardeners: undefined })),
    })!.gardener!;
    expect(unnamed.name).toBeNull();
    expect(gardenerRunText(unnamed, 0)).toMatch(/names this thread/u);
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

  it("lists what the machine's supervisor would send about this project, would-send first", () => {
    const row = (key: string, wouldSend: boolean, projects: ReadonlyArray<string>) => ({
      kind: "ended_no_report" as const,
      subject: "thread:writer",
      evidence: `${key}: ended without a report.`,
      key,
      ticks: wouldSend ? 2 : 1,
      wouldSend,
      threads: ["writer"],
      projects: [...projects],
    });
    const machine = (supervisor: FleetMachineInput["supervisor"]) =>
      fleetActivityView({
        open: { environmentId: here, threadId: ThreadId.make("lead") },
        shells: SHELLS,
        roles: ROLES,
        machines: [{ environmentId: here, label: "home", online: true, supervisor }],
      })?.machines[0]?.supervisor;
    const shown = machine({
      dryRun: true,
      tickedAt: 0,
      tick: 2,
      unread: ["links"],
      rows: [row("a", false, [game]), row("b", true, [game]), row("c", true, ["project-other"])],
      silence: [],
    });
    expect(shown?.wouldSend).toBe(1);
    expect(shown?.rows.map((entry) => [entry.key, entry.status])).toEqual([
      ["b", "would send"],
      ["a", "seen on 1 tick"],
    ]);
    expect(shown?.note).toBe("Not read on its last tick: links.");
    expect(machine(undefined)).toBeUndefined();
  });
});

describe("a task on an offline machine (fork issue 1599)", () => {
  const claude = ProviderDriverKind.make("claudeAgent");
  const remote = (threadId: string, status: string, environmentId = off) => ({
    status,
    title: null,
    providerInstanceId: "claudeAgent",
    remoteChild: { environmentId, threadId: ThreadId.make(threadId), title: `task ${threadId}` },
  });

  it("is listed under its machine with the record's icon, while the machine is offline", () => {
    const records = [
      remote("stuck", "running"),
      remote("done", "completed"),
      { status: "running", title: "local", providerInstanceId: "claudeAgent" },
    ];
    const tasks = fleetRemoteTasks(records, () => claude);
    const shown = (machines: ReadonlyArray<FleetMachineInput>) =>
      fleetActivityView({
        open: { environmentId: here, threadId: ThreadId.make("lead") },
        shells: SHELLS,
        roles: ROLES,
        machines,
        remoteTasks: tasks,
      });
    expect(shown(MACHINES)?.offline).toEqual([
      {
        environmentId: off,
        label: "laptop",
        tasks: [
          {
            environmentId: off,
            threadId: ThreadId.make("stuck"),
            title: "task stuck",
            driver: claude,
            status: "running",
          },
        ],
      },
    ]);
    // The machine comes back: no offline row; its thread shows from its own shell instead.
    const back = MACHINES.map((machine) =>
      machine.environmentId === off ? { ...machine, online: true } : machine,
    );
    expect(shown(back)?.offline).toEqual([]);
  });

  it("is listed while its machine is switched off here (fork issue 1853), and not while that machine first connects", () => {
    const tasks = fleetRemoteTasks([remote("stuck", "running")], () => claude);
    // As the fleet view reads each machine: online unless its status is unreachable.
    const offlineRows = (phase: EnvironmentConnectionPhase, enabled: boolean) =>
      fleetActivityView({
        open: { environmentId: here, threadId: ThreadId.make("lead") },
        shells: SHELLS,
        roles: ROLES,
        machines: MACHINES.map((machine) =>
          machine.environmentId === off
            ? {
                ...machine,
                online:
                  fleetMachineStatus({ entry: { enabled }, connection: { phase } }, () => ({
                    kind: "pending",
                  })).kind !== "unreachable",
              }
            : machine,
        ),
        remoteTasks: tasks,
      })?.offline.map((row) => row.tasks.map((task) => task.threadId));
    expect(offlineRows("available", false)).toEqual([[ThreadId.make("stuck")]]);
    expect(offlineRows("available", true)).toEqual([]);
    expect(offlineRows("connecting", true)).toEqual([]);
  });

  it("keeps only each thread's latest record, so a reopened then finished task leaves", () => {
    expect(
      fleetRemoteTasks([remote("again", "running"), remote("again", "completed")], () => claude),
    ).toEqual([]);
  });
});
