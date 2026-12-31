// Fork (calm sidebar): the thread menu's Role entry, which picks it offers for a thread and the
// one settings patch each pick saves. Each test names the question it answers.
import type { ThreadRoles } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  buildSidebarThreadMenuItems,
  buildThreadActionMenuItems,
} from "../../threadActionMenu.logic";
import {
  isThreadRoleMenuId,
  MAKE_GARDENER,
  MAKE_ORCHESTRATOR,
  MAKE_SUB_ORCHESTRATOR,
  REMOVE_ROLE,
  THREAD_ROLE_MENU,
  threadRoleMenuItems,
  threadRoleMenuState,
  threadRolePatch,
} from "./threadRoleMenu.logic";

const topLevel = { parentThreadId: null, relationshipToParent: null, rootThreadId: "t" } as never;
const thread = (id: string, projectId = "project-game", changes: object = {}) => ({
  id,
  projectId,
  lineage: topLevel,
  delegatedFrom: null,
  deletedAt: null,
  ...changes,
});
const roles = (
  assistant: string | null,
  orchestrators: Record<string, string> = {},
  subOrchestrators?: Record<string, string>,
  gardeners?: Record<string, string>,
) =>
  ({
    assistant,
    orchestrators,
    ...(subOrchestrators ? { subOrchestrators } : {}),
    ...(gardeners ? { gardeners } : {}),
  }) as ThreadRoles;
const TITLES: Record<string, string> = { lead: "Game lead", helper: "Helper", tend: "Gardener" };
const state = (
  self: ReturnType<typeof thread> | null,
  value: ThreadRoles | null,
  canWriteSettings = true,
  assistantEnabled = true,
) =>
  threadRoleMenuState({
    thread: self,
    roles: value,
    assistantEnabled,
    canWriteSettings,
    titleOf: (id) => TITLES[id] ?? null,
  });
const picks = (value: ReturnType<typeof state>) =>
  threadRoleMenuItems(value)[0]?.children?.map((item) => [
    item.id,
    item.label,
    item.checked === true ? "checked, disabled" : item.detail,
  ]);

