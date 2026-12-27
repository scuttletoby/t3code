import { useAtomMount } from "@effect/atom-react";
import { useEffect } from "react";

import { environmentCatalog } from "../../../connection/catalog";
import {
  createRunningThreadKeepAliveAtom,
  environmentThreadShells,
  environmentThreadStateAtom,
} from "../../../state/threads";
import { startLiveWebReload } from "../liveWeb/liveWebReload";
import { createSyncedEnvironmentIdsAtom } from "./workingThreadSync.logic";

// Upstream keeps running threads synced only for local machines, and only on desktop
// (pingdotgg/t3code#48443). The fork does it for every machine, on web too.
const workingThreadSyncAtom = createRunningThreadKeepAliveAtom({
  environmentIdsAtom: createSyncedEnvironmentIdsAtom(environmentCatalog.catalogValueAtom),
  threadsAtom: environmentThreadShells.environmentThreadsAtom,
  stateAtom: environmentThreadStateAtom,
});

/** Keeps every working thread's live state synced while the app is open, whatever is on screen. */
export function ForkWorkingThreadSync() {
  useAtomMount(workingThreadSyncAtom);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- Listens to the tab going into the background, outside React; it lives here because this is the fork's one element in the root route.
  useEffect(startLiveWebReload, []);
  return null;
}
