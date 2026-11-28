/**
 * Fork (HO5): "Handoff N" in place of upstream's "New session" divider. Rendered just before
 * upstream's fresh-session line in `UserMessageRow`, it hides that next sibling with CSS, so no
 * upstream line moves. Any other message: nothing rendered, nothing hidden.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { EraserIcon } from "lucide-react";

import type { TimelineRow } from "../../chat/timelineRowContext";
import { TimelineSystemDivider } from "../../chat/TimelineSystemDivider";

/** The server's handoff message id: `handoff:<thread>:<run>`, then optional `:loud` and `:retry1`. */
const HANDOFF_MESSAGE_PREFIX = "handoff:";
/** The handoff message's first line names its number in the thread, from 1 (server `handoffMessageText`). */
const HANDOFF_HEADER = /^\[T3 handoff ([1-9]\d{0,8})\]/;

type MessageRow = Extract<TimelineRow, { kind: "message" }>;

/**
 * This message's handoff number, or null when it is not a handoff's first message: a fresh-session
 * user message whose id is the server's handoff id for its thread and whose text starts with the
 * handoff header. Old or partial rows (no projected item, no thread id, no text) give null.
 */
export function handoffNumber(row: MessageRow | null | undefined): number | null {
  const item = row?.projectedItem?.item;
  if (item?.type !== "user_message" || item.freshContext !== true) return null;
  const threadId: unknown = item.threadId;
  const messageId: unknown = item.messageId;
  if (typeof threadId !== "string" || threadId === "" || typeof messageId !== "string") return null;
  const prefix = `${HANDOFF_MESSAGE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix) || messageId.length === prefix.length) return null;
  const text: unknown = row?.message?.text ?? item.text;
  const match = typeof text === "string" ? HANDOFF_HEADER.exec(text) : null;
  return match ? Number(match[1]) : null;
}

/** "Handoff N" for a handoff's first message, hiding the next sibling (upstream's divider). */
export function Label({ row }: { readonly row: MessageRow }) {
  const number = handoffNumber(row);
  if (number === null) return null;
  return (
    <div data-fork-handoff-divider="" className="[&+*]:hidden">
      <TimelineSystemDivider label={`Handoff ${number}`} icon={EraserIcon} />
    </div>
  );
}
