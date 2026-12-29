/**
 * Fork (issue 1531): with two or more switched-on machines this card replaces upstream's Machine
 * load card: fleet CPU and memory bars, a colored piece and legend entry per machine, disk rows of
 * the thread's machine. It polls only while upstream's card would (fleetLoad.logic.ts).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type {
  HostPressureLevel,
  HostResourcesSnapshot,
} from "@t3tools/contracts/resourceTelemetry";
import * as Option from "effect/Option";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";
import type { ComponentType, ReactNode } from "react";

import { formatBytes } from "../../../lib/formatBytes";
import { cn } from "../../../lib/utils";
import { environmentHostPressureAtom, environmentPresentations } from "../../../state/presentation";
import { serverEnvironment } from "../../../state/server";
import {
  type HostStorageSummary,
  percentOf,
  summarizeHostStorage,
} from "@t3tools/client-runtime/host-storage";
import { ThreadDetailsSection } from "../../chat/ThreadDetailsSection";
import { UsageRow, type UsageTone } from "../../chat/ThreadDetailsUsage";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import { machineUnreachable } from "../remoteChild/remoteChildLook.logic";
import {
  type FleetLoad,
  LEGEND_STATUS_TEXT,
  type LoadBar,
  type MachineLoadInput,
  showsFleet,
  summarizeFleetLoad,
} from "./fleetLoad.logic";

/** One missed 15 s refresh plus its 5 s timeout: a sample older than this is not kept. */
const STALE_LIMIT_MS = 40_000;

interface FleetSamples {
  readonly machines: ReadonlyArray<MachineLoadInput>;
  readonly snapshots: ReadonlyMap<string, HostResourcesSnapshot>;
}

const NO_FLEET: FleetSamples = { machines: [], snapshots: new Map() };
const IDLE_ATOM = Atom.make(NO_FLEET).pipe(Atom.withLabel("fork-fleet-load:idle"));

/** Each switched-on machine; a connected one subscribes to its live host sample. */
export const fleetSamplesAtom = Atom.make((get): FleetSamples => {
  const machines: MachineLoadInput[] = [];
  const snapshots = new Map<string, HostResourcesSnapshot>();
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
    // One failed ask keeps the last good sample; a second in a row drops it (older than the limit).
    const previous = AsyncResult.isFailure(result)
      ? Option.getOrNull(result.previousSuccess)
      : null;
    const sample = AsyncResult.isSuccess(result)
      ? result.value
      : previous !== null && Date.now() - previous.timestamp < STALE_LIMIT_MS
        ? previous.value
        : null;
    if (sample === null) {
      machines.push({
        ...base,
        state: { kind: AsyncResult.isFailure(result) ? "noAnswer" : "waiting" },
      });
      continue;
    }
    snapshots.set(environmentId, sample);
    machines.push({
      ...base,
      state: {
        kind: "sample",
        cpuUtilization: sample.cpuUtilization,
        cpuCount: sample.cpuCount,
        totalMemoryBytes: sample.totalMemoryBytes,
        availableMemoryBytes: sample.availableMemoryBytes,
      },
    });
  }
  return { machines, snapshots };
}).pipe(Atom.withLabel("fork-fleet-load"));

export interface FleetCardProps {
  readonly environmentId: EnvironmentId;
  readonly load: FleetLoad;
  /** The thread's own machine's sample, for its disk row; null while it has none. */
  readonly snapshot: HostResourcesSnapshot | null;
}

/** The fleet card's props while it should show, else null (upstream's card shows). */
export function useFleetLoad(active: boolean, environmentId: EnvironmentId): FleetCardProps | null {
  const samples = useAtomValue(active ? fleetSamplesAtom : IDLE_ATOM);
  const load = summarizeFleetLoad(samples.machines);
  if (!showsFleet(load)) return null;
  return { environmentId, load, snapshot: samples.snapshots.get(environmentId) ?? null };
}

const TONE_RANK = { none: 0, elevated: 1, severe: 2 } as const;

const toneOf = (level: HostPressureLevel | undefined): UsageTone =>
  level === "severe" ? "error" : level === "elevated" ? "warning" : null;

function FleetBarRow({
  label,
  bar,
  tone,
  value,
  ariaValue,
  details,
}: {
  readonly label: string;
  readonly bar: LoadBar;
  readonly tone: UsageTone;
  readonly value: string;
  readonly ariaValue: string;
  readonly details: ReadonlyArray<string>;
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <div
            tabIndex={0}
            aria-label={[`${label}: ${ariaValue}`, ...details].join(". ")}
            className="col-span-3 grid h-6 cursor-default grid-cols-subgrid items-center rounded-lg px-2.5 outline-none hover:bg-black/[0.035] focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring data-popup-open:bg-black/[0.035] dark:hover:bg-white/[0.08] dark:data-popup-open:bg-white/[0.08]"
          />
        }
      >
        <span className="max-w-28 truncate text-muted-foreground">{label}</span>
        <span className="flex h-[3px] overflow-hidden rounded-full bg-muted-foreground/30 dark:bg-muted-foreground/20 forced-colors:outline">
          {bar.pieces.map((piece) =>
            piece.percent > 0 ? (
              <span
                key={piece.id}
                data-fleet-piece={piece.label}
                className={cn("h-full forced-colors:bg-[Highlight]", piece.color)}
                style={{ width: `max(${piece.percent}%, 2px)` }}
              />
            ) : null,
          )}
        </span>
        <span
          className={cn(
            "text-end font-medium whitespace-nowrap tabular-nums",
            tone === "error"
              ? "text-error-foreground"
              : tone === "warning"
                ? "text-warning-foreground"
                : "text-foreground/80",
          )}
        >
          {value}
        </span>
      </TooltipTrigger>
      <TooltipPopup side="left" sideOffset={16}>
        <div className="flex flex-col gap-0.5">
          {details.map((line) => (
            <span key={line} className="text-foreground">
              {line}
            </span>
          ))}
        </div>
      </TooltipPopup>
    </Tooltip>
  );
}

