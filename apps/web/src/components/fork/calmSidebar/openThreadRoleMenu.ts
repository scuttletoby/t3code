/**
 * Fork (fork issue 3308): the Role picks alone, as a right-click menu of a thread row that has no
 * thread menu of its own (an orchestrator's pinned sub-orchestrators and gardener).
 */
import { threadRoleMenuItems } from "@t3tools/client-runtime/state/thread-roles";
import type { ContextMenuSource, ScopedThreadRef } from "@t3tools/contracts";

import { readLocalApi } from "../../../localApi";
import { readThreadRoleMenuState, runIfThreadRoleMenuAction } from "./threadRoleMenu";

export async function openThreadRoleMenu(
  threadRef: ScopedThreadRef,
  position: { readonly x: number; readonly y: number },
  source?: ContextMenuSource,
): Promise<void> {
  const picks = threadRoleMenuItems(readThreadRoleMenuState(threadRef))[0]?.children;
  if (picks === undefined) return;
  const picked = await readLocalApi()?.contextMenu.show(picks, position, source);
  if (picked != null) runIfThreadRoleMenuAction(threadRef, picked);
}
