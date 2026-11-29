/**
 * Fork (calm sidebar): the phone's calm-view switches in expo-sqlite's key-value store, its own
 * database file apart from upstream's (docs/fork/README.md).
 */
import Storage from "expo-sqlite/kv-store";
import { useSyncExternalStore } from "react";

import { type CalmHomeBackend, createCalmHomeStore } from "./calmHomeStore";

const backend = (): CalmHomeBackend => Storage;

export const calmHomeDeviceStore = createCalmHomeStore(backend);

export function useCalmHomeSwitch(key: string): readonly [boolean, (value: boolean) => void] {
  const value = useSyncExternalStore(calmHomeDeviceStore.subscribe, () =>
    calmHomeDeviceStore.get(key),
  );
  return [value, (next: boolean) => calmHomeDeviceStore.set(key, next)] as const;
}
