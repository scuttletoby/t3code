/**
 * Fork (sidebar Memory section): memory used on each machine this device has switched on, and the
 * sum over them, at the foot of the sidebar. Right-click the sidebar to show or hide it
 * (`sidebarMemoryEnabled`, this device only, off by default). It reads upstream's live host sample
 * (`serverEnvironment.liveHostResources`, the query the thread's Machine load card reads): while
 * the section is on, the sidebar is open and the window is visible, that query asks each
 * connected machine every 15 seconds, once per machine however many places read it.
 * Docs: docs/fork/settings/client.sidebarMemoryEnabled.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this section is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentId, HostPressureLevel } from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom } from "effect/reactivity";
import type { MouseEvent as ReactMouseEvent } from "react";
import { useSyncExternalStore } from "react";

import { contextMenuSourceOf } from "../../../contextMenuSource";
import {
  getClientSettings,
  updateClientSettings,
  useClientSettings,
} from "../../../hooks/useSettings";
import { formatBytes } from "../../../lib/formatBytes";
import { readLocalApi } from "../../../localApi";
import { environmentHostPressureAtom, environmentPresentations } from "../../../state/presentation";
import { serverEnvironment } from "../../../state/server";
import { percentOf } from "../../chat/ThreadDetailsMachineLoad.logic";
import { UsageRow, type UsageTone } from "../../chat/ThreadDetailsUsage";
import { useSidebarVisibility } from "../../ui/sidebar";
import { machineUnreachable } from "../remoteChild/remoteChildLook.logic";
import {
  type MachineMemoryInput,
  type MemoryRow,
  opensSidebarMenu,
  SIDEBAR_MEMORY_MENU_ID,
  sidebarMemoryMenuItem,
  summarizeMemory,
} from "./sidebarMemory.logic";

/** One missed 15 s refresh plus its 5 s timeout: a sample older than this is not kept. */
const STALE_LIMIT_MS = 40_000;
const NO_MACHINES: ReadonlyArray<MachineMemoryInput> = [];
const IDLE_ATOM = Atom.make(NO_MACHINES).pipe(Atom.withLabel("fork-sidebar-memory:idle"));

/** Each machine switched on for this device; a connected one subscribes to its live sample. */
const machinesMemoryAtom = Atom.make((get): ReadonlyArray<MachineMemoryInput> => {
  const machines: MachineMemoryInput[] = [];
  for (const [environmentId, presentation] of get(environmentPresentations.presentationsAtom)) {
    if (!presentation.entry.enabled) continue;
    const base = { id: environmentId, label: presentation.entry.target.label };
    if (presentation.connection.phase !== "connected") {
      machines.push({
        ...base,
        state: { kind: machineUnreachable(presentation) ? "offline" : "waiting" },
      });
      continue;
    }
    const result = get(serverEnvironment.liveHostResources({ environmentId, input: {} }));
    // One failed ask (a timeout) keeps the last good sample, marked stale, rather than a gap; a
    // second one in a row drops it, since the sample is then older than STALE_LIMIT_MS.
    const previous = AsyncResult.isFailure(result)
      ? Option.getOrNull(result.previousSuccess)
      : null;
    const sample = AsyncResult.isSuccess(result)
      ? result.value
      : previous !== null &&
          // oxlint-disable-next-line effecttsgo/global-date -- `AsyncResult` timestamps come from `Date.now`.
          Date.now() - previous.timestamp < STALE_LIMIT_MS
        ? previous.value
        : null;
    machines.push({
      ...base,
      state:
        sample !== null
          ? {
              kind: "sample",
              totalBytes: sample.totalMemoryBytes,
              availableBytes: sample.availableMemoryBytes,
              stale: AsyncResult.isFailure(result),
            }
          : AsyncResult.isFailure(result)
            ? { kind: "noAnswer" }
            : { kind: "waiting" },
    });
  }
  return machines;
}).pipe(Atom.withLabel("fork-sidebar-memory"));

function subscribeDocumentVisibility(onStoreChange: () => void): () => void {
  if (typeof document === "undefined") return () => {};
  document.addEventListener("visibilitychange", onStoreChange);
  return () => document.removeEventListener("visibilitychange", onStoreChange);
}

const readDocumentVisible = () =>
  typeof document === "undefined" || document.visibilityState !== "hidden";
const readServerDocumentVisible = () => true;

const toneOf = (level: HostPressureLevel | undefined): UsageTone =>
  level === "severe" ? "error" : level === "elevated" ? "warning" : null;

const STATUS_TEXT = { offline: "offline", waiting: "…", noAnswer: "no answer" } as const;

