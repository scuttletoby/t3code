// Fork (fleet machine load, fork issue 1531): which machines the fleet bars count, and their totals.
import { EnvironmentId, type HostResourcesSnapshot } from "@t3tools/contracts";
import * as Cause from "effect/Cause";
import * as Option from "effect/Option";
import { AsyncResult } from "effect/reactivity";
import { describe, expect, it } from "vite-plus/test";

import {
  type FleetLoadInput,
  fleetCpu,
  fleetMemory,
  makeFleetLoadSelector,
} from "./fleetLoad.logic";

const GiB = 1024 ** 3;
const snapshot = (
  cpuUtilization: number | null,
  cpuCount: number,
  totalGiB: number,
  freeGiB: number,
) =>
  ({
    sampledAt: 1,
    cpuUtilization,
    cpuCount,
    totalMemoryBytes: totalGiB * GiB,
    availableMemoryBytes: freeGiB * GiB,
  }) as HostResourcesSnapshot;
const machine = (
  id: string,
  result: FleetLoadInput["result"],
  connected = true,
): FleetLoadInput => ({ environmentId: EnvironmentId.make(id), label: id, connected, result });
const ok = (value: HostResourcesSnapshot) => AsyncResult.success(value);

describe("fleet machine load", () => {
  it("counts only online machines with a current sample, each keeping its catalog color", () => {
    const failed = AsyncResult.failure<HostResourcesSnapshot, Error>(
      Cause.fail(new Error("down")),
      {
        previousSuccess: Option.some(ok(snapshot(0.9, 4, 8, 1))),
      },
    );
    const select = makeFleetLoadSelector();
    const loads = select([
      machine("offline", ok(snapshot(0.5, 4, 8, 4)), false),
      machine("a", ok(snapshot(0.5, 8, 16, 8))),
      machine("pending", AsyncResult.initial(true)),
      machine("failed", failed),
      machine("b", ok(snapshot(null, 4, 32, 18.5))),
    ]);
    expect(loads.map((load) => [load.label, load.colorIndex])).toEqual([
      ["a", 1],
      ["b", 4],
    ]);
    // b reports no CPU reading: CPU counts a only, memory counts both.
    expect(fleetCpu(loads)).toMatchObject({
      used: 4,
      total: 8,
      parts: [{ label: "a", share: 0.5 }],
    });
    const memory = fleetMemory(loads)!;
    expect([memory.used / GiB, memory.total / GiB]).toEqual([21.5, 48]);
    expect(memory.parts.map((part) => part.share)).toEqual([8 / 48, 13.5 / 48]);
  });

  it("leaves a machine out after a reconnect until a sample newer than the held one arrives", () => {
    const select = makeFleetLoadSelector();
    const old = ok(snapshot(0.42, 4, 8, 4));
    const other = machine("other", ok(snapshot(0.1, 4, 8, 4)));
    const labels = (inputs: ReadonlyArray<FleetLoadInput>) =>
      select(inputs).map((load) => load.label);
    expect(labels([machine("a", old), other])).toEqual(["a", "other"]);
    // Dropped: not asked while offline.
    expect(labels([machine("a", null, false), other])).toEqual(["other"]);
    // Reconnected, but the refresh has not answered yet: the query still holds the old sample.
    expect(labels([machine("a", old), other])).toEqual(["other"]);
    expect(labels([machine("a", ok(snapshot(0.17, 4, 8, 4))), other])).toEqual(["a", "other"]);
  });
});
