/**
 * Fork (sidebar Memory section): the rows the section draws from each machine's host sample
 * (upstream's `server.getHostResources`, the same query the thread's Machine load card reads) and
 * the right-click menu item that shows or hides it. Docs: docs/fork/settings/client.sidebarMemoryEnabled.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the section is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */

/** What this client knows of one machine's memory now. */
export type MachineMemoryState =
  | { readonly kind: "sample"; readonly totalBytes: number; readonly availableBytes: number }
  /** Switched on for this device but not connected: no sample is current. */
  | { readonly kind: "offline" }
  /** Connected, first sample not back yet. */
  | { readonly kind: "waiting" }
  /** Connected, the last ask failed (an older server, a timeout) and no sample is held. */
  | { readonly kind: "noAnswer" };

export interface MachineMemoryInput {
  readonly id: string;
  readonly label: string;
  readonly state: MachineMemoryState;
}

export interface MemoryRow {
  readonly id: string;
  readonly label: string;
  /** Used and total bytes; null when the machine gave no usable sample. */
  readonly usedBytes: number | null;
  readonly totalBytes: number | null;
  readonly status: "sample" | "offline" | "waiting" | "noAnswer";
}

export interface MemoryTotal {
  readonly usedBytes: number;
  readonly totalBytes: number;
  /** Machines whose sample is in the sum, of all machines listed. */
  readonly counted: number;
  readonly machines: number;
}

export interface MemorySummary {
  readonly rows: ReadonlyArray<MemoryRow>;
  /** Only with two or more machines listed and at least one sample; one machine's row is its total. */
  readonly total: MemoryTotal | null;
}

const usable = (value: number): boolean => Number.isFinite(value) && value >= 0;

function rowOf(machine: MachineMemoryInput): MemoryRow {
  const base = { id: machine.id, label: machine.label };
  const { state } = machine;
  if (state.kind !== "sample") {
    return { ...base, usedBytes: null, totalBytes: null, status: state.kind };
  }
  // A sample with no total, or numbers that are not byte counts, says nothing.
  if (!usable(state.totalBytes) || state.totalBytes === 0 || !usable(state.availableBytes)) {
    return { ...base, usedBytes: null, totalBytes: null, status: "noAnswer" };
  }
  const usedBytes = Math.min(
    state.totalBytes,
    Math.max(0, state.totalBytes - state.availableBytes),
  );
  return { ...base, usedBytes, totalBytes: state.totalBytes, status: "sample" };
}

/** One row per machine (by name), and the sum over those with a sample. */
export function summarizeMemory(machines: ReadonlyArray<MachineMemoryInput>): MemorySummary {
  const rows = machines
    .map(rowOf)
    .toSorted((a, b) => a.label.localeCompare(b.label) || a.id.localeCompare(b.id));
  let usedBytes = 0;
  let totalBytes = 0;
  let counted = 0;
  for (const row of rows) {
    if (row.usedBytes === null || row.totalBytes === null) continue;
    usedBytes += row.usedBytes;
    totalBytes += row.totalBytes;
    counted += 1;
  }
  const total =
    rows.length >= 2 && counted > 0
      ? { usedBytes, totalBytes, counted, machines: rows.length }
      : null;
  return { rows, total };
}

export const SIDEBAR_MEMORY_MENU_ID = "fork-sidebar-memory";

/** The sidebar's right-click item: ticked while the section shows; a click flips it. */
export function sidebarMemoryMenuItem(enabled: boolean) {
  return { id: SIDEBAR_MEMORY_MENU_ID, label: "Memory", checked: enabled } as const;
}

/**
 * Whether a right-click on the sidebar opens its section menu: not when a row already opened its
 * own menu (it prevents the default), and not in a text field, whose menu is the browser's.
 */
export function opensSidebarMenu(event: {
  readonly defaultPrevented: boolean;
  readonly target: EventTarget | null;
}): boolean {
  if (event.defaultPrevented) return false;
  const target = event.target;
  if (typeof Element === "undefined" || !(target instanceof Element)) return true;
  return target.closest("input, textarea, [contenteditable=''], [contenteditable='true']") === null;
}
