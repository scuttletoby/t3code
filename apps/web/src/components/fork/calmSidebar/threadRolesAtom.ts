/**
 * Fork (calm sidebar): the web's one atom of resolved thread roles, by environment
 * (client-runtime's `createThreadRolesAtom` over the web's own catalog, settings and thread atoms),
 * and the one assistant every device shows (fork issue 1598: `assistantHomeView`).
 */
import {
  createAssistantHomeAtom,
  createThreadRolesAtom,
} from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Atom from "effect/reactivity/Atom";

import { environmentCatalog } from "../../../connection/catalog";
import { serverEnvironment } from "../../../state/server";
import { environmentThreadShells, environmentThreadStateAtom } from "../../../state/threads";

export const forkThreadRolesAtom = createThreadRolesAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
});

const NONE: ReadonlySet<EnvironmentId> = new Set();

/** Which server's assistant every device shows and which home to name (fork issue 1598). */
export const forkAssistantHomeAtom = createAssistantHomeAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  rolesAtom: forkThreadRolesAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  configValueAtom: serverEnvironment.configValueAtom,
});

/**
 * The server whose assistant has the corner of every page and no row in the sidebar, as a set
 * (empty: none). One at most: the other servers' assistants are not shown (fork issue 1598).
 */
export const forkAssistantOnAtom = (() => {
  let previous = NONE;
  return Atom.make((get) => {
    const { shown } = get(forkAssistantHomeAtom);
    if (shown === null) return NONE;
    if (previous.has(shown)) return previous;
    previous = new Set([shown]);
    return previous;
  }).pipe(Atom.withLabel("fork-assistant-on"));
})();

/**
 * Keeps the shown assistant's thread open (its detail stream mounted), so this device's cache of
 * it stays fresh and it reads from there while its server is down (fork issue 1598).
 */
export const forkAssistantKeepSyncedAtom = Atom.make((get) => {
  const { shown } = get(forkAssistantHomeAtom);
  const threadId = shown === null ? null : (get(forkThreadRolesAtom).get(shown)?.assistant ?? null);
  if (shown !== null && threadId !== null) get.mount(environmentThreadStateAtom(shown, threadId));
  return null;
}).pipe(Atom.withLabel("fork-assistant-keep-synced"));
