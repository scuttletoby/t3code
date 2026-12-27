// Fork: the map's "Add environment" for a machine known only through a link pairs this client
// there in one step through a connected environment whose live link has full access, and falls
// back to upstream's pairing-code dialog, saying why.
import type { LinkedEnvironmentConnection } from "@t3tools/client-runtime/linked-thread";
import type { FleetGraph, FleetLinkEdge } from "@t3tools/client-runtime/environments-map";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";

import type { AddEnvironmentPrefill } from "~/state/linkedThreadView";

/** The connected environments whose link to a machine can pair this client there. */
export interface Via {
  /** Absent: no link can, so the pairing code is the only way. */
  readonly via?: ReadonlyArray<EnvironmentId>;
}

/** A machine the client knows only through other environments' links to it. */
export type LinkedEnvironmentTarget = AddEnvironmentPrefill & Via;

/** What the map's add returns: Connections' add settles when the pairing (or dialog) is done. */
export type Added = void | Promise<unknown>;

/** Why the one-step pairing did not connect, for the pairing-code dialog to say. */
export type LinkedEnvironmentPairingFailure = Exclude<
  LinkedEnvironmentConnection,
  { readonly type: "connected" }
>;

/**
 * The connected environments whose live link to a machine has full access: only those may pair
 * this client there. Expired links and environments this client is not connected to cannot ask.
 * Spread into the add target; with none it adds nothing, so the target stays upstream's.
 */
export function pairingVia(graph: FleetGraph, incoming: ReadonlyArray<FleetLinkEdge>): Via {
  const via = incoming
    .filter(
      (edge) =>
        edge.link.access === "full-access" &&
        edge.link.status !== "expired" &&
        graph.nodes.some(
          (node) =>
            node.id === edge.from && node.kind === "environment" && node.phase === "connected",
        ),
    )
    .map((edge) => edge.sourceEnvironmentId);
  return via.length === 0 ? {} : { via };
}

/**
 * Adds a machine known only through a link: in one step through the first link that can pair
 * this client there, else with a pairing code of the user's own. `addWithCode` opens the
 * pairing-code dialog; `failure` is null when no link could be asked.
 */
export async function addLinkedEnvironment(
  target: LinkedEnvironmentTarget,
  pairThroughLink: (viaEnvironmentId: EnvironmentId) => Promise<LinkedEnvironmentConnection>,
  addWithCode: (
    prefill: AddEnvironmentPrefill,
    failure: LinkedEnvironmentPairingFailure | null,
  ) => void,
): Promise<LinkedEnvironmentConnection | null> {
  let failure: LinkedEnvironmentPairingFailure | null = null;
  for (const viaEnvironmentId of target.via ?? []) {
    const outcome = await pairThroughLink(viaEnvironmentId);
    if (outcome.type === "connected") return outcome;
    // A link that reached the machine knows its address better than the map does.
    if (failure === null || failure.type === "unreachable") failure = outcome;
  }
  addWithCode(
    {
      environmentId: target.environmentId,
      label: failure?.label ?? target.label,
      host: (failure?.type === "manual" ? failure.host : null) ?? target.host,
    },
    failure,
  );
  return failure;
}
