/**
 * Fork (fleet machine load, fork issue 1531): the thread details card's machine load once two or
 * more machines are online. One CPU bar and one memory bar for the whole fleet, each machine its own
 * colored part, with a legend; the disk row stays the thread's own machine's. With one machine
 * online the upstream card shows as before.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this card's fleet view is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type EnvironmentId,
  type HostPressureLevel,
  worstHostPressureLevel,
} from "@t3tools/contracts";
import type { ReactNode } from "react";

import { formatBytes } from "../../../lib/formatBytes";
import { cn } from "../../../lib/utils";
import { useServerConfigs } from "../../../state/entities";
import { ThreadDetailsSection } from "../../chat/ThreadDetailsSection";
import { UsageRow, type UsageTone } from "../../chat/ThreadDetailsUsage";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import {
  type FleetBar,
  type FleetMachineLoad,
  fleetColor,
  fleetCpu,
  fleetMemory,
  worstLevel,
} from "./fleetLoad.logic";

import { forkFleetHostLoadAtom } from "./fleetLoadAtom";

const toneOf = (level: HostPressureLevel): UsageTone =>
  level === "severe" ? "error" : level === "elevated" ? "warning" : null;

const percent = (fraction: number) => Math.round(Math.max(0, Math.min(1, fraction)) * 100);

const cpus = (count: number) => `${Math.round(count * 10) / 10} ${count === 1 ? "CPU" : "CPUs"}`;

function ForkFleetMachineLoad({
  environmentId,
  machines,
}: {
  readonly environmentId: EnvironmentId;
  readonly machines: ReadonlyArray<FleetMachineLoad>;
}) {
  const configs = useServerConfigs();
  const pressureOf = (machine: FleetMachineLoad) =>
    configs.get(machine.environmentId)?.hostPressure;
  // CPU and storage stalls both slow work down, so the CPU row carries the worse of the two.
  const cpuLevel = worstLevel(
    machines.map((machine) => {
      const pressure = pressureOf(machine);
      return pressure === undefined
        ? undefined
        : worstHostPressureLevel({ ...pressure, memory: "none", disk: "none" });
    }),
  );
  const memoryLevel = worstLevel(machines.map((machine) => pressureOf(machine)?.memory));
  const cpu = fleetCpu(machines);
  const memory = fleetMemory(machines);
  const own = machines.find((machine) => machine.environmentId === environmentId) ?? null;
  const diskFree = own?.snapshot.diskFreeBytes ?? null;
  const diskTotal = own?.snapshot.diskTotalBytes ?? null;
  const ownPressure = own === null ? undefined : pressureOf(own);
  return (
    <ThreadDetailsSection
      headingId="thread-details-machine-load-heading"
      title="Machine load"
      showHeading={false}
    >
      <div
        className="grid grid-cols-[auto_minmax(3rem,1fr)_auto] gap-x-3 text-xs"
        data-testid="fork-fleet-machine-load"
      >
        <FleetRow
          label="CPU"
          bar={cpu}
          tone={toneOf(cpuLevel)}
          value={cpu === null ? "Unavailable" : `${percent(cpu.used / cpu.total)}%`}
          summary={
            cpu === null
              ? null
              : cpuLevel === "none"
                ? `${cpus(cpu.total)} on ${cpu.parts.length} machines`
                : "Work waits for a free CPU or for the disk, so agents run slowly."
          }
          partText={(part) => `${percent(part.used / part.total)}% of ${cpus(part.total)}`}
        />
        <FleetRow
          label="Memory"
          bar={memory}
          tone={toneOf(memoryLevel)}
          value={
            memory === null
              ? "Unavailable"
              : `${formatBytes(memory.used)} / ${formatBytes(memory.total)}`
          }
          summary={
            memory === null
              ? null
              : memoryLevel === "none"
                ? `${formatBytes(memory.total - memory.used)} available`
                : "Agents keep waiting while the system frees up memory."
          }
          partText={(part) => `${formatBytes(part.used)} / ${formatBytes(part.total)}`}
        />
        {own !== null && diskFree !== null && diskTotal !== null && diskTotal > 0 ? (
          <UsageRow
            label="Disk"
            fill={percent((diskTotal - diskFree) / diskTotal)}
            tone={toneOf(ownPressure?.disk ?? "none")}
            muted
            value={`${formatBytes(diskFree)} free`}
            tooltip={
              <span className="text-foreground">
                {`Where T3 Code keeps its data and worktrees, on ${own.label}`}
              </span>
            }
          />
        ) : null}
        <ul
          className="col-span-3 flex flex-wrap gap-x-3 gap-y-0.5 px-2.5 pt-1 text-2xs text-muted-foreground"
          aria-label="Machines"
        >
          {machines.map((machine) => (
            <li
              key={machine.environmentId}
              className="flex min-w-0 items-center gap-1"
              data-testid="fork-fleet-machine-load-legend"
            >
              <span
                aria-hidden
                className={cn("size-2 shrink-0 rounded-full", fleetColor(machine.colorIndex))}
              />
              <span className="max-w-28 truncate">{machine.label}</span>
            </li>
          ))}
        </ul>
      </div>
    </ThreadDetailsSection>
  );
}

/** The upstream card's one seam: `Card` once `loadAtom` holds two or more machines. */
export { ForkFleetMachineLoad as Card, forkFleetHostLoadAtom as loadAtom };

