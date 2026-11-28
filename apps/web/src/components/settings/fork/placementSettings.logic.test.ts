import { DEFAULT_PLACEMENT_SETTINGS, ServerSettings } from "@t3tools/contracts";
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
  withPlacementWeight,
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
    expect(patch).toEqual({ mode: "advise", labels: [], factsCommand: "", never: [], weights: {} });
    // The server's merge rule: a save that names every field replaces the kept text.
    const saved = decode({ placement: patch }).placement;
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

  it("drops the key for normal or remove, since no weight is normal", () => {
    expect(withPlacementWeight({ a: "less" }, "b", "prefer")).toEqual({ a: "less", b: "prefer" });
    expect(withPlacementWeight({ a: "less" }, "a", "normal")).toEqual({});
    expect(withPlacementWeight({ a: "less" }, "a", null)).toEqual({});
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
