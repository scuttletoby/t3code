/**
 * Fork (calm sidebar): the web's one atom of resolved thread roles, by environment
 * (client-runtime's `createThreadRolesAtom` over the web's own catalog, settings and thread atoms),
 * and the servers whose assistant is on, whose thread the sidebar keeps on top.
 */
import { createThreadRolesAtom } from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { environmentCatalog } from "../../../connection/catalog";
import { serverEnvironment } from "../../../state/server";
import { environmentThreadShells } from "../../../state/threads";

export const forkThreadRolesAtom = createThreadRolesAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
});

const NONE: ReadonlySet<EnvironmentId> = new Set();

/**
 * The servers with an assistant thread that have `assistant.enabled` on. Only servers that name
 * a role are read; the same set is kept while it is equal, so the sidebar redraws only on a change.
 */
export const forkAssistantOnAtom = (() => {
  let previous = NONE;
  return Atom.make((get) => {
    const next = new Set<EnvironmentId>();
    for (const [environmentId, roles] of get(forkThreadRolesAtom)) {
      if (roles.assistant === null) continue;
      if (get(serverEnvironment.settingsValueAtom(environmentId))?.assistant?.enabled === true) {
        next.add(environmentId);
      }
    }
    if (next.size === previous.size && [...next].every((id) => previous.has(id))) return previous;
    previous = next.size === 0 ? NONE : next;
    return previous;
  }).pipe(Atom.withLabel("fork-assistant-on"));
})();