const STATUS_TOOLTIP = {
  offline: (label: string) => `${label} is not connected`,
  waiting: (label: string) => `Waiting for ${label}'s first sample`,
  noAnswer: (label: string) => `${label} gave no memory sample`,
} as const;

function MachineRow({ row, tone }: { readonly row: MemoryRow; readonly tone: UsageTone }) {
  if (row.usedBytes === null || row.totalBytes === null || row.status !== "sample") {
    const status = row.status === "sample" ? "noAnswer" : row.status;
    return (
      <UsageRow
        label={row.label}
        fill={null}
        tone={null}
        muted
        value={STATUS_TEXT[status]}
        tooltip={STATUS_TOOLTIP[status](row.label)}
      />
    );
  }
  const used = formatBytes(row.usedBytes);
  const total = formatBytes(row.totalBytes);
  return (
    <UsageRow
      label={row.label}
      fill={percentOf(row.usedBytes / row.totalBytes)}
      tone={row.stale ? null : tone}
      muted
      value={`${used} / ${total}`}
      tooltip={`${row.label}: ${used} used of ${total}, ${formatBytes(row.totalBytes - row.usedBytes)} free${row.stale ? " (last sample; the latest ask got no answer)" : ""}`}
    />
  );
}

function SidebarMemoryRows() {
  const visible = useSyncExternalStore(
    subscribeDocumentVisibility,
    readDocumentVisible,
    readServerDocumentVisible,
  );
  // The mobile sheet stays mounted while closed, so the sidebar's own open state gates the asks too.
  const sidebarShown = useSidebarVisibility();
  const machines = useAtomValue(visible && sidebarShown ? machinesMemoryAtom : IDLE_ATOM);
  const pressures = useAtomValue(environmentHostPressureAtom);
  if (machines.length === 0) return null;
  const { rows, total } = summarizeMemory(machines);
  return (
    <section aria-labelledby="fork-sidebar-memory-heading" className="flex flex-col gap-0.5">
      <h2
        id="fork-sidebar-memory-heading"
        className="px-2.5 text-[11px] font-medium tracking-wide text-muted-foreground/80 uppercase"
      >
        Memory
      </h2>
      <div className="grid grid-cols-[auto_minmax(1.5rem,1fr)_auto] gap-x-3 text-xs">
        {rows.map((row) => (
          <MachineRow
            key={row.id}
            row={row}
            tone={toneOf(pressures.get(row.id as EnvironmentId)?.memory)}
          />
        ))}
        {total !== null ? (
          <UsageRow
            label={
              total.counted === total.machines
                ? "Total"
                : `Total (${total.counted} of ${total.machines})`
            }
            fill={percentOf(total.usedBytes / total.totalBytes)}
            tone={null}
            value={`${formatBytes(total.usedBytes)} / ${formatBytes(total.totalBytes)}`}
            tooltip={
              total.counted === total.machines
                ? `All ${total.machines} machines: ${formatBytes(total.usedBytes)} used of ${formatBytes(total.totalBytes)}`
                : `${total.counted} of ${total.machines} machines (the others gave no sample): ${formatBytes(total.usedBytes)} used of ${formatBytes(total.totalBytes)}`
            }
          />
        ) : null}
      </div>
    </section>
  );
}

/** The section at the foot of the sidebar; nothing while it is switched off. */
export function ForkSidebarMemory() {
  const enabled = useClientSettings((settings) => settings.sidebarMemoryEnabled);
  return enabled ? <SidebarMemoryRows /> : null;
}

/** Whether the right-clicked node sits in selected text, whose menu stays the browser's. */
function selectionCovers(target: EventTarget): boolean {
  if (typeof window === "undefined" || !(target instanceof Node)) return false;
  const selection = window.getSelection();
  return selection !== null && !selection.isCollapsed && selection.containsNode(target, true);
}

/**
 * The sidebar's right-click menu (where no row opened its own): Memory, ticked while it shows.
 * A pick flips this device's `sidebarMemoryEnabled`.
 */
export function openForkSidebarMenu(event: ReactMouseEvent<HTMLElement>): void {
  if (!opensSidebarMenu(event, selectionCovers(event.target))) return;
  const api = readLocalApi();
  if (!api) return;
  event.preventDefault();
  const enabled = getClientSettings().sidebarMemoryEnabled;
  const position = { x: event.clientX, y: event.clientY };
  void api.contextMenu
    .show([sidebarMemoryMenuItem(enabled)], position, contextMenuSourceOf(event))
    .then((clicked) => {
      if (clicked !== SIDEBAR_MEMORY_MENU_ID) return;
      return updateClientSettings({ sidebarMemoryEnabled: !enabled });
    })
    .catch(() => undefined);
}
