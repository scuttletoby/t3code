/// <reference types="vite-plus/client" />

import {
  DEFAULT_PLAYTEST_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  MCP_THREAD_PROFILES_MAX,
  PlaytestSettings,
  ProjectId,
  ProviderInstanceId,
  ServerSettings,
  ServerSettingsPatch,
  ThreadId,
} from "@t3tools/contracts";
import { WaitCheck } from "@t3tools/contracts/waitFor";
import * as Duration from "effect/Duration";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  applyForkSettingsPatch,
  clearProjectSettingsOverridesWithForkKeys,
  forkSettingsWriteProblem,
  keepLeftOutForkProjectKeys,
  mcpProfileUses,
  playtestProgramProblem,
  splitForkSettingsPatch,
} from "./forkSettingsPatch.ts";
import { clearProjectSettingsOverrides, resolveProjectSettings } from "./projectSettings.ts";
import { applyServerSettingsPatch } from "./serverSettings.ts";
// The source text, to pin the fork's lines in upstream's file.
import SERVER_SETTINGS_SOURCE from "./serverSettings.ts?raw";

const claude = ProviderInstanceId.make("claude-a");
const codex = ProviderInstanceId.make("codex-b");

const greenCheck = Schema.decodeSync(WaitCheck)({ argv: ["/bin/true"] });
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeServerSettings = Schema.decodeUnknownSync(ServerSettings);
const encodeServerSettings = Schema.encodeSync(ServerSettings);
const encodePatch = Schema.encodeUnknownSync(ServerSettingsPatch);
/** Through JSON, as the wire carries it: fresh objects, never the ones the server holds. */
const overWire = (value: unknown): unknown => JSON.parse(JSON.stringify(value));
const decodePlaytest = Schema.decodeUnknownSync(PlaytestSettings);
const playtestAdapter = (program: string) => {
  const step = (name: string) => ({ argv: [program, name] });
  return {
    enabled: true,
    claim: step("claim"),
    renew: step("renew"),
    push: [{ name: "deploy", ...step("deploy") }],
    release: step("release"),
  };
};
const PLAYTEST_ADAPTER = playtestAdapter("/usr/local/bin/game");

const current: ServerSettings = {
  ...DEFAULT_SERVER_SETTINGS,
  usagePacing: {
    [claude]: { reservePercent: 20, burnFirst: true, noLimits: false },
    [codex]: { reservePercent: 5, burnFirst: false, noLimits: true },
  },
  usagePacingLowerEffort: { high: "medium", xhigh: "high" },
  waitFor: { ...DEFAULT_SERVER_SETTINGS.waitFor, enabled: true, maxPerThread: 7 },
  waitChecks: { "ci-green": greenCheck },
  agentSlots: { ...DEFAULT_SERVER_SETTINGS.agentSlots, maxPerAccount: { [claude]: 2 } },
};

