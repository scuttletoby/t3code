// Fork (calm sidebar): a thread menu's Role entry, which picks it offers for a thread, why a role is
// greyed out, and the one settings patch each pick saves. Each test names the question it answers.
import type { ContextMenuItem, ThreadRoles } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  isThreadRoleMenuId,
  MAKE_GARDENER,
  MAKE_ORCHESTRATOR,
  MAKE_SUB_ORCHESTRATOR,
  REMOVE_ROLE,
  type RoleMenuThread,
  THREAD_ROLE_MENU,
  type ThreadRoleMenuId,
  threadRoleMenuItems,
  threadRoleMenuState,
  threadRolePatch,
} from "./threadRolesMenu.ts";

const topLevel = { parentThreadId: null, relationshipToParent: null, rootThreadId: "t" } as never;
const subagent = {
  parentThreadId: "p",
  relationshipToParent: "subagent",
  rootThreadId: "p",
} as never;
const thread = (id: string, projectId = "game", changes: Partial<RoleMenuThread> = {}) => ({
  id,
  projectId,
  title: `Thread ${id}`,
  lineage: topLevel,
  delegatedFrom: null,
  archivedAt: null,
  deletedAt: null,
  ...changes,
});
type Thread = ReturnType<typeof thread>;
const roles = (value: {
  readonly assistant?: string;
  readonly orchestrators?: Record<string, string>;
  readonly subOrchestrators?: Record<string, string>;
  readonly gardeners?: Record<string, string>;
}) => ({ assistant: null, orchestrators: {}, ...value }) as unknown as ThreadRoles;

const PROJECTS: Record<string, { title: string; isScratch?: boolean }> = {
  game: { title: "Game" },
  site: { title: "Site" },
  scratch: { title: "Scratch", isScratch: true },
};
const KNOWN = [
  thread("lead"),
  thread("site-lead", "site"),
  thread("helper"),
  thread("tend"),
  thread("old-lead", "site", { archivedAt: "x" }),
];
const threadOf = (id: string) => KNOWN.find((known) => known.id === id) ?? null;
const state = (
  self: Thread | null,
  value: ThreadRoles | null | undefined,
  changes: Partial<Parameters<typeof threadRoleMenuState>[0]> = {},
) =>
  threadRoleMenuState({
    thread: self,
    settings: { threadRoles: value ?? null, assistant: { enabled: true } },
    canWriteSettings: true,
    threadOf,
    projectOf: (id) => PROJECTS[id] ?? null,
    ...changes,
  });
const line = (item: ContextMenuItem): string =>
  [
    item.disabled ? "off" : "on",
    item.checked ? "checked" : "",
    item.label,
    item.detail ?? "",
    ...(item.children ?? []).map((child) => `> ${line(child)}`),
  ]
    .filter((part) => part !== "")
    .join(" | ");
const picks = (value: ReturnType<typeof state>) =>
  threadRoleMenuItems(value)[0]?.children?.map(line);
const patch = (pick: ThreadRoleMenuId, self: Thread, value: ThreadRoles) =>
  threadRolePatch(pick, self, value, threadOf)?.threadRoles ?? null;
const under = (lead: string): ThreadRoleMenuId => `${MAKE_SUB_ORCHESTRATOR}:${lead}`;

