// Fork (issue 885): the Host tools section's rows and the whole value each change saves. Each test
// names the question it answers.
import {
  DEFAULT_SERVER_SETTINGS,
  hostToolsAccess,
  HostToolsSettingsFromSettingsFile,
  HostToolsSettingsPatch,
} from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  hostToolsComputerRows,
  hostToolsIsDefault,
  hostToolsLocalInputValue,
  hostToolsOffUntilFromLocal,
  hostToolsProjectRows,
  hostToolsUnreadableText,
  hostToolsWithComputer,
  hostToolsWithProject,
} from "./hostToolsSettings.logic";

const read = Schema.decodeUnknownSync(HostToolsSettingsFromSettingsFile);
const savePatch = Schema.decodeUnknownSync(HostToolsSettingsPatch);
const NOW = Date.parse("2026-11-29T12:00:00Z");
const time = (iso: string) => `T(${iso})`;
const LINKS = [
  { environmentId: "pc", label: "Desk PC" },
  { environmentId: "laptop", label: "" },
];

describe("hostToolsComputerRows", () => {
  it("lists every linked computer, on by default, in the links' order", () => {
    expect(hostToolsComputerRows(read({}), LINKS, NOW, time)).toEqual([
      { environmentId: "pc", label: "Desk PC", linked: true, pick: "on", until: null, state: "On" },
      {
        environmentId: "laptop",
        label: "laptop",
        linked: true,
        pick: "on",
        until: null,
        state: "On",
      },
    ]);
  });

  it("an off-until time ahead reads as off, one passed as on again (the picker too), as hostToolsAccess reads them", () => {
    const settings = read({
      computers: {
        pc: { offUntil: "2026-11-30T08:00:00Z" },
        laptop: { offUntil: "2026-11-29T11:00:00Z" },
      },
      projects: ["p"],
    });
    const rows = hostToolsComputerRows(settings, LINKS, NOW, time);
    expect(rows.map((row) => [row.pick, row.until, row.state])).toEqual([
      ["offUntil", "2026-11-30T08:00:00Z", "Off until T(2026-11-30T08:00:00Z)"],
      ["on", null, "On again since T(2026-11-29T11:00:00Z)"],
    ]);
    const check = (environmentId: string) =>
      hostToolsAccess(settings, {
        environmentId,
        projectId: "p",
        now: NOW,
        tool: "read",
        lineage: { threads: ["thread-1"], complete: true },
        outsideInput: {},
      });
    expect(check("pc").ok).toBe(false);
    expect(check("laptop").ok).toBe(true);
  });

  it("keeps an entry for a computer that is no longer linked, after the linked ones", () => {
    const rows = hostToolsComputerRows(
      read({ computers: { old: "off", pc: "off", "a-old": "on" } }),
      LINKS.slice(0, 1),
      NOW,
      time,
    );
    expect(rows.map((row) => [row.environmentId, row.linked, row.state])).toEqual([
      ["pc", true, "Off"],
      ["a-old", false, "On"],
      ["old", false, "Off"],
    ]);
  });

  it("does not read an inherited name as a computer's entry", () => {
    const rows = hostToolsComputerRows(
      read({}),
      [{ environmentId: "constructor", label: "x" }],
      NOW,
      time,
    );
    expect(rows[0]?.state).toBe("On");
  });
});

describe("hostToolsProjectRows", () => {
  it("lists this machine's projects by title, allowed only when listed, then listed ids it does not know", () => {
    const rows = hostToolsProjectRows(read({ projects: ["gone", "site"] }), [
      { id: "site", title: "Site" },
      { id: "game", title: "Game" },
      { id: "blank", title: " " },
    ]);
    expect(rows).toEqual([
      { projectId: "blank", label: "blank", known: true, allowed: false },
      { projectId: "game", label: "Game", known: true, allowed: false },
      { projectId: "site", label: "Site", known: true, allowed: true },
      { projectId: "gone", label: "gone", known: false, allowed: true },
    ]);
  });
});