describe("fork settings patch", () => {
  it("splits off the fork fields and leaves every other key", () => {
    const [fork, rest] = splitForkSettingsPatch({
      enableAgentBrowserAccess: true,
      usagePacingGate: "advise",
      automaticUpdates: true,
    });
    expect(fork).toEqual({ usagePacingGate: "advise" });
    // `automaticUpdates` is inline in settings.ts, so upstream's merge applies it.
    expect(rest).toEqual({ enableAgentBrowserAccess: true, automaticUpdates: true });
    expect(applyForkSettingsPatch(current, {})).toEqual({});
  });

  it("replaces a `replace` field whole", () => {
    expect(
      applyForkSettingsPatch(current, {
        usagePacingLowerEffort: { high: "low" },
        waitChecks: {},
        headlessUsageRefreshInterval: Duration.zero,
      }),
    ).toEqual({
      usagePacingLowerEffort: { high: "low" },
      waitChecks: {},
      headlessUsageRefreshInterval: Duration.zero,
    });
  });

  it("replaces the handoff value whole, so a stored command source never outlives a save", () => {
    const stored = decodePatch({
      handoff: { source: "command", command: ["/usr/local/bin/state"] },
    }).handoff;
    const saved = decodePatch({ handoff: { mode: "handoff" } }).handoff;
    const next = applyForkSettingsPatch({ ...current, handoff: stored! }, { handoff: saved! });
    expect(next.handoff).toEqual(saved);
    expect(next.handoff).not.toHaveProperty("command");
  });

  it("merges a `merge-fields` field: a field left out keeps its stored value", () => {
    const next = applyForkSettingsPatch(current, {
      waitFor: { maxPerThread: 9 },
      agentSlots: { maxPerAccount: { [codex]: 1 } },
    });
    expect(next.waitFor).toEqual({ ...current.waitFor, maxPerThread: 9 });
    // `maxPerAccount` is one field, so it is replaced whole.
    expect(next.agentSlots).toEqual({ ...current.agentSlots, maxPerAccount: { [codex]: 1 } });
  });

  it("merges entries: null removes one, a new one starts from the defaults", () => {
    const next = applyForkSettingsPatch(current, {
      usagePacing: {
        [claude]: { burnFirst: false },
        [codex]: null,
        [ProviderInstanceId.make("new-c")]: { reservePercent: 10 },
      },
    });
    expect(next.usagePacing).toEqual({
      [claude]: { reservePercent: 20, burnFirst: false, noLimits: false },
      "new-c": { reservePercent: 10, burnFirst: false, noLimits: false },
    });
  });

  it("is what applyServerSettingsPatch does with a patch's fork fields", () => {
    const next = applyServerSettingsPatch(current, {
      enableAgentBrowserAccess: false,
      usagePacing: { [codex]: null },
      waitFor: { prSweepSeconds: 60 },
      headlessUsageRefreshInterval: Duration.minutes(5),
    });
    expect(next.enableAgentBrowserAccess).toBe(false);
    expect(Object.keys(next.usagePacing)).toEqual([claude]);
    expect(next.waitFor).toEqual({ ...current.waitFor, prSweepSeconds: 60 });
    expect(Duration.toMillis(next.headlessUsageRefreshInterval)).toBe(300_000);
    expect(next.waitChecks).toBe(current.waitChecks);
  });

  describe("replaces entries (MCP profiles and thread picks)", () => {
    const t = (id: string) => ThreadId.make(id);
    const withPicks: ServerSettings = {
      ...current,
      mcpProfiles: { lean: { servers: [], t3Tools: ["threads"], future: true } },
      mcpThreadProfiles: { a: "lean", b: "lean", c: "all" },
    };

    it("keeps both of two picks saved at once", () => {
      const first = {
        ...withPicks,
        ...applyForkSettingsPatch(withPicks, { mcpThreadProfiles: { [t("d")]: "lean" } }),
      };
      // The second client's patch names only its own thread, so the first pick stays.
      const second = applyForkSettingsPatch(first, { mcpThreadProfiles: { [t("e")]: "all" } });
      expect(second.mcpThreadProfiles).toEqual({
        a: "lean",
        b: "lean",
        c: "all",
        d: "lean",
        e: "all",
      });
    });

    it("removes a pick on null and moves a changed pick to the newest", () => {
      const next = applyForkSettingsPatch(withPicks, {
        mcpThreadProfiles: { [t("a")]: "all", [t("b")]: null },
      });
      expect(Object.entries(next.mcpThreadProfiles ?? {})).toEqual([
        ["c", "all"],
        ["a", "all"],
      ]);
    });

    describe(`the ${MCP_THREAD_PROFILES_MAX}-pick cap`, () => {
      const full: ServerSettings = {
        ...current,
        mcpThreadProfiles: Object.fromEntries(
          Array.from({ length: MCP_THREAD_PROFILES_MAX }, (_, i) => [`old-${i}`, "t3-only"]),
        ),
      };
      const after = (base: ServerSettings, patch: Parameters<typeof applyServerSettingsPatch>[1]) =>
        applyServerSettingsPatch(base, patch);

      it("never widens a live thread to make room", () => {
        const next = applyForkSettingsPatch(full, {
          mcpThreadProfiles: { [t("new")]: "t3-only" },
        }).mcpThreadProfiles!;
        expect(next["old-0"]).toBe("t3-only");
        expect(Object.keys(next)).toHaveLength(MCP_THREAD_PROFILES_MAX + 1);
      });

      it("refuses the save that would go over, saying to remove old ones first", () => {
        const patch = { mcpThreadProfiles: { [t("new")]: "t3-only" } };
        expect(forkSettingsWriteProblem(full, after(full, patch))).toBe(
          `mcpThreadProfiles would hold ${MCP_THREAD_PROFILES_MAX + 1} entries, more than the ${MCP_THREAD_PROFILES_MAX} allowed: remove old ones first, then save again.`,
        );
      });

      it("takes a save at the cap that replaces or removes picks", () => {
        // Replaces an existing pick: still 500.
        expect(
          forkSettingsWriteProblem(
            full,
            after(full, { mcpThreadProfiles: { [t("old-0")]: "all" } }),
          ),
        ).toBeUndefined();
        // Removes one and adds one in the same save: still 500.
        expect(
          forkSettingsWriteProblem(
            full,
            after(full, { mcpThreadProfiles: { [t("old-1")]: null, [t("new")]: "all" } }),
          ),
        ).toBeUndefined();
      });

      it("lets a map already over the cap (a hand edit) take saves that do not grow it", () => {
        const over: ServerSettings = {
          ...full,
          mcpThreadProfiles: { ...full.mcpThreadProfiles, extra: "t3-only" },
        };
        expect(
          forkSettingsWriteProblem(over, after(over, { enableAgentBrowserAccess: false })),
        ).toBeUndefined();
        expect(
          forkSettingsWriteProblem(
            over,
            after(over, { mcpThreadProfiles: { [t("old-0")]: null } }),
          ),
        ).toBeUndefined();
        expect(
          forkSettingsWriteProblem(over, after(over, { mcpThreadProfiles: { [t("new")]: "all" } })),
        ).toMatch(/remove old ones first/);
      });
    });

    it("replaces a profile whole, so a save repairs one this build cannot read", () => {
      const next = applyForkSettingsPatch(withPicks, {
        mcpProfiles: { lean: { servers: ["docs"], t3Tools: "all" }, review: null },
      });
      expect(next.mcpProfiles).toEqual({ lean: { servers: ["docs"], t3Tools: "all" } });
    });

    it("goes through applyServerSettingsPatch", () => {
      const next = applyServerSettingsPatch(withPicks, {
        mcpProfile: "lean",
        mcpSubagentProfile: "t3-only",
        mcpThreadProfiles: { [t("c")]: null },
      });
      expect([next.mcpProfile, next.mcpSubagentProfile]).toEqual(["lean", "t3-only"]);
      expect(next.mcpThreadProfiles).toEqual({ a: "lean", b: "lean" });
      expect(next.mcpProfiles).toBe(withPicks.mcpProfiles);
    });
  });

  it("pins the fork's lines in serverSettings.ts", () => {
    const lines = SERVER_SETTINGS_SOURCE.split("\n");
    // The import, the split, the destructuring from the upstream half and one spread.
    expect(
      lines.filter((line) =>
        /forkSettingsPatch|ForkSettingsPatch|forkPatch|upstreamPatch/.test(line),
      ),
    ).toHaveLength(4);
    expect(lines.filter((line) => /\bFork:/.test(line))).toHaveLength(1);
  });
});

