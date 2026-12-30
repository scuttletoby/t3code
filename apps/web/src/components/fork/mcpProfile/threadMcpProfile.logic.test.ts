import { ServerSettings, mcpProfilePickReason } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  type McpProfileShell,
  type McpProfileFacts,
  isMcpProfileMenuAction,
  mcpProfileFactsThreadIds,
  mcpProfileMenuItems,
  mcpProfileMenuPatch,
  mcpProfileMenuState,
  threadMcpProfile,
  threadMcpProfileText,
  threadPickEffect,
  threadPickMark,
} from "./threadMcpProfile.logic";

const fromFile = Schema.decodeUnknownSync(ServerSettings);

const shell = (
  id: string,
  parent: string | null = null,
  extra: Partial<McpProfileShell> = {},
): McpProfileShell =>
  ({
    id,
    projectId: "project-1",
    lineage: {
      parentThreadId: parent,
      relationshipToParent: parent === null ? null : "subagent",
      rootThreadId: id,
    },
    ...extra,
  }) as McpProfileShell;

/** The server has no pick and no mark for any thread asked about. */
const NO_FACTS: McpProfileFacts = {
  _tag: "Answered",
  answer: {
    starterPicks: { state: "answered", picks: [] },
    assistantMarks: { state: "answered", threadIds: [] },
  },
};

