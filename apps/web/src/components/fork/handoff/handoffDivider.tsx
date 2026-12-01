/**
 * Fork (HO5): a handoff shows as one gray line with its token estimate and a fold chevron.
 * Rendered first in upstream's `UserMessageRow`, it hides every later sibling with CSS so no
 * upstream line moves. Display only: stored items keep their full text.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ThreadStructure } from "@t3tools/client-runtime/state/models";
import type { OrchestrationV2ThreadProjection } from "@t3tools/contracts";
import { formatTokens } from "@t3tools/shared/usageFormat";
import { ChevronDownIcon, EraserIcon } from "lucide-react";
import { use, useLayoutEffect, useRef, useState } from "react";

import { cn } from "~/lib/utils";
import { useQuietThreadProjection } from "../../../state/entities";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { environmentThreadDetails } from "../../../state/threads";
import { findRevealRef } from "../../chat/markdownFindContext";
import { TimelineRowCtx, type TimelineRow } from "../../chat/timelineRowContext";
import { TimelineSystemDivider } from "../../chat/TimelineSystemDivider";

/** The server's handoff message id: `handoff:<thread>:<run>`, then optional `:loud` and `:retry1`. */
const HANDOFF_MESSAGE_PREFIX = "handoff:";
const HANDOFF_LOUD_SUFFIX = ":loud";
const HANDOFF_RETRY_SUFFIX = ":retry1";
/** The handoff message's first line names its number in the thread, from 1 (server `handoffMessageText`). */
const HANDOFF_HEADER = /^\[T3 handoff ([1-9]\d{0,8})\]/;
/** The write turn's prompt id: `handoff-write:<thread>:<run>`, then optional marks (server `handoffWriteIds`). */
const HANDOFF_WRITE_PREFIX = "handoff-write:";
const HANDOFF_ACCOUNT_SUFFIX = ":account";
const HANDOFF_FALLBACK_SUFFIX = ":fallback";
/** The line every write turn's prompt holds (server `handoffWriteText`). */
const HANDOFF_WRITE_LINE = "Start your reply with this line, alone: [T3 handoff notes]";
/** The first line of the old session's notes reply (server `HANDOFF_AGENT_MARKER`). */
const HANDOFF_NOTES_MARKER = "[T3 handoff notes]";
/** More than upstream's chain of restart continuations (3, `RestartContinuation.ts`) ever makes. */
const MAX_CONTINUATIONS = 8;

const utf8Encoder = new TextEncoder();

export type MessageRow = Extract<TimelineRow, { kind: "message" }>;

export interface HandoffFoldSection {
  readonly key: string;
  readonly title: string;
  readonly text: string;
}