describe("fork settings save check (MCP profile references)", () => {
  const project = ProjectId.make("project-1");
  const stored: ServerSettings = {
    ...DEFAULT_SERVER_SETTINGS,
    mcpProfiles: { lean: { servers: [], t3Tools: ["threads"] } },
    mcpThreadProfiles: { "thread-old": "(unreadable number)" },
    // Odd values a hand edit or an older build left; reading keeps them.
    projectSettingsOverrides: {
      [project]: { mcpProfile: "Lean", mcpSubagentProfile: "" },
    },
  };
  const problemAfter = (patch: Parameters<typeof applyServerSettingsPatch>[1]) =>
    forkSettingsWriteProblem(stored, applyServerSettingsPatch(stored, patch));

  it("lets a project save its other settings while an odd stored reference stays as it was", () => {
    expect(
      problemAfter({
        projectSettingsOverrides: {
          [project]: {
            mcpProfile: "Lean",
            mcpSubagentProfile: "",
            enableAgentBrowserAccess: true,
          },
        },
      }),
    ).toBeUndefined();
    expect(problemAfter({ enableAgentBrowserAccess: false })).toBeUndefined();
    // An unreadable pick left as it was does not block another thread's pick.
    expect(problemAfter({ mcpThreadProfiles: { "thread-1": "lean" } })).toBeUndefined();
  });

  it.each([
    ["a default that names a profile", { mcpProfile: "lean" }],
    ["a built-in default", { mcpProfile: "t3-only" }],
    ["inherit as the sub-agent rule", { mcpSubagentProfile: "inherit" }],
    ["a pick of a built-in", { mcpThreadProfiles: { "thread-1": "all" } }],
    ["a pick of the assistant's built-in", { mcpThreadProfiles: { "thread-1": "assistant" } }],
    [
      "a default added in the same save",
      { mcpProfiles: { docs: { servers: ["docs"], t3Tools: "all" } }, mcpProfile: "docs" },
    ],
    [
      "a project's reference cleared",
      { projectSettingsOverrides: { [project]: { mcpProfile: "" } } },
    ],
    [
      "inherit as a project's sub-agent rule",
      {
        projectSettingsOverrides: {
          [project]: { mcpProfile: "Lean", mcpSubagentProfile: "inherit" },
        },
      },
    ],
  ] as const)("takes %s", (_name, patch) => {
    expect(problemAfter(patch)).toBeUndefined();
  });

  it.each([
    [
      "a default that names no profile",
      { mcpProfile: "gone" },
      /^mcpProfile names MCP profile "gone", which is not set up: add that profile first, or pick "all" or "t3-only"\.$/,
    ],
    ["inherit as the default", { mcpProfile: "inherit" }, /^mcpProfile cannot be "inherit"/],
    [
      "a sub-agent rule that names no profile",
      { mcpSubagentProfile: "gone" },
      /^mcpSubagentProfile names MCP profile "gone"/,
    ],
    [
      "a pick that names no profile",
      { mcpThreadProfiles: { "thread-1": "gone" } },
      /^The pick for thread thread-1 names MCP profile "gone"/,
    ],
    [
      "inherit as a pick",
      { mcpThreadProfiles: { "thread-1": "inherit" } },
      /^The pick for thread thread-1 cannot be "inherit"/,
    ],
    [
      "a project's changed reference to no profile",
      { projectSettingsOverrides: { [project]: { mcpProfile: "Docs" } } },
      /^Project project-1's mcpProfile names MCP profile "Docs"/,
    ],
    [
      "inherit as a project's default",
      { projectSettingsOverrides: { [project]: { mcpProfile: "inherit" } } },
      /^Project project-1's mcpProfile cannot be "inherit"/,
    ],
    [
      "a new project's reference to no profile",
      {
        projectSettingsOverrides: { [ProjectId.make("project-2")]: { mcpSubagentProfile: "gone" } },
      },
      /^Project project-2's mcpSubagentProfile names MCP profile "gone"/,
    ],
  ] as const)("refuses %s, saying how to fix it", (_name, patch, message) => {
    expect(problemAfter(patch)).toMatch(message);
  });
});

describe("fork settings save check (deleting an MCP profile in use)", () => {
  const project = ProjectId.make("project-1");
  const stored: ServerSettings = {
    ...DEFAULT_SERVER_SETTINGS,
    mcpProfiles: {
      lean: { servers: [], t3Tools: ["threads"] },
      spare: { servers: [], t3Tools: "all" },
      // A hand entry under a built-in's name.
      all: { servers: [], t3Tools: [] },
    },
    mcpThreadProfiles: { "thread-b": " lean ", "thread-a": "lean", "thread-c": "t3-only" },
    projectSettingsOverrides: { [project]: { mcpSubagentProfile: "lean" } },
  };
  const problemAfter = (
    base: ServerSettings,
    patch: Parameters<typeof applyServerSettingsPatch>[1],
  ) => forkSettingsWriteProblem(base, applyServerSettingsPatch(base, patch));

  it("refuses it, naming each setting that uses it (the client's rule)", () => {
    expect(mcpProfileUses(stored, "lean")).toEqual([
      { kind: "project-subagent-rule", projectId: project },
      { kind: "thread-pick", threadId: "thread-a" },
      { kind: "thread-pick", threadId: "thread-b" },
    ]);
    expect(problemAfter(stored, { mcpProfiles: { lean: null } })).toBe(
      `MCP profile "lean" cannot be deleted: it is in use by project ${project}'s mcpSubagentProfile, the pick for thread thread-a, the pick for thread thread-b. Change those first.`,
    );
    const asDefault = { ...stored, mcpProfile: "lean", mcpSubagentProfile: "lean" };
    expect(problemAfter(asDefault, { mcpProfiles: { lean: null } })).toMatch(
      /in use by mcpProfile, mcpSubagentProfile, project/,
    );
  });

  it("takes it once nothing uses it, also in the same save, and again when it is gone", () => {
    expect(problemAfter(stored, { mcpProfiles: { spare: null } })).toBeUndefined();
    const sameSave = {
      mcpProfiles: { lean: null },
      mcpThreadProfiles: { [ThreadId.make("thread-a")]: null, [ThreadId.make("thread-b")]: "all" },
      projectSettingsOverrides: { [project]: { mcpSubagentProfile: "" } },
    };
    expect(problemAfter(stored, sameSave)).toBeUndefined();
    // Runs again: the profile is already gone, so the same delete is no longer a delete.
    const after = applyServerSettingsPatch(stored, sameSave);
    expect(problemAfter(after, { mcpProfiles: { lean: null } })).toBeUndefined();
  });

  it("lets a hand entry under a built-in's name go, and old dangling picks block nothing", () => {
    expect(problemAfter(stored, { mcpProfiles: { all: null } })).toBeUndefined();
    // A pick that names a profile already missing (an old state) blocks no other delete.
    const dangling = { ...stored, mcpThreadProfiles: { ...stored.mcpThreadProfiles, x: "gone" } };
    expect(problemAfter(dangling, { mcpProfiles: { spare: null } })).toBeUndefined();
  });
});