describe("thread menu Role entry", () => {
  it("offers the same role actions in sidebar and header menus, including after assignment", () => {
    for (const holder of [null, "a", "lead"]) {
      const forkThreadRole = state(
        thread("a"),
        roles(null, holder ? { "project-game": holder } : {}),
      );
      const input = {
        canOperate: true,
        branch: null,
        isPinned: false,
        isSettled: false,
        autoSettleEnabled: true,
        isSnoozed: false,
        canSnoozeNow: true,
        isRegeneratingTitle: false,
        isRunning: false,
        hasCompletedRun: true,
        confirmsDelete: true,
        snoozePresets: [],
        supports: {
          settlement: true,
          autoSettleOptOut: true,
          snooze: true,
          pinning: true,
          titleRegeneration: true,
        },
        forkThreadRole,
      };
      for (const menu of [buildSidebarThreadMenuItems(input), buildThreadActionMenuItems(input)]) {
        expect(menu.filter((item) => item.id === THREAD_ROLE_MENU)).toMatchObject(
          threadRoleMenuItems(forkThreadRole),
        );
      }
    }
  });

  it("no entry where no role can be set: no settings right, settings not loaded, a child or a deleted thread", () => {
    expect(state(thread("a"), roles(null), false)).toBeUndefined();
    expect(state(thread("a"), null)).toBeUndefined();
    expect(state(null, roles(null))).toBeUndefined();
    const subagent = { parentThreadId: "p", relationshipToParent: "subagent", rootThreadId: "p" };
    expect(state(thread("a", "project-game", { lineage: subagent }), roles(null))).toBeUndefined();
    expect(state(thread("a", "project-game", { delegatedFrom: {} }), roles(null))).toBeUndefined();
    expect(state(thread("a", "project-game", { deletedAt: "x" }), roles(null))).toBeUndefined();
    // The active assistant's thread: T3 keeps it, so no role is set or removed here.
    expect(
      state(thread("lead"), roles("lead", { "project-game": "lead" }), true, true),
    ).toBeUndefined();
    // With assistant.enabled off (pointer preserved), the thread is ordinary and keeps its Role menu.
    expect(picks(state(thread("lead"), roles("lead"), true, false))).toEqual([
      [MAKE_ORCHESTRATOR, "Make project orchestrator", undefined],
    ]);
    expect(threadRoleMenuItems(undefined)).toEqual([]);
  });

  it("a thread with no role and no holder: Make project orchestrator, never Make assistant", () => {
    expect(picks(state(thread("a"), roles("ghost")))).toEqual([
      [MAKE_ORCHESTRATOR, "Make project orchestrator", undefined],
    ]);
    expect(threadRoleMenuItems(state(thread("a"), roles(null)))[0]).toMatchObject({
      id: THREAD_ROLE_MENU,
      label: "Role",
    });
  });

  it("another thread holds the role: Replace, naming the holder (or a stand-in when not loaded), and Make sub-orchestrator under the orchestrator", () => {
    expect(picks(state(thread("a"), roles("ghost", { "project-game": "lead" })))).toEqual([
      [MAKE_ORCHESTRATOR, "Replace project orchestrator", "now Game lead"],
      [MAKE_SUB_ORCHESTRATOR, "Make sub-orchestrator", "under Game lead"],
      [MAKE_GARDENER, "Make gardener", "under Game lead"],
    ]);
    expect(picks(state(thread("a"), roles(null, { "project-game": "ghost" })))).toEqual([
      [MAKE_ORCHESTRATOR, "Replace project orchestrator", "now a thread not loaded"],
      [MAKE_SUB_ORCHESTRATOR, "Make sub-orchestrator", "under a thread not loaded"],
      [MAKE_GARDENER, "Make gardener", "under a thread not loaded"],
    ]);
  });

  it("the thread holds a role: it shows checked and disabled, and Remove role is offered", () => {
    expect(picks(state(thread("lead"), roles(null, { "project-game": "lead" })))).toEqual([
      [MAKE_ORCHESTRATOR, "Project orchestrator", "checked, disabled"],
      [REMOVE_ROLE, "Remove role", undefined],
    ]);
    const held = threadRoleMenuItems(
      state(thread("lead"), roles(null, { "project-game": "lead" })),
    )[0]?.children?.[0];
    expect(held).toMatchObject({ checked: true, disabled: true });
    const sub = roles(null, { "project-game": "lead" }, { helper: "lead" });
    expect(picks(state(thread("helper"), sub))).toEqual([
      [MAKE_ORCHESTRATOR, "Replace project orchestrator", "now Game lead"],
      [MAKE_SUB_ORCHESTRATOR, "Sub-orchestrator", "checked, disabled"],
      [MAKE_GARDENER, "Make gardener", "under Game lead"],
      [REMOVE_ROLE, "Remove role", undefined],
    ]);
  });

  it("a project has one gardener: Replace names it, the gardener shows checked, and the pick clears the old one", () => {
    const gardened = roles(null, { "project-game": "lead" }, undefined, { tend: "lead" });
    expect(picks(state(thread("a"), gardened))?.[2]).toEqual([
      MAKE_GARDENER,
      "Replace gardener",
      "now Gardener",
    ]);
    expect(picks(state(thread("tend"), gardened))?.slice(2)).toEqual([
      [MAKE_GARDENER, "Gardener", "checked, disabled"],
      [REMOVE_ROLE, "Remove role", undefined],
    ]);
    // One save: the old gardener's entry goes, and the thread's sub-orchestrator entry with it.
    const both = roles(null, { "project-game": "lead" }, { a: "lead" }, { tend: "lead" });
    expect(threadRolePatch(MAKE_GARDENER, thread("a"), both)).toEqual({
      threadRoles: { gardeners: { tend: null, a: "lead" }, subOrchestrators: { a: null } },
    });
    expect(threadRolePatch(MAKE_SUB_ORCHESTRATOR, thread("tend"), both)).toEqual({
      threadRoles: { subOrchestrators: { tend: "lead" }, gardeners: { tend: null } },
    });
    expect(threadRolePatch(REMOVE_ROLE, thread("tend"), both)).toEqual({
      threadRoles: { gardeners: { tend: null } },
    });
  });

  it("a thread that moved keeps an old project's pointer: Remove role clears it too", () => {
    const moved = state(thread("lead", "project-site"), roles(null, { "project-game": "lead" }));
    expect(moved?.holdsOtherProjectRole).toBe(true);
    expect(picks(moved)?.map(([id]) => id)).toContain(REMOVE_ROLE);
    // A sub-orchestrator entry under an orchestrator that moved on: no role now, still removable.
    const stale = state(thread("helper"), roles(null, {}, { helper: "old-lead" }));
    expect(picks(stale)?.map(([id]) => id)).toEqual([MAKE_ORCHESTRATOR, REMOVE_ROLE]);
  });

  it("Make saves one pointer; the server merges it per key", () => {
    const self = thread("a");
    expect(threadRolePatch(MAKE_ORCHESTRATOR, self, roles(null))).toEqual({
      threadRoles: { orchestrators: { "project-game": "a" } },
    });
    const lead = roles(null, { "project-game": "lead" });
    expect(threadRolePatch(MAKE_SUB_ORCHESTRATOR, self, lead)).toEqual({
      threadRoles: { subOrchestrators: { a: "lead" } },
    });
    expect(threadRolePatch(MAKE_SUB_ORCHESTRATOR, thread("lead"), lead)).toBeNull();
    // Orchestrator rules a sub-orchestrator entry out: the same patch clears it.
    const sub = roles(null, { "project-game": "lead" }, { a: "lead" });
    expect(threadRolePatch(MAKE_ORCHESTRATOR, self, sub)).toEqual({
      threadRoles: { orchestrators: { "project-game": "a" }, subOrchestrators: { a: null } },
    });
  });

  it("Remove clears every orchestrator pointer naming the thread, and leaves the others alone", () => {
    const value = roles("x", { "project-game": "a", "project-old": "a", "project-site": "b" });
    expect(threadRolePatch(REMOVE_ROLE, thread("a"), value)).toEqual({
      threadRoles: { orchestrators: { "project-game": null, "project-old": null } },
    });
    expect(threadRolePatch(REMOVE_ROLE, thread("b"), roles("a", {}))).toBeNull();
    expect(threadRolePatch(REMOVE_ROLE, thread("b"), roles("a", {}, { b: "c", d: "c" }))).toEqual({
      threadRoles: { subOrchestrators: { b: null } },
    });
    expect(threadRolePatch(THREAD_ROLE_MENU, thread("a"), value)).toBeNull();
  });

  it("knows its own ids, and no other menu's", () => {
    expect([THREAD_ROLE_MENU, MAKE_ORCHESTRATOR, REMOVE_ROLE].every(isThreadRoleMenuId)).toBe(true);
    expect(isThreadRoleMenuId("copy")).toBe(false);
    expect(isThreadRoleMenuId("fork-roles")).toBe(false);
  });
});
