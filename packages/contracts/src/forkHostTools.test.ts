// Fork (issue 885, host tools): the `hostTools` settings block on the agent machine and the access
// check of design §4.3 rule 9. Failure table row: "off until" in the past is on, a bad value is off,
// a project with no setting is off.
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { FORK_PERSON_ONLY_KEYS } from "./forkSettings.ts";
import { DEFAULT_HOST_TOOLS_SETTINGS, hostToolsAccess } from "./forkHostTools.ts";
import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const encodeServer = Schema.encodeSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

const NOW = Date.parse("2026-11-29T12:00:00Z");
const access = (hostTools: unknown, environmentId: string, projectId: string | undefined) =>
  hostToolsAccess(decodeServer({ hostTools }).hostTools, {
    environmentId,
    projectId,
    now: NOW,
    tool: "read",
    lineage: { threads: ["thread-1"], complete: true },
    outsideInput: {},
  });

describe("hostTools settings", () => {
  it("reads an old file as no computer off and no project allowed", () => {
    expect(decodeServer({}).hostTools).toEqual(DEFAULT_HOST_TOOLS_SETTINGS);
    expect(DEFAULT_HOST_TOOLS_SETTINGS).toEqual({ computers: {}, projects: [] });
    expect(decodeServer({ hostTools: {} }).hostTools).toEqual(DEFAULT_HOST_TOOLS_SETTINGS);
  });

  it("reads a good value as written and writes it back the same", () => {
    const hostTools = {
      computers: { "env-pc": "off", "env-laptop": { offUntil: "2026-12-01T08:00:00+01:00" } },
      projects: ["project-a"],
    };
    const settings = decodeServer({ hostTools });
    expect(settings.hostTools).toEqual(hostTools);
    expect(encodeServer(settings).hostTools).toEqual(hostTools);
  });

  it("reads a bad value as unreadable, keeps the text and writes it back unchanged", () => {
    const bad = [
      null,
      true,
      "on",
      [],
      { computers: [] },
      { computers: { "env-pc": "paused" } },
      { computers: { "env-pc": { offUntil: "tomorrow" } } },
      { computers: { "env-pc": { offUntil: "2026-12-01T08:00:00" } } },
      { computers: { "env-pc": { offUntil: "2026-13-45T08:00:00Z" } } },
      { projects: "project-a" },
      { projects: ["project-a", "project-a"] },
      { projects: [""] },
      { computer: {} },
      { computers: { "env-pc": { offUntil: "2026-12-01T08:00:00Z", note: "x" } } },
    ];
    for (const hostTools of bad) {
      const settings = decodeServer({ hostTools, enableAgentBrowserAccess: false });
      expect(settings.hostTools).toMatchObject({
        computers: {},
        projects: [],
        unreadable: hostTools,
      });
      expect(settings.hostTools.problem).toEqual(expect.any(String));
      expect(settings.enableAgentBrowserAccess).toBe(false);
      expect(encodeServer(settings).hostTools).toEqual(hostTools);
      expect(decodeServer(encodeServer(settings)).hostTools).toEqual(settings.hostTools);
    }
  });

  it("reads computer keys that are not trimmed, or that trim to one id, as unreadable", () => {
    for (const hostTools of [
      { computers: { "env-pc": "off", "env-pc ": "on" }, projects: ["p"] },
      { computers: { "env-pc ": "off", "env-pc": "on" }, projects: ["p"] },
      { computers: { " env-pc": "off" }, projects: ["p"] },
    ]) {
      const settings = decodeServer({ hostTools });
      expect(settings.hostTools, JSON.stringify(hostTools)).toMatchObject({
        computers: {},
        projects: [],
        unreadable: hostTools,
      });
      expect(settings.hostTools.problem).toMatch(/trimmed/);
      expect(encodeServer(settings).hostTools).toEqual(hostTools);
      expect(access(hostTools, "env-pc", "p")).toMatchObject({ ok: false, kind: "setting" });
    }
  });

  it("reads an offUntil day the month does not have as unreadable, never rolled over", () => {
    for (const offUntil of ["2027-02-31T00:00Z", "2026-02-29T08:00:00Z", "2026-04-31T08:00:00Z"]) {
      const hostTools = { computers: { "env-pc": { offUntil } }, projects: ["p"] };
      expect(decodeServer({ hostTools }).hostTools, offUntil).toMatchObject({
        computers: {},
        projects: [],
        unreadable: hostTools,
      });
    }
    const leap = { computers: { "env-pc": { offUntil: "2028-02-29T08:00:00Z" } }, projects: ["p"] };
    expect(decodeServer({ hostTools: leap }).hostTools).toEqual(leap);
  });

  it("is a person's setting only", () => {
    expect(FORK_PERSON_ONLY_KEYS).toContain("hostTools");
  });
});

