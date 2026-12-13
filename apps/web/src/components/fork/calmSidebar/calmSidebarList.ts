/**
 * Fork (calm sidebar): the role rows, drawn by the fork outside upstream's list, still go into
 * `useSidebarThreads`' order, lookup, sections and parked keys, which jump keys, ranges, the bulk
 * menu, swipes, Un-settle / Wake, settle-next and dragging read. `undefined` leaves upstream's data
 * as it is.
 */
import type { EnvironmentServerConfig } from "@t3tools/client-runtime/connection";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";
import type { EnvironmentId } from "@t3tools/contracts";

import { resolveSidebarReorderableThreadKeys, type SidebarSection } from "../../Sidebar.logic";
import { calmThreadKey, type CalmListRow } from "./calmSidebar.logic";

/** The role rows in the order they are drawn (after the draft rows, above upstream's rows). */
export type Top = ReadonlyArray<CalmListRow>;

const NO_THREADS: ReadonlyArray<EnvironmentThreadShell> = [];

/** The role rows' threads, to lead upstream's ordered rows as they are drawn. */
export function topThreads(top: Top | undefined): ReadonlyArray<EnvironmentThreadShell> {
  return top === undefined ? NO_THREADS : top.map((row) => row.thread);
}

/** Each role row's section, in upstream's section map (swipes stay in one section; drags read it). */
export function setTopSections(sections: Map<string, SidebarSection>, top: Top | undefined): void {
  for (const row of top ?? []) sections.set(calmThreadKey(row.thread), row.section);
}

/**
 * Upstream's settled and snoozed key sets with the parked role rows added, spread after upstream's
 * own (`{}` when there are none, so its sets stand). The thread menu reads them for Unsettle and
 * Unsnooze, and the next thread after a settle skips them.
 */
export function parkedKeys(
  top: Top | undefined,
  settledThreads: ReadonlyArray<EnvironmentThreadShell>,
  snoozedThreads: ReadonlyArray<EnvironmentThreadShell>,
): {
  readonly settledThreadKeys?: Set<string>;
  readonly snoozedThreadKeys?: Set<string>;
} {
  const settled = top?.filter((row) => row.section === "settled") ?? [];
  const snoozed = top?.filter((row) => row.section === "snoozed") ?? [];
  if (settled.length === 0 && snoozed.length === 0) return {};
  return {
    settledThreadKeys: new Set(
      [...settledThreads, ...settled.map((row) => row.thread)].map(calmThreadKey),
    ),
    snoozedThreadKeys: new Set(
      [...snoozedThreads, ...snoozed.map((row) => row.thread)].map(calmThreadKey),
    ),
  };
}

/**
 * Upstream's draggable keys plus the role rows its own rule lets drag (connected, config loaded),
 * spread after upstream's (`{}` when none is added). A role row only drags out to the composer,
 * as a folder row does: it is not in upstream's sortable list (`useForkCalmSidebar`'s `dragsOut`).
 */
export function dragKeys(
  partition: { readonly draggableThreadKeys: ReadonlySet<string> },
  input: {
    readonly forkTop?: Top;
    readonly serverConfigs: ReadonlyMap<
      EnvironmentId,
      Pick<EnvironmentServerConfig, "environment">
    >;
    readonly connectedEnvironmentIds: readonly EnvironmentId[];
  },
): { readonly draggableThreadKeys?: Set<string> } {
  if (input.forkTop === undefined || input.forkTop.length === 0) return {};
  const { draggableThreadKeys: top } = resolveSidebarReorderableThreadKeys({
    threads: topThreads(input.forkTop),
    serverConfigs: input.serverConfigs,
    connectedEnvironmentIds: input.connectedEnvironmentIds,
  });
  if (top.size === 0) return {};
  return { draggableThreadKeys: new Set([...partition.draggableThreadKeys, ...top]) };
}