describe("fork settings save check (a project's kept reviewRules text)", () => {
  const project = ProjectId.make("project-1");
  const other = ProjectId.make("project-2");
  const BAD = { preset: "strict", runner: { driver: "claudeAgent" } };
  // As the file holds it: one project's bad hand edit, another project off.
  const stored = decodeServerSettings({
    projectSettingsOverrides: {
      [project]: { reviewRules: BAD, defaultAutoPull: false },
      [other]: { reviewRules: { preset: "off" } },
    },
  });
  // A client resends a project's whole entry as it holds it: the server sends its settings as
  // JSON, the client decodes them, and its save comes back as JSON. So the kept text the server
  // compares is a fresh copy, never the stored object (a `===` compare would refuse every save).
  const resend = (settings: ServerSettings, id: ProjectId, entry: Record<string, unknown>) => {
    const held = decodeServerSettings(overWire(encodeServerSettings(settings)));
    return decodePatch(
      overWire(
        encodePatch({
          projectSettingsOverrides: { [id]: { ...held.projectSettingsOverrides[id], ...entry } },
        }),
      ),
    );
  };
  const save = (settings: ServerSettings, patch: ServerSettingsPatch) => {
    const next = applyServerSettingsPatch(settings, patch);
    return { next, problem: forkSettingsWriteProblem(settings, next) };
  };
  const kept = (unreadable: unknown) => ({ reviewRules: { preset: "off", unreadable } });

  it("takes the stored text back unchanged, and the same save again", () => {
    const patch = resend(stored, project, { defaultAutoPull: true });
    // The wire made a copy: equal text, another object.
    const sent = patch.projectSettingsOverrides?.[project]?.reviewRules as
      | { readonly unreadable?: unknown }
      | undefined;
    const held = stored.projectSettingsOverrides[project]?.reviewRules as
      | { readonly unreadable?: unknown }
      | undefined;
    expect(sent?.unreadable).toEqual(held?.unreadable);
    expect(sent?.unreadable).not.toBe(held?.unreadable);
    const first = save(stored, patch);
    expect(first.problem).toBeUndefined();
    expect(first.next.projectSettingsOverrides[project]?.reviewRules).toEqual(
      stored.projectSettingsOverrides[project]?.reviewRules,
    );
    // Runs again from what the first save left: still the same text, still accepted.
    const again = save(first.next, resend(first.next, project, { defaultAutoPull: true }));
    expect(again.problem).toBeUndefined();
    expect(again.next).toEqual(first.next);
  });

  it.each([
    ["other text than the stored one", project, kept({ preset: "recommended", lenses: ["x"] })],
    ["text for a project that stores none", ProjectId.make("project-3"), kept(BAD)],
    ["text for a project whose stored value reads well", other, kept(BAD)],
    ["a large text nobody stored", project, kept("x".repeat(100_000))],
  ])("refuses %s, so a save never brings text in", (_name, id, entry) => {
    const problem = save(stored, resend(stored, id, entry)).problem;
    expect(problem).toContain(`Project ${id}'s reviewRules`);
  });

  it("refuses a stale client's text after the person fixed the value elsewhere", () => {
    const fixed = save(stored, resend(stored, project, { reviewRules: { preset: "recommended" } }));
    expect(fixed.problem).toBeUndefined();
    // The stale client still holds the old entry and resends it whole.
    expect(save(fixed.next, resend(stored, project, { defaultAutoPull: true })).problem).toContain(
      `Project ${project}'s reviewRules`,
    );
  });

  it("lets a person replace or clear the kept text, and an older client leave it out", () => {
    for (const reviewRules of [{ preset: "off" }, { preset: "recommended" }, null]) {
      expect(
        save(stored, resend(stored, project, { reviewRules })).problem,
        JSON.stringify(reviewRules),
      ).toBeUndefined();
    }
    expect(
      save(
        stored,
        decodePatch({ projectSettingsOverrides: { [project]: { defaultAutoPull: true } } }),
      ).problem,
    ).toBeUndefined();
    expect(save(stored, decodePatch({ enableAgentBrowserAccess: false })).problem).toBeUndefined();
  });
});

