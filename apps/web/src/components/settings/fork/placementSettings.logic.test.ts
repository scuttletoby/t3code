import { DEFAULT_PLACEMENT_SETTINGS, ServerSettings } from "@t3tools/contracts/settings";
import { applyServerSettingsPatch } from "@t3tools/shared/serverSettings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  isDefaultPlacement,
  parseFactsCommand,
  parsePlacementLabels,
  parsePlacementNever,
  placementNeedsView,
  placementNeverText,
  placementSavePatch,
  placementWeightRows,
  unreadablePlacementText,
  placementWeightPatch,
} from "./placementSettings.logic";

const decode = Schema.decodeUnknownSync(ServerSettings);

describe("placement panel: labels", () => {
  it("takes commas or spaces and stores them as the server does (trimmed, lower-cased, no repeats)", () => {
    expect(parsePlacementLabels(" GPU, ci-runner  gpu,,")).toEqual({
      labels: ["gpu", "ci-runner"],
    });
    expect(parsePlacementLabels("")).toEqual({ labels: [] });
  });

  it("refuses a label the server refuses, and saves nothing", () => {
    const result = parsePlacementLabels("a".repeat(65));
    expect("error" in result).toBe(true);
  });
});

describe("placement panel: never groups", () => {
  it("reads one group per line and writes them back the same way", () => {
    const result = parsePlacementNever("ci-runner, owner-logins\n\n gpu laptop ");
    expect(result).toEqual({
      never: [
        ["ci-runner", "owner-logins"],
        ["gpu", "laptop"],
      ],
    });
    expect(placementNeverText("never" in result ? result.never : [])).toBe(
      "ci-runner, owner-logins\ngpu, laptop",
    );
  });

  it("refuses a group of one label (GPU and gpu are one), naming the line", () => {
    const result = parsePlacementNever("a, b\nGPU gpu");
    expect(result).toMatchObject({ error: expect.stringContaining("line 2") });
  });
});

describe("placement panel: facts command", () => {
  it("takes an absolute path for the server's OS, trimmed; empty is no command", () => {
    expect(parseFactsCommand(" /opt/t3/facts.sh ", "linux")).toEqual({
      factsCommand: "/opt/t3/facts.sh",
    });
    expect(parseFactsCommand("C:\\t3-placement\\facts.exe", "windows")).toEqual({
      factsCommand: "C:\\t3-placement\\facts.exe",
    });
    expect(parseFactsCommand("", "darwin")).toEqual({ factsCommand: "" });
  });

  it("refuses a relative path or a command line with no shell to run it", () => {
    expect(parseFactsCommand("facts.sh", "linux")).toHaveProperty("error");
    expect(parseFactsCommand("./facts.sh", null)).toHaveProperty("error");
  });

  it("refuses what the runner would refuse: a Windows program that is not an .exe, and arguments", () => {
    expect(parseFactsCommand("C:\\facts.cmd", "windows")).toMatchObject({
      error: expect.stringContaining("is not an .exe"),
    });
    expect(parseFactsCommand("C:\\facts.exe --json", "windows")).toMatchObject({
      error: expect.stringContaining("has arguments after the path"),
    });
    expect(parseFactsCommand("/opt/facts.sh --json", "linux")).toMatchObject({
      error: expect.stringContaining("has arguments after the path"),
    });
    expect(parseFactsCommand("C:\\Program Files\\Kit\\facts.exe", "windows")).toEqual({
      factsCommand: "C:\\Program Files\\Kit\\facts.exe",
    });
    expect(parseFactsCommand("/opt/my tools/facts", "linux")).toEqual({
      factsCommand: "/opt/my tools/facts",
    });
  });

  it("refuses another OS's path when the server's OS is known, and leaves it to the server otherwise", () => {
    expect(parseFactsCommand("C:\\t3\\facts.exe", "linux")).toMatchObject({
      error: expect.stringContaining("not a full path on this server's OS"),
    });
    expect(parseFactsCommand("/usr/local/bin/facts", "windows")).toHaveProperty("error");
    expect(parseFactsCommand("C:\\t3\\facts.exe", "unknown")).toEqual({
      factsCommand: "C:\\t3\\facts.exe",
    });
    expect(parseFactsCommand("C:\\t3\\facts.exe", null)).toEqual({
      factsCommand: "C:\\t3\\facts.exe",
    });
  });
});

