/**
 * Fork (assistant panel): the closed panel keeps the assistant's chat mounted, and a chat out of
 * sight reads no messages. The visit tracker sees no thread there until the panel opens.
 */
import { useAtomSet } from "@effect/atom-react";
import { threadKey } from "@t3tools/client-runtime/state/entities";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Atom from "effect/reactivity/Atom";
import { useLayoutEffect } from "react";

const closedPanelThreadAtom = Atom.make<string | null>(null).pipe(
  Atom.keepAlive,
  Atom.withLabel("fork-assistant-closed-panel-thread"),
);

/** The visit tracker's shells, without the one the closed panel holds. */
export function forkSeenShells<Shell>(shellAtom: (key: string) => Atom.Atom<Shell | null>): {
  // Optional, so that it may follow upstream's own entry.
  readonly threadShellAtom?: (ref: ScopedThreadRef) => Atom.Atom<Shell | null>;
} {
  const seen = Atom.family((key: string) =>
    Atom.make((get) => (get(closedPanelThreadAtom) === key ? null : get(shellAtom(key)))).pipe(
      Atom.withLabel(`fork-seen-thread-shell:${key}`),
    ),
  );
  return { threadShellAtom: (ref: ScopedThreadRef) => seen(threadKey(ref)) };
}

/** Says that the panel holds this thread's chat out of sight; null while it shows it, or has none. */
export function useClosedPanelThread(threadRef: ScopedThreadRef | null) {
  const setClosed = useAtomSet(closedPanelThreadAtom);
  const key = threadRef === null ? null : threadKey(threadRef);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- tells the visit tracker, which runs outside React, before it sees the chat this commit mounts
  useLayoutEffect(() => {
    setClosed(key);
    return () => setClosed(null);
  }, [key, setClosed]);
}