describe("fork settings save check (a project's reviewRulesRepo)", () => {
  const project = ProjectId.make("project-1");
  const stored = decodeServerSettings({
    projectSettingsOverrides: {
      [project]: { reviewRulesRepo: "owner/name.git", reviewRules: { preset: "off" } },
    },
  });
  const save = (settings: ServerSettings, patch: ServerSettingsPatch) => {
    const next = keepLeftOutForkProjectKeys(
      settings,
      patch,
      applyServerSettingsPatch(settings, patch),
    );
    return { next, problem: forkSettingsWriteProblem(settings, next) };
  };
  const entry = (value: Record<string, unknown>) =>
    decodePatch(overWire({ projectSettingsOverrides: { [project]: value } }));

  it.each([
    ["a URL", "https://github.com/owner/name"],
    ["a name ending .git", "other/name.git"],
    ["an owner starting with -", "-owner/name"],
    ["empty text", ""],
  ])("refuses a new value that is %s, naming the project and the key", (_name, value) => {
    const problem = save(DEFAULT_SERVER_SETTINGS, entry({ reviewRulesRepo: value })).problem;
    expect(problem).toContain(`Project ${project}'s reviewRulesRepo`);
    expect(problem).toContain("owner/name");
  });

  it("takes a good value, and leaves the project's review rules as they were", () => {
    const { next, problem } = save(stored, entry({ reviewRulesRepo: "Code-Owner/code" }));
    expect(problem).toBeUndefined();
    expect(next.projectSettingsOverrides[project]).toEqual({
      reviewRulesRepo: "Code-Owner/code",
      reviewRules: { preset: "off" },
    });
  });

  it("takes a hand-edited bad value back unchanged, so it blocks no other save", () => {
    const held = decodeServerSettings(overWire(encodeServerSettings(stored)));
    const { next, problem } = save(
      stored,
      entry({ ...held.projectSettingsOverrides[project], defaultAutoPull: true }),
    );
    expect(problem).toBeUndefined();
    expect(next.projectSettingsOverrides[project]?.reviewRulesRepo).toBe("owner/name.git");
  });

  it("keeps it when an older client leaves it out, and clears it on null", () => {
    const kept = save(stored, entry({ defaultAutoPull: true }));
    expect(kept.problem).toBeUndefined();
    expect(kept.next.projectSettingsOverrides[project]?.reviewRulesRepo).toBe("owner/name.git");
    const cleared = save(stored, entry({ reviewRulesRepo: null, reviewRules: { preset: "off" } }));
    expect(cleared.problem).toBeUndefined();
    expect(cleared.next.projectSettingsOverrides[project]).toEqual({
      reviewRules: { preset: "off" },
    });
  });

  it("keeps pullRequestHold when left out, clears it on null, and refuses stale unreadable text", () => {
    const withHold = decodeServerSettings({
      projectSettingsOverrides: {
        [project]: { pullRequestHold: { check: "hold-check", labels: ["hold"] } },
      },
    });
    const kept = save(withHold, entry({ defaultAutoPull: true }));
    expect(kept.problem).toBeUndefined();
    expect(kept.next.projectSettingsOverrides[project]?.pullRequestHold).toEqual({
      check: "hold-check",
      labels: ["hold"],
    });
    const cleared = save(withHold, entry({ pullRequestHold: null }));
    expect(cleared.problem).toBeUndefined();
    expect(cleared.next.projectSettingsOverrides[project]?.pullRequestHold).toBeUndefined();

    const badStored = decodeServerSettings({
      projectSettingsOverrides: { [project]: { pullRequestHold: { check: "" } } },
    });
    const stale = save(
      badStored,
      entry({ pullRequestHold: { check: "", labels: [], unreadable: { check: "   " } } }),
    );
    expect(stale.problem).toContain(`Project ${project}'s pullRequestHold`);
  });
});

