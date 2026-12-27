/** Fork (assistant panel): which assistant the corner of a thread shows. */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey, scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";

import { forkAssistantHomeAtom, forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";

/** The one assistant every device shows; null when it is off or not made yet. */
export function useShownAssistant(): ScopedThreadRef | null {
  const { shown } = useAtomValue(forkAssistantHomeAtom);
  const roles = useAtomValue(forkThreadRolesAtom);
  const threadId = shown === null ? null : (roles.get(shown)?.assistant ?? null);
  return shown === null || threadId === null ? null : scopeThreadRef(shown, threadId);
}

/** The assistant the corner of this thread shows; none on its own page. */
export function useCornerAssistant(threadRef: ScopedThreadRef | null): ScopedThreadRef | null {
  const assistantRef = useShownAssistant();
  if (threadRef === null || assistantRef === null) return null;
  return scopedThreadKey(threadRef) === scopedThreadKey(assistantRef) ? null : assistantRef;
}
