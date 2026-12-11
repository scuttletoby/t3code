/**
 * Fork (machines, fork issues 1136 and 1572): every machine's `fork.workPanel` capacity read,
 * refreshed once a minute while the fleet activity view shows. The server answers every viewer
 * from one shared read, so this costs no call of its own.
 */
import { createEnvironmentRpcQueryAtomFamily } from "@t3tools/client-runtime/state/runtime";
import { FORK_WORK_PANEL_METHOD } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { environmentPresentations } from "../../../state/presentation";
import { type FleetMachine, fleetMachineStatus, machineAnswerOf } from "./capacity.logic";

const WORK_PANEL_REFRESH_MS = 60_000;

const forkWorkPanelAtom = createEnvironmentRpcQueryAtomFamily(connectionAtomRuntime, {
  label: "environment-data:fork:work-panel",
  tag: FORK_WORK_PANEL_METHOD,
  staleTimeMs: WORK_PANEL_REFRESH_MS / 2,
  refreshIntervalMs: WORK_PANEL_REFRESH_MS,
  idleTtlMs: 0,
});

/**
 * Every machine the client knows, with its capacity and slot filler queue read (`fork.workPanel`
 * without a thread). A machine that is not connected is not asked; it reads offline only once it
 * is known unreachable, and waiting while it still connects.
 */
export const forkFleetAtom = Atom.make((get): ReadonlyArray<FleetMachine> => {
  const machines: Array<FleetMachine> = [];
  for (const [environmentId, presentation] of get(environmentPresentations.presentationsAtom)) {
    machines.push({
      environmentId,
      label: presentation.entry.target.label,
      status: fleetMachineStatus(presentation.connection.phase, () =>
        machineAnswerOf(get(forkWorkPanelAtom({ environmentId, input: {} }))),
      ),
    });
  }
  return machines;
}).pipe(Atom.withLabel("web-fork-fleet"));