describe("a project's null for playtest, handoff and reviewRules resolves to the server's value", () => {
  const project = ProjectId.make("project-1");
  // The server's values, each away from its default, so "the server's" differs from "off".
  const SERVER_FILE = {
    playtest: PLAYTEST_ADAPTER,
    handoff: { mode: "handoff" },
    reviewRules: { preset: "recommended" },
  };
  const KEYS = ["playtest", "handoff", "reviewRules"] as const;
  /** The server's save (apps/server fork/serverSettingsPatch.ts): upstream's, then the kept keys. */
  const serverSave = (current: ServerSettings, patch: ServerSettingsPatch) =>
    keepLeftOutForkProjectKeys(current, patch, applyServerSettingsPatch(current, patch));
  const serverValue = (settings: ServerSettings, key: (typeof KEYS)[number]) => settings[key];
  /** What every reader gets: the resolved value and its source, and the project's raw override. */
  const resolved = (settings: ServerSettings, key: (typeof KEYS)[number]) => {
    const { settings: effective, sources, overrides } = resolveProjectSettings(settings, project);
    return { value: effective[key], source: sources[key], has: Object.hasOwn(overrides, key) };
  };
  const expectServers = (settings: ServerSettings, key: (typeof KEYS)[number]) => {
    const got = resolved(settings, key);
    expect(got.value, key).not.toBeNull();
    expect(got.value, key).toEqual(serverValue(settings, key));
    expect(got.source, key).toBe("environment");
    expect(got.has, key).toBe(false);
  };

  it.each(KEYS)("an old file's hand-written %s: null reads as the server's", (key) => {
    const settings = decodeServerSettings({
      ...SERVER_FILE,
      projectSettingsOverrides: { [project]: { [key]: null, defaultAutoPull: false } },
    });
    expectServers(settings, key);
    // A save of another key (runs again: twice) leaves it the server's, and the file without it.
    let next = settings;
    for (let run = 0; run < 2; run += 1) {
      next = serverSave(next, decodePatch({ enableAgentBrowserAccess: run === 0 }));
      expectServers(next, key);
      expect(
        encodeServerSettings(next).projectSettingsOverrides?.[project],
        `${key} run ${run}`,
      ).toEqual({ defaultAutoPull: false });
    }
  });

  it.each(KEYS)("a project entry that holds only %s: null reads as empty", (key) => {
    const settings = decodeServerSettings({
      ...SERVER_FILE,
      projectSettingsOverrides: { [project]: { [key]: null } },
    });
    expectServers(settings, key);
  });

  it.each(KEYS)("the save step clears %s from the unsplit patch's null, on its own", (key) => {
    const own = {
      playtest: playtestAdapter("/opt/project/game"),
      handoff: { mode: "compact" },
      reviewRules: { preset: "off" },
    }[key];
    const stored = decodeServerSettings({
      ...SERVER_FILE,
      projectSettingsOverrides: { [project]: { [key]: own, defaultAutoPull: false } },
    });
    const clear = decodePatch({
      projectSettingsOverrides: { [project]: { [key]: null, defaultAutoPull: false } },
    });
    // A `next` that holds the `null` (upstream's merge of an unsplit patch) comes out without it.
    const holdsNull = {
      ...stored,
      projectSettingsOverrides: { [project]: { [key]: null, defaultAutoPull: false } },
    } as unknown as ServerSettings;
    const cleaned = keepLeftOutForkProjectKeys(stored, clear, holdsNull);
    expectServers(cleaned, key);
    expect(cleaned.projectSettingsOverrides[project], key).toEqual({ defaultAutoPull: false });
    // An entry the `null` leaves empty is dropped.
    const onlyNull = decodePatch({ projectSettingsOverrides: { [project]: { [key]: null } } });
    const holdsOnlyNull = {
      ...stored,
      projectSettingsOverrides: { [project]: { [key]: null } },
    } as unknown as ServerSettings;
    expect(
      Object.hasOwn(
        keepLeftOutForkProjectKeys(stored, onlyNull, holdsOnlyNull).projectSettingsOverrides,
        project,
      ),
      key,
    ).toBe(false);
    // Why the step must see the unsplit patch: handed the split one, it keeps the stored value.
    const [, split] = splitForkSettingsPatch(clear);
    const wrong = keepLeftOutForkProjectKeys(
      stored,
      split,
      applyServerSettingsPatch(stored, clear),
    );
    expect(resolved(wrong, key).source, key).toBe("project");
  });

  it.each(KEYS)("a client's clear of %s (null) resolves to the server's on both sides", (key) => {
    const own = {
      playtest: playtestAdapter("/opt/project/game"),
      handoff: { mode: "compact" },
      reviewRules: { preset: "off" },
    }[key];
    const stored = decodeServerSettings({
      ...SERVER_FILE,
      projectSettingsOverrides: { [project]: { [key]: own, defaultAutoPull: false } },
    });
    expect(resolved(stored, key).source, key).toBe("project");
    const clear = decodePatch(
      overWire({
        projectSettingsOverrides: { [project]: { [key]: null, defaultAutoPull: false } },
      }),
    );
    // The web shows a pending save with upstream's patch alone; the server adds the kept keys.
    const pending = applyServerSettingsPatch(stored, clear);
    expectServers(pending, key);
    const saved = serverSave(stored, clear);
    expectServers(saved, key);
    expect(forkSettingsWriteProblem(stored, saved), key).toBeUndefined();
    // Runs again: the same clear on the cleared settings changes nothing.
    expect(serverSave(saved, clear), key).toEqual(saved);
    // Two clients: an older one that holds the entry from before and leaves the key out does not
    // bring the old value back, and one that resends the cleared entry keeps it cleared.
    const older = decodePatch({
      projectSettingsOverrides: { [project]: { defaultAutoPull: true } },
    });
    expectServers(serverSave(saved, older), key);
    const fresh = decodePatch(
      overWire({
        projectSettingsOverrides: {
          [project]: encodeServerSettings(saved).projectSettingsOverrides?.[project],
        },
      }),
    );
    expectServers(serverSave(saved, fresh), key);
  });

  it("keeps a Pi folder limit through older clients' saves until an explicit reset", () => {
    expect(decodeServerSettings({}).piFolderLimit).toBe("anywhere");
    const inherited = serverSave(decodeServerSettings({}), decodePatch({ piFolderLimit: "ask" }));
    const limited = serverSave(
      inherited,
      decodePatch({
        projectSettingsOverrides: { [project]: { piFolderLimit: "only" } },
      }),
    );
    const older = decodePatch({
      projectSettingsOverrides: { [project]: { defaultAutoPull: true } },
    });
    const saved = decodeServerSettings(
      encodeServerSettings(serverSave(serverSave(limited, older), older)),
    );
    expect(resolveProjectSettings(saved, project).settings.piFolderLimit).toBe("only");
    const oldReset = serverSave(saved, { projectSettingsOverrides: { [project]: null } });
    expect(resolveProjectSettings(oldReset, project).settings.piFolderLimit).toBe("only");
    const reset = clearProjectSettingsOverridesWithForkKeys(oldReset, project, ["piFolderLimit"]);
    const cleared = serverSave(saved, { projectSettingsOverrides: { [project]: reset } });
    expect(resolveProjectSettings(cleared, project).settings.piFolderLimit).toBe("ask");
    expect(() => decodeServerSettings({ piFolderLimit: "invalid" })).toThrow();
  });

  it("empty or missing settings resolve every key to the server's default", () => {
    for (const file of [
      {},
      { projectSettingsOverrides: {} },
      { projectSettingsOverrides: { [project]: {} } },
    ]) {
      const settings = decodeServerSettings(file);
      for (const key of KEYS) {
        const got = resolved(settings, key);
        expect(got.value, key).toEqual(DEFAULT_SERVER_SETTINGS[key]);
        expect(got.source, key).toBe("environment");
      }
    }
  });
});

describe("fork settings save check (playtest programs on the server's OS)", () => {
  const project = ProjectId.make("project-1");
  const adapter = (program: string) => decodePlaytest(playtestAdapter(program));
  const settings = (
    server: ServerSettings["playtest"],
    projectValue?: ServerSettings["playtest"],
  ): ServerSettings => ({
    ...current,
    playtest: server,
    projectSettingsOverrides:
      projectValue === undefined ? {} : { [project]: { playtest: projectValue } },
  });
  const off = settings(DEFAULT_PLAYTEST_SETTINGS);

  it("refuses a program a save sets that is not fully qualified on this OS", () => {
    // `/…` is drive-relative on Windows; `C:\…` is a relative file name on Linux and macOS.
    expect(playtestProgramProblem(off, settings(adapter("/opt/game")), "win32")).toMatch(
      /"\/opt\/game"/,
    );
    expect(playtestProgramProblem(off, settings(adapter("/opt/game")), "linux")).toBeUndefined();
    expect(playtestProgramProblem(off, settings(adapter("C:\\game")), "linux")).toMatch(
      /"C:\\game"/,
    );
    expect(playtestProgramProblem(off, settings(adapter("C:\\game")), "win32")).toBeUndefined();
    const inProject = settings(DEFAULT_PLAYTEST_SETTINGS, adapter("/opt/game"));
    expect(playtestProgramProblem(off, inProject, "win32")).toMatch(/project-1/);
  });

  it("never refuses a program the save leaves as it was, so a hand edit blocks no other save", () => {
    const stored = settings(adapter("/opt/game"), adapter("/opt/game"));
    const next = { ...stored, enableAgentBrowserAccess: !stored.enableAgentBrowserAccess };
    expect(playtestProgramProblem(stored, next, "win32")).toBeUndefined();
  });
});

