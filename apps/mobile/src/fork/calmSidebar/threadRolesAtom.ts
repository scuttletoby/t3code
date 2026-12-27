/**
 * Fork (calm sidebar): the phone's one atom of resolved thread roles, by environment (client-runtime's
 * `createThreadRolesAtom` over the phone's own catalog, settings and thread atoms), and the one
 * assistant this device shows, by the web's rule (`assistantHomeView`).
 */
import {
  createAssistantHomeAtom,
  createThreadRolesAtom,
} from "@t3tools/client-runtime/state/thread-roles";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Atom from "effect/reactivity/Atom";

import { environmentCatalog } from "../../connection/catalog";
import { serverEnvironment } from "../../state/server";
import { environmentThreadShells } from "../../state/threads";

export const forkThreadRolesAtom = createThreadRolesAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
});

const homeAtom = createAssistantHomeAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  rolesAtom: forkThreadRolesAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  configValueAtom: serverEnvironment.configValueAtom,
});

/** The assistant that has the face and no row in the list; null: it is off or not made yet. */
export const forkShownAssistantAtom = (() => {
  let previous: ScopedThreadRef | null = null;
  return Atom.make((get): ScopedThreadRef | null => {
    const { shown } = get(homeAtom);
    const threadId =
      shown === null ? null : (get(forkThreadRolesAtom).get(shown)?.assistant ?? null);
    if (shown === null || threadId === null) previous = null;
    else if (previous?.environmentId !== shown || previous.threadId !== threadId) {
      previous = { environmentId: shown, threadId };
    }
    return previous;
  }).pipe(Atom.withLabel("fork-shown-assistant"));
})();