describe("the whole value a change saves", () => {
  const settings = read({ computers: { pc: "off" }, projects: ["a", "b"] });

  it("switching a computer off, off until a time, or on keeps the other field and the server accepts it", () => {
    const off = hostToolsWithComputer(settings, "laptop", "off");
    expect(off).toEqual({ computers: { pc: "off", laptop: "off" }, projects: ["a", "b"] });
    const until = hostToolsWithComputer(settings, "pc", { offUntil: "2026-12-01T08:00:00.000Z" });
    expect(until.computers).toEqual({ pc: { offUntil: "2026-12-01T08:00:00.000Z" } });
    for (const patch of [off, until]) expect(savePatch(patch)).toEqual(patch);
  });

  it("switching a computer on removes its entry, since no entry is on", () => {
    expect(hostToolsWithComputer(settings, "pc", "on")).toEqual({
      computers: {},
      projects: ["a", "b"],
    });
    expect(hostToolsWithComputer(settings, "pc", null).computers).toEqual({});
  });

  it("a computer whose id is an Object name (constructor, __proto__) saves and clears as its own entry", () => {
    for (const id of ["constructor", "__proto__", "toString"]) {
      const off = hostToolsWithComputer(read({}), id, "off");
      expect(Object.keys(off.computers)).toEqual([id]);
      expect(Object.getOwnPropertyDescriptor(off.computers, id)?.value).toBe("off");
      const stored = read(JSON.parse(`{"computers":{"${id}":"off"},"projects":[]}`));
      expect(Object.keys(hostToolsWithComputer(stored, id, "on").computers)).toEqual([]);
      expect(Object.keys(hostToolsWithComputer(stored, "pc", "off").computers).toSorted()).toEqual(
        [id, "pc"].toSorted(),
      );
    }
  });

  it("allowing a project adds it once, at the end; refusing one keeps the others' order", () => {
    expect(hostToolsWithProject(settings, "c", true).projects).toEqual(["a", "b", "c"]);
    expect(hostToolsWithProject(settings, "a", true).projects).toEqual(["b", "a"]);
    const refused = hostToolsWithProject(settings, "a", false);
    expect(refused).toEqual({ computers: { pc: "off" }, projects: ["b"] });
    expect(savePatch(refused)).toEqual(refused);
  });

  it("never sends the unreadable text, so a change replaces a bad value whole", () => {
    const bad = read({ computers: { pc: "maybe" }, projects: ["a"] });
    expect(hostToolsUnreadableText(bad)).toBe('{"computers":{"pc":"maybe"},"projects":["a"]}');
    const patch = hostToolsWithProject(bad, "a", true);
    expect(patch).toEqual({ computers: {}, projects: ["a"] });
    expect(Object.keys(patch).toSorted()).toEqual(["computers", "projects"]);
  });
});

describe("hostToolsIsDefault", () => {
  it("is the default only with nothing set and a readable value", () => {
    expect(hostToolsIsDefault(DEFAULT_SERVER_SETTINGS.hostTools)).toBe(true);
    expect(hostToolsIsDefault(read({ projects: ["a"] }))).toBe(false);
    expect(hostToolsIsDefault(read({ computers: { pc: "off" } }))).toBe(false);
    expect(hostToolsIsDefault(read(null))).toBe(false);
  });
});

describe("the off-until time picker", () => {
  it("turns this device's local time into an ISO time with a zone, and back", () => {
    const picked = hostToolsOffUntilFromLocal("2026-12-01T08:30", NOW);
    expect(picked.ok).toBe(true);
    if (!picked.ok) return;
    expect(picked.offUntil).toBe(new Date("2026-12-01T08:30").toISOString());
    expect(savePatch(hostToolsWithComputer(read({}), "pc", { offUntil: picked.offUntil }))).toEqual(
      { computers: { pc: { offUntil: picked.offUntil } }, projects: [] },
    );
    expect(hostToolsLocalInputValue(picked.offUntil)).toBe("2026-12-01T08:30");
  });

  it("refuses an empty value, a day the month lacks and a time not ahead", () => {
    expect(hostToolsOffUntilFromLocal("", NOW)).toMatchObject({ ok: false });
    expect(hostToolsOffUntilFromLocal("2027-02-31T08:00", NOW)).toMatchObject({ ok: false });
    expect(hostToolsOffUntilFromLocal("2026-11-01T08:00", NOW)).toMatchObject({
      ok: false,
      reason: expect.stringContaining("ahead"),
    });
  });

  it("an unreadable stored time gives an empty field", () => {
    expect(hostToolsLocalInputValue("not a time")).toBe("");
  });
});
