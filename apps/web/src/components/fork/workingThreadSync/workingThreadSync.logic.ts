import {
  type EnvironmentCatalogState,
  enabledEnvironmentIds,
} from "@t3tools/client-runtime/state/connections";
import { arrayElementsEqual } from "@t3tools/client-runtime/state/entities";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Atom from "effect/reactivity/Atom";

/** Every enabled machine, local or not: the same array until the set changes. */
export function createSyncedEnvironmentIdsAtom(
  catalogValueAtom: Atom.Atom<EnvironmentCatalogState>,
) {
  let previous: ReadonlyArray<EnvironmentId> = [];
  return Atom.make((get): ReadonlyArray<EnvironmentId> => {
    const next = [...enabledEnvironmentIds(get(catalogValueAtom))];
    if (arrayElementsEqual(previous, next)) return previous;
    previous = next;
    return next;
  }).pipe(Atom.withLabel("fork-working-thread-sync-environment-ids"));
}
