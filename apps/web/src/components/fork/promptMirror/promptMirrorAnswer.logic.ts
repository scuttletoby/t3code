/**
 * Fork (prompt mirror): which cards the owner answers in the thread they read, bound to the asking
 * machine and thread so the answer goes straight there: a task's secret and link cards, and any
 * card of the prompt index (upstream shows those nowhere here). Pure.
 */
import type { ThreadStructureVisibleTurnItem } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { MirrorEntry } from "@t3tools/contracts/settings";

/**
 * A card the owner answers here; a question is answered by opening its thread, a step (one only a
 * person at that machine can take) is marked done.
 */
export type AnswerKind = "secret" | "pairing" | "approval" | "question" | "step";

export interface AnswerHere {
  /** The task's thread, on the machine that asked. */
  readonly threadRef: ScopedThreadRef;
  readonly kind: AnswerKind;
  /** The card's turn item id in that thread. */
  readonly promptId: string;
}

/**
 * Where an open card is answered from this app: the asking thread on its machine, when that
 * machine is the parent's or one this app is connected to now. A task's question or approval is
 * left to upstream's cards; a card last seen on an offline machine is not answered. `null`:
 * answered there.
 */
export function answerHere(
  entry: MirrorEntry,
  parent: ScopedThreadRef,
  connected: ReadonlyArray<EnvironmentId>,
): AnswerHere | null {
  if (entry.status !== "open" || entry.promptId === null || entry.kind === null) return null;
  if (entry.taskId !== null && entry.kind !== "secret" && entry.kind !== "pairing") return null;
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
  kind: "secret" | "pairing",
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
