/**
 * Fork (assistant texting look): the phone's resolved thread roles (client-runtime's
 * `createThreadRolesAtom` over the phone's own catalog, settings and thread atoms) and, from them,
 * whether a thread is the assistant now.
 */
import { createThreadRolesAtom } from "@t3tools/client-runtime/state/thread-roles";

import { environmentCatalog } from "../../connection/catalog";
import { serverEnvironment } from "../../state/server";
import { environmentThreadShells } from "../../state/threads";
import { createIsAssistantThreadAtom } from "./assistantThread";

const forkThreadRolesAtom = createThreadRolesAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
});

export const isAssistantThreadAtom = createIsAssistantThreadAtom({
  threadShellAtom: environmentThreadShells.threadShellAtom,
  rolesAtom: forkThreadRolesAtom,
});
