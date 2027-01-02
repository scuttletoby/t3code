/**
 * Fork (issue 1531): the thread details Machine load card for the whole fleet. One CPU bar and one
 * memory bar over every switched-on machine that answers, each machine its own colored piece, and
 * a legend of names and colors. A machine that is not connected, or whose numbers are missing or
 * not numbers, adds no piece and no total; the legend names it with its state.
 */

export const AGENT_MEMORY_LABEL = "Agent memory";

/** What this client knows of one machine's load now. */
export type MachineLoadState =
  | {
      readonly kind: "sample";
      /** 0 to 1 over all of the machine's CPUs; null when the machine cannot measure it. */
      readonly cpuUtilization: number | null;
      readonly cpuCount: number;
      readonly totalMemoryBytes: number;
      readonly availableMemoryBytes: number;
    }
  | { readonly kind: "offline" }
  | { readonly kind: "waiting" }
  | { readonly kind: "noAnswer" };

export interface MachineLoadInput {
  readonly id: string;
  readonly label: string;
  readonly state: MachineLoadState;
}

/** Fill classes, light and dark alike; none is a warning or error color. */
export const MACHINE_COLORS = [
  "bg-sky-500",
  "bg-violet-500",
  "bg-emerald-500",
  "bg-fuchsia-500",
  "bg-cyan-500",
  "bg-indigo-400",
  "bg-lime-500",
  "bg-pink-400",
] as const;

export interface LoadPiece {
  readonly id: string;
  readonly label: string;
  readonly color: string;
  /** Width on the bar, 0 to 100, of the whole fleet's capacity. */
  readonly percent: number;
  /** This machine alone: 0 to 1 of its own CPUs or memory. */
  readonly ownFraction: number;
  readonly used: number;
  readonly total: number;
}

export interface LoadBar {
  readonly pieces: ReadonlyArray<LoadPiece>;
  /** Over the machines with pieces: CPUs busy (CPU) or bytes used (memory), of the total. */
  readonly used: number;
  readonly total: number;
}

export interface LegendEntry {
  readonly id: string;
  readonly label: string;
  /** Null for a machine that adds no piece. */
  readonly color: string | null;
  readonly status: "online" | "offline" | "waiting" | "noAnswer";
}

export interface FleetLoad {
  readonly cpu: LoadBar | null;
  readonly memory: LoadBar | null;
  readonly legend: ReadonlyArray<LegendEntry>;
}

const count = (value: number): boolean => Number.isFinite(value) && value >= 0;

/** Pieces in legend order; a bar is null when no machine adds one. */
function barOf(
  parts: ReadonlyArray<{
    readonly entry: LegendEntry;
    readonly used: number;
    readonly total: number;
  }>,
): LoadBar | null {
  const total = parts.reduce((sum, part) => sum + part.total, 0);
  if (parts.length === 0 || total <= 0) return null;
  const used = parts.reduce((sum, part) => sum + part.used, 0);
  return {
    used,
    total,
    pieces: parts.map(({ entry, used: partUsed, total: partTotal }) => ({
      id: entry.id,
      label: entry.label,
      color: entry.color!,
      percent: (partUsed / total) * 100,
      ownFraction: partTotal > 0 ? partUsed / partTotal : 0,
      used: partUsed,
      total: partTotal,
    })),
  };
}

/**
 * Machines by name. Colors go by that order over every switched-on machine, so one going offline
 * does not recolor the others.
 */
export function summarizeFleetLoad(machines: ReadonlyArray<MachineLoadInput>): FleetLoad {
  const sorted = machines.toSorted(
    (a, b) => a.label.localeCompare(b.label) || a.id.localeCompare(b.id),
  );
  const legend: LegendEntry[] = [];
  const cpuParts: Array<{ entry: LegendEntry; used: number; total: number }> = [];
  const memoryParts: Array<{ entry: LegendEntry; used: number; total: number }> = [];
  sorted.forEach((machine, index) => {
    const { state } = machine;
    const color = MACHINE_COLORS[index % MACHINE_COLORS.length]!;
    const base = { id: machine.id, label: machine.label };
    if (state.kind !== "sample") {
      legend.push({ ...base, color: null, status: state.kind });
      return;
    }
    const cpu =
      state.cpuUtilization !== null &&
      Number.isFinite(state.cpuUtilization) &&
      count(state.cpuCount) &&
      state.cpuCount > 0
        ? {
            used: Math.min(1, Math.max(0, state.cpuUtilization)) * state.cpuCount,
            total: state.cpuCount,
          }
        : null;
    const memory =
      count(state.totalMemoryBytes) &&
      state.totalMemoryBytes > 0 &&
      count(state.availableMemoryBytes)
        ? {
            used: Math.min(
              state.totalMemoryBytes,
              Math.max(0, state.totalMemoryBytes - state.availableMemoryBytes),
            ),
            total: state.totalMemoryBytes,
          }
        : null;
    if (cpu === null && memory === null) {
      legend.push({ ...base, color: null, status: "noAnswer" });
      return;
    }
    const entry: LegendEntry = { ...base, color, status: "online" };
    legend.push(entry);
    if (cpu !== null) cpuParts.push({ entry, ...cpu });
    if (memory !== null) memoryParts.push({ entry, ...memory });
  });
  return { cpu: barOf(cpuParts), memory: barOf(memoryParts), legend };
}

/** The fleet card shows with two or more switched-on machines, once one of them has numbers. */
export const showsFleet = (load: FleetLoad): boolean =>
  load.legend.length >= 2 && load.legend.some((entry) => entry.status === "online");

export const LEGEND_STATUS_TEXT = {
  offline: "offline",
  waiting: "waiting",
  noAnswer: "no answer",
} as const;
