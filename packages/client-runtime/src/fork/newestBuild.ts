/**
 * Fork (issue 2828): an update that found nothing newer for its machine ends as a normal result, and
 * the machine's config is marked so no client offers the update while the machine still finds nothing.
 */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  FORK_OWNER_READ_METHOD,
  markRunsNewestBuild,
  type NothingNewerResult,
  nothingNewerVersion,
} from "@t3tools/contracts/rpc";
import { type ServerConfig } from "@t3tools/contracts/server";
import * as Effect from "effect/Effect";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";

import type * as EnvironmentRegistry from "../connection/registry.ts";
import { createEnvironmentRpcQueryAtomFamily } from "../state/runtime.ts";

/** Between two reads while the offer is held back; the machine itself looks once an hour. */
const HELD_READ_INTERVAL = "5 minutes";

/** Before the update's failure is shown: `toIdle`, and success, when nothing newer exists. */
export const settleNothingNewer =
  (toIdle: Effect.Effect<void>) =>
  <A, E, R>(update: Effect.Effect<A, E, R>): Effect.Effect<A | NothingNewerResult, E, R> =>
    update.pipe(
      Effect.catch((error) => {
        const version = nothingNewerVersion(error);
        return version === null
          ? Effect.fail(error)
          : Effect.as(toIdle, {
              targetVersion: version,
              method: "desktop-app" as const,
              nothingNewer: true as const,
            });
      }),
    );

type ConfigAtoms = (id: EnvironmentId | null) => Atom.Atom<ServerConfig | null>;

/**
 * `configValueAtom` with each config marked while its machine says it has nothing newer. Optional
 * only in type, so the spread that puts it over the unmarked one type-checks.
 */
export function holdOffers<R, ER>(
  runtime: Atom.AtomRuntime<EnvironmentRegistry.EnvironmentRegistry | R, ER>,
  atoms: {
    readonly configValueAtom: ConfigAtoms;
    readonly updateStateAtom: (id: EnvironmentId) => Atom.Atom<{ readonly status: string }>;
  },
): { readonly configValueAtom?: ConfigAtoms } {
  const read = createEnvironmentRpcQueryAtomFamily(runtime, {
    label: "environment-data:fork:newest-build",
    tag: FORK_OWNER_READ_METHOD,
    // An update that just ended may have been answered "nothing newer".
    refreshTrigger: ({ environmentId }) => updateEnded(environmentId),
  });
  const updateEnded = Atom.family((environmentId: EnvironmentId) =>
    Atom.make((get) => get(atoms.updateStateAtom(environmentId)).status === "running"),
  );
  const heldAtom = Atom.family((environmentId: EnvironmentId) => {
    const readAtom = read({ environmentId, input: { view: "newestBuild" } });
    const polledAtom = readAtom.pipe(Atom.withRefresh(HELD_READ_INTERVAL));
    return Atom.make((get) => {
      const answer = AsyncResult.getOrElse(get(readAtom), () => null);
      const held = answer?.view === "newestBuild" && answer.read.nothingNewer;
      if (held) get(polledAtom);
      return held;
    });
  });
  return {
    configValueAtom: Atom.family((environmentId: EnvironmentId | null) => {
      const configAtom = atoms.configValueAtom(environmentId);
      if (environmentId === null) return configAtom;
      return Atom.make((get) => {
        const config = get(configAtom);
        // Only a desktop app gives this answer, so no other machine is asked.
        return config?.environment.capabilities.desktopAppUpdate === true &&
          get(heldAtom(environmentId))
          ? markRunsNewestBuild(config)
          : config;
      });
    }),
  };
}
