/**
 * Fork: hides a handoff write turn's `[T3 handoff notes]` assistant reply (and its meta row) once
 * the handoff's first message is in the thread, or shows it as one gray line before then, and
 * relabels/drops handoff turns in the timeline minimap. Display only: stored items keep their full
 * text.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { use } from "react";

import { useAssistantMessageText, useQuietThreadProjection } from "../../../state/entities";
import type { ChatMessage } from "../../../types";
import type { TimelineMinimapItem } from "../../chat/timelineMinimapItems";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import { slotFillerLine, slotFillerLineText } from "../slotFiller/slotFillerLine";
import {
  findHandoffOwnerRowId,
  findWriteRequestText,
  formatHandoffTokens,
  HandoffFoldDivider,
  handoffFirstMessage,
  handoffLineSummary,
  isHandoffNotesText,
  isHandoffWrite,
  makeFullProjectionReader,
  type HandoffFoldSection,
  type MessageRow,
  parseHandoffMessageId,
  resolveWriteTurnForRun,
  useHiddenSiblingsOutOfFind,
  useRedirectFindToOwner,
} from "./handoffDivider";

/** Completely hides the notes reply once its handoff's first message is in the thread. */
function HandoffNotesHidden({
  rowId,
  ownerId,
}: {
  readonly rowId: string;
  readonly ownerId: string;
}) {
  const ref = useHiddenSiblingsOutOfFind();
  useRedirectFindToOwner(rowId, ownerId);
  return <div ref={ref} data-fork-handoff-notes-hidden="" className="[&~*]:hidden" />;
}

/** Inner component mounted only when an assistant message starts with `[T3 handoff notes]`. */
function HandoffNotesMatched({ row, text }: { readonly row: MessageRow; readonly text: string }) {
  const ctx = use(TimelineRowCtx);
  const projection = useQuietThreadProjection(ctx.threadRef)?.projection ?? null;
  const runId = row.projectedItem?.item.runId ?? row.message.runId;
  const writeTurn = resolveWriteTurnForRun(projection, runId);
  if (writeTurn.kind !== "write") return null;
  const handoffOwnerId = findHandoffOwnerRowId(
    projection,
    writeTurn.threadId,
    writeTurn.sourceRunId,
  );
  if (handoffOwnerId !== null) {
    return <HandoffNotesHidden rowId={row.id} ownerId={handoffOwnerId} />;
  }
  const readFullProjection = makeFullProjectionReader(ctx.threadRef);
  const request = findWriteRequestText(
    projection,
    readFullProjection,
    writeTurn.threadId,
    writeTurn.sourceRunId,
  );
  const sections: HandoffFoldSection[] = [
    ...(request !== null
      ? [{ key: "request", rowId: request.id, title: "Handoff request", text: request.text }]
      : []),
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

/** First child in `AssistantTimelineRow`: hides or folds a confirmed write turn's notes reply; else nothing. */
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
  if (writeTurn.kind !== "write") return null;
  return <div data-fork-handoff-notes-meta="" className="[&~*]:hidden" />;
}

/** First child in `AssistantMetaTimelineRow`: hides the meta bar of a confirmed write turn's notes reply; else nothing. */
export function Meta({ message }: { readonly message: ChatMessage }) {
  if (!isHandoffNotesText(message.text)) return null;
  return <HandoffNotesMetaMatched message={message} />;
}

/**
 * Called right after `deriveTimelineMinimapItems` pushes a user turn's item: drops the write
 * turn's prompt (and its notes reply), replaces a handoff's first message with its short label,
 * and collapses an identical retry into that single minimap item.
 */
export function forkHandoffMinimapItem(items: TimelineMinimapItem[], row: MessageRow): void {
  if (items.length === 0) return;
  // Fork: a slot filler message previews as its gray line.
  const filler = slotFillerLine(row);
  if (filler !== null) {
    const last = items.at(-1)!;
    items[items.length - 1] = { ...last, userText: slotFillerLineText(filler) };
    return;
  }
  if (isHandoffWrite(row)) {
    items.pop();
    return;
  }
  const handoff = handoffFirstMessage(row);
  if (handoff !== null) {
    const last = items.at(-1);
    if (last === undefined) return;
    const summary = handoffLineSummary(handoff.text);
    const previous = items.at(-2);
    if (
      previous !== undefined &&
      parseHandoffMessageId(handoff.threadId, previous.id) === handoff.sourceRunId &&
      previous.userText === summary
    ) {
      items.pop();
      if (last.assistantText !== null) {
        items[items.length - 1] = { ...previous, assistantText: last.assistantText };
      }
      return;
    }
    items[items.length - 1] = { ...last, userText: summary };
  }
}
