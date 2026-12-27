// Fork (MCP profiles, fork issue 875): the sidebar thread menu's MCP profile entry, read as the
// menu opens and run on a click. The server's facts decide the profile shown: when they are old,
// empty, unreadable or late, the entry never shows a wider profile than the server applies.
import { AuthSettingsWriteScope } from "@t3tools/contracts/auth";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ScopedThreadRef } from "@t3tools/contracts/environment";
import { ServerSettings } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { McpProfileFacts } from "./threadMcpProfile.logic";

const state = vi.hoisted(() => ({
  settings: null as unknown,
  shells: [] as Array<unknown>,
  canWrite: true,
  facts: vi.fn<(...args: Array<unknown>) => Promise<unknown>>(),
  command: vi.fn<(...args: Array<unknown>) => Promise<unknown>>(),
  toast: vi.fn(),
}));

vi.mock("../../../rpc/atomRegistry", () => ({
  appAtomRegistry: { get: () => state.settings },
}));
vi.mock("../../../state/server", () => ({
  serverEnvironment: { settingsValueAtom: () => "settings", updateSettings: "update-settings" },
}));
vi.mock("../../../state/entities", () => ({ readThreadShells: () => state.shells }));
vi.mock("../../../state/session", () => ({
  readEnvironmentScope: (_environmentId: string, scope: string) =>
    scope === AuthSettingsWriteScope && state.canWrite,
}));
vi.mock("../../ui/toast", () => ({
  toastManager: { add: state.toast },
  stackedThreadToast: (toast: unknown) => toast,
}));
vi.mock("./mcpProfileFactsAtom", () => ({ readMcpProfileFacts: state.facts }));
vi.mock("@t3tools/client-runtime/state/runtime", () => ({
  runAtomCommand: state.command,
  isAtomCommandInterrupted: () => false,
  squashAtomCommandFailure: (result: { cause: unknown }) => result.cause,
}));

import {
  MCP_PROFILE_MENU_READ_TIMEOUT_MS,
  readMcpProfileMenuState,
  runIfMcpProfileMenuAction,
} from "./threadMcpProfileMenu";

const environmentId = EnvironmentId.make("local");
const ref = (threadId: string): ScopedThreadRef => ({
  environmentId,
  threadId: ThreadId.make(threadId),
});
const shell = (id: string, parent: string | null = null) => ({
  id,
  environmentId,
  projectId: "project-1",
  lineage: {
    parentThreadId: parent,
    relationshipToParent: parent === null ? null : "subagent",
    rootThreadId: parent ?? id,
  },
});
const fromFile = Schema.decodeUnknownSync(ServerSettings);
const answered = (
  picks: Record<string, string> = {},
  marks: ReadonlyArray<string> = [],
): McpProfileFacts =>
  ({
    _tag: "Answered",
    answer: {
      starterPicks: {
        state: "answered",
        picks: Object.entries(picks).map(([threadId, profile]) => ({ threadId, profile })),
      },
      assistantMarks: { state: "answered", threadIds: marks },
    },
  }) as unknown as McpProfileFacts;
const label = async (threadId: string) => {
  const menuState = await readMcpProfileMenuState(ref(threadId));
  const { mcpProfileMenuItems } = await import("./threadMcpProfile.logic");
  return mcpProfileMenuItems(menuState)[0]?.label;
};

beforeEach(() => {
  state.settings = fromFile({
    mcpProfiles: { narrow: { servers: ["docs"], t3Tools: "all" } },
  });
  state.shells = [
    shell("parent"),
    shell("child", "parent"),
    { ...shell("away"), environmentId: "x" },
  ];
  state.canWrite = true;
  state.facts.mockReset();
  state.command.mockReset().mockResolvedValue(AsyncResult.success(undefined));
  state.toast.mockReset();
});

