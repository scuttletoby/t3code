// Fork (calm sidebar): the phone's Settings rows of thread roles. Each test names its question.
import type { ThreadRoles } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { roleSettingsRows } from "./threadRoleSettings.logic";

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

describe("phone thread roles rows", () => {
  it("lists each pointer with its holder, marks one that gives no role, and removes that one alone", () => {
    const rows = (assistantKept: boolean) =>
      roleSettingsRows({
        roles: { ...ROLES, assistant: "site" } as unknown as ThreadRoles,
        assistantKept,
        threads: THREADS,
        projects: PROJECTS,
      });
    expect(rows(false).map((row) => [row.label, row.value, row.problem, row.remove])).toEqual([
      ["Assistant", "Thread site", null, { threadRoles: { assistant: null } }],
      [
        "Orchestrator of Game",
        "Thread lead",
        null,
        { threadRoles: { orchestrators: { "project-game": null } } },
      ],
      [
        "Orchestrator of project project-gone",
        "thread ghost",
        "missing: no such thread here",
        { threadRoles: { orchestrators: { "project-gone": null } } },
      ],
    ]);
    // The server refuses to clear the assistant T3 keeps.
    expect(rows(true)[0]!.remove).toBeNull();
  });
});