describe("hostTools save", () => {
  const good = { computers: { "env-pc": { offUntil: "2026-12-01T08:00:00Z" } }, projects: ["p"] };

  it("takes a whole good value", () => {
    expect(decodePatch({ hostTools: good }).hostTools).toEqual(good);
    expect(decodePatch({ hostTools: { computers: {}, projects: [] } }).hostTools).toEqual({
      computers: {},
      projects: [],
    });
  });

  it("refuses a value without both fields, a bad entry, a repeat or an unknown key", () => {
    for (const hostTools of [
      null,
      {},
      { computers: {} },
      { projects: [] },
      { computers: { "env-pc": "paused" }, projects: [] },
      { computers: { "env-pc": { offUntil: "soon" } }, projects: [] },
      { computers: {}, projects: ["p", "p"] },
      { ...good, extra: true },
      { ...good, unreadable: {} },
      { computers: { "env-pc": { offUntil: "2026-12-01T08:00:00Z", note: "x" } }, projects: [] },
    ]) {
      expect(() => decodePatch({ hostTools }), JSON.stringify(hostTools)).toThrow();
    }
  });

  it("refuses computer keys that are not trimmed, or that trim to one id", () => {
    for (const computers of [
      { "env-pc": "off", "env-pc ": "on" },
      { "env-pc ": "off", "env-pc": "on" },
      { " env-pc": "off" },
    ]) {
      expect(
        () => decodePatch({ hostTools: { computers, projects: [] } }),
        JSON.stringify(computers),
      ).toThrow(/trimmed/);
    }
  });

  it("refuses an offUntil day the month does not have", () => {
    const hostTools = { computers: { "env-pc": { offUntil: "2027-02-31T00:00Z" } }, projects: [] };
    expect(() => decodePatch({ hostTools })).toThrow();
  });
});

describe("hostToolsAccess", () => {
  const allowed = { projects: ["project-a"] };

  it("refuses a project with no setting, and a call with no project", () => {
    expect(access(undefined, "env-pc", "project-a")).toMatchObject({ ok: false, kind: "project" });
    expect(access({}, "env-pc", "project-a")).toMatchObject({ ok: false, kind: "project" });
    expect(access(allowed, "env-pc", "project-b")).toMatchObject({ ok: false, kind: "project" });
    expect(access(allowed, "env-pc", undefined)).toMatchObject({ ok: false, kind: "project" });
  });

  it("lets a listed project use a computer with no entry or switched on", () => {
    expect(access(allowed, "env-pc", "project-a")).toEqual({ ok: true });
    expect(access({ ...allowed, computers: { "env-pc": "on" } }, "env-pc", "project-a")).toEqual({
      ok: true,
    });
  });

  it("refuses a computer switched off, before the project is asked", () => {
    const off = { ...allowed, computers: { "env-pc": "off" } };
    expect(access(off, "env-pc", "project-a")).toMatchObject({ ok: false, kind: "computer" });
    expect(access(off, "env-pc", "project-b")).toMatchObject({ ok: false, kind: "computer" });
    expect(access(off, "env-laptop", "project-a")).toEqual({ ok: true });
  });

  it("refuses until offUntil, and is on again from that time", () => {
    const until = "2026-11-29T13:00:00+01:00"; // 12:00 UTC, NOW itself
    const later = "2026-11-29T12:00:01Z";
    const at = (offUntil: string) =>
      access({ ...allowed, computers: { "env-pc": { offUntil } } }, "env-pc", "project-a");
    expect(at(later)).toEqual({
      ok: false,
      kind: "computer",
      reason: `host tools are off for computer env-pc until ${later}`,
      until: later,
    });
    expect(at(until)).toEqual({ ok: true });
    expect(at("2026-11-28T00:00:00Z")).toEqual({ ok: true });
  });

  it("refuses every call while the setting is bad", () => {
    const bad = { projects: ["project-a"], computers: { "env-pc": "paused" } };
    const answer = access(bad, "env-laptop", "project-a");
    expect(answer).toMatchObject({ ok: false, kind: "setting" });
    expect(answer.ok === false && answer.reason).toMatch(/hostTools setting is not valid/);
  });

  it("refuses when now is not a finite time", () => {
    const settings = decodeServer({
      hostTools: { computers: { "env-pc": { offUntil: "2026-12-01T08:00:00Z" } }, projects: ["p"] },
    }).hostTools;
    for (const now of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      for (const environmentId of ["env-pc", "env-laptop"]) {
        const input = { environmentId, projectId: "p", now, tool: "read" as const };
        expect(
          hostToolsAccess(settings, {
            ...input,
            lineage: { threads: [], complete: true },
            outsideInput: {},
          }),
        ).toMatchObject({
          ok: false,
          kind: "time",
        });
      }
    }
  });

  it("does not read an inherited key as a computer entry", () => {
    expect(access(allowed, "constructor", "project-a")).toEqual({ ok: true });
    expect(access(allowed, "toString", "project-a")).toEqual({ ok: true });
  });
});
