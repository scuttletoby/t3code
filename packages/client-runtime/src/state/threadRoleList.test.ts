// Fork (calm sidebar): the Settings list of thread roles (web and phone): which pointers it marks,
// what Remove and a pick save, and which threads a role offers. Each test names its question.
import { ThreadId, type ThreadRoles } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  removeRolePatch,
  roleCandidates,
  roleEntryText,
  roleListEntries,
  type RoleListThread,
  roleSlots,
  setRolePatch,
} from "./threadRoles.ts";
const topLevel = { parentThreadId: null, relationshipToParent: null, rootThreadId: "t" } as never;
const thread = (id: string, projectId: string, changes: Partial<RoleListThread> = {}) =>
  ({
    id,
    projectId,
    title: `Thread ${id}`,
    lineage: topLevel,
    delegatedFrom: null,
    archivedAt: null,
    deletedAt: null,
    ...changes,
  }) as RoleListThread;

const ROLES = {
  assistant: "helper",
  orchestrators: {
    "project-game": "lead",
    "project-site": "gone",
    "project-docs": "archived",
    "project-app": "wanderer",
    "project-api": "subagent",
    "project-web": "deleted",
  },
} as unknown as ThreadRoles;

const THREADS = [
  thread("helper", "project-scratch"),
  thread("lead", "project-game"),
  thread("archived", "project-docs", { archivedAt: "2026-11-01T00:00:00.000Z" }),
  thread("wanderer", "project-game"),
  thread("subagent", "project-api", {
    lineage: { parentThreadId: "p", relationshipToParent: "subagent", rootThreadId: "p" } as never,
  }),
  thread("deleted", "project-web", { deletedAt: "2026-11-02T00:00:00.000Z" }),
];

describe("thread roles list", () => {
  it("no roles, or settings not loaded: an empty list", () => {
    expect(roleListEntries(null, THREADS)).toEqual([]);
    expect(roleListEntries({ assistant: null, orchestrators: {} } as ThreadRoles, [])).toEqual([]);
  });

  it("lists the assistant first, then each orchestrator, each marked when it gives no role now", () => {
    expect(
      roleListEntries(ROLES, THREADS).map((entry) => [entry.key, entry.title, entry.problem]),
    ).toEqual([
      ["assistant", "Thread helper", null],
      ["orchestrator:project-game", "Thread lead", null],
      ["orchestrator:project-site", null, "missing"],
      ["orchestrator:project-docs", "Thread archived", "archived"],
      ["orchestrator:project-app", "Thread wanderer", "moved"],
      ["orchestrator:project-api", "Thread subagent", "child"],
      // A deleted thread's title is not shown, as the assistant's t3_thread_roles does.
      ["orchestrator:project-web", null, "deleted"],
    ]);
  });

  it("names the project, and stands in for a thread or project this client does not have", () => {
    const [assistant, game, site] = roleListEntries(ROLES, THREADS);
    const title = (projectId: string) => (projectId === "project-game" ? "Game" : null);
    expect(roleEntryText(assistant!, title)).toEqual({
      role: "Assistant",
      thread: "Thread helper",
      problem: null,
    });
    expect(roleEntryText(game!, title).role).toBe("Orchestrator of Game");
    expect(roleEntryText(site!, title)).toEqual({
      role: "Orchestrator of project project-site",
      thread: "thread gone",
      problem: "missing: no such thread here",
    });
  });

  it("shows a deleted thread by its id and the deleted mark", () => {
    const deleted = roleListEntries(ROLES, THREADS).at(-1)!;
    expect(roleEntryText(deleted, () => null)).toEqual({
      role: "Orchestrator of project project-web",
      thread: "thread deleted",
      problem: "missing: the thread was deleted",
    });
  });

  it("Remove clears that one pointer alone", () => {
    const [assistant, game] = roleListEntries(ROLES, THREADS);
    expect(removeRolePatch(assistant!)).toEqual({ threadRoles: { assistant: null } });
    expect(removeRolePatch(game!)).toEqual({
      threadRoles: { orchestrators: { "project-game": null } },
    });
  });
});

