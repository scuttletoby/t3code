// Fork (calm sidebar): the phone's Settings rows of thread roles. Each test names its question.
import type { ThreadRoles } from "@t3tools/contracts/settings";
import { describe, expect, it } from "vite-plus/test";

import { rolePickPatch, roleSettingsRows } from "./threadRoleSettings.logic";

const topLevel = { parentThreadId: null, relationshipToParent: null, rootThreadId: "t" } as never;
const thread = (
  id: string,
  projectId: string,
  updatedAt: string,
  archivedAt: string | null = null,
) => ({
  id,
  projectId,
  title: `Thread ${id}`,
  lineage: topLevel,
  archivedAt,
  deletedAt: null,
  updatedAt,
});

const THREADS = [
  thread("lead", "project-game", "2026-11-20T00:00:00.000Z"),
  thread("new", "project-game", "2026-11-29T00:00:00.000Z"),
  thread("site", "project-site", "2026-11-28T00:00:00.000Z"),
  thread("paused", "project-site", "2026-11-30T00:00:00.000Z", "2026-11-30T01:00:00.000Z"),
];
const PROJECTS = [
  { id: "project-game", title: "Game" },
  { id: "project-site", title: "Site" },
];
const ROLES = {
  assistant: null,
  orchestrators: { "project-game": "lead", "project-gone": "ghost" },
} as unknown as ThreadRoles;

const rows = () => roleSettingsRows({ roles: ROLES, threads: THREADS, projects: PROJECTS });

describe("phone thread roles rows", () => {
  it("a server whose settings are not loaded, or predate roles, shows no rows", () => {
    expect(roleSettingsRows({ roles: undefined, threads: THREADS, projects: PROJECTS })).toEqual(
      [],
    );
  });

  it("shows each role with its holder or None, and marks a pointer that gives no role", () => {
    expect(rows().map((row) => [row.label, row.value, row.problem])).toEqual([
      ["Assistant", "None", null],
      ["Orchestrator of Game", "Thread lead", null],
      ["Orchestrator of Site", "None", null],
      ["Orchestrator of project project-gone", "thread ghost", "missing: no such thread here"],
    ]);
  });

  it("the menu offers the threads that would hold the role, newest first, and Remove for a held one", () => {
    const [assistant, game, site, gone] = rows();
    expect(assistant!.actions.map((action) => action.title)).toEqual([
      "Thread new",
      "Thread site",
      "Thread lead",
    ]);
    expect(game!.actions.map((action) => action.title)).toEqual(["Thread new", "Remove role"]);
    // An archived thread is not offered.
    expect(site!.actions.map((action) => action.title)).toEqual(["Thread site"]);
    // A pointer to a missing thread can only be removed.
    expect(gone!.actions).toEqual([
      { id: "fork-role-remove", title: "Remove role", attributes: { destructive: true } },
    ]);
  });

  it("a scratch project's orchestrator pointer is a leftover row: its title, and Remove only", () => {
    const leftover = roleSettingsRows({
      roles: {
        assistant: null,
        orchestrators: { "project-scratch": "jot" },
      } as unknown as ThreadRoles,
      threads: [
        ...THREADS,
        thread("jot", "project-scratch", "2026-11-29T00:00:00.000Z"),
        thread("jot2", "project-scratch", "2026-11-30T00:00:00.000Z"),
      ],
      projects: [...PROJECTS, { id: "project-scratch", title: "Scratch", isScratch: true }],
    }).at(-1)!;
    expect([leftover.label, leftover.value]).toEqual(["Orchestrator of Scratch", "Thread jot"]);
    expect(leftover.actions.map((action) => action.title)).toEqual(["Remove role"]);
  });

  it("a role no thread can hold says so instead of an empty menu", () => {
    const [assistant] = roleSettingsRows({ roles: ROLES, threads: [], projects: [] });
    expect(assistant!.actions).toEqual([
      {
        id: "fork-role-none",
        title: "No thread can hold this role",
        attributes: { disabled: true },
      },
    ]);
  });

  it("a pick saves that one role; Remove clears that one pointer; other entries save nothing", () => {
    const [assistant, game, , gone] = rows();
    const pick = (row: typeof assistant, title: string) =>
      rolePickPatch(row!.slot, row!.actions.find((action) => action.title === title)!.id);
    expect(pick(assistant, "Thread site")).toEqual({ threadRoles: { assistant: "site" } });
    expect(pick(game, "Thread new")).toEqual({
      threadRoles: { orchestrators: { "project-game": "new" } },
    });
    expect(pick(gone, "Remove role")).toEqual({
      threadRoles: { orchestrators: { "project-gone": null } },
    });
    expect(rolePickPatch(assistant!.slot, "fork-role-remove")).toBeNull();
    expect(rolePickPatch(assistant!.slot, "fork-role-none")).toBeNull();
    expect(rolePickPatch(assistant!.slot, "fork-role-pick:")).toBeNull();
  });
});
