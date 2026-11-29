/**
 * Fork (assistant texting look): the phone's per-device switch, kept in the fork's own key-value
 * store (not upstream's mobile preferences). One key holding "true" or "false"; a missing,
 * unreadable or unknown value reads as on (assistantLook.logic.ts), as the web's setting does.
 */
import { readAssistantChatView, writeAssistantChatView } from "./assistantLook.logic";

export interface AssistantLookBackend {
  readonly getItemSync: (key: string) => string | null;
  readonly setItemSync: (key: string, value: string) => void;
}

export interface AssistantLookStore {
  readonly get: () => boolean;
  readonly set: (value: boolean) => void;
  readonly subscribe: (listener: () => void) => () => void;
}

export function createAssistantLookStore(
  key: string,
  backend: () => AssistantLookBackend,
): AssistantLookStore {
  let cached: boolean | undefined;
  const listeners = new Set<() => void>();
  const read = (): boolean => {
    try {
      return readAssistantChatView(backend().getItemSync(key));
    } catch (cause) {
      console.warn("[fork assistant-look] could not read the switch; reading it as on", { cause });
      return true;
    }
  };
  return {
    get: () => {
      cached ??= read();
      return cached;
    },
    set: (value) => {
      try {
        backend().setItemSync(key, writeAssistantChatView(value));
        cached = value;
      } catch (cause) {
        console.warn("[fork assistant-look] could not save the switch", { cause });
        cached = read();
      }
      for (const listener of listeners) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };
}