describe("placement panel: saves", () => {
  it("sends only the changed field over a readable value", () => {
    const shown = decode({ placement: { mode: "advise", labels: ["gpu"] } }).placement;
    expect(placementSavePatch(shown, { factsCommand: "/opt/facts" })).toEqual({
      factsCommand: "/opt/facts",
    });
    expect(isDefaultPlacement(shown)).toBe(false);
    expect(isDefaultPlacement(DEFAULT_PLACEMENT_SETTINGS)).toBe(true);
  });

  it("sends every field over a value the file could not read, so the server takes the save", () => {
    const shown = decode({ placement: { mode: "advise", label: ["typo"] } }).placement;
    expect(unreadablePlacementText(shown)).toBe('{"mode":"advise","label":["typo"]}');
    expect(isDefaultPlacement(shown)).toBe(false);
    const patch = placementSavePatch(shown, { mode: "advise" });
    // It names the kept text it replaces, so the server refuses it once another window fixed it.
    expect(patch).toEqual({
      mode: "advise",
      labels: [],
      factsCommand: "",
      never: [],
      weights: {},
      unreadable: { mode: "advise", label: ["typo"] },
    });
    // The server's merge rule: a save that names every field replaces the kept text.
    const saved = applyServerSettingsPatch(
      decode({ placement: { mode: "advise", label: ["typo"] } }),
      {
        placement: patch,
      },
    ).placement;
    expect(unreadablePlacementText(saved)).toBeNull();
    expect(saved.mode).toBe("advise");
  });
});

describe("placement panel: weights", () => {
  it("lists each linked machine by name with normal for no weight, then stored weights of machines not linked", () => {
    const rows = placementWeightRows(
      { "env-b": "prefer", "env-gone": "manual" },
      new Map([
        ["env-c", "Workstation"],
        ["env-b", "Build box"],
      ]),
    );
    expect(rows).toEqual([
      { id: "env-b", name: "Build box", weight: "prefer", stored: true },
      { id: "env-c", name: "Workstation", weight: "normal", stored: false },
      { id: "env-gone", name: null, weight: "manual", stored: true },
    ]);
  });

  it("sends only the changed machine's weight; normal or remove sends null, since no weight is normal", () => {
    expect(placementWeightPatch("b", "prefer")).toEqual({ b: "prefer" });
    expect(placementWeightPatch("a", "normal")).toEqual({ a: null });
    expect(placementWeightPatch("a", null)).toEqual({ a: null });
  });

  it("keeps a weight another window set meanwhile for another machine", () => {
    const stored = decode({ placement: { weights: { m1: "prefer" } } });
    // This window still shows no weights when it sets m2.
    const saved = applyServerSettingsPatch(stored, {
      placement: { weights: placementWeightPatch("m2", "less") },
    });
    expect(saved.placement.weights).toEqual({ m1: "prefer", m2: "less" });
  });

  it("clears every weight with an empty map, as a reset to the defaults sends", () => {
    const stored = decode({ placement: { mode: "advise", weights: { m1: "prefer" } } });
    const saved = applyServerSettingsPatch(stored, {
      placement: { ...DEFAULT_PLACEMENT_SETTINGS },
    });
    expect(isDefaultPlacement(saved.placement)).toBe(true);
  });
});

describe("placement panel: needs", () => {
  it("shows labels, or the file's own text and problem for needs it could not read", () => {
    expect(placementNeedsView(["gpu", "cuda"])).toEqual({ text: "gpu, cuda", problem: null });
    const broken = decode({ placementNeeds: "gpu" }).placementNeeds;
    const view = placementNeedsView(broken);
    expect(view.text).toBe('"gpu"');
    expect(view.problem).not.toBeNull();
  });
});