describe("a project save keeps the fork keys its entry leaves out", () => {
  const project = ProjectId.make("project-1");
  const other = ProjectId.make("project-2");
  const base: ServerSettings = {
    ...current,
    mcpProfiles: { lean: { servers: [], t3Tools: [] } },
    projectSettingsOverrides: {
      [project]: { mcpProfile: "lean", mcpSubagentProfile: "t3-only", defaultProjectScripts: [] },
      [other]: { defaultAutoPull: true },
    },
  };
  type Patch = Parameters<typeof applyServerSettingsPatch>[1];
  // What the server does: upstream's patch, then the kept keys (apps/server/src/fork).
  const save = (settings: ServerSettings, patch: Patch) =>
    keepLeftOutForkProjectKeys(settings, patch, applyServerSettingsPatch(settings, patch));

  it("an older client's project save keeps the project's MCP profile", () => {
    const patch = { projectSettingsOverrides: { [project]: { defaultProjectScripts: [] } } };
    const next = save(base, patch);
    expect(next.projectSettingsOverrides[project]).toEqual({
      mcpProfile: "lean",
      mcpSubagentProfile: "t3-only",
      defaultProjectScripts: [],
    });
    expect(next.projectSettingsOverrides[other]).toEqual({ defaultAutoPull: true });
    expect(forkSettingsWriteProblem(base, next)).toBeUndefined();
    // Run again: the same result.
    expect(save(next, patch)).toEqual(next);
  });

  it("keeps them when the entry comes back empty (upstream would drop the entry)", () => {
    expect(
      save(base, { projectSettingsOverrides: { [project]: {} } }).projectSettingsOverrides,
    ).toEqual({
      [project]: { mcpProfile: "lean", mcpSubagentProfile: "t3-only" },
      [other]: { defaultAutoPull: true },
    });
  });

  it("clears a key only on an explicit empty value, and changes one that is sent", () => {
    const patch = {
      projectSettingsOverrides: { [project]: { mcpProfile: "", mcpSubagentProfile: "lean" } },
    };
    const next = save(base, patch);
    // Cleared means not stored: the project inherits again, as after upstream's clear.
    expect(next.projectSettingsOverrides[project]).toEqual({ mcpSubagentProfile: "lean" });
    expect(save(next, patch)).toEqual(next);
  });

  it("drops a project's entry that an explicit empty value leaves with nothing", () => {
    const only: ServerSettings = {
      ...base,
      projectSettingsOverrides: { [project]: { mcpProfile: "lean" } },
    };
    const next = save(only, { projectSettingsOverrides: { [project]: { mcpProfile: "" } } });
    expect(next.projectSettingsOverrides).toEqual({});
    // A new project sent with only an empty value stores nothing either.
    expect(
      save(base, { projectSettingsOverrides: { [ProjectId.make("new")]: { mcpProfile: "" } } })
        .projectSettingsOverrides,
    ).toEqual(base.projectSettingsOverrides);
  });

  it("keeps nothing for a removed project or one that had no keys", () => {
    const next = save(base, {
      projectSettingsOverrides: { [project]: null, [other]: { defaultAutoPull: false } },
    });
    expect(next.projectSettingsOverrides).toEqual({ [other]: { defaultAutoPull: false } });
  });

  it("does not keep a stored blank MCP key an older client left out", () => {
    // A hand edit's `""` or `null` reads as `""` (not set); it is not carried into the next save.
    const s = {
      ...base,
      projectSettingsOverrides: { [project]: { mcpProfile: "", defaultAutoPull: true } },
    } as ServerSettings;
    const patch = { projectSettingsOverrides: { [project]: { defaultAutoPull: false } } };
    const next = save(s, patch);
    expect(next.projectSettingsOverrides[project]).toEqual({ defaultAutoPull: false });
    expect(save(next, patch)).toEqual(next);
    // Only the blank key goes: a set one beside it is still kept.
    const mixed = {
      ...base,
      projectSettingsOverrides: { [project]: { mcpProfile: "", mcpSubagentProfile: "lean" } },
    } as ServerSettings;
    expect(
      save(mixed, { projectSettingsOverrides: { [project]: {} } }).projectSettingsOverrides[
        project
      ],
    ).toEqual({ mcpSubagentProfile: "lean" });
  });

  it("keeps a project's playtest value a save leaves out, so the project never falls back to the server's adapter", () => {
    const own = decodePlaytest(PLAYTEST_ADAPTER);
    const serverOn: ServerSettings = { ...base, playtest: own };
    // An older client does not know `playtest` and saves the project's other fields without it.
    const patch = { projectSettingsOverrides: { [project]: { defaultAutoPull: false } } };
    for (const projectValue of [
      DEFAULT_PLAYTEST_SETTINGS,
      decodePlaytest({ ...PLAYTEST_ADAPTER, renewMinutes: 3 }),
    ]) {
      const s: ServerSettings = {
        ...serverOn,
        projectSettingsOverrides: { [project]: { playtest: projectValue, defaultAutoPull: true } },
      };
      const next = save(s, patch);
      expect(next.projectSettingsOverrides[project]).toEqual({
        playtest: projectValue,
        defaultAutoPull: false,
      });
      expect(save(next, patch)).toEqual(next);
    }
    // Only an explicit `null` clears it (the project then uses the server's value again).
    const s: ServerSettings = {
      ...serverOn,
      projectSettingsOverrides: { [project]: { playtest: DEFAULT_PLAYTEST_SETTINGS } },
    };
    const clear = decodePatch({ projectSettingsOverrides: { [project]: { playtest: null } } });
    expect(save(s, clear).projectSettingsOverrides).toEqual({});
    expect(save(save(s, clear), clear)).toEqual(save(s, clear));
  });

  it("returns the settings untouched when no project entry leaves a stored key out", () => {
    const patch = { enableAgentBrowserAccess: false };
    const next = applyServerSettingsPatch(base, patch);
    expect(keepLeftOutForkProjectKeys(base, patch, next)).toBe(next);
  });
});

