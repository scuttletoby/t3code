/**
 * Fork (sidebar Memory section): the rows the section draws from each machine's host sample
 * (upstream's `server.getHostResources`, the same query the thread's Machine load card reads) and
 * the right-click menu item that shows or hides it. Docs: docs/fork/settings/client.sidebarMemoryEnabled.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the section is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */

/** What this client knows of one machine's memory now. */
export type MachineMemoryState =
  | {
      readonly kind: "sample";
      readonly totalBytes: number;
      readonly availableBytes: number;
      /** The last good sample, kept while the latest ask failed (a timeout). */
      readonly stale?: boolean;
    }
  /** Switched on for this device but not connected: no sample is current. */
  | { readonly kind: "offline" }
  /** Connected, first sample not back yet. */
  | { readonly kind: "waiting" }
  /** Connected, the last ask failed (an older server, a timeout) and no earlier sample is held. */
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
  /** A sample row showing the last good sample because the latest ask failed. */
  readonly stale: boolean;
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
    return { ...base, usedBytes: null, totalBytes: null, status: state.kind, stale: false };
  }
  // A sample with no total, or numbers that are not byte counts, says nothing.
  if (!usable(state.totalBytes) || state.totalBytes === 0 || !usable(state.availableBytes)) {
    return { ...base, usedBytes: null, totalBytes: null, status: "noAnswer", stale: false };
  }
  const usedBytes = Math.min(
    state.totalBytes,
    Math.max(0, state.totalBytes - state.availableBytes),
  );
  return {
    ...base,
    usedBytes,
    totalBytes: state.totalBytes,
    status: "sample",
    stale: state.stale === true,
  };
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

/** Right-clicks here keep the browser's own menu: links, text fields, editable text. */
const NATIVE_MENU_SELECTOR =
  "a[href], input, textarea, select, [contenteditable]:not([contenteditable='false'])";

/**
 * Whether a right-click on the sidebar opens its section menu. Not when a row already opened its
 * own menu (it prevents the default), not on selected text or where the browser's own menu
 * belongs (links, text fields, editable text), and not when the click came from outside the
 * sidebar's own DOM: React passes a right-click on a portaled menu or dialog up the component tree
 * to the sidebar's handler (upstream's SidebarThreadGroup heading checks the same).
 */
export function opensSidebarMenu(
  event: {
    readonly defaultPrevented: boolean;
    readonly target: unknown;
    readonly currentTarget: { contains(node: unknown): boolean };
  },
  textSelected: boolean,
): boolean {
  if (event.defaultPrevented || textSelected) return false;
  const { target } = event;
  if (typeof target !== "object" || target === null || !event.currentTarget.contains(target)) {
    return false;
  }
  const closest = (target as { readonly closest?: unknown }).closest;
  return typeof closest !== "function" || closest.call(target, NATIVE_MENU_SELECTOR) === null;
}
