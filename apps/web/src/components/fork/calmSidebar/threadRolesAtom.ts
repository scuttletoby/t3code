/**
 * Fork (calm sidebar): the web's one atom of resolved thread roles, by environment
 * (client-runtime's `createThreadRolesAtom` over the web's own catalog, settings and thread atoms),
 * and the one assistant every device shows (fork issue 1598: `assistantHomeView`).
 */
import { enabledEnvironmentIds } from "@t3tools/client-runtime/state/connections";
import {
  type AssistantHomeView,
  assistantHomeView,
  createThreadRolesAtom,
} from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { environmentCatalog } from "../../../connection/catalog";
import { serverEnvironment } from "../../../state/server";
import { environmentThreadShells, environmentThreadStateAtom } from "../../../state/threads";

export const forkThreadRolesAtom = createThreadRolesAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
});

const NONE: ReadonlySet<EnvironmentId> = new Set();

const sameView = (a: AssistantHomeView, b: AssistantHomeView) =>
  a.shown === b.shown &&
  a.home === b.home &&
  a.conflict === b.conflict &&
  a.toName.length === b.toName.length &&
  a.toName.every((id, index) => b.toName[index] === id);

/**
 * Which server's assistant every device shows and which home to name (fork issue 1598), from each
 * enabled server's settings, roles and `alwaysOn` (cached, so it holds while a server is down).
 * The same value is kept while it is equal, so readers redraw only on a change.
 */
export const forkAssistantHomeAtom = (() => {
  let previous: AssistantHomeView = { shown: null, home: null, toName: [], conflict: false };
  return Atom.make((get) => {
    const roles = get(forkThreadRolesAtom);
    const next = assistantHomeView(
      Array.from(
        enabledEnvironmentIds(get(environmentCatalog.catalogValueAtom)),
        (environmentId) => {
          const assistant = get(serverEnvironment.settingsValueAtom(environmentId))?.assistant;
          return {
            environmentId,
            enabled: assistant?.enabled === true,
            home: assistant?.home ?? null,
            hasAssistant: (roles.get(environmentId)?.assistant ?? null) !== null,
            alwaysOn: get(serverEnvironment.configValueAtom(environmentId))?.environment.alwaysOn,
          };
        },
      ),
    );
    if (sameView(previous, next)) return previous;
    previous = next;
    return next;
  }).pipe(Atom.withLabel("fork-assistant-home"));
})();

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