describe("thread menu Role entry", () => {
  it("a thread that can hold no role, or a client that cannot set one: Role stays and says why and what to do", () => {
    const why = (value: ReturnType<typeof state>) => {
      expect(threadRoleMenuItems(value)[0]).toMatchObject({ id: THREAD_ROLE_MENU, label: "Role" });
      expect(threadRoleMenuItems(value)[0]!.disabled).toBeUndefined();
      return picks(value)!.join(" / ");
    };
    const none = roles({});
    expect([
      why(state(thread("a", "game", { lineage: subagent }), none)),
      why(state(thread("a", "game", { delegatedFrom: {} }), none)),
      why(state(thread("a"), none, { canWriteSettings: false })),
      why(state(thread("a"), none, { settings: null })),
      why(state(thread("a"), undefined)),
      why(state(thread("a"), roles({ assistant: "a" }))),
    ]).toEqual([
      "off | A subagent or side chat holds no role / off | Set the role on its main thread",
      "off | A task from another machine holds no role / off | Set it on the thread that sent it",
      "off | This device may not change settings / off | Pair it again with settings access",
      "off | Settings of this machine are not loaded / off | Try again once it is connected",
      "off | This machine's T3 Code has no roles yet / off | Update T3 Code there first",
      "off | T3 keeps this thread as the assistant / off | Change that in the Assistant settings",
    ]);
    expect(threadRoleMenuItems(state(null, none))).toEqual([]);
    expect(threadRoleMenuItems(state(thread("a", "game", { deletedAt: "x" }), none))).toEqual([]);
  });

  it("no orchestrator yet: that pick is open and the roles under one say what they need", () => {
    const needs = [
      "off | Make sub-orchestrator | needs an orchestrator first",
      "off | Make gardener | needs an orchestrator first",
    ];
    expect(picks(state(thread("a"), roles({})))).toEqual([
      "on | Make project orchestrator",
      ...needs,
    ]);
    expect(picks(state(thread("a", "scratch"), roles({})))).toEqual([
      "off | Make project orchestrator | not in a project",
      ...needs,
    ]);
  });

  it("one orchestrator: sub-orchestrator is one pick, also from another project, where a gardener cannot be", () => {
    const value = roles({ orchestrators: { game: "lead" }, gardeners: { tend: "lead" } });
    expect(picks(state(thread("a"), value))).toEqual([
      "on | Replace project orchestrator | now Thread lead",
      "on | Make sub-orchestrator | under Thread lead",
      "on | Replace gardener | now Thread tend",
    ]);
    expect(picks(state(thread("a", "site"), value))).toEqual([
      "on | Make project orchestrator",
      "on | Make sub-orchestrator | under Thread lead",
      "off | Make gardener | needs an orchestrator first",
    ]);
    // This client does not have the orchestrator's thread: still offered for its own project.
    expect(picks(state(thread("a"), roles({ orchestrators: { game: "ghost" } })))?.[1]).toBe(
      "on | Make sub-orchestrator | under a thread not loaded",
    );
  });

  it("several orchestrators: a list, the project's own first, the current one checked", () => {
    const orchestrators = { site: "site-lead", game: "lead" };
    expect(picks(state(thread("a"), roles({ orchestrators })))?.[1]).toBe(
      "on | Make sub-orchestrator | > on | Thread lead | Game | > on | Thread site-lead | Site",
    );
    const held = roles({ orchestrators, subOrchestrators: { a: "site-lead" } });
    expect(picks(state(thread("a"), held))?.slice(1)).toEqual([
      "on | Sub-orchestrator | > on | Thread lead | Game | > off | checked | Thread site-lead | Site",
      "on | Make gardener | under Thread lead",
      "on | Remove role",
    ]);
  });

  it("a held role is checked; an orchestrator gives its role up before it works under another", () => {
    const value = roles({
      orchestrators: { game: "lead", site: "site-lead" },
      gardeners: { tend: "lead" },
    });
    expect(picks(state(thread("lead"), value))).toEqual([
      "off | checked | Project orchestrator",
      "off | Make sub-orchestrator | remove its role first",
      "off | Make gardener | remove its role first",
      "on | Remove role",
    ]);
    expect(picks(state(thread("tend"), value))?.slice(2)).toEqual([
      "off | checked | Gardener",
      "on | Remove role",
    ]);
  });

  it("an archived orchestrator is not offered, and a mark that gives no role can still be removed", () => {
    const archived = roles({ orchestrators: { site: "old-lead" } });
    expect(picks(state(thread("a", "site"), archived))?.slice(1)).toEqual([
      "off | Make sub-orchestrator | the orchestrator is archived or gone",
      "off | Make gardener | the orchestrator is archived or gone",
    ]);
    const stale = state(thread("helper"), roles({ subOrchestrators: { helper: "gone" } }));
    expect(picks(stale)?.at(-1)).toBe("on | Remove role");
    const moved = state(thread("lead", "site"), roles({ orchestrators: { game: "lead" } }));
    expect(picks(moved)?.at(-1)).toBe("on | Remove role");
  });

  it("a pick saves its own pointers only, and the thread gives up any other role", () => {
    const value = roles({
      orchestrators: { game: "lead", site: "site-lead" },
      subOrchestrators: { a: "lead" },
      gardeners: { tend: "lead" },
    });
    expect(patch(under("site-lead"), thread("a"), value)).toEqual({
      subOrchestrators: { a: "site-lead" },
    });
    expect(patch(under("lead"), thread("tend"), value)).toEqual({
      subOrchestrators: { tend: "lead" },
      gardeners: { tend: null },
    });
    expect(patch(MAKE_GARDENER, thread("a"), value)).toEqual({
      subOrchestrators: { a: null },
      gardeners: { tend: null, a: "lead" },
    });
    expect(patch(REMOVE_ROLE, thread("lead"), value)).toEqual({ orchestrators: { game: null } });
    // Moved to another project since: its old pointer goes with the new role.
    expect(patch(MAKE_ORCHESTRATOR, thread("lead", "scratch"), value)).toEqual({
      orchestrators: { game: null, scratch: "lead" },
    });
  });

  it("a new orchestrator takes over the old one's threads, and leaves behind one that is gone", () => {
    const value = roles({
      orchestrators: { game: "lead", site: "site-lead" },
      subOrchestrators: { a: "lead", helper: "lead", deleted: "lead", other: "site-lead" },
      gardeners: { tend: "lead" },
    });
    expect(patch(MAKE_ORCHESTRATOR, thread("a"), value)).toEqual({
      orchestrators: { game: "a" },
      subOrchestrators: { a: null, helper: "a" },
      gardeners: { tend: "a" },
    });
  });

  it("the roles changed since the menu opened: a pick that means nothing now saves nothing", () => {
    const now = roles({ orchestrators: { game: "a" } });
    expect(patch(under("lead"), thread("helper"), now)).toBeNull();
    expect(patch(MAKE_ORCHESTRATOR, thread("a"), now)).toBeNull();
    expect(patch(MAKE_GARDENER, thread("b", "site"), now)).toBeNull();
    expect(patch(REMOVE_ROLE, thread("b"), now)).toBeNull();
  });

  it("knows its own ids, and no other menu's", () => {
    expect([THREAD_ROLE_MENU, under("x"), REMOVE_ROLE].every(isThreadRoleMenuId)).toBe(true);
    expect(["copy", "fork-roles"].some(isThreadRoleMenuId)).toBe(false);
  });
});
