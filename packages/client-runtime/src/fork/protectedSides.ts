/**
 * Fork: which machine is "Work" and which one is its "Free time". The agents of Free time own their
 * T3, so nothing it says about itself counts for it: only Work's own statement makes a machine Free
 * time, and a machine is called Work only when the one it names agrees. A machine that any other one
 * calls Free time never has its plain name. The word goes into the machine's name, so every question,
 * list and notice that shows the name carries it.
 */
import type { EnvironmentId, ProtectedSide, ServerConfig } from "@t3tools/contracts";
import * as Option from "effect/Option";
import { Atom } from "effect/reactivity";

import type { ConnectionCatalogEntry } from "../connection/catalog.ts";
import type { EnvironmentCatalogState } from "../state/connections.ts";

interface Machine {
  readonly label: string;
  readonly side: ProtectedSide | undefined;
}

const freeTimeName = (label: string) => `${label} - Free time`;
/** The machines contradict each other: one lies, and this cannot tell which. */
const unclear = (label: string) => `${label} - Free time or Work, not known which`;

/** The names that differ from the machines' own. Empty while no machine has a protected project. */
const sideNames = (
  machines: ReadonlyMap<EnvironmentId, Machine>,
): ReadonlyMap<EnvironmentId, string> => {
  const names = new Map<EnvironmentId, string>();
  const claims = [...machines].flatMap(([id, { label, side }]) =>
    side?.side === "work" ? [{ id, label, key: side.key, targets: side.freeTime }] : [],
  );
  const claimsOn = (id: EnvironmentId) =>
    claims.filter(
      (claim) => claim.id !== id && claim.targets.some(({ environmentId }) => environmentId === id),
    );
  /** The machine it names says the same: both keys fit. */
  const agreed = ({ key, targets }: (typeof claims)[number]) =>
    targets.some((target) => {
      const side = machines.get(target.environmentId)?.side;
      return side?.side === "free-time" && side.key === target.key && side.work === key;
    });
  /**
   * The Free time of one computer can answer with the environment of another computer, but only with
   * its own key. Nothing tells this device a machine's key but the machine; it may be away, too.
   */
  const hasItsKey = ({ targets }: (typeof claims)[number], id: EnvironmentId) => {
    const key = machines.get(id)?.side?.key;
    return targets.some(
      (target) => target.environmentId === id && (key === undefined || target.key === key),
    );
  };
  for (const [id, { label, side }] of machines) {
    const own = claims.find((claim) => claim.id === id);
    const isWork = own !== undefined && agreed(own);
    const by = claimsOn(id);
    if (by.some((claim) => isWork || claimsOn(claim.id).some((back) => back.id === id))) {
      names.set(id, unclear(label));
      continue;
    }
    // Enough for the plain word: one that is not itself called Free time names it, with its own key.
    const work = by.find((claim) => claimsOn(claim.id).length === 0 && hasItsKey(claim, id));
    if (work !== undefined) names.set(id, freeTimeName(work.label));
    else if (side?.side === "free-time") names.set(id, freeTimeName(label));
    else if (by.length > 0) names.set(id, unclear(label));
    else if (isWork) names.set(id, `${label} - Work`);
  }
  return names;
};

const named = (entry: ConnectionCatalogEntry, label: string): ConnectionCatalogEntry => ({
  ...entry,
  target: Object.assign(
    Object.create(Object.getPrototypeOf(entry.target) as object),
    entry.target,
    { label },
  ) as ConnectionCatalogEntry["target"],
});

/** The catalog with the names a person reads: the same one while no name differs. */
export const createNamedCatalogAtom = (input: {
  readonly catalogValueAtom: Atom.Atom<EnvironmentCatalogState>;
  readonly serverConfigValueAtom: (environmentId: EnvironmentId) => Atom.Atom<ServerConfig | null>;
}) => {
  // One per machine, so that a push of its providers ends here.
  const sideAtom = Atom.family((environmentId: EnvironmentId) =>
    Atom.make((get) => {
      const side = get(input.serverConfigValueAtom(environmentId))?.protectedSide;
      const previous = Option.getOrUndefined(get.self<ProtectedSide | undefined>());
      return JSON.stringify(previous) === JSON.stringify(side) ? previous : side;
    }),
  );
  return Atom.make((get) => {
    const catalog = get(input.catalogValueAtom);
    const { entries } = catalog;
    const names = sideNames(
      new Map(
        [...entries].map(([id, entry]) => [
          id,
          { label: entry.target.label, side: get(sideAtom(id)) },
        ]),
      ),
    );
    if (names.size === 0) return catalog;
    return {
      ...catalog,
      entries: new Map(
        [...entries].map(([id, entry]) => {
          const name = names.get(id);
          return [id, name === undefined ? entry : named(entry, name)];
        }),
      ),
    };
  }).pipe(Atom.withLabel("environment-catalog-with-sides"));
};

/** The name in a presentation, over the machine's own. */
export const shownName = (
  presentation: { readonly entry: ConnectionCatalogEntry } | null,
): { readonly label?: string } =>
  presentation === null ? {} : { label: presentation.entry.target.label };