const factsOf = (
  picks: Record<string, string>,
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

const PROFILES = {
  docs: { servers: ["docs", "mail"], t3Tools: "all" },
  narrow: { servers: ["docs"], t3Tools: "all" },
};

describe("a thread's effective MCP profile", () => {
  it("is all from an old settings file, with nothing picked", () => {
    const state = mcpProfileMenuState(fromFile({}), "t1", [shell("t1")], NO_FACTS, true);
    expect(state.profile).toMatchObject({ _tag: "Resolved", name: "all", source: "environment" });
    expect(state.pick).toBeNull();
    expect(mcpProfileMenuItems(state)[0]!.label).toBe("MCP profile: all");
  });

  it("shows a child's set cut down to its parent's", () => {
    const settings = fromFile({
      mcpProfiles: PROFILES,
      mcpSubagentProfile: "docs",
      mcpThreadProfiles: { parent: "narrow" },
    });
    const shells = [shell("parent"), shell("child", "parent")];
    const profile = threadMcpProfile(settings, "child", shells, NO_FACTS);
    expect(profile).toMatchObject({
      _tag: "Resolved",
      name: "docs",
      source: "subagent-rule",
      narrowedByParent: true,
      profile: { servers: ["docs"], t3Tools: "all" },
    });
    const [item] = mcpProfileMenuItems(
      mcpProfileMenuState(settings, "child", shells, NO_FACTS, true),
    );
    expect(item!.label).toBe("MCP profile: docs, cut down to the parent's");
    expect(threadMcpProfileText(profile)).toBe(
      "docs (the sub-agent rule), cut down to the parent's: Servers: docs · T3 tools: all",
    );
  });

  it("cuts a task another machine delegated down to the profile it carried", () => {
    const settings = fromFile({ mcpProfiles: PROFILES, mcpSubagentProfile: "docs" });
    const carried = { name: "narrow", servers: ["docs"], t3Tools: "all" };
    const task = shell("task", null, {
      delegatedFrom: { environmentId: "env-b", threadId: "far", title: "Far", mcpProfile: carried },
    } as unknown as Partial<McpProfileShell>);
    expect(threadMcpProfile(settings, "task", [task], NO_FACTS)).toMatchObject({
      name: "docs",
      source: "subagent-rule",
      narrowedByParent: true,
      profile: { servers: ["docs"] },
    });
    // The client's shells hold null for a thread nobody delegated: a top-level thread.
    const local = shell("local", null, { delegatedFrom: null });
    expect(threadMcpProfile(settings, "local", [local], NO_FACTS)).toMatchObject({
      name: "all",
      source: "environment",
    });
  });

  it("does not guess when a parent is not loaded or a profile is missing", () => {
    const settings = fromFile({ mcpProfiles: PROFILES, mcpProfile: "narrow" });
    expect(threadMcpProfile(settings, "child", [shell("child", "gone")], NO_FACTS)._tag).toBe(
      "Unknown",
    );
    // The owner's pick stands without the parent, as on the server.
    const picked = fromFile({
      mcpProfiles: PROFILES,
      mcpProfile: "narrow",
      mcpThreadProfiles: { child: "docs" },
    });
    expect(threadMcpProfile(picked, "child", [shell("child", "gone")], NO_FACTS)).toMatchObject({
      name: "docs",
      source: "thread-pick",
    });
    const missing = fromFile({ mcpThreadProfiles: { t1: "lean" } });
    const profile = threadMcpProfile(missing, "t1", [shell("t1")], NO_FACTS);
    expect(profile._tag).toBe("CannotApply");
    expect(
      mcpProfileMenuItems(mcpProfileMenuState(missing, "t1", [shell("t1")], NO_FACTS, true))[0]!
        .label,
    ).toBe("MCP profile: cannot apply");
  });
});

describe("the thread menu's MCP profile entry", () => {
  const settings = fromFile({
    mcpProfiles: PROFILES,
    mcpThreadProfiles: { t1: "narrow", other: "docs" },
  });

  it("offers each profile with the pick checked, and clear with the next-message note", () => {
    const [item] = mcpProfileMenuItems(
      mcpProfileMenuState(settings, "t1", [shell("t1")], NO_FACTS, true),
    );
    expect(item!.children!.map((child) => [child.id, child.checked ?? false])).toEqual([
      ["mcp-profile:pick:all", false],
      ["mcp-profile:pick:t3-only", false],
      // The built-in `assistant` is a choice for every thread: it only narrows and gives no role.
      ["mcp-profile:pick:assistant", false],
      ["mcp-profile:pick:docs", false],
      ["mcp-profile:pick:narrow", true],
      ["mcp-profile:clear", false],
    ]);
    expect(item!.children!.at(-1)!.detail).toBe("A change applies from the next message.");
  });

  it("a pick writes this thread's key alone; clear writes null", () => {
    const picks = settings.mcpThreadProfiles;
    expect(mcpProfileMenuPatch(picks, "t1", "mcp-profile:pick:docs")).toEqual({
      mcpThreadProfiles: { t1: "docs" },
    });
    expect(mcpProfileMenuPatch(picks, "t1", "mcp-profile:clear")).toEqual({
      mcpThreadProfiles: { t1: null },
    });
    // Picking what is already picked, or opening the entry, writes nothing.
    expect(mcpProfileMenuPatch(picks, "t1", "mcp-profile:pick:narrow")).toBeNull();
    expect(mcpProfileMenuPatch(picks, "t1", "mcp-profile")).toBeNull();
    expect(mcpProfileMenuPatch(picks, "new", "mcp-profile:clear")).toBeNull();
    expect(isMcpProfileMenuAction("mcp-profile:pick:docs")).toBe(true);
    expect(isMcpProfileMenuAction("pin")).toBe(false);
  });

  it("only shows the profile to a client that cannot write settings", () => {
    const items = mcpProfileMenuItems(
      mcpProfileMenuState(settings, "t1", [shell("t1")], NO_FACTS, false),
    );
    expect(items).toEqual([
      expect.objectContaining({ disabled: true, label: "MCP profile: narrow" }),
    ]);
    expect(items[0]!.children).toBeUndefined();
    expect(mcpProfileMenuItems(undefined)).toEqual([]);
  });
});

describe("what a pick gives a thread", () => {
  // A delegated child that runs cut down to its parent's `narrow` (docs only).
  const settings = fromFile({
    mcpProfiles: PROFILES,
    mcpSubagentProfile: "docs",
    mcpThreadProfiles: { parent: "narrow" },
  });
  const shells = [shell("parent"), shell("child", "parent")];

  it("says when a pick gives a limited child more than its parent has", () => {
    const wide = threadPickEffect(settings, "child", "all", shells, NO_FACTS);
    expect(wide).toEqual({
      text: "With this pick the thread gets Servers: all · T3 tools: all. That is more than the parent's narrow (Servers: docs · T3 tools: all): a pick is never cut down to the parent's, so this thread gets the wider set.",
      widerThanParent: true,
      mayBeWiderThanParent: false,
    });
    // The text matches what the resolver then gives the thread: the pick, not cut down.
    const picked = fromFile({
      mcpProfiles: PROFILES,
      mcpSubagentProfile: "docs",
      mcpThreadProfiles: { parent: "narrow", child: "all" },
    });
    expect(threadMcpProfile(picked, "child", shells, NO_FACTS)).toMatchObject({
      source: "thread-pick",
      narrowedByParent: false,
      profile: { servers: "all", t3Tools: "all" },
    });
  });

  it("says nothing more for a pick within the parent's set, or for a top thread", () => {
    expect(threadPickEffect(settings, "child", "narrow", shells, NO_FACTS)).toEqual({
      text: "With this pick the thread gets Servers: docs · T3 tools: all.",
      widerThanParent: false,
      mayBeWiderThanParent: false,
    });
    expect(threadPickEffect(settings, "parent", "all", shells, NO_FACTS).widerThanParent).toBe(
      false,
    );
  });

  it("cuts a carried profile's task the same way", () => {
    const carried = { name: "narrow", servers: ["docs"], t3Tools: "all" };
    const task = shell("task", null, {
      delegatedFrom: { environmentId: "env-b", threadId: "far", title: "Far", mcpProfile: carried },
    } as unknown as Partial<McpProfileShell>);
    expect(threadPickEffect(settings, "task", "docs", [task], NO_FACTS)).toMatchObject({
      widerThanParent: true,
      text: expect.stringContaining(
        "more than narrow (sent by the machine that delegated it) (Servers: docs · T3 tools: all)",
      ),
    });
  });

  it("does not guess for a thread or parent not loaded here, or a pick that cannot apply", () => {
    expect(threadPickEffect(settings, "elsewhere", "all", shells, NO_FACTS)).toEqual({
      text: "With this pick the thread gets Servers: all · T3 tools: all. This thread is not loaded here, so whether that is more than its parent has cannot be told; a pick is never cut down to the parent's.",
      widerThanParent: false,
      mayBeWiderThanParent: true,
    });
    expect(
      threadPickEffect(settings, "child", "all", [shell("child", "gone")], NO_FACTS).text,
    ).toMatch(/cannot be told \(its parent's profile cannot be worked out here\)/);
    const missing = threadPickEffect(settings, "child", "lean", shells, NO_FACTS);
    expect(missing.text).toMatch(
      /^With this pick the thread cannot start: MCP profile "lean" is not set up/,
    );
  });
});

describe("a pick when the parent's limit cannot be worked out", () => {
  // `nothing` keeps no server, no T3 tool and no built-in tool: within any parent's set.
  const settings = fromFile({
    mcpProfiles: { ...PROFILES, nothing: { servers: [], t3Tools: [], builtinTools: "none" } },
    mcpThreadProfiles: { parent: "narrow" },
  });
  const shells = [shell("parent"), shell("child", "parent")];
  const LATE: McpProfileFacts = {
    _tag: "Unknown",
    message: "The server did not answer in time, so the MCP profile it applies is not known here.",
  };

  it("a pick that keeps anything may be wider; one that keeps nothing cannot be", () => {
    const all = threadPickEffect(settings, "child", "all", shells, LATE);
    expect(all).toMatchObject({ widerThanParent: false, mayBeWiderThanParent: true });
    expect(all.text).toMatch(/cannot be told \(its parent's profile cannot be worked out here\)/);
    expect(threadPickEffect(settings, "child", "narrow", shells, LATE)).toMatchObject({
      mayBeWiderThanParent: true,
    });
    expect(threadPickEffect(settings, "child", "nothing", shells, LATE)).toMatchObject({
      widerThanParent: false,
      mayBeWiderThanParent: false,
    });
    // A thread not loaded here: its parent cannot be told either.
    expect(threadPickEffect(settings, "elsewhere", "all", shells, NO_FACTS)).toMatchObject({
      mayBeWiderThanParent: true,
    });
  });

  it("is never 'may be wider' when the parent's limit is known, or the thread has no parent", () => {
    for (const name of ["all", "narrow"]) {
      expect(threadPickEffect(settings, "child", name, shells, NO_FACTS).mayBeWiderThanParent).toBe(
        false,
      );
      expect(threadPickEffect(settings, "parent", name, shells, LATE).mayBeWiderThanParent).toBe(
        false,
      );
    }
    expect(threadPickEffect(settings, "child", "lean", shells, LATE).mayBeWiderThanParent).toBe(
      false,
    );
  });

  it("the menu labels each pick that may be wider, as plainly as one that is (#102)", () => {
    const [item] = mcpProfileMenuItems(mcpProfileMenuState(settings, "child", shells, LATE, true));
    expect(item!.label).toBe("MCP profile: unknown");
    const pick = (name: string) =>
      item!.children!.find((c) => c.id === `mcp-profile:pick:${name}`)!;
    for (const name of ["all", "docs", "narrow"]) {
      expect(pick(name)).toMatchObject({
        label: `${name} (may be wider than its parent's)`,
        detail: threadPickEffect(settings, "child", name, shells, LATE).text,
      });
    }
    expect(pick("nothing").label).toBe("nothing");
    // A top thread has no parent to be wider than.
    const [top] = mcpProfileMenuItems(mcpProfileMenuState(settings, "parent", shells, LATE, true));
    expect(top!.children!.find((c) => c.id === "mcp-profile:pick:all")!.label).toBe("all");
  });

  it("one mark for the menu and Settings: wider, may be wider, or none", () => {
    expect(threadPickMark(threadPickEffect(settings, "child", "all", shells, NO_FACTS))).toBe(
      "wider than its parent's",
    );
    expect(threadPickMark(threadPickEffect(settings, "child", "all", shells, LATE))).toBe(
      "may be wider than its parent's",
    );
    expect(threadPickMark(threadPickEffect(settings, "child", "narrow", shells, NO_FACTS))).toBe(
      null,
    );
  });
});

describe("a blank pick from a hand edit", () => {
  it("shows as no pick, as the resolver ignores it, and can be cleared", () => {
    const settings = fromFile({ mcpProfiles: PROFILES, mcpThreadProfiles: { t1: "  " } });
    const state = mcpProfileMenuState(settings, "t1", [shell("t1")], NO_FACTS, true);
    expect(state).toMatchObject({ pick: null, blankPick: true });
    expect(state.profile).toMatchObject({ name: "all", source: "environment" });
    const [item] = mcpProfileMenuItems(state);
    expect(item!.children!.filter((child) => child.checked)).toEqual([]);
    const clear = item!.children!.at(-1)!;
    expect(clear.disabled).toBe(false);
    expect(clear.detail).toMatch(/^Its pick in settings.json is blank, so it is ignored\./);
    expect(mcpProfileMenuPatch(settings.mcpThreadProfiles, "t1", "mcp-profile:clear")).toEqual({
      mcpThreadProfiles: { t1: null },
    });
    // A thread with no entry at all: nothing to clear.
    const none = mcpProfileMenuState(settings, "t2", [shell("t2")], NO_FACTS, true);
    expect(none.blankPick).toBe(false);
    expect(mcpProfileMenuItems(none)[0]!.children!.at(-1)!.disabled).toBe(true);
  });
});

describe("what only the server knows of a thread's profile (fork.mcpProfileFacts, #875)", () => {
  const settings = fromFile({ mcpProfiles: PROFILES, mcpThreadProfiles: { parent: "docs" } });
  const shells = [shell("parent"), shell("child", "parent"), shell("grandchild", "child")];

  it("shows a child the narrower profile its starter picked, and its own sub-agents too", () => {
    const facts = factsOf({ child: "narrow" });
    expect(threadMcpProfile(settings, "child", shells, facts)).toMatchObject({
      _tag: "Resolved",
      name: "narrow",
      source: "starter-pick",
      profile: { servers: ["docs"], t3Tools: "all" },
    });
    expect(threadMcpProfile(settings, "grandchild", shells, facts)).toMatchObject({
      profile: { servers: ["docs"], t3Tools: "all" },
      narrowedByParent: true,
    });
    const [item] = mcpProfileMenuItems(mcpProfileMenuState(settings, "child", shells, facts, true));
    expect(item!.label).toBe("MCP profile: narrow");
    expect(item!.detail).toBe("narrow (picked by the thread that started it)");
    // A pick for the child that keeps more than the starter's pick says so.
    expect(threadPickEffect(settings, "grandchild", "docs", shells, facts)).toMatchObject({
      widerThanParent: true,
    });
  });

  it("each pick in the menu says what the thread gets, and marks one wider than its parent's (#102)", () => {
    const facts = factsOf({ child: "narrow" });
    const [item] = mcpProfileMenuItems(mcpProfileMenuState(settings, "child", shells, facts, true));
    const pick = (name: string) =>
      item!.children!.find((c) => c.id === `mcp-profile:pick:${name}`)!;
    // The parent has docs: a pick of all keeps more, and a pick is never cut down to the parent's.
    expect(pick("all")).toMatchObject({
      label: "all (wider than its parent's)",
      destructive: true,
      detail: threadPickEffect(settings, "child", "all", shells, facts).text,
    });
    expect(pick("all").detail).toMatch(/That is more than the parent's docs/);
    for (const name of ["docs", "narrow"]) {
      expect(pick(name)).toMatchObject({
        label: name,
        detail: threadPickEffect(settings, "child", name, shells, facts).text,
      });
      expect(pick(name).destructive).toBeUndefined();
    }
  });

  it("marks a thread the assistant started with the owner rule", () => {
    const launched = [shell("launched"), shell("helper", "launched")];
    const facts = factsOf({}, ["launched"]);
    for (const id of ["launched", "helper"]) {
      const profile = threadMcpProfile(settings, id, launched, facts);
      expect(profile).toMatchObject({ _tag: "Resolved", assistantLineage: true });
      expect(threadMcpProfileText(profile)).toBe(
        "all (the default profile). The assistant's owner rule applies: it acts only on what the owner asks.",
      );
    }
  });

  it("refuses as the server does when it cannot read its records", () => {
    const unreadablePicks: McpProfileFacts = {
      _tag: "Answered",
      answer: {
        starterPicks: { state: "unknown", reason: "The picks cannot be read." },
        assistantMarks: { state: "answered", threadIds: [] },
      },
    };
    const refused = threadMcpProfile(settings, "child", shells, unreadablePicks);
    expect(refused).toEqual({ _tag: "Refused", message: "The picks cannot be read." });
    expect(threadMcpProfileText(refused)).toBe("Cannot apply: The picks cannot be read.");
    expect(
      mcpProfileMenuItems(mcpProfileMenuState(settings, "child", shells, unreadablePicks, true))[0]!
        .label,
    ).toBe("MCP profile: cannot apply");
    // The owner's pick for the thread itself stands, as on the server.
    expect(threadMcpProfile(settings, "parent", shells, unreadablePicks)).toMatchObject({
      source: "thread-pick",
    });
    const unreadableMarks: McpProfileFacts = {
      _tag: "Answered",
      answer: {
        starterPicks: { state: "answered", picks: [] },
        assistantMarks: { state: "unknown", reason: "The marks cannot be read." },
      },
    };
    expect(threadMcpProfile(settings, "parent", shells, unreadableMarks)).toEqual({
      _tag: "Refused",
      message: "The marks cannot be read.",
    });
    expect(
      threadMcpProfile(settings, "child", shells, { _tag: "Unknown", message: "Not read yet." }),
    ).toEqual({ _tag: "Unknown", message: "Not read yet." });
  });

  it("asks about each thread's lineage once", () => {
    expect(mcpProfileFactsThreadIds(["grandchild", "child", "elsewhere"], shells)).toEqual([
      "child",
      "grandchild",
      "parent",
    ]);
  });
});

describe("the model pickers' providers for a thread's profile (#879)", () => {
  it("shows a provider that cannot run the assistant's profile as not available, with why", () => {
    const settings = fromFile({
      assistant: { enabled: true },
      threadRoles: { assistant: "assistant" },
    });
    const profile = threadMcpProfile(settings, "assistant", [shell("assistant")], NO_FACTS);
    if (profile._tag !== "Resolved") throw new Error(`not resolved: ${profile._tag}`);
    expect(profile.name).toBe("assistant");
    expect(mcpProfilePickReason(profile, "antigravity")).toBe(
      'Not available: this thread\'s MCP profile "assistant" runs only on Claude or Codex.',
    );
    expect(mcpProfilePickReason(profile, "claudeAgent")).toBeNull();
    expect(mcpProfilePickReason(profile, "codex")).toBeNull();
    const other = threadMcpProfile(settings, "other", [shell("other")], NO_FACTS);
    if (other._tag !== "Resolved") throw new Error(`not resolved: ${other._tag}`);
    expect(mcpProfilePickReason(other, "antigravity")).toBeNull();
  });
});
