/**
 * Fork (assistant texting look): the phone's switch in expo-sqlite's key-value store, its own
 * database file apart from upstream's (docs/fork/README.md).
 */
import Storage from "expo-sqlite/kv-store";
import { useSyncExternalStore } from "react";

import { ASSISTANT_CHAT_VIEW_KEY } from "./assistantLook.logic";
import { type AssistantLookBackend, createAssistantLookStore } from "./assistantLookStore";

const backend = (): AssistantLookBackend => Storage;

export const assistantLookDeviceStore = createAssistantLookStore(ASSISTANT_CHAT_VIEW_KEY, backend);

export function useAssistantChatView(): readonly [boolean, (value: boolean) => void] {
  const value = useSyncExternalStore(
    assistantLookDeviceStore.subscribe,
    assistantLookDeviceStore.get,
  );
  return [value, assistantLookDeviceStore.set] as const;
}
