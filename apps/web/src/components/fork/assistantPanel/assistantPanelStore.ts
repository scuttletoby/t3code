/**
 * Fork (assistant panel): whether the assistant's panel is open in this window, and whether this
 * device likes it big. Open is not kept: a reload starts closed. The typed text is the assistant
 * thread's own composer draft, which is kept already.
 */
import { parseScopedThreadKey, scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

import { rightPanelHostRef, useRightPanelStore } from "../../../rightPanelStore";

interface AssistantPanelState {
  readonly open: boolean;
  /** Opens over the thread at full size, where there is a choice. */
  readonly big: boolean;
  /** The first message the person had not seen when they opened: the "New" line goes above it. */
  readonly newFrom: string | null;
  readonly show: (newFrom: string | null) => void;
  readonly close: () => void;
  readonly setBig: (big: boolean) => void;
}

export const useAssistantPanelStore = create<AssistantPanelState>()(
  persist(
    (set) => ({
      open: false,
      big: false,
      newFrom: null,
      show: (newFrom) => set({ open: true, newFrom }),
      // The line stays while the panel leaves, so no text moves; the next open sets it anew.
      close: () => set({ open: false }),
      setBig: (big) => set({ big }),
    }),
    {
      name: "t3code:fork:assistant-panel:v1",
      storage: createJSONStorage(() => localStorage),
      partialize: ({ big }) => ({ big }),
      // Only a real yes counts, so an old or broken value means the normal size.
      merge: (stored, current) => ({
        ...current,
        big:
          typeof stored === "object" && stored !== null && "big" in stored && stored.big === true,
      }),
    },
  ),
);

/** Panel opens that raised the "a person did this" count without a person. */
const pageOpens = new Map<string, number>();

/**
 * A page an agent drives opened a popup, and the panel store counts every browser open as the
 * person's. Called right before that open, so it does not close the assistant.
 */
export function markPageOpenedPanel(threadRef: ScopedThreadRef): void {
  const key = scopedThreadKey(rightPanelHostRef(threadRef));
  pageOpens.set(key, (pageOpens.get(key) ?? 0) + 1);
}

/** How often a person opened, picked or closed something in the right panel of the thread `key`. */
export function personPanelActions(key: string): number {
  const threadRef = parseScopedThreadKey(key);
  if (threadRef === null) return 0;
  const all = useRightPanelStore.getState().getUserActionRevision(threadRef);
  return all - (pageOpens.get(key) ?? 0);
}
