/** Fork (assistant panel): the ref the panel's composer puts its handle in, which says when it does. */
import type { ComposerHandleRef } from "../../../composerHandleContext";

export type ComposerSlot = ComposerHandleRef & {
  readonly subscribe: (listener: () => void) => () => void;
};

export function createComposerSlot(): ComposerSlot {
  const listeners = new Set<() => void>();
  let handle: ComposerHandleRef["current"] = null;
  return {
    get current() {
      return handle;
    },
    set current(next) {
      handle = next;
      for (const listener of listeners) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
