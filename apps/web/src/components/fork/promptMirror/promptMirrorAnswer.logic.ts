/**
 * Fork (prompt mirror): which secret and link cards of a parent's tasks the owner can
 * answer in the parent thread, and the task's own card to answer them with. The card is upstream's,
 * bound to the task's machine and thread, so the answer goes from this app straight to the machine
 * that asked; the parent's machine and its model never see it. Pure.
 */
import type { ThreadStructureVisibleTurnItem } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentId, MirrorEntry, ScopedThreadRef } from "@t3tools/contracts";

/** A card the owner answers: upstream shows neither kind in the parent. */
export type AnswerKind = "secret" | "pairing";

export interface AnswerHere {
  /** The task's thread, on the machine that asked. */
  readonly threadRef: ScopedThreadRef;
  readonly kind: AnswerKind;
  /** The card's turn item id in that thread. */
  readonly promptId: string;
}

/**
 * Where an open secret or link card is answered from this app: the task's thread on its machine,
 * when that machine is the parent's or one this app is connected to now. `null`: answered there.
 */
export function answerHere(
  entry: MirrorEntry,
  parent: ScopedThreadRef,
  connected: ReadonlyArray<EnvironmentId>,
): AnswerHere | null {
  if (entry.status !== "open" || entry.promptId === null) return null;
  if (entry.kind !== "secret" && entry.kind !== "pairing") return null;
  const environmentId = entry.machine === null ? parent.environmentId : entry.machine.environmentId;
  if (!connected.includes(environmentId)) return null;
  return {
    threadRef: { environmentId, threadId: entry.childThreadId },
    kind: entry.kind,
    promptId: entry.promptId,
  };
}

export type AnswerCardItem = ThreadStructureVisibleTurnItem & {
  readonly item: Extract<
    ThreadStructureVisibleTurnItem["item"],
    { readonly type: "secret_request" | "link_request" }
  >;
};

/**
 * The task's own card for a mirror card: the item with its id and kind, in any state (an answered
 * card shows its outcome until the mirror drops it). `null`: not in the thread as loaded.
 */
export function answerCardItem(
  items: ReadonlyArray<ThreadStructureVisibleTurnItem>,
  kind: AnswerKind,
  promptId: string,
): AnswerCardItem | null {
  const type = kind === "secret" ? "secret_request" : "link_request";
  for (const visible of items) {
    if (visible.item.id === promptId && visible.item.type === type) {
      return visible as AnswerCardItem;
    }
  }
  return null;
}