describe("clearing a project's MCP profile (reset to inherited)", () => {
  const p1 = ProjectId.make("project-1");
  const base = {
    ...current,
    mcpProfile: "t3-only",
    projectSettingsOverrides: { [p1]: { mcpProfile: "all", defaultAutoPull: true } },
  } as ServerSettings;
  type Patch = Parameters<typeof applyServerSettingsPatch>[1];
  const save = (settings: ServerSettings, patch: Patch) =>
    keepLeftOutForkProjectKeys(settings, patch, applyServerSettingsPatch(settings, patch));

  it("clearing a project's MCP profile with the fork's clear helper clears it", () => {
    const patch = {
      projectSettingsOverrides: {
        [p1]: clearProjectSettingsOverridesWithForkKeys(base, p1, ["mcpProfile"]),
      },
    };
    const next = save(base, patch);
    expect(next.projectSettingsOverrides[p1]).toEqual({ defaultAutoPull: true });
    expect(next.projectSettingsOverrides[p1]?.mcpProfile).toBeUndefined();
    expect(forkSettingsWriteProblem(base, next)).toBeUndefined();
    // Run again (a second click, or a retry after a lost reply): the same result.
    expect(
      save(next, {
        projectSettingsOverrides: {
          [p1]: clearProjectSettingsOverridesWithForkKeys(next, p1, ["mcpProfile"]),
        },
      }),
    ).toEqual(next);
  });

  it("clears both MCP keys and other keys at once, and removes an entry left with nothing", () => {
    const both = {
      ...base,
      projectSettingsOverrides: { [p1]: { mcpProfile: "all", mcpSubagentProfile: "all" } },
    } as ServerSettings;
    expect(clearProjectSettingsOverridesWithForkKeys(both, p1, ["mcpProfile"])).toEqual({
      mcpProfile: "",
      mcpSubagentProfile: "all",
    });
    expect(
      clearProjectSettingsOverridesWithForkKeys(both, p1, ["mcpProfile", "mcpSubagentProfile"]),
    ).toBeNull();
    expect(
      save(base, {
        projectSettingsOverrides: {
          [p1]: clearProjectSettingsOverridesWithForkKeys(base, p1, [
            "mcpProfile",
            "defaultAutoPull",
          ]),
        },
      }).projectSettingsOverrides,
    ).toEqual({});
  });

  it("does not send a stored blank MCP key back when clearing it", () => {
    const blank = {
      ...base,
      projectSettingsOverrides: { [p1]: { mcpProfile: "", defaultAutoPull: true } },
    } as ServerSettings;
    // Nothing to clear: the key is left out, and the server keeps a blank value no longer.
    expect(clearProjectSettingsOverridesWithForkKeys(blank, p1, ["mcpProfile"])).toEqual({
      defaultAutoPull: true,
    });
    const patch = {
      projectSettingsOverrides: {
        [p1]: clearProjectSettingsOverridesWithForkKeys(blank, p1, ["mcpProfile"]),
      },
    };
    expect(save(blank, patch).projectSettingsOverrides[p1]).toEqual({ defaultAutoPull: true });
  });

  it("is upstream's clear helper when no stored MCP key is cleared", () => {
    for (const keys of [
      ["defaultAutoPull"],
      ["mcpSubagentProfile"],
      ["defaultAutoPull", "mcpSubagentProfile"],
    ] as const) {
      expect(clearProjectSettingsOverridesWithForkKeys(base, p1, keys)).toEqual(
        clearProjectSettingsOverrides(base, p1, keys),
      );
    }
    const missing = ProjectId.make("missing");
    expect(clearProjectSettingsOverridesWithForkKeys(base, missing, ["mcpProfile"])).toBeNull();
    expect(clearProjectSettingsOverrides(base, missing, ["mcpProfile"])).toBeNull();
  });

  it("clears a project's playtest value with the fork's clear helper (it sends null)", () => {
    const s = {
      ...base,
      projectSettingsOverrides: {
        [p1]: { playtest: DEFAULT_PLAYTEST_SETTINGS, defaultAutoPull: true },
      },
    } as ServerSettings;
    const entry = clearProjectSettingsOverridesWithForkKeys(s, p1, ["playtest"]);
    expect(entry).toEqual({ playtest: null, defaultAutoPull: true });
    const next = save(s, decodePatch({ projectSettingsOverrides: { [p1]: entry } }));
    expect(next.projectSettingsOverrides[p1]).toEqual({ defaultAutoPull: true });
  });

  it("pins upstream's helper keeping the profile (it leaves the key out, like an older client)", () => {
    // If this turns red, upstream's clear changed: re-check the fork helper and the PR's notes.
    const patch = {
      projectSettingsOverrides: { [p1]: clearProjectSettingsOverrides(base, p1, ["mcpProfile"]) },
    };
    expect(save(base, patch).projectSettingsOverrides[p1]?.mcpProfile).toBe("all");
  });
});
