// Fork (fleet machine load, fork issue 1531): every online machine's live CPU and memory sample.
import { Atom } from "effect/reactivity";

import { environmentCatalog } from "../../../connection/catalog";
import { environmentPresentations } from "../../../state/presentation";
import { serverEnvironment } from "../../../state/server";
import { type FleetLoadInput, makeFleetLoadSelector } from "./fleetLoad.logic";

const selectFleetLoad = makeFleetLoadSelector();

/**
 * In the catalog's order, which gives each machine its color. A machine that is not connected is
 * not asked; the card's own machine shares the upstream card's query.
 */
export const forkFleetHostLoadAtom = Atom.make((get) => {
  const inputs: Array<FleetLoadInput> = [];
  for (const environmentId of get(environmentCatalog.catalogValueAtom).entries.keys()) {
    const presentation = get(environmentPresentations.presentationAtom(environmentId));
    if (presentation === null) continue;
    const connected = presentation.connection.phase === "connected";
    inputs.push({
      environmentId,
      label: presentation.entry.target.label,
      connected,
      result: connected
        ? get(serverEnvironment.liveHostResources({ environmentId, input: {} }))
        : null,
    });
  }
  return selectFleetLoad(inputs);
}).pipe(Atom.withLabel("web-fork-fleet-host-load"));
