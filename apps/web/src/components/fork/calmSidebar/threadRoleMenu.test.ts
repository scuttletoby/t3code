// Fork (calm sidebar): the thread menu hook's entry module. It loads without the app graph (so
// upstream's hook test, which mocks react bare, still loads), and delegates to the runtime once
// the app installs it. Each test names the question it answers.
import {
  MAKE_ORCHESTRATOR,
  REMOVE_ROLE,
  THREAD_ROLE_MENU,
  threadRoleMenuItems,
} from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it, vi } from "vite-plus/test";

import {
  buildSidebarThreadMenuItems,
  buildThreadActionMenuItems,
} from "../../threadActionMenu.logic";
import {
  installThreadRoleMenuRuntime,
  readThreadRoleMenuState,
  runIfThreadRoleMenuAction,
} from "./threadRoleMenu";

const ref = { environmentId: EnvironmentId.make("local"), threadId: ThreadId.make("a") };

describe("thread menu Role entry module", () => {
  it("before the app installs its runtime: no entry, and a Role pick is still claimed, not run elsewhere", () => {
    expect(readThreadRoleMenuState(ref)).toBeUndefined();
    expect(runIfThreadRoleMenuAction(ref, MAKE_ORCHESTRATOR)).toBe(true);
    expect(runIfThreadRoleMenuAction(ref, "copy")).toBe(false);
  });

  it("once installed: reads and runs go to the runtime; other menu ids stay the caller's", () => {
    const state = { kind: "blocked", why: "No role here", fix: "Set it there" } as const;
    const run = vi.fn();
    installThreadRoleMenuRuntime({ read: () => state, run });
    expect(readThreadRoleMenuState(ref)).toBe(state);
    expect(runIfThreadRoleMenuAction(ref, REMOVE_ROLE)).toBe(true);
    expect(run).toHaveBeenCalledWith(ref, REMOVE_ROLE);
    expect(runIfThreadRoleMenuAction(ref, "archive")).toBe(false);
    expect(run).toHaveBeenCalledTimes(1);
  });

  // The sidebar's own menu left the entry out for a week while the title's had it.
  it("shows in the sidebar's and the title's menu, readable also for a read-only client", () => {
    const forkThreadRole = { kind: "blocked", why: "No role here", fix: "Set it there" } as const;
    for (const canOperate of [true, false]) {
      const input = {
        canOperate,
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
        const role = menu.filter((item) => item.id === THREAD_ROLE_MENU);
        expect(role).toMatchObject(threadRoleMenuItems(forkThreadRole));
        expect(role[0]!.disabled).not.toBe(true);
      }
    }
  });
});
