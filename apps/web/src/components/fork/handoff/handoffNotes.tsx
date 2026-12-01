/**
 * Fork: hides a handoff write turn's `[T3 handoff notes]` assistant reply (and its meta row) once
 * the handoff's first message is in the thread, or shows it as one gray line before then, and
 * relabels/drops handoff turns in the timeline minimap. Display only: stored items keep their full
 * text.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { use } from "react";

import { useAssistantMessageText, useQuietThreadProjection } from "../../../state/entities";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { environmentThreadDetails } from "../../../state/threads";
import type { ChatMessage } from "../../../types";
import type { TimelineMinimapItem } from "../../chat/timelineMinimapItems";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import {
  findWriteRequestText,
  formatHandoffTokens,
  HandoffFoldDivider,
  handoffFirstMessage,
  handoffLineSummary,
  hasHandoffFirstMessage,
  isHandoffNotesText,
  isHandoffWrite,
  type HandoffFoldSection,
  type MessageRow,
  resolveWriteTurnForRun,
  useHiddenSiblingsOutOfFind,
} from "./handoffDivider";

/** Completely hides the notes reply once its handoff's first message is in the thread. */
function HandoffNotesHidden() {
  const ref = useHiddenSiblingsOutOfFind();
  return <div ref={ref} data-fork-handoff-notes-hidden="" className="[&~*]:hidden" />;
}

/** Inner component mounted only when an assistant message starts with `[T3 handoff notes]`. */
function HandoffNotesMatched({ row, text }: { readonly row: MessageRow; readonly text: string }) {
  const ctx = use(TimelineRowCtx);
  const projection = useQuietThreadProjection(ctx.threadRef)?.projection ?? null;
  const runId = row.projectedItem?.item.runId ?? row.message.runId;
  const writeTurn = resolveWriteTurnForRun(projection, runId);
  if (writeTurn.kind === "other") return null;
  if (
    writeTurn.kind === "write" &&
    hasHandoffFirstMessage(projection, writeTurn.threadId, writeTurn.sourceRunId)
  ) {
    return <HandoffNotesHidden />;
  }
  const fullProjection =
    ctx.threadRef !== null
      ? (appAtomRegistry.get(environmentThreadDetails.threadAtom(ctx.threadRef))?.projection ??
        null)
      : null;
  const request =
    writeTurn.kind === "write"
      ? findWriteRequestText(projection, fullProjection, writeTurn.threadId, writeTurn.sourceRunId)
      : null;
  const sections: HandoffFoldSection[] = [
    ...(request !== null ? [{ key: "request", title: "Handoff request", text: request.text }] : []),
    { key: `notes:${row.message.id}`, title: "Handoff notes", text },
  ];
  return (
    <HandoffFoldDivider
      markerAttr="notes"
      label="Handoff notes"
      tokenLabel={formatHandoffTokens(text)}
      showLabel="Show handoff notes"
      hideLabel="Hide handoff notes"
      sections={sections}
    />
  );
}

/** First child in `AssistantTimelineRow`: hides or folds a write turn's notes reply; else nothing. */
export function Line({ row }: { readonly row: MessageRow }) {
  const ctx = use(TimelineRowCtx);
  const liveText = useAssistantMessageText(
    row.message.streaming ? ctx.threadRef : null,
    row.projectedItem?.item.id,
  );
  const text = liveText ?? row.message.text;
  if (!isHandoffNotesText(text)) return null;
  return <HandoffNotesMatched row={row} text={text} />;
}

/** Inner component mounted only when an assistant meta row's message starts with `[T3 handoff notes]`. */
function HandoffNotesMetaMatched({ message }: { readonly message: ChatMessage }) {
  const ctx = use(TimelineRowCtx);
  const projection = useQuietThreadProjection(ctx.threadRef)?.projection ?? null;
  const writeTurn = resolveWriteTurnForRun(projection, message.runId);
  if (writeTurn.kind === "other") return null;
  return <div data-fork-handoff-notes-meta="" className="[&~*]:hidden" />;
}

/** First child in `AssistantMetaTimelineRow`: hides the meta bar of a handoff notes reply; else nothing. */
export function Meta({ message }: { readonly message: ChatMessage }) {
  if (!isHandoffNotesText(message.text)) return null;
  return <HandoffNotesMetaMatched message={message} />;
}

/**
 * Called right after `deriveTimelineMinimapItems` pushes a user turn's item: drops the write
 * turn's prompt (and its notes reply), and replaces a handoff's first message with its short label.
 */
export function forkHandoffMinimapItem(items: TimelineMinimapItem[], row: MessageRow): void {
  if (items.length === 0) return;
  if (isHandoffWrite(row)) {
    items.pop();
    return;
  }
  const handoff = handoffFirstMessage(row);
  if (handoff !== null) {
    const last = items.at(-1);
    if (last !== undefined) {
      items[items.length - 1] = { ...last, userText: handoffLineSummary(handoff.text) };
    }
  }
}