/** One fleet card: CPU and memory over every machine, the thread's machine's disk, a legend. */
export function Card({
  environmentId,
  load,
  snapshot,
  DiskTooltip,
}: FleetCardProps & {
  readonly DiskTooltip: ComponentType<{
    readonly storage: HostStorageSummary;
    readonly diskPressure: HostPressureLevel | undefined;
    readonly pressureFreeBytes: number | null | undefined;
  }>;
}) {
  const pressures = useAtomValue(environmentHostPressureAtom);
  const worst = (kind: "cpu" | "memory", bar: LoadBar): UsageTone => {
    let level: HostPressureLevel = "none";
    for (const piece of bar.pieces) {
      const own = pressures.get(piece.id as EnvironmentId)?.[kind] ?? "none";
      if (TONE_RANK[own] > TONE_RANK[level]) level = own;
    }
    return toneOf(level);
  };
  const pressed = (kind: "cpu" | "memory", id: string) =>
    toneOf(pressures.get(id as EnvironmentId)?.[kind]) !== null;
  const pressure = pressures.get(environmentId);
  const storage = snapshot === null ? null : summarizeHostStorage(snapshot);
  const ioTone = toneOf(pressure?.io);
  const rows: ReactNode[] = [];
  if (load.cpu !== null) {
    const cpu = load.cpu;
    const percent = `${percentOf(cpu.used / cpu.total)}%`;
    rows.push(
      <FleetBarRow
        key="cpu"
        label="CPU"
        bar={cpu}
        tone={worst("cpu", cpu)}
        value={percent}
        ariaValue={`${percent} of ${cpu.total} CPUs on ${cpu.pieces.length} machines`}
        details={cpu.pieces.map(
          (piece) =>
            `${piece.label}: ${percentOf(piece.ownFraction)}% of ${piece.total} CPU${piece.total === 1 ? "" : "s"}${pressed("cpu", piece.id) ? " · tasks wait for a free CPU" : ""}`,
        )}
      />,
    );
  }
  if (load.memory !== null) {
    const memory = load.memory;
    const value = `${formatBytes(memory.used)} / ${formatBytes(memory.total)}`;
    rows.push(
      <FleetBarRow
        key="memory"
        label="Memory"
        bar={memory}
        tone={worst("memory", memory)}
        value={value}
        ariaValue={`${value} used on ${memory.pieces.length} machines`}
        details={memory.pieces.map(
          (piece) =>
            `${piece.label}: ${formatBytes(piece.used)} / ${formatBytes(piece.total)}${pressed("memory", piece.id) ? " · short of memory" : ""}`,
        )}
      />,
    );
  }
  return (
    <ThreadDetailsSection
      headingId="thread-details-machine-load-heading"
      title="Machine load"
      showHeading={false}
      data-thread-details-compact-rows
      data-fork-fleet-load
    >
      <div className="flex flex-col gap-1">
        <div className="grid grid-cols-[auto_minmax(1.5rem,1fr)_auto] gap-x-3 text-xs">
          {rows}
          {storage !== null ? (
            <UsageRow
              label="Disk"
              fill={storage.primary.usedPercent}
              tone={toneOf(pressure?.disk)}
              muted
              value={`${formatBytes(storage.primary.usedBytes)} / ${formatBytes(storage.primary.totalBytes)}`}
              ariaValue={`${formatBytes(storage.primary.usedBytes)} of ${formatBytes(storage.primary.totalBytes)} used, ${formatBytes(storage.primary.freeBytes)} free, on this thread's machine`}
              tooltip={
                <DiskTooltip
                  storage={storage}
                  diskPressure={pressure?.disk}
                  pressureFreeBytes={pressure?.diskFreeBytes}
                />
              }
            />
          ) : null}
          {ioTone !== null ? (
            <UsageRow
              label="Disk I/O"
              fill={null}
              tone={ioTone}
              value={ioTone === "error" ? "High wait time" : "Elevated wait time"}
              description={["Some tasks are waiting for disk reads or writes."]}
              tooltip="Some tasks are waiting for disk reads or writes."
            />
          ) : null}
        </div>
        <ul
          aria-label="Machines"
          className="flex flex-wrap gap-x-3 gap-y-0.5 px-2.5 text-2xs text-muted-foreground"
        >
          {load.legend.map((entry) => (
            <li key={entry.id} className="flex min-w-0 items-center gap-1.5">
              <span
                aria-hidden
                className={cn(
                  "size-2 shrink-0 rounded-full",
                  entry.color ?? "bg-muted-foreground/40",
                )}
              />
              <span className={cn("truncate", entry.id === environmentId && "text-foreground/80")}>
                {entry.label}
              </span>
              {entry.status !== "online" ? (
                <span className="shrink-0 text-muted-foreground/70">
                  {LEGEND_STATUS_TEXT[entry.status]}
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      </div>
    </ThreadDetailsSection>
  );
}
