import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  DEFAULT_HANDOFF_SETTINGS,
  HANDOFF_THREADS_MAX,
  HandoffSettings,
  handoffWhen,
  OFF_HANDOFF_SETTINGS,
  holdsThreadRole,
  resolveHandoffSettings,
} from "./handoff.ts";
import { FORK_AGENT_WRITABLE_KEYS, FORK_PERSON_ONLY_KEYS } from "./forkSettings.ts";
import { ProjectSettingsOverrides, ServerSettings, ServerSettingsPatch } from "./settings.ts";
import { T3ProjectFile } from "./t3ProjectFile.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const decodeProject = Schema.decodeUnknownSync(ProjectSettingsOverrides);
const decodeHandoff = Schema.decodeSync(HandoffSettings);
const decodeUnknownHandoff = Schema.decodeUnknownSync(HandoffSettings);
const readFile = (handoff: unknown) =>
  decodeServer(handoff === undefined ? {} : { handoff }).handoff;
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeRepoFile = Schema.decodeUnknownSync(T3ProjectFile);
const ON = { mode: "handoff" } as const;

describe("handoff settings", () => {
  it("defaults to handoff for ordinary and role threads, no writing turn, 150K backstop and 75K idle", () => {
    expect(DEFAULT_HANDOFF_SETTINGS).toEqual({
      mode: "handoff",
      roles: "handoff",
      threads: {},
      source: "none",
      instructions: "",
      sizeTokens: 150_000,
      idleTokens: 75_000,
    });
  });

  it("reads missing key as defaults and leaves project overrides unset", () => {
    expect(readFile(undefined)).toEqual(DEFAULT_HANDOFF_SETTINGS);
    expect(decodeProject({}).handoff).toBeUndefined();
  });

  it("reads a handoff saved without a source as `none`; `agent` only when it is set", () => {
    // Old settings: `mode: handoff` alone keeps its handoffs (parts 1, 3 and 4), no write turns.
    expect(readFile(ON).source).toBe("none");
    expect(readFile({ ...ON, source: "agent" }).source).toBe("agent");
    // A save preserves the explicit source; a missing key defaults to `none`.
    const encode = Schema.encodeSync(HandoffSettings);
    expect(encode(decodeHandoff({ ...ON, source: "agent" }))).toMatchObject({ source: "agent" });
    expect(encode(decodeHandoff({ ...ON, source: "none" }))).toMatchObject({ source: "none" });
  });

  it("preserves legacy omitted roles ('Same as above') and no-source writer on saved server and project profiles", () => {
    // Saved server profile with mode off and custom size keeps roles omitted (follows mode) and source none.
    const savedOff = readFile({ mode: "off", sizeTokens: 100_000 });
    expect(savedOff.mode).toBe("off");
    expect(savedOff.roles).toBeUndefined();
    expect(savedOff.source).toBe("none");
    expect(savedOff.sizeTokens).toBe(100_000);
    expect(resolveHandoffSettings(savedOff, undefined, "t-role", "orchestrator").mode).toBe("off");
    expect(
      resolveHandoffSettings({ ...savedOff, mode: "handoff" }, undefined, "t-role", "orchestrator")
        .mode,
    ).toBe("handoff");

    // Saved project override without roles falls back to the project's own mode, not server's roles.
    const serverDefault = readFile(undefined);
    const projectCompact = decodeServer({
      projectSettingsOverrides: { p: { handoff: { mode: "compact" } } },
    }).projectSettingsOverrides["p" as never]?.handoff;
    expect(projectCompact?.roles).toBeUndefined();
    expect(projectCompact?.source).toBe("none");
    expect(
      resolveHandoffSettings(serverDefault, projectCompact, "t-role", "orchestrator").mode,
    ).toBe("compact");
  });

  it("reads a good value as written", () => {
    const value = {
      mode: "off",
      threads: { "thread-1": "handoff", "thread-2": "compact" },
      source: "command",
      command: ["/usr/local/bin/state", "--print"],
      idleTokens: 0,
      modelSelection: { instanceId: "claude-a", model: "opus" },
    };
    expect(readFile(value)).toMatchObject(value);
  });

  it.each([
    ["a mode no build knows", { mode: "handof" }],
    ["a bad thread mode", { ...ON, threads: { "thread-1": "on" } }],
    ["a command source without a command", { ...ON, source: "command" }],
    ["a relative size", { ...ON, sizeTokens: "150K" }],
    ["a size under the handoff floor", { ...ON, sizeTokens: 5_000 }],
    ["an idle size under the floor", { ...ON, idleTokens: 5 }],
    ["a negative refusal margin", { ...ON, refuseMarginTokens: -1 }],
    ["a list, not an object", [ON]],
    ["too many thread modes", { ...ON, threads: threadModes(HANDOFF_THREADS_MAX + 1) }],
  ])("reads %s as off, never as handoff, and a save refuses it", (_name, value) => {
    expect(readFile(value)).toEqual(OFF_HANDOFF_SETTINGS);
    expect(
      decodeServer({
        projectSettingsOverrides: { p: { handoff: value } },
      }).projectSettingsOverrides["p" as never]?.handoff,
    ).toEqual(OFF_HANDOFF_SETTINGS);
    expect(() => decodePatch({ handoff: value })).toThrow();
  });

  it.each([
    ["a field from a newer build", { ...ON, cacheWarm: true }],
    ["a typo", { ...ON, sizeToken: 100_000 }],
    [
      "a newer field in the model",
      { ...ON, modelSelection: { instanceId: "a", model: "x", newer: 1 } },
    ],
  ])("reads %s as off; a save refuses it", (_name, value) => {
    expect(readFile(value)).toEqual(OFF_HANDOFF_SETTINGS);
    expect(() => decodePatch({ handoff: value })).toThrow();
    expect(() => decodePatch({ projectSettingsOverrides: { p: { handoff: value } } })).toThrow();
  });

  it("takes the most thread modes allowed", () => {
    const threads = threadModes(HANDOFF_THREADS_MAX);
    expect(Object.keys(readFile({ ...ON, threads }).threads)).toHaveLength(HANDOFF_THREADS_MAX);
    expect(decodePatch({ handoff: { ...ON, threads } }).handoff?.threads).toEqual(threads);
  });

  it("resolves a thread: its own mode (project, then server), else its project's value whole", () => {
    const server = decodeHandoff({ ...ON, threads: { t1: "compact", t2: "off" } });
    const project = decodeHandoff({ mode: "off", threads: { t2: "handoff" } });
    expect(resolveHandoffSettings(server, undefined, "t1").mode).toBe("compact");
    expect(resolveHandoffSettings(server, undefined, "t3").mode).toBe("handoff");
    // The project's value replaces the server's; a thread entry still wins over its `mode`.
    expect(resolveHandoffSettings(server, project, "t1")).toEqual({
      settings: project,
      mode: "compact",
    });
    expect(resolveHandoffSettings(server, project, "t2").mode).toBe("handoff");
    expect(resolveHandoffSettings(server, project, "t3").mode).toBe("off");
    // A thread id that no longer exists is never read; an inherited key name is no thread.
    expect(resolveHandoffSettings(server, null, "toString").mode).toBe("handoff");
  });

  it("gives a thread holding a role the roles mode, below its own mode (HO6)", () => {
    const server = decodeHandoff({ mode: "off", roles: "handoff", threads: { t1: "compact" } });
    expect(resolveHandoffSettings(server, undefined, "t2", "orchestrator").mode).toBe("handoff");
    expect(resolveHandoffSettings(server, undefined, "t2", null).mode).toBe("off");
    // A thread's own mode still wins.
    expect(resolveHandoffSettings(server, undefined, "t1", "orchestrator").mode).toBe("compact");
    // A project's value replaces the server's whole, `roles` too: not set there, its `mode`.
    const project = decodeHandoff({ mode: "compact" });
    expect(resolveHandoffSettings(server, project, "t2", "orchestrator").mode).toBe("compact");
    // The assistant hands off by default, small and never by a write turn; a lower value,
    // idle `0`, `roles` or its own mode stand.
    const assistant = (handoff: HandoffSettings, threadId = "t2") =>
      resolveHandoffSettings(handoff, undefined, threadId, "assistant");
    expect(assistant(DEFAULT_HANDOFF_SETTINGS)).toEqual({
      settings: {
        ...DEFAULT_HANDOFF_SETTINGS,
        source: "none",
        sizeTokens: 60_000,
        idleTokens: 30_000,
      },
      mode: "handoff",
    });
    const low = decodeHandoff({ sizeTokens: 40_000, idleTokens: 0, source: "agent" });
    expect(assistant(low).settings).toMatchObject({ sizeTokens: 40_000, idleTokens: 0 });
    expect(assistant(low).settings.source).toBe("none");
    expect(assistant(server).mode).toBe("handoff");
    expect(assistant(decodeHandoff({ roles: "off" })).mode).toBe("off");
    expect(assistant(server, "t1").mode).toBe("compact");
    // Fresh profile defaults roles to `handoff`.
    expect(DEFAULT_HANDOFF_SETTINGS.roles).toBe("handoff");
    expect(() => decodeUnknownHandoff({ roles: "sometimes" })).toThrow();
  });

  it("knows the assistant and a project's own orchestrator as holding a role (HO6)", () => {
    const roles = { assistant: "t-assistant", orchestrators: { "p-1": "t-orch" } };
    expect(holdsThreadRole(roles, { id: "t-assistant", projectId: "p-9" })).toBe("assistant");
    expect(holdsThreadRole(roles, { id: "t-assistant", projectId: "p-9" }, false)).toBeNull();
    expect(
      holdsThreadRole(
        { assistant: "t-orch", orchestrators: { "p-1": "t-orch" } },
        { id: "t-orch", projectId: "p-1" },
        false,
      ),
    ).toBe("orchestrator");
    expect(holdsThreadRole(roles, { id: "t-orch", projectId: "p-1" })).toBe("orchestrator");
    // Another project's orchestrator pointer is no role here; nor an inherited key name.
    expect(holdsThreadRole(roles, { id: "t-orch", projectId: "p-2" })).toBeNull();
    expect(holdsThreadRole(roles, { id: "t-other", projectId: "toString" })).toBeNull();
    expect(
      holdsThreadRole({ assistant: null, orchestrators: {} }, { id: "t", projectId: "p" }),
    ).toBeNull();
  });

  it("knows a sub-orchestrator under any project's orchestrator and a gardener under its own (#3306, #3308)", () => {
    const roles = {
      assistant: null,
      orchestrators: { "p-1": "t-orch", "p-2": "t-orch-2" },
      subOrchestrators: { "t-sub": "t-orch", "t-stale": "t-gone", "t-orch": "t-orch" },
      gardeners: { "t-garden": "t-orch", "t-stale-garden": "t-gone" },
    };
    const role = (id: string, projectId = "p-1") => holdsThreadRole(roles, { id, projectId });
    expect(role("t-sub")).toBe("subOrchestrator");
    expect(role("t-garden")).toBe("gardener");
    expect(role("t-orch")).toBe("orchestrator");
    // A stale mark: its orchestrator was replaced; a gardener's also when it is another project's.
    for (const id of ["t-stale", "t-stale-garden"]) expect(role(id)).toBeNull();
    for (const projectId of ["p-2", "p-3", "toString"]) {
      expect(role("t-sub", projectId)).toBe("subOrchestrator");
      expect(role("t-garden", projectId)).toBeNull();
    }
    expect(role("toString")).toBeNull();
    // The roles mode, below the thread's own mode, on and off; not the assistant's low backstops.
    for (const held of ["subOrchestrator", "gardener"] as const) {
      const server = decodeHandoff({ mode: "off", roles: "handoff", threads: { t1: "off" } });
      expect(resolveHandoffSettings(server, undefined, "t2", held)).toEqual({
        settings: server,
        mode: "handoff",
      });
      expect(resolveHandoffSettings(server, undefined, "t1", held).mode).toBe("off");
      const listed = decodeHandoff({ roles: "off", threads: { t1: "handoff" } });
      expect(resolveHandoffSettings(listed, undefined, "t1", held).mode).toBe("handoff");
      // An older file without `roles`: its `mode`, as before.
      expect(resolveHandoffSettings(decodeHandoff({}), undefined, "t2", held).mode).toBe("off");
    }
  });

  it("takes the command from the person's settings only, never an agent or a repository file", () => {
    const fromCommand = { ...ON, source: "command", command: ["print-state", "--json"] };
    // The command is a field of `handoff`, a person-only key: no T3 tool's input may name it
    // (personOnlySettings.test.ts), and no agent may write it.
    expect(FORK_PERSON_ONLY_KEYS).toContain("handoff");
    expect(FORK_AGENT_WRITABLE_KEYS).not.toContain("handoff");
    expect(decodePatch({ handoff: fromCommand }).handoff?.command).toEqual(fromCommand.command);
    // A repository's t3.json has no `handoff`: one written there is never read.
    expect("handoff" in T3ProjectFile.fields).toBe(false);
    const repoFile = decodeRepoFile({ handoff: fromCommand });
    expect("handoff" in repoFile).toBe(false);
    // `command` without a command is refused, never run as an empty program.
    expect(() => decodePatch({ handoff: { ...ON, source: "command" } })).toThrow();
  });

  it("hands off early, just before full or never: a saved `off` and a bad value are never early", () => {
    expect(handoffWhen("handoff")).toBe("early");
    expect(handoffWhen(readFile({}).mode)).toBe("full");
    expect(handoffWhen(readFile({ mode: "handof" }).mode)).toBe("full");
    expect(handoffWhen("compact")).toBe("never");
  });
});

function threadModes(count: number): Record<string, "handoff"> {
  return Object.fromEntries(
    Array.from({ length: count }, (_, index) => [`thread-${index}`, "handoff"]),
  );
}
