/**
 * Fork (assistant icon badge): one entry in App.tsx's app services, so the count follows the
 * assistant while any screen is open and is disposed with the other services on a reload. It acts
 * only while this device's Assistant chat view switch is on (assistantLookDeviceStore) and
 * notifications may show a badge. Rules: assistantIconBadge.logic.ts. Docs: docs/fork/README.md.
 */
import type * as AtomRegistry from "effect/reactivity/AtomRegistry";
import * as Notifications from "expo-notifications";
import Storage from "expo-sqlite/kv-store";
import { AppState, Platform } from "react-native";

import { environmentCatalog } from "../../connection/catalog";
import { serverEnvironment } from "../../state/server";
import { environmentThreadShells } from "../../state/threads";
import { assistantLookDeviceStore } from "../assistantLook/assistantLookDeviceStore";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import {
  ASSISTANT_ICON_BADGE_SET_KEY,
  createAssistantIconBadge,
  createAssistantIconCountAtom,
  permissionsAllowBadge,
} from "./assistantIconBadge.logic";

const assistantIconCountAtom = createAssistantIconCountAtom({
  catalogValueAtom: environmentCatalog.catalogValueAtom,
  settingsValueAtom: serverEnvironment.settingsValueAtom,
  environmentThreadIndexAtom: environmentThreadShells.environmentThreadIndexAtom,
  threadShellAtom: environmentThreadShells.threadShellAtom,
  rolesAtom: forkThreadRolesAtom,
});

export function installForkAssistantIconBadge(registry: AtomRegistry.AtomRegistry): () => void {
  return startForkAssistantIconBadge(registry).dispose;
}

/** The install, with the writer's `idle` for tests. */
export function startForkAssistantIconBadge(registry: AtomRegistry.AtomRegistry): {
  readonly dispose: () => void;
  readonly idle: () => Promise<void>;
} {
  const badge = createAssistantIconBadge({
    mayShowBadge: async () =>
      permissionsAllowBadge(Platform.OS, await Notifications.getPermissionsAsync()),
    setCount: (count) => Notifications.setBadgeCountAsync(count),
    readSet: () => Storage.getItemSync(ASSISTANT_ICON_BADGE_SET_KEY) === "true",
    writeSet: (set) => Storage.setItemSync(ASSISTANT_ICON_BADGE_SET_KEY, set ? "true" : "false"),
    warn: (message, cause) => console.warn(message, { cause }),
  });
  const apply = () =>
    badge.update(assistantLookDeviceStore.get() ? registry.get(assistantIconCountAtom) : null);
  const unsubscribeCount = registry.subscribe(assistantIconCountAtom, apply, { immediate: true });
  const unsubscribeSwitch = assistantLookDeviceStore.subscribe(apply);
  const appState = AppState.addEventListener("change", (state) => {
    if (state === "active") badge.refresh();
  });
  return {
    dispose: () => {
      unsubscribeCount();
      unsubscribeSwitch();
      appState.remove();
      badge.dispose();
    },
    idle: badge.idle,
  };
}