/** Parses `handoff:<thread>:<run>[:loud][:retry1]` for `threadId`; null for any other id. */
function parseHandoffMessageId(threadId: string, messageId: string): string | null {
  const prefix = `${HANDOFF_MESSAGE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  if (rest.endsWith(HANDOFF_RETRY_SUFFIX)) rest = rest.slice(0, -HANDOFF_RETRY_SUFFIX.length);
  if (rest.endsWith(HANDOFF_LOUD_SUFFIX)) rest = rest.slice(0, -HANDOFF_LOUD_SUFFIX.length);
  return rest === "" ? null : rest;
}

/** Parses `handoff-write:<thread>:<run>[:account][:fallback][:loud]` for `threadId`; null for any other id. */
function parseHandoffWriteId(threadId: string, messageId: string): string | null {
  const prefix = `${HANDOFF_WRITE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  if (rest.endsWith(HANDOFF_LOUD_SUFFIX)) rest = rest.slice(0, -HANDOFF_LOUD_SUFFIX.length);
  if (rest.endsWith(HANDOFF_FALLBACK_SUFFIX)) rest = rest.slice(0, -HANDOFF_FALLBACK_SUFFIX.length);
  if (rest.endsWith(HANDOFF_ACCOUNT_SUFFIX)) rest = rest.slice(0, -HANDOFF_ACCOUNT_SUFFIX.length);
  return rest === "" ? null : rest;
}

/** Same ~4 UTF-8 bytes per token estimate upstream uses in `handoffBudget.ts`. */
function estimateHandoffTokens(text: string): number {
  if (text.trim() === "") return 0;
  return Math.ceil(utf8Encoder.encode(text).length / 4);
}

/** Clean token label for a handoff line, or null when 0 / unavailable. */
export function formatHandoffTokens(text: string): string | null {
  const tokens = estimateHandoffTokens(text);
  if (tokens <= 0) return null;
  return `~${formatTokens(tokens)} ${tokens === 1 ? "token" : "tokens"}`;
}

/** Short label shared by the collapsed gray line and the minimap hover preview. */
export function handoffLineSummary(text: string): string {
  const tokens = formatHandoffTokens(text);
  return tokens === null ? "Context handed off" : `Context handed off · ${tokens}`;
}

/** True when `text` starts with the `[T3 handoff notes]` marker line alone. */
export function isHandoffNotesText(text: unknown): text is string {
  if (typeof text !== "string") return false;
  const firstLine = text.trimStart().split(/\r?\n/, 1)[0]?.trim();
  return firstLine === HANDOFF_NOTES_MARKER;
}

/** The row's user message fields when it is a `user_message` projected item with valid ids and text. */
function userMessageFields(row: MessageRow | null | undefined): {
  readonly threadId: string;
  readonly messageId: string;
  readonly text: string;
  readonly freshContext: boolean;
} | null {
  const item = row?.projectedItem?.item;
  if (item?.type !== "user_message") return null;
  const threadId: unknown = item.threadId;
  const messageId: unknown = item.messageId;
  if (typeof threadId !== "string" || threadId === "" || typeof messageId !== "string") return null;
  const rawMessageText: unknown = row?.message?.text;
  const rawItemText: unknown = item.text;
  const text =
    typeof rawMessageText === "string" && rawMessageText !== ""
      ? rawMessageText
      : typeof rawItemText === "string"
        ? rawItemText
        : rawMessageText;
  return typeof text === "string"
    ? { threadId, messageId, text, freshContext: item.freshContext === true }
    : null;
}

/**
 * Details of a handoff's first message, or null when `row` is not one: a fresh-session user
 * message whose id is the server's handoff id for its thread and whose text starts with the
 * handoff header. Old or partial rows (no projected item, no thread id, no text) give null.
 */
export function handoffFirstMessage(row: MessageRow | null | undefined) {
  const message = userMessageFields(row);
  if (!message?.freshContext) return null;
  const sourceRunId = parseHandoffMessageId(message.threadId, message.messageId);
  if (sourceRunId === null) return null;
  const match = HANDOFF_HEADER.exec(message.text);
  return match
    ? {
        number: Number(match[1]),
        threadId: message.threadId,
        sourceRunId,
        messageId: message.messageId,
        text: message.text,
      }
    : null;
}

/** This message's handoff number, or null when it is not a handoff's first message. */
export function handoffNumber(row: MessageRow | null | undefined): number | null {
  return handoffFirstMessage(row)?.number ?? null;
}

/** The write turn's prompt: the server's write id for this thread and the write turn's line. */
export function isHandoffWrite(row: MessageRow | null | undefined): boolean {
  const message = userMessageFields(row);
  if (message === null) return false;
  return (
    parseHandoffWriteId(message.threadId, message.messageId) !== null &&
    message.text.includes(HANDOFF_WRITE_LINE)
  );
}

/** Walks `restartContinuationOfRunId` back to the first run of the chain, or null on a broken/looping chain. */
function runChainOrigin(runs: ThreadStructure["runs"], runId: string) {
  const start = runs.find((candidate) => candidate.id === runId);
  if (start === undefined) return undefined;
  const seen = new Set<string>([start.id]);
  let current = start;
  while (current.restartContinuationOfRunId !== undefined) {
    const prior = runs.find((candidate) => candidate.id === current.restartContinuationOfRunId);
    if (prior === undefined || seen.has(prior.id) || seen.size > MAX_CONTINUATIONS) {
      return null;
    }
    seen.add(prior.id);
    current = prior;
  }
  return current;
}

/**
 * Classifies `runId` in `projection` as a handoff write turn (`write`), a confirmed non-write turn
 * (`other`), or `unknown` when the projection or run is not loaded.
 */
export function resolveWriteTurnForRun(
  projection: ThreadStructure | null | undefined,
  runId: string | null | undefined,
):
  | { readonly kind: "write"; readonly threadId: string; readonly sourceRunId: string }
  | { readonly kind: "other" }
  | { readonly kind: "unknown" } {
  if (!projection || !runId) return { kind: "unknown" };
  const origin = runChainOrigin(projection.runs, runId);
  if (origin !== undefined) {
    if (origin === null) return { kind: "other" };
    const sourceRunId = parseHandoffWriteId(origin.threadId, origin.userMessageId);
    return sourceRunId !== null
      ? { kind: "write", threadId: origin.threadId, sourceRunId }
      : { kind: "other" };
  }
  const userItem = projection.visibleTurnItems.find(
    (entry) => entry.item.type === "user_message" && entry.item.runId === runId,
  )?.item;
  if (userItem?.type === "user_message") {
    const sourceRunId = parseHandoffWriteId(userItem.threadId, userItem.messageId);
    return sourceRunId !== null
      ? { kind: "write", threadId: userItem.threadId, sourceRunId }
      : { kind: "other" };
  }
  return { kind: "unknown" };
}

function readMessageText(
  projection: ThreadStructure,
  fullProjection: OrchestrationV2ThreadProjection | null | undefined,
  messageId: string,
  itemText?: string,
): string | null {
  const fromMessages = projection.messages.find((candidate) => candidate.id === messageId)?.text;
  if (typeof fromMessages === "string" && fromMessages !== "") return fromMessages;
  if (typeof itemText === "string" && itemText !== "") return itemText;
  const fromFullMessages = fullProjection?.messages.find(
    (candidate) => candidate.id === messageId,
  )?.text;
  if (typeof fromFullMessages === "string" && fromFullMessages !== "") return fromFullMessages;
  const fromFullItems = fullProjection?.visibleTurnItems.find(
    (entry) =>
      (entry.item.type === "user_message" || entry.item.type === "assistant_message") &&
      entry.item.messageId === messageId,
  )?.item;
  if (
    fromFullItems &&
    (fromFullItems.type === "user_message" || fromFullItems.type === "assistant_message") &&
    fromFullItems.text !== ""
  ) {
    return fromFullItems.text;
  }
  return null;
}

/** True when `projection`'s visible timeline already holds a fresh-session handoff message for `(threadId, sourceRunId)`. */
export function hasHandoffFirstMessage(
  projection: ThreadStructure | null | undefined,
  threadId: string,
  sourceRunId: string,
): boolean {
  if (!projection) return false;
  return projection.visibleTurnItems.some((entry) => {
    const item = entry.item;
    if (item.type !== "user_message" || item.freshContext !== true) return false;
    if (item.threadId !== threadId) return false;
    if (parseHandoffMessageId(threadId, item.messageId) !== sourceRunId) return false;
    const text = readMessageText(projection, null, item.messageId, item.text);
    return text !== null && HANDOFF_HEADER.test(text);
  });
}

/** Finds the write turn's prompt text for `(threadId, sourceRunId)` in `projection`, if present. */
export function findWriteRequestText(
  projection: ThreadStructure | null | undefined,
  fullProjection: OrchestrationV2ThreadProjection | null | undefined,
  threadId: string,
  sourceRunId: string,
): { readonly text: string; readonly runId: string | null } | null {
  if (!projection) return null;
  for (const entry of projection.visibleTurnItems) {
    const item = entry.item;
    if (item.type !== "user_message" || item.threadId !== threadId) continue;
    if (parseHandoffWriteId(threadId, item.messageId) !== sourceRunId) continue;
    const text = readMessageText(projection, fullProjection, item.messageId, item.text);
    if (text !== null && text.includes(HANDOFF_WRITE_LINE)) {
      return { text, runId: item.runId };
    }
  }
  return null;
}

/**
 * Finds the hidden companion items (request prompt and `[T3 handoff notes]` reply) that belong to
 * `handoff`. When a handoff was retried, only the first visible handoff message for that source
 * run attaches them so thread find never counts them twice.
 */
function findHandoffCompanionItems(
  projection: ThreadStructure | null | undefined,
  fullProjection: OrchestrationV2ThreadProjection | null | undefined,
  handoff: {
    readonly threadId: string;
    readonly sourceRunId: string;
    readonly messageId: string;
  },
): {
  readonly requestText: string | null;
  readonly notes: ReadonlyArray<{ readonly id: string; readonly text: string }>;
} {
  if (!projection) return { requestText: null, notes: [] };

  const firstOwner = projection.visibleTurnItems.find((entry) => {
    const item = entry.item;
    if (item.type !== "user_message" || item.freshContext !== true) return false;
    if (item.threadId !== handoff.threadId) return false;
    if (parseHandoffMessageId(handoff.threadId, item.messageId) !== handoff.sourceRunId)
      return false;
    const text = readMessageText(projection, fullProjection, item.messageId, item.text);
    return text !== null && HANDOFF_HEADER.test(text);
  });
  if (firstOwner?.item.type === "user_message" && firstOwner.item.messageId !== handoff.messageId) {
    return { requestText: null, notes: [] };
  }

  const request = findWriteRequestText(
    projection,
    fullProjection,
    handoff.threadId,
    handoff.sourceRunId,
  );
  const writeRunIds = new Set<string>();
  if (request?.runId) writeRunIds.add(request.runId);
  for (const candidate of projection.runs) {
    const origin = runChainOrigin(projection.runs, candidate.id);
    if (
      origin &&
      origin.threadId === handoff.threadId &&
      parseHandoffWriteId(handoff.threadId, origin.userMessageId) === handoff.sourceRunId
    ) {
      writeRunIds.add(candidate.id);
    }
  }

  const notes: Array<{ readonly id: string; readonly text: string }> = [];
  if (writeRunIds.size > 0) {
    for (const entry of projection.visibleTurnItems) {
      const item = entry.item;
      if (item.type !== "assistant_message" || item.runId === null || !writeRunIds.has(item.runId))
        continue;
      const text = readMessageText(projection, fullProjection, item.messageId);
      if (isHandoffNotesText(text)) notes.push({ id: item.messageId, text });
    }
  }
  return { requestText: request?.text ?? null, notes };
}

const FIND_TEXT = "[data-thread-find-text]";
const FIND_IGNORE = "data-thread-find-ignore";

/**
 * Keeps the text of the upstream elements this one hides with CSS out of thread find: find cannot
 * open a CSS-hidden element, so their matches would be counted and stepped to but never shown. Uses
 * upstream's own find opt-out attribute, kept on across re-renders and remounts under the row, and
 * removes only the attributes this effect added when unmounted.
 */
export function useHiddenSiblingsOutOfFind() {
  const ref = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- keeps upstream's hidden sibling DOM nodes marked out of find while mounted
  useLayoutEffect(() => {
    const own = ref.current;
    const row = own?.parentElement;
    if (!own || !row) return;
    const marked = new Set<Element>();
    const apply = () => {
      for (let next = own.nextElementSibling; next; next = next.nextElementSibling)
        for (const scope of [next, ...next.querySelectorAll(FIND_TEXT)])
          if (scope.matches(FIND_TEXT) && !scope.hasAttribute(FIND_IGNORE)) {
            scope.setAttribute(FIND_IGNORE, "");
            marked.add(scope);
          }
    };
    apply();
    const observer = new MutationObserver(apply);
    observer.observe(row, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      for (const scope of marked) scope.removeAttribute(FIND_IGNORE);
    };
  }, []);
  return ref;
}

/** Shared gray system line with chevron and single findable fold panel. */
export function HandoffFoldDivider({
  markerAttr,
  label,
  tokenLabel,
  showLabel,
  hideLabel,
  sections,
}: {
  readonly markerAttr: "line" | "notes";
  readonly label: string;
  readonly tokenLabel: string | null;
  readonly showLabel: string;
  readonly hideLabel: string;
  readonly sections: ReadonlyArray<HandoffFoldSection>;
}) {
  const ctx = use(TimelineRowCtx);
  const [open, setOpen] = useState(false);
  const ref = useHiddenSiblingsOutOfFind();
  // Find reads the DOM, so the closed text stays mounted but hidden while find is open, and a
  // match in it opens it (`beforematch` does not bubble, so the listener sits on the panel itself),
  // as upstream's folded automation prompts do. It is the row's only find copy.
  const revealRef = findRevealRef(() => setOpen(true));
  const mounted = open || ctx.findActive;
  const chevron = (
    <ChevronDownIcon
      aria-hidden="true"
      data-fork-handoff-chevron=""
      className={cn(
        "size-3 shrink-0 transition-transform",
        tokenLabel !== null && "ml-1",
        open && "rotate-180",
      )}
    />
  );
  return (
    <div
      ref={ref}
      data-fork-handoff-line={markerAttr === "line" ? "" : undefined}
      data-fork-handoff-notes-line={markerAttr === "notes" ? "" : undefined}
      className="[&~*]:hidden"
    >
      <TimelineSystemDivider
        label={label}
        detail={
          tokenLabel !== null ? (
            <>
              <span>{tokenLabel}</span>
              {chevron}
            </>
          ) : (
            chevron
          )
        }
        showDetailSeparator={tokenLabel !== null}
        icon={EraserIcon}
        actionLabel={open ? hideLabel : showLabel}
        onAction={() => setOpen((value) => !value)}
      />
      {mounted ? (
        <div
          ref={revealRef}
          hidden={!open}
          className="mx-auto max-h-96 max-w-3xl space-y-3 overflow-auto rounded-lg border border-border/70 px-3 py-2 text-xs whitespace-pre-wrap wrap-anywhere text-muted-foreground"
          data-thread-find-text="true"
        >
          {sections.length === 1
            ? sections[0]!.text
            : sections.map((section, index) => (
                <div
                  key={section.key}
                  className={cn(index > 0 && "border-t border-border/50 pt-2")}
                >
                  <div className="mb-1 text-2xs font-medium text-foreground/70">
                    {section.title}
                  </div>
                  <div>{section.text}</div>
                </div>
              ))}
        </div>
      ) : null}
    </div>
  );
}

/** The handoff's gray line, and its hidden request, notes reply, and handoff text once opened. */
function HandoffLine({
  handoff,
}: {
  readonly handoff: {
    readonly number: number;
    readonly threadId: string;
    readonly sourceRunId: string;
    readonly messageId: string;
    readonly text: string;
  };
}) {
  const ctx = use(TimelineRowCtx);
  const projection = useQuietThreadProjection(ctx.threadRef)?.projection ?? null;
  const fullProjection =
    ctx.threadRef !== null
      ? (appAtomRegistry.get(environmentThreadDetails.threadAtom(ctx.threadRef))?.projection ??
        null)
      : null;
  const companions = findHandoffCompanionItems(projection, fullProjection, handoff);
  const sections: HandoffFoldSection[] = [
    ...(companions.requestText !== null
      ? [{ key: "request", title: "Handoff request", text: companions.requestText }]
      : []),
    ...companions.notes.map((note) => ({
      key: `notes:${note.id}`,
      title: "Handoff notes",
      text: note.text,
    })),
    { key: `handoff:${handoff.messageId}`, title: `Handoff ${handoff.number}`, text: handoff.text },
  ];
  return (
    <HandoffFoldDivider
      markerAttr="line"
      label="Context handed off"
      tokenLabel={formatHandoffTokens(handoff.text)}
      showLabel="Show what was handed off"
      hideLabel="Hide the handoff"
      sections={sections}
    />
  );
}

/** The write turn's prompt: nothing seen and nothing found here (folded into the handoff line). */
function HandoffWrite() {
  const ref = useHiddenSiblingsOutOfFind();
  return <div ref={ref} data-fork-handoff-write="" className="[&~*]:hidden" />;
}

/** The handoff's line for its first message; nothing for the write turn's prompt; else nothing. */
export function Label({ row }: { readonly row: MessageRow }) {
  const handoff = handoffFirstMessage(row);
  if (handoff !== null) return <HandoffLine handoff={handoff} />;
  if (isHandoffWrite(row)) return <HandoffWrite />;
  return null;
}
