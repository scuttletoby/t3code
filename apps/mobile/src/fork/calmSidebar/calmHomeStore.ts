/**
 * Fork (calm sidebar): the calm view's per-device switches, kept in the fork's own key-value
 * store (not upstream's mobile preferences). Each switch is one key holding "true" or "false"; a
 * missing, unreadable or unknown value reads as off, so a phone that never set it, or one whose
 * write failed, shows upstream's list.
 */
import { readCalmFlag, writeCalmFlag } from "./calmHome.logic";

/** Whether the calm view is on. */
export const CALM_HOME_ENABLED_KEY = "t3code-fork.calm-home.enabled";
/** Whether "Other threads" is open; closed by default. */
export const CALM_HOME_OTHER_EXPANDED_KEY = "t3code-fork.calm-home.other-expanded";

export interface CalmHomeBackend {
  readonly getItemSync: (key: string) => string | null;
  readonly setItemSync: (key: string, value: string) => void;
}

export interface CalmHomeStore {
  readonly get: (key: string) => boolean;
  readonly set: (key: string, value: boolean) => void;
  readonly subscribe: (listener: () => void) => () => void;
}

export function createCalmHomeStore(backend: () => CalmHomeBackend): CalmHomeStore {
  const cache = new Map<string, boolean>();
  const listeners = new Set<() => void>();
  const read = (key: string): boolean => {
    try {
      return readCalmFlag(backend().getItemSync(key));
    } catch (cause) {
      console.warn("[fork calm-home] could not read a switch; reading it as off", { key, cause });
      return false;
    }
  };
  return {
    get: (key) => {
      const cached = cache.get(key);
      if (cached !== undefined) return cached;
      const value = read(key);
      cache.set(key, value);
      return value;
    },
    set: (key, value) => {
      try {
        backend().setItemSync(key, writeCalmFlag(value));
        cache.set(key, value);
      } catch (cause) {
        console.warn("[fork calm-home] could not save a switch", { key, cause });
        cache.set(key, read(key));
      }
      for (const listener of listeners) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };
}