describe("roles a person may set (the phone's Calm view section)", () => {
  const PROJECTS = [
    { id: "project-game" },
    { id: "project-new" },
    { id: "project-old", archivedAt: "2026-11-01T00:00:00.000Z" },
  ];

  it("settings not loaded, or a server that predates roles: nothing to set", () => {
    expect(roleSlots(null, THREADS, PROJECTS)).toEqual([]);
    expect(roleSlots(undefined, THREADS, PROJECTS)).toEqual([]);
  });

  it("offers the assistant and each unarchived project, then every other pointer so it can be removed", () => {
    expect(
      roleSlots(ROLES, THREADS, PROJECTS).map((slot) => [slot.key, slot.entry?.threadId ?? null]),
    ).toEqual([
      ["assistant", "helper"],
      ["orchestrator:project-game", "lead"],
      ["orchestrator:project-new", null],
      // An archived project gets no new orchestrator; pointers for projects not listed stay.
      ["orchestrator:project-site", "gone"],
      ["orchestrator:project-docs", "archived"],
      ["orchestrator:project-app", "wanderer"],
      ["orchestrator:project-api", "subagent"],
      ["orchestrator:project-web", "deleted"],
    ]);
  });

  it("with no roles yet, still offers the assistant and one orchestrator per project", () => {
    const empty = { assistant: null, orchestrators: {} } as unknown as ThreadRoles;
    expect(roleSlots(empty, THREADS, PROJECTS).map((slot) => [slot.key, slot.entry])).toEqual([
      ["assistant", null],
      ["orchestrator:project-game", null],
      ["orchestrator:project-new", null],
    ]);
  });

  it("a role offers only threads that would hold it, newest first, without its holder", () => {
    const threads = [
      ...THREADS,
      thread("fresh", "project-game", { updatedAt: "2026-11-29T00:00:00.000Z" }),
      thread("stale", "project-game", { updatedAt: "2026-11-02T00:00:00.000Z" }),
      thread("elsewhere", "project-site", { updatedAt: "2026-11-30T00:00:00.000Z" }),
    ];
    const [assistant, game] = roleSlots(ROLES, threads, PROJECTS);
    // The orchestrator: its own project's top-level, unarchived threads (not the holder "lead").
    expect(roleCandidates(game!, threads).map((t) => t.id)).toEqual(["fresh", "stale", "wanderer"]);
    // The assistant: any project's, still without archived, deleted or sub-agent threads.
    expect(roleCandidates(assistant!, threads).map((t) => t.id)).toEqual([
      "elsewhere",
      "fresh",
      "stale",
      "lead",
      "wanderer",
    ]);
    expect(roleCandidates(assistant!, threads, 2).map((t) => t.id)).toEqual(["elsewhere", "fresh"]);
    // The caller's list keeps its order.
    expect(threads.at(-1)!.id).toBe("elsewhere");
  });

  it("a pointer the list does not offer (scratch, archived or unknown project) is a leftover: Remove only", () => {
    const roles = {
      assistant: null,
      orchestrators: { "project-scratch": "helper", "project-old": "old-lead" },
    } as unknown as ThreadRoles;
    const threads = [
      ...THREADS,
      thread("scratch-two", "project-scratch"),
      thread("old-two", "project-old"),
    ];
    const projects = [...PROJECTS, { id: "project-scratch", isScratch: true as const }];
    const slots = roleSlots(roles, threads, projects);
    // A scratch project gets no orchestrator: its pointer trails the offered slots like any leftover.
    expect(slots.map((slot) => [slot.key, slot.listed])).toEqual([
      ["assistant", true],
      ["orchestrator:project-game", true],
      ["orchestrator:project-new", true],
      ["orchestrator:project-scratch", false],
      ["orchestrator:project-old", false],
    ]);
    // A leftover offers no threads to pick, only Remove.
    expect(
      slots.filter((slot) => !slot.listed).map((slot) => roleCandidates(slot, threads)),
    ).toEqual([[], []]);
  });

  it("a pick gives that one role to the thread; Remove on a slot clears that one pointer", () => {
    const [assistant, , newProject] = roleSlots(ROLES, THREADS, PROJECTS);
    expect(setRolePatch(assistant!, ThreadId.make("lead"))).toEqual({
      threadRoles: { assistant: "lead" },
    });
    expect(setRolePatch(newProject!, ThreadId.make("wanderer"))).toEqual({
      threadRoles: { orchestrators: { "project-new": "wanderer" } },
    });
    expect(removeRolePatch(newProject!)).toEqual({
      threadRoles: { orchestrators: { "project-new": null } },
    });
  });
});
