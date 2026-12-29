// Fork (issue 1531): the fleet Machine load card's pieces, totals and legend.
import { summarizeAgentMemory } from "@t3tools/client-runtime/fork/agent-memory";
import { describe, expect, it } from "vite-plus/test";

import { MACHINE_COLORS, showsFleet, summarizeFleetLoad } from "./fleetLoad.logic";

const GB = 1024 ** 3;
const sample = (cpuUtilization: number | null, cpuCount: number, total: number, free: number) => ({
  kind: "sample" as const,
  cpuUtilization,
  cpuCount,
  totalMemoryBytes: total * GB,
  availableMemoryBytes: free * GB,
});

describe("fleet machine load", () => {
  it("sums every answering machine into one bar per resource, one piece each", () => {
    const load = summarizeFleetLoad([
      { id: "s", label: "server", state: sample(0.5, 8, 32, 16) },
      { id: "l", label: "laptop", state: sample(0.25, 4, 16, 12) },
      { id: "m", label: "mac", state: { kind: "offline" } },
      // Unmeasured CPU adds no CPU piece; its memory still counts.
      { id: "p", label: "pc", state: sample(null, 12, 4, 1) },
      // Numbers that are not counts add nothing anywhere.
      { id: "x", label: "xbox", state: sample(Number.NaN, 0, Number.NaN, 1) },
    ]);
    // Legend by name; colors by that order, so the offline machine keeps its slot.
    expect(load.legend).toEqual([
      { id: "l", label: "laptop", color: MACHINE_COLORS[0], status: "online" },
      { id: "m", label: "mac", color: null, status: "offline" },
      { id: "p", label: "pc", color: MACHINE_COLORS[2], status: "online" },
      { id: "s", label: "server", color: MACHINE_COLORS[3], status: "online" },
      { id: "x", label: "xbox", color: null, status: "noAnswer" },
    ]);
    expect(load.cpu).toMatchObject({ used: 5, total: 12 });
    expect(
      load.cpu?.pieces.map(({ id, percent, ownFraction }) => [id, percent, ownFraction]),
    ).toEqual([
      ["l", (1 / 12) * 100, 0.25],
      ["s", (4 / 12) * 100, 0.5],
    ]);
    expect(load.memory).toMatchObject({ used: 23 * GB, total: 52 * GB });
    expect(load.memory?.pieces.map(({ id, used }) => [id, used / GB])).toEqual([
      ["l", 4],
      ["p", 3],
      ["s", 16],
    ]);
    expect(showsFleet(load)).toBe(true);
  });

  it("leaves one machine, or a fleet with no numbers yet, to upstream's card", () => {
    expect(
      showsFleet(summarizeFleetLoad([{ id: "s", label: "server", state: sample(0.1, 8, 32, 16) }])),
    ).toBe(false);
    const silent = summarizeFleetLoad([
      { id: "s", label: "server", state: { kind: "waiting" } },
      { id: "m", label: "mac", state: { kind: "offline" } },
    ]);
    expect([silent.cpu, silent.memory, showsFleet(silent)]).toEqual([null, null, false]);
  });
});

it("sums agent memory above each floor, keeping missing machines out of both figures", () => {
  const summary = summarizeAgentMemory([
    { id: "a", label: "A", reading: { takenBytes: 12, availableBytes: 21, floorBytes: 4 } },
    { id: "b", label: "B", reading: { takenBytes: 9, availableBytes: 1, floorBytes: 4 } },
    { id: "c", label: "C", reading: "offline" },
  ]);
  expect(summary).toMatchObject({ taken: 21, whole: 38, counted: 2 });
  expect(summary.rows[2]).toMatchObject({ label: "C", status: "offline" });
});
