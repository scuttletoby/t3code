// Fork (MCP profiles, fork issue 875): the thread menu's builder takes the MCP profile entry (and
// the host tools' Outside input item it carries, issue 885).
import { ServerSettings } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  buildThreadActionMenuItems,
  type ThreadActionMenuState,
} from "../../threadActionMenu.logic";
import { type McpProfileShell, mcpProfileMenuState } from "./threadMcpProfile.logic";

const baseState: ThreadActionMenuState = {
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
  supports: {
    settlement: true,
    autoSettleOptOut: true,
    snooze: true,
    pinning: true,
    titleRegeneration: true,
  },
  snoozePresets: [],
};

const shell = {
  id: "t1",
  projectId: "project-1",
  lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: "t1" },
} as unknown as McpProfileShell;

const settings = Schema.decodeSync(ServerSettings)({
  mcpProfiles: { docs: { servers: ["docs"], t3Tools: "all" } },
});

describe("the thread menu's MCP profile entry", () => {
  it("is in the menu, just before the copy items (Copy link first), when its caller fills it", () => {
    const forkMcpProfile = mcpProfileMenuState(
      settings,
      "t1",
      [shell],
      { _tag: "Unknown", message: "Reading which MCP profile the server applies." },
      true,
    );
    const ids = buildThreadActionMenuItems({ ...baseState, forkMcpProfile }).map((item) => item.id);
    expect(ids).toContain("mcp-profile");
    expect(ids[ids.indexOf("mcp-profile") + 1]).toBe("copy-thread");
    // The host tools' Outside input item (issue 885) rides on it, right after it.
    const outsideInput = {
      threadId: "t1",
      marked: false,
      through: null,
      full: false,
      canWrite: true,
    };
    const withItem = buildThreadActionMenuItems({
      ...baseState,
      forkMcpProfile: { ...forkMcpProfile, outsideInput },
    }).map((item) => item.id);
    const at = withItem.indexOf("mcp-profile");
    expect(withItem.slice(at, at + 3)).toEqual([
      "mcp-profile",
      "host-tools:outside-input:mark",
      "copy-thread",
    ]);
  });

  it("is not in the menu when its caller leaves it out", () => {
    const ids = buildThreadActionMenuItems(baseState).map((item) => item.id);
    expect(ids).not.toContain("mcp-profile");
  });
});