/** A row like upstream's UsageRow, its bar split into one colored part per machine. */
function FleetRow({
  label,
  bar,
  tone,
  value,
  summary,
  partText,
}: {
  readonly label: string;
  readonly bar: FleetBar | null;
  readonly tone: UsageTone;
  readonly value: string;
  readonly summary: string | null;
  readonly partText: (part: FleetBar["parts"][number]) => string;
}) {
  const tooltip: ReactNode = (
    <div className="flex flex-col gap-0.5">
      {summary === null ? null : <span className="text-foreground">{summary}</span>}
      {bar?.parts.map((part) => (
        <span key={part.environmentId} className="flex items-center gap-1.5">
          <span aria-hidden className={cn("size-2 rounded-full", fleetColor(part.colorIndex))} />
          <span className="text-muted-foreground">{part.label}</span>
          <span className="tabular-nums text-foreground">{partText(part)}</span>
        </span>
      ))}
    </div>
  );
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <div
            tabIndex={0}
            aria-label={`${label}: ${value}`}
            className="col-span-3 grid h-6 cursor-default grid-cols-subgrid items-center rounded-lg px-2.5 outline-none hover:bg-black/[0.035] focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring data-popup-open:bg-black/[0.035] dark:hover:bg-white/[0.08] dark:data-popup-open:bg-white/[0.08]"
          />
        }
      >
        <span className="max-w-28 truncate text-muted-foreground">{label}</span>
        {bar === null ? null : (
          <span className="flex h-[3px] overflow-hidden rounded-full bg-muted-foreground/30 dark:bg-muted-foreground/20">
            {bar.parts.map((part) =>
              part.share > 0 ? (
                <span
                  key={part.environmentId}
                  data-testid="fork-fleet-machine-load-part"
                  className={cn("h-full", fleetColor(part.colorIndex))}
                  style={{ width: `${part.share * 100}%` }}
                />
              ) : null,
            )}
          </span>
        )}
        <span
          className={cn(
            "text-end font-medium tabular-nums",
            bar === null && "col-span-2",
            tone === "error"
              ? "text-error-foreground"
              : tone === "warning"
                ? "text-warning-foreground"
                : bar === null
                  ? "text-muted-foreground"
                  : "text-foreground/80",
          )}
        >
          {value}
        </span>
      </TooltipTrigger>
      <TooltipPopup side="left" sideOffset={16}>
        {tooltip}
      </TooltipPopup>
    </Tooltip>
  );
}
