// Fork (placement row P9 fix round): saves of `placement` two windows make at once, and the facts
// commands a save refuses because the runner would refuse them anyway.
import {
  DEFAULT_SERVER_SETTINGS,
  ServerSettings,
  ServerSettingsPatch,
} from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  forkSettingsWriteProblem,
  keepLeftOutForkProjectKeys,
  placementFactsCommandSaveProblem,
} from "./forkSettingsPatch.ts";
import { applyServerSettingsPatch } from "./serverSettings.ts";

const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeSettings = Schema.decodeUnknownSync(ServerSettings);
const encodeSettings = Schema.encodeSync(ServerSettings);

/** The file as the server writes it and reads it back. */
const throughFile = (settings: ServerSettings): ServerSettings =>
  decodeSettings(JSON.parse(JSON.stringify(encodeSettings(settings))));

/** One save as the server makes it: decoded, applied, checked (a refusal throws), written, read. */
const save = (current: ServerSettings, patch: unknown, platform = "linux"): ServerSettings => {
  const decoded = decodePatch(JSON.parse(JSON.stringify(patch)));
  const next = keepLeftOutForkProjectKeys(
    current,
    decoded,
    applyServerSettingsPatch(current, decoded),
  );
  const problem =
    forkSettingsWriteProblem(current, next) ??
    placementFactsCommandSaveProblem(current, next, platform);
  if (problem !== undefined) throw new Error(problem);
  return throughFile(next);
};

/** The settings as a client holds them (sent over the wire, read again). */
const onClient = (settings: ServerSettings): ServerSettings => throughFile(settings);

const START = throughFile(DEFAULT_SERVER_SETTINGS);

const FULL = {
  mode: "advise",
  labels: ["gpu", "ci-runner"],
  factsCommand: "/usr/local/bin/placement-facts",
  never: [["ci-runner", "owner-logins"]],
  weights: { "env-desk": "prefer" },
};

describe("saving placement from two windows", () => {
  it("refuses a stale window's whole save over text another window has fixed meanwhile", () => {
    const bad = { mode: "enforce", weights: { "env-desk": "bad" } };
    const stored = decodeSettings({ ...encodeSettings(START), placement: bad });
    // The stale window still shows the kept text; another window fixed the value since.
    const shown = onClient(stored).placement;
    const fixed = save(stored, { placement: FULL });
    const stale = { ...FULL, labels: [], factsCommand: "", never: [], weights: {}, mode: "off" };
    expect(() => save(fixed, { placement: { ...stale, unreadable: shown.unreadable } })).toThrow(
      "placement was changed elsewhere since this window read it as not valid: reload",
    );
    // Also when another window wrote other kept text, or the setting is gone (an empty file).
    const otherBad = decodeSettings({ ...encodeSettings(START), placement: { mode: "x" } });
    expect(() => save(otherBad, { placement: { ...stale, unreadable: shown.unreadable } })).toThrow(
      "changed elsewhere",
    );
    expect(() =>
      save(START, {
        placement: { ...stale, unreadable: shown.unreadable },
      }),
    ).toThrow("changed elsewhere");
    // Over the very text it showed, the whole save replaces it, and `unreadable` is not stored.
    const replaced = save(stored, { placement: { ...FULL, unreadable: shown.unreadable } });
    expect(replaced.placement).toEqual(FULL);
    expect(encodeSettings(replaced).placement).toEqual(FULL);
    // A partial save that names the text is refused when it decodes (it would drop fields).
    expect(() =>
      save(stored, { placement: { mode: "advise", unreadable: shown.unreadable } }),
    ).toThrow("unreadable only in a save of every placement field");
  });

  it("merges weights per machine, so two windows setting different machines keep both", () => {
    const one = save(START, { placement: { weights: { m1: "prefer" } } });
    const both = save(one, { placement: { weights: { m2: "less" } } });
    expect(both.placement.weights).toEqual({ m1: "prefer", m2: "less" });
    // The same save again changes nothing; null removes one machine's weight only.
    expect(save(both, { placement: { weights: { m2: "less" } } })).toEqual(both);
    expect(save(both, { placement: { weights: { m1: null } } }).placement.weights).toEqual({
      m2: "less",
    });
    // Removing a weight that is not stored is a no-op.
    expect(save(START, { placement: { weights: { m9: null } } }).placement.weights).toEqual({});
  });

  it("clears every weight with an empty map, and runs again the same", () => {
    const set = save(START, { placement: { weights: { m1: "prefer", m2: "less" } } });
    const cleared = save(set, { placement: { weights: {} } });
    expect(cleared.placement.weights).toEqual({});
    expect(save(cleared, { placement: { weights: {} } })).toEqual(cleared);
  });

  it("refuses a save that would hold more than 256 machine weights", () => {
    const many = Object.fromEntries(Array.from({ length: 256 }, (_, i) => [`m${i}`, "less"]));
    const full = save(START, { placement: { weights: many } });
    expect(Object.keys(full.placement.weights)).toHaveLength(256);
    expect(() => save(full, { placement: { weights: { extra: "prefer" } } })).toThrow(
      "placement.weights would hold 257 entries, more than the 256 allowed",
    );
    // A change of a stored machine's weight still saves.
    expect(
      save(full, { placement: { weights: { m0: "prefer" } } }).placement.weights,
    ).toMatchObject({ m0: "prefer" });
  });
});

describe("saving a facts command the runner would refuse", () => {
  it.each([
    ["C:\\facts.cmd", "win32", "is not an .exe"],
    ["C:\\tools\\facts.bat", "win32", "is not an .exe"],
    ["C:\\facts.exe --json", "win32", "has arguments after the path"],
    ["/opt/facts.sh --json", "linux", "has arguments after the path"],
    ["/opt/facts.sh -j", "darwin", "has arguments after the path"],
  ])("refuses factsCommand %j on %s at save time (%s)", (command, platform, reason) => {
    expect(() => save(START, { placement: { factsCommand: command } }, platform)).toThrow(
      `placement: factsCommand "${command}" ${reason}`,
    );
  });

  it.each([
    ["C:\\Program Files\\Facts Kit\\facts.EXE", "win32"],
    ["/opt/my tools/facts", "linux"],
    ["/opt/a -b/facts", "linux"],
  ])("takes factsCommand %j on %s (a space is part of the path)", (command, platform) => {
    expect(
      save(START, { placement: { factsCommand: command } }, platform).placement.factsCommand,
    ).toBe(command);
  });
});
