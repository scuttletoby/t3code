/** Fork (assistant): `assistantHomeView` (assistantHome.ts) as an atom over an app's own atoms. */
import type { EnvironmentId } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { type AssistantHomeView, assistantHomeView } from "./assistantHome.ts";
import { type EnvironmentCatalogState, enabledEnvironmentIds } from "./connections.ts";
import type { ResolvedThreadRoles } from "./threadRoles.ts";

const sameView = (a: AssistantHomeView, b: AssistantHomeView) =>
  a.shown === b.shown &&
  a.home === b.home &&
  a.conflict === b.conflict &&
  a.toName.length === b.toName.length &&
  a.toName.every((id, index) => b.toName[index] === id);

/**
 * Which server's assistant every device shows and which home to name, from each enabled server's
 * settings, roles and `alwaysOn` (cached, so it holds while a server is down). The same value is
 * kept while it is equal, so readers redraw only on a change.
 */
export function createAssistantHomeAtom(input: {
  readonly catalogValueAtom: Atom.Atom<EnvironmentCatalogState>;
  readonly rolesAtom: Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>;
  readonly settingsValueAtom: (environmentId: EnvironmentId) => Atom.Atom<{
    readonly assistant?: { readonly enabled?: boolean; readonly home?: string | null };
  } | null>;
  readonly configValueAtom: (environmentId: EnvironmentId) => Atom.Atom<{
    readonly environment: { readonly alwaysOn?: boolean | undefined };
  } | null>;
}): Atom.Atom<AssistantHomeView> {
  let previous: AssistantHomeView = { shown: null, home: null, toName: [], conflict: false };
  return Atom.make((get) => {
    const roles = get(input.rolesAtom);
    const next = assistantHomeView(
      Array.from(enabledEnvironmentIds(get(input.catalogValueAtom)), (environmentId) => {
        const settings = get(input.settingsValueAtom(environmentId));
        const assistant = settings?.assistant;
        return {
          environmentId,
          enabled: settings === null ? null : assistant?.enabled === true,
          home: assistant?.home ?? null,
          hasAssistant: (roles.get(environmentId)?.assistant ?? null) !== null,
          alwaysOn: get(input.configValueAtom(environmentId))?.environment.alwaysOn,
        };
      }),
    );
    if (sameView(previous, next)) return previous;
    previous = next;
    return next;
  }).pipe(Atom.withLabel("fork-assistant-home"));
}