describe("reading the entry as the sidebar's menu opens", () => {
  it("asks the server about the thread's lineage in its own environment, within the limit", async () => {
    state.facts.mockResolvedValue(answered());
    expect(await label("child")).toBe("MCP profile: all");
    expect(state.facts).toHaveBeenCalledExactlyOnceWith(
      environmentId,
      ["child", "parent"],
      MCP_PROFILE_MENU_READ_TIMEOUT_MS,
    );
  });

  it("shows the narrower profile the child's starter picked, as the server applies it", async () => {
    state.facts.mockResolvedValue(answered({ child: "narrow" }));
    expect(await label("child")).toBe("MCP profile: narrow");
  });

  it.each([
    [
      "an older server (no answer)",
      "The server did not say which MCP profile it applies here (it may run an older T3).",
    ],
    [
      "a late answer",
      "The server did not answer in time, so the MCP profile it applies is not known here.",
    ],
  ])("%s: unknown, never the wider profile worked out here", async (_name, message) => {
    state.facts.mockResolvedValue({ _tag: "Unknown", message });
    const menuState = await readMcpProfileMenuState(ref("child"));
    expect(menuState?.profile).toEqual({ _tag: "Unknown", message });
    expect(await label("child")).toBe("MCP profile: unknown");
  });

  it("a sub-agent its starter narrowed: a pick wider than its parent's says so before the click", async () => {
    state.settings = fromFile({
      mcpProfiles: { narrow: { servers: ["docs"], t3Tools: "all" } },
      mcpThreadProfiles: { parent: "narrow" },
    });
    state.facts.mockResolvedValue(answered({ child: "narrow" }));
    const { mcpProfileMenuItems } = await import("./threadMcpProfile.logic");
    const [entry] = mcpProfileMenuItems(await readMcpProfileMenuState(ref("child")));
    expect(entry!.label).toBe("MCP profile: narrow");
    const all = entry!.children!.find((item) => item.id === "mcp-profile:pick:all")!;
    expect(all.label).toBe("all (wider than its parent's)");
    expect(all.detail).toMatch(
      /^With this pick the thread gets .*That is more than the parent's narrow .*: a pick is never cut down to the parent's/,
    );
  });

  it("facts not read in time: each pick that may be wider than its parent's says so", async () => {
    state.settings = fromFile({
      mcpProfiles: { narrow: { servers: ["docs"], t3Tools: "all" } },
      mcpThreadProfiles: { parent: "narrow" },
    });
    state.facts.mockResolvedValue({
      _tag: "Unknown",
      message:
        "The server did not answer in time, so the MCP profile it applies is not known here.",
    });
    const { mcpProfileMenuItems } = await import("./threadMcpProfile.logic");
    const [entry] = mcpProfileMenuItems(await readMcpProfileMenuState(ref("child")));
    expect(entry!.label).toBe("MCP profile: unknown");
    const labels = entry!.children!.filter((item) => item.id.startsWith("mcp-profile:pick:"));
    // Each profile keeps something, so each may be wider.
    expect(labels.map((item) => item.label)).toEqual(
      labels.map(
        (item) => `${item.id.slice("mcp-profile:pick:".length)} (may be wider than its parent's)`,
      ),
    );
    expect(labels.map((item) => item.label)).toContain("all (may be wider than its parent's)");
    expect(labels[0]!.detail).toMatch(
      /cannot be told \(its parent's profile cannot be worked out here\)/,
    );
  });

  it("unreadable starter picks: cannot apply, as the server refuses it", async () => {
    state.facts.mockResolvedValue({
      _tag: "Answered",
      answer: {
        starterPicks: { state: "unknown", reason: "starter-mcp-profiles.json is unreadable" },
        assistantMarks: { state: "answered", threadIds: [] },
      },
    });
    expect(await label("child")).toBe("MCP profile: cannot apply");
  });

  it("settings not loaded: no entry, and nothing is asked", async () => {
    state.settings = null;
    expect(await readMcpProfileMenuState(ref("child"))).toBeUndefined();
    expect(state.facts).not.toHaveBeenCalled();
  });

  it("reads the host tools' Outside input item with it, once a project may use host tools", async () => {
    state.facts.mockResolvedValue(answered());
    expect((await readMcpProfileMenuState(ref("child")))?.outsideInput).toBeUndefined();
    state.settings = fromFile({
      hostTools: { computers: {}, projects: ["project-1"] },
      hostToolsOutsideInput: { parent: true },
    });
    expect((await readMcpProfileMenuState(ref("child")))?.outsideInput).toMatchObject({
      threadId: "child",
      marked: false,
      through: { _tag: "Above" },
      canWrite: true,
    });
  });

  it("a client that may not change settings gets the entry without picks", async () => {
    state.canWrite = false;
    state.facts.mockResolvedValue(answered());
    const menuState = await readMcpProfileMenuState(ref("parent"));
    expect(menuState?.canWrite).toBe(false);
  });
});

describe("a click on the entry", () => {
  it("saves that one thread's pick", () => {
    expect(runIfMcpProfileMenuAction(ref("child"), "mcp-profile:pick:narrow")).toBe(true);
    expect(state.command).toHaveBeenCalledOnce();
    expect(state.command.mock.calls[0]![2]).toEqual({
      environmentId,
      input: { patch: { mcpThreadProfiles: { child: "narrow" } } },
    });
  });

  // Another window, or a deleted parent's mark moving down, can change the mark while the menu is open.
  it.each([
    ["marks it", {}, {}, true],
    ["marks it, marked meanwhile", {}, { child: true }, true],
    ["removes its mark", { child: true }, { child: true }, null],
    ["removes its mark, removed meanwhile", { child: true }, {}, null],
  ])("a click on Outside input does what the item said: %s", async (_name, opened, now, mark) => {
    const { mcpProfileMenuItems } = await import("./threadMcpProfile.logic");
    const settingsWith = (marks: unknown) =>
      fromFile({
        hostTools: { computers: {}, projects: ["project-1"] },
        hostToolsOutsideInput: marks,
      });
    state.facts.mockResolvedValue(answered());
    state.settings = settingsWith(opened);
    const items = mcpProfileMenuItems(await readMcpProfileMenuState(ref("child")));
    const { id } = items.find((item) => item.label === "Outside input")!;
    state.settings = settingsWith(now);
    // The second click repeats the first: it never flips the mark back.
    expect(runIfMcpProfileMenuAction(ref("child"), id)).toBe(true);
    expect(runIfMcpProfileMenuAction(ref("child"), id)).toBe(true);
    const save = { environmentId, input: { patch: { hostToolsOutsideInput: { child: mark } } } };
    expect(state.command.mock.calls.map((call) => call[2])).toEqual([save, save]);
  });

  it("claims the entry itself without a save, and leaves other ids to the caller", () => {
    expect(runIfMcpProfileMenuAction(ref("child"), "mcp-profile")).toBe(true);
    expect(runIfMcpProfileMenuAction(ref("child"), "copy")).toBe(false);
    expect(state.command).not.toHaveBeenCalled();
  });

  it("says so when the server refuses the save", async () => {
    state.settings = fromFile({
      mcpProfiles: { narrow: { servers: ["docs"], t3Tools: "all" } },
      mcpThreadProfiles: { child: "narrow" },
    });
    state.command.mockResolvedValue(AsyncResult.fail(new Error("refused")));
    expect(runIfMcpProfileMenuAction(ref("child"), "mcp-profile:clear")).toBe(true);
    expect(state.command.mock.calls[0]![2]).toEqual({
      environmentId,
      input: { patch: { mcpThreadProfiles: { child: null } } },
    });
    await vi.waitFor(() => expect(state.toast).toHaveBeenCalledOnce());
    expect(state.toast.mock.calls[0]![0]).toMatchObject({ title: "MCP profile not saved" });
  });
});
