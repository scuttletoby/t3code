/**
 * Fork (fleet machine load, fork issue 1531): the thread details card's CPU and memory bars across
 * every online machine. Each machine is one colored part of the bar; a machine that is offline,
 * has no sample yet, failed its last read or still holds the sample from before it dropped is left
 * out, so one machine's missing numbers never break the bars.
 */
import type { EnvironmentId, HostPressureLevel, HostResourcesSnapshot } from "@t3tools/contracts";
import type { AsyncResult } from "effect/reactivity";

/** One machine as the client knows it, in the environment catalog's order. */
export interface FleetLoadInput {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly connected: boolean;
  /** The live host-resources read; null when the machine is not asked (not connected). */
  readonly result: AsyncResult.AsyncResult<HostResourcesSnapshot, unknown> | null;
}

export interface FleetMachineLoad {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  /** Its place in the catalog, so a machine keeps its color while others come and go. */
  readonly colorIndex: number;
  readonly snapshot: HostResourcesSnapshot;
}

/** Machine colors, none of them the warning or error tones. */
export const FLEET_COLORS = [
  "bg-sky-500",
  "bg-violet-500",
  "bg-emerald-500",
  "bg-fuchsia-500",
  "bg-cyan-500",
  "bg-orange-500",
  "bg-lime-500",
  "bg-pink-500",
] as const;

export const fleetColor = (colorIndex: number) => FLEET_COLORS[colorIndex % FLEET_COLORS.length]!;

/**
 * The machines with a current sample. A reconnecting query keeps its last sample, also briefly
 * after it reconnects (the upstream card's rule, per machine): a machine stays out until a sample
 * other than the one it had when the connection dropped arrives. The returned function keeps that
 * per machine across calls.
 */
export function makeFleetLoadSelector(): (
  inputs: ReadonlyArray<FleetLoadInput>,
) => ReadonlyArray<FleetMachineLoad> {
  const lastSeen = new Map<EnvironmentId, HostResourcesSnapshot>();
  const held = new Map<EnvironmentId, HostResourcesSnapshot>();
  return (inputs) => {
    const known = new Set(inputs.map((input) => input.environmentId));
    for (const map of [lastSeen, held]) {
      for (const environmentId of map.keys())
        if (!known.has(environmentId)) map.delete(environmentId);
    }
    const machines: Array<FleetMachineLoad> = [];
    inputs.forEach((input, colorIndex) => {
      const sample = input.result?._tag === "Success" ? input.result.value : null;
      if (!input.connected) {
        const prior = sample ?? lastSeen.get(input.environmentId);
        if (prior !== undefined) held.set(input.environmentId, prior);
        return;
      }
      if (sample === null || held.get(input.environmentId) === sample) return;
      held.delete(input.environmentId);
      lastSeen.set(input.environmentId, sample);
      machines.push({
        environmentId: input.environmentId,
        label: input.label,
        colorIndex,
        snapshot: sample,
      });
    });
    return machines;
  };
}

export interface FleetBarPart {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly colorIndex: number;
  /** This machine's used amount, as a share (0 to 1) of the whole fleet's total. */
  readonly share: number;
  readonly used: number;
  readonly total: number;
}

export interface FleetBar {
  readonly parts: ReadonlyArray<FleetBarPart>;
  readonly used: number;
  readonly total: number;
}

function fleetBar(
  machines: ReadonlyArray<FleetMachineLoad>,
  pick: (snapshot: HostResourcesSnapshot) => { used: number; total: number } | null,
): FleetBar | null {
  const counted = machines.flatMap((machine) => {
    const amount = pick(machine.snapshot);
    return amount === null || amount.total <= 0 ? [] : [{ machine, ...amount }];
  });
  const total = counted.reduce((sum, entry) => sum + entry.total, 0);
  if (total <= 0) return null;
  return {
    parts: counted.map(({ machine, used, total: machineTotal }) => ({
      environmentId: machine.environmentId,
      label: machine.label,
      colorIndex: machine.colorIndex,
      share: used / total,
      used,
      total: machineTotal,
    })),
    used: counted.reduce((sum, entry) => sum + entry.used, 0),
    total,
  };
}

/** Busy CPUs of all CPUs: each machine's utilization times its CPU count. */
export const fleetCpu = (machines: ReadonlyArray<FleetMachineLoad>) =>
  fleetBar(machines, (snapshot) =>
    snapshot.cpuUtilization === null
      ? null
      : {
          used: Math.max(0, Math.min(1, snapshot.cpuUtilization)) * snapshot.cpuCount,
          total: snapshot.cpuCount,
        },
  );

/** Memory in use (everything on the machine, not only agents) of all memory. */
export const fleetMemory = (machines: ReadonlyArray<FleetMachineLoad>) =>
  fleetBar(machines, (snapshot) => ({
    used: Math.max(0, snapshot.totalMemoryBytes - snapshot.availableMemoryBytes),
    total: snapshot.totalMemoryBytes,
  }));

const LEVEL_ORDER: ReadonlyArray<HostPressureLevel> = ["none", "elevated", "severe"];

/** The worst of the machines' levels; "none" when none reports one. */
export function worstLevel(
  levels: ReadonlyArray<HostPressureLevel | undefined>,
): HostPressureLevel {
  let worst: HostPressureLevel = "none";
  for (const level of levels) {
    if (level !== undefined && LEVEL_ORDER.indexOf(level) > LEVEL_ORDER.indexOf(worst))
      worst = level;
  }
  return worst;
}
