/** Fork (assistant panel): which assistant the corner of a thread shows. */
import { useAtomValue } from "@effect/atom-react";
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts";

import { forkAssistantHomeAtom, forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";

/** The one assistant every device shows, unless this is its own thread; null when it is off. */
export function useCornerAssistant(threadRef: ScopedThreadRef | null): ScopedThreadRef | null {
  const { shown } = useAtomValue(forkAssistantHomeAtom);
  const roles = useAtomValue(forkThreadRolesAtom);
  const threadId = shown === null ? null : (roles.get(shown)?.assistant ?? null);
  if (threadRef === null || shown === null || threadId === null) return null;
  if (threadRef.environmentId === shown && threadRef.threadId === threadId) return null;
  return scopeThreadRef(shown, threadId);
}
