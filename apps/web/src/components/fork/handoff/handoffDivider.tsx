/**
 * Fork (HO5): a handoff shows as one gray line with its token estimate and a fold chevron.
 * Rendered first in upstream's `UserMessageRow`, it hides every later sibling with CSS so no
 * upstream line moves. Display only: stored items keep their full text.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { LegendListRef } from "@legendapp/list/react";
import type { ThreadStructure } from "@t3tools/client-runtime/state/models";
import type { OrchestrationV2ThreadProjection } from "@t3tools/contracts";
import { formatTokens } from "@t3tools/shared/usageFormat";
import {
  ChevronDownIcon,
  EraserIcon,
  LayersIcon,
  TriangleAlertIcon,
  type LucideIcon,
} from "lucide-react";
import { use, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";

import { cn } from "~/lib/utils";
import { useQuietThreadProjection } from "../../../state/entities";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { environmentThreadDetails } from "../../../state/threads";
import { findRevealRef } from "../../chat/markdownFindContext";
import { ThreadFindTimelineContext } from "../../chat/ThreadFindProvider";
import { TimelineRowCtx, type TimelineRow } from "../../chat/timelineRowContext";
import { TimelineSystemDivider } from "../../chat/TimelineSystemDivider";
import { slotFillerLine, type SlotFillerLine } from "../slotFiller/slotFillerLine";

/** The server's handoff message id: `handoff:<thread>:<run>`, then optional `:loud` and `:retry1`. */
const HANDOFF_MESSAGE_PREFIX = "handoff:";
const HANDOFF_LOUD_SUFFIX = ":loud";
const HANDOFF_TURN_SUFFIX = ":turn";
const HANDOFF_RETRY_SUFFIX = ":retry1";
/** The handoff message's first line names its number in the thread, from 1 (server `handoffMessageText`). */
const HANDOFF_HEADER = /^\[T3 handoff ([1-9]\d{0,8})\]/;
/** The write turn's prompt id: `handoff-write:<thread>:<run>`, then optional marks (server `handoffWriteIds`). */
const HANDOFF_WRITE_PREFIX = "handoff-write:";
const HANDOFF_ACCOUNT_SUFFIX = ":account";
const HANDOFF_FALLBACK_SUFFIX = ":fallback";
const HANDOFF_RESEND_MARK = ":resend";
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
  /** Original timeline row id when this section was relocated from another row (for thread find). */
  readonly rowId?: string;
}

/** Parses `handoff:<thread>:<run>[:turn][:loud][:retry1]` for `threadId`; null for any other id. */
export function parseHandoffMessageId(threadId: string, messageId: string): string | null {
  const prefix = `${HANDOFF_MESSAGE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  for (const suffix of [HANDOFF_RETRY_SUFFIX, HANDOFF_LOUD_SUFFIX, HANDOFF_TURN_SUFFIX]) {
    if (rest.endsWith(suffix)) rest = rest.slice(0, -suffix.length);
  }
  return rest === "" ? null : rest;
}

/** Parses `handoff-write:<thread>:<run>[:resend][:account][:fallback][:loud]` for `threadId`; null for any other id. */
function parseHandoffWriteId(threadId: string, messageId: string): string | null {
  const prefix = `${HANDOFF_WRITE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  if (rest.endsWith(HANDOFF_LOUD_SUFFIX)) rest = rest.slice(0, -HANDOFF_LOUD_SUFFIX.length);
  if (rest.endsWith(HANDOFF_FALLBACK_SUFFIX)) rest = rest.slice(0, -HANDOFF_FALLBACK_SUFFIX.length);
  if (rest.endsWith(HANDOFF_ACCOUNT_SUFFIX)) rest = rest.slice(0, -HANDOFF_ACCOUNT_SUFFIX.length);
  if (rest.endsWith(HANDOFF_RESEND_MARK)) rest = rest.slice(0, -HANDOFF_RESEND_MARK.length);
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

type WriteTurnClassification =
  | { readonly kind: "write"; readonly threadId: string; readonly sourceRunId: string }
  | { readonly kind: "other" };

interface WriteCandidate {
  readonly id: string;
  readonly runId: string | null;
  readonly itemText: string | undefined;
}

interface ProjectionHandoffIndex {
  readonly messagesById: ReadonlyMap<string, string>;
  readonly writeTurnByRunId: ReadonlyMap<string, WriteTurnClassification>;
  readonly writeRunIdsByKey: ReadonlyMap<string, ReadonlySet<string>>;
  readonly writeCandidatesByKey: ReadonlyMap<string, ReadonlyArray<WriteCandidate>>;
  readonly firstHandoffByKey: ReadonlyMap<
    string,
    { readonly messageId: string; readonly text: string }
  >;
  readonly duplicateRetryIdsByKey: ReadonlyMap<string, ReadonlySet<string>>;
  readonly assistantMessageIdsByRunId: ReadonlyMap<string, ReadonlyArray<string>>;
}

const handoffIndexCache = new WeakMap<ThreadStructure, ProjectionHandoffIndex>();

const handoffKey = (threadId: string, sourceRunId: string) => `${threadId}\0${sourceRunId}`;

/** Walks `restartContinuationOfRunId` back to the first run of the chain via indexed lookup. */
function runChainOrigin(
  runsById: ReadonlyMap<string, ThreadStructure["runs"][number]>,
  runId: string,
) {
  const start = runsById.get(runId);
  if (start === undefined) return undefined;
  const seen = new Set<string>([start.id]);
  let current = start;
  while (current.restartContinuationOfRunId !== undefined) {
    const prior = runsById.get(current.restartContinuationOfRunId);
    if (prior === undefined || seen.has(prior.id) || seen.size > MAX_CONTINUATIONS) {
      return null;
    }
    seen.add(prior.id);
    current = prior;
  }
  return current;
}

/** Indexes runs, write-turn classifications, first handoff owners, and companion items once per projection. */
function getProjectionHandoffIndex(projection: ThreadStructure): ProjectionHandoffIndex {
  const cached = handoffIndexCache.get(projection);
  if (cached !== undefined) return cached;

  const messagesById = new Map<string, string>();
  for (const message of projection.messages) {
    if (typeof message.text === "string" && message.text !== "") {
      messagesById.set(message.id, message.text);
    }
  }

  const runsById = new Map<string, ThreadStructure["runs"][number]>();
  for (const run of projection.runs) {
    runsById.set(run.id, run);
  }

  const writeTurnByRunId = new Map<string, WriteTurnClassification>();
  const writeRunIdsByKey = new Map<string, Set<string>>();
  for (const run of projection.runs) {
    const origin = runChainOrigin(runsById, run.id);
    if (origin === null) {
      writeTurnByRunId.set(run.id, { kind: "other" });
      continue;
    }
    if (origin === undefined) continue;
    const sourceRunId = parseHandoffWriteId(origin.threadId, origin.userMessageId);
    if (sourceRunId !== null) {
      writeTurnByRunId.set(run.id, { kind: "write", threadId: origin.threadId, sourceRunId });
      const key = handoffKey(origin.threadId, sourceRunId);
      let runIds = writeRunIdsByKey.get(key);
      if (runIds === undefined) {
        runIds = new Set();
        writeRunIdsByKey.set(key, runIds);
      }
      runIds.add(run.id);
    } else {
      writeTurnByRunId.set(run.id, { kind: "other" });
    }
  }

  const writeCandidatesByKey = new Map<string, WriteCandidate[]>();
  const firstHandoffByKey = new Map<
    string,
    { readonly messageId: string; readonly text: string }
  >();
  const duplicateRetryIdsByKey = new Map<string, Set<string>>();
  const assistantMessageIdsByRunId = new Map<string, string[]>();

  for (const entry of projection.visibleTurnItems) {
    const item = entry.item;
    if (item.type === "user_message") {
      const writeSourceRunId = parseHandoffWriteId(item.threadId, item.messageId);
      if (item.runId !== null && !writeTurnByRunId.has(item.runId)) {
        writeTurnByRunId.set(
          item.runId,
          writeSourceRunId !== null
            ? { kind: "write", threadId: item.threadId, sourceRunId: writeSourceRunId }
            : { kind: "other" },
        );
      }
      if (writeSourceRunId !== null) {
        const key = handoffKey(item.threadId, writeSourceRunId);
        let candidates = writeCandidatesByKey.get(key);
        if (candidates === undefined) {
          candidates = [];
          writeCandidatesByKey.set(key, candidates);
        }
        candidates.push({ id: item.messageId, runId: item.runId, itemText: item.text });
      }
      if (item.freshContext === true) {
        const handoffSourceRunId = parseHandoffMessageId(item.threadId, item.messageId);
        if (handoffSourceRunId !== null) {
          const key = handoffKey(item.threadId, handoffSourceRunId);
          const text =
            messagesById.get(item.messageId) ??
            (typeof item.text === "string" && item.text !== "" ? item.text : null);
          if (text !== null && HANDOFF_HEADER.test(text)) {
            const firstOwner = firstHandoffByKey.get(key);
            if (firstOwner === undefined) {
              firstHandoffByKey.set(key, { messageId: item.messageId, text });
            } else if (firstOwner.messageId !== item.messageId && firstOwner.text === text) {
              let retries = duplicateRetryIdsByKey.get(key);
              if (retries === undefined) {
                retries = new Set();
                duplicateRetryIdsByKey.set(key, retries);
              }
              retries.add(item.messageId);
            }
          }
        }
      }
    } else if (item.type === "assistant_message" && item.runId !== null) {
      let ids = assistantMessageIdsByRunId.get(item.runId);
      if (ids === undefined) {
        ids = [];
        assistantMessageIdsByRunId.set(item.runId, ids);
      }
      ids.push(item.messageId);
    }
  }

  const index: ProjectionHandoffIndex = {
    messagesById,
    writeTurnByRunId,
    writeRunIdsByKey,
    writeCandidatesByKey,
    firstHandoffByKey,
    duplicateRetryIdsByKey,
    assistantMessageIdsByRunId,
  };
  handoffIndexCache.set(projection, index);
  return index;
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
  return getProjectionHandoffIndex(projection).writeTurnByRunId.get(runId) ?? { kind: "unknown" };
}

function readMessageText(
  index: ProjectionHandoffIndex,
  readFullProjection: () => OrchestrationV2ThreadProjection | null | undefined,
  messageId: string,
  itemText?: string,
): string | null {
  const fromMessages = index.messagesById.get(messageId);
  if (fromMessages !== undefined) return fromMessages;
  if (typeof itemText === "string" && itemText !== "") return itemText;
  const fullProjection = readFullProjection();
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

/** Returns the first visible fresh-session handoff message id for `(threadId, sourceRunId)`, or null. */
export function findHandoffOwnerRowId(
  projection: ThreadStructure | null | undefined,
  threadId: string,
  sourceRunId: string,
): string | null {
  if (!projection) return null;
  return (
    getProjectionHandoffIndex(projection).firstHandoffByKey.get(handoffKey(threadId, sourceRunId))
      ?.messageId ?? null
  );
}

/**
 * Resolves the visible fold owner for a hidden write-turn prompt: the first handoff row when
 * present, else the first `[T3 handoff notes]` reply of that write turn (orphan fold), else null.
 */
function findWriteOwnerRowId(
  projection: ThreadStructure | null | undefined,
  readFullProjection: () => OrchestrationV2ThreadProjection | null | undefined,
  threadId: string,
  sourceRunId: string,
  rowId: string,
): string | null {
  if (!projection) return null;
  const index = getProjectionHandoffIndex(projection);
  const key = handoffKey(threadId, sourceRunId);
  const firstHandoff = index.firstHandoffByKey.get(key);
  if (firstHandoff !== undefined && firstHandoff.messageId !== rowId) {
    return firstHandoff.messageId;
  }
  const writeRunIds = new Set<string>(index.writeRunIdsByKey.get(key));
  for (const candidate of index.writeCandidatesByKey.get(key) ?? []) {
    if (candidate.id === rowId && candidate.runId !== null) writeRunIds.add(candidate.runId);
  }
  for (const runId of writeRunIds) {
    const messageIds = index.assistantMessageIdsByRunId.get(runId);
    if (messageIds === undefined) continue;
    for (const messageId of messageIds) {
      if (messageId === rowId) continue;
      const text = readMessageText(index, readFullProjection, messageId);
      if (isHandoffNotesText(text)) return messageId;
    }
  }
  return null;
}

/** Finds the write turn's prompt id and text for `(threadId, sourceRunId)` in `projection`, if present. */
export function findWriteRequestText(
  projection: ThreadStructure | null | undefined,
  readFullProjection: () => OrchestrationV2ThreadProjection | null | undefined,
  threadId: string,
  sourceRunId: string,
): { readonly id: string; readonly text: string; readonly runId: string | null } | null {
  if (!projection) return null;
  const index = getProjectionHandoffIndex(projection);
  const candidates = index.writeCandidatesByKey.get(handoffKey(threadId, sourceRunId));
  if (candidates === undefined) return null;
  for (const candidate of candidates) {
    const text = readMessageText(index, readFullProjection, candidate.id, candidate.itemText);
    if (text !== null && text.includes(HANDOFF_WRITE_LINE)) {
      return { id: candidate.id, text, runId: candidate.runId };
    }
  }
  return null;
}

/**
 * Finds the hidden companion items (request prompt and `[T3 handoff notes]` reply) that belong to
 * `handoff`. Only the first visible handoff message for that source run owns them.
 */
function findHandoffCompanionItems(
  projection: ThreadStructure | null | undefined,
  readFullProjection: () => OrchestrationV2ThreadProjection | null | undefined,
  handoff: {
    readonly threadId: string;
    readonly sourceRunId: string;
    readonly messageId: string;
  },
): {
  readonly request: { readonly id: string; readonly text: string } | null;
  readonly notes: ReadonlyArray<{ readonly id: string; readonly text: string }>;
} {
  if (!projection) return { request: null, notes: [] };
  const index = getProjectionHandoffIndex(projection);
  const key = handoffKey(handoff.threadId, handoff.sourceRunId);
  const firstOwner = index.firstHandoffByKey.get(key);
  if (firstOwner !== undefined && firstOwner.messageId !== handoff.messageId) {
    return { request: null, notes: [] };
  }

  const request = findWriteRequestText(
    projection,
    readFullProjection,
    handoff.threadId,
    handoff.sourceRunId,
  );
  const indexedWriteRuns = index.writeRunIdsByKey.get(key);
  const writeRunIds = new Set<string>(indexedWriteRuns);
  if (request?.runId) writeRunIds.add(request.runId);

  const notes: Array<{ readonly id: string; readonly text: string }> = [];
  for (const runId of writeRunIds) {
    const messageIds = index.assistantMessageIdsByRunId.get(runId);
    if (messageIds === undefined) continue;
    for (const messageId of messageIds) {
      const text = readMessageText(index, readFullProjection, messageId);
      if (isHandoffNotesText(text)) notes.push({ id: messageId, text });
    }
  }
  return {
    request: request !== null ? { id: request.id, text: request.text } : null,
    notes,
  };
}

const FIND_TEXT = "[data-thread-find-text]";
const FIND_IGNORE = "data-thread-find-ignore";
const FIND_MATCH_VIEW_MARGIN = 96;

function findRowIndexInList(list: LegendListRef, rowId: string): number {
  const state = list.getState?.();
  const fromKey = state?.indexByKey?.(rowId);
  if (typeof fromKey === "number" && fromKey >= 0) return fromKey;
  if (Array.isArray(state?.data)) {
    return state.data.findIndex(
      (candidate: unknown) =>
        typeof candidate === "object" &&
        candidate !== null &&
        "id" in candidate &&
        (candidate as { readonly id?: unknown }).id === rowId,
    );
  }
  return -1;
}

/**
 * When Thread Find materializes a hidden companion or duplicate-retry row while its visible fold
 * owner is outside LegendList's mounted window, redirects LegendList to the owner row so the fold
 * mounts, opens on `beforematch`, and highlights under the original row id.
 */
export function useRedirectFindToOwner(rowId: string, ownerId: string | null): void {
  const ctx = use(TimelineRowCtx);
  const find = useContext(ThreadFindTimelineContext);
  const activeMatch = find?.activeFindMatch ?? null;
  const navigationId = find?.findNavigationId ?? 0;
  const occurrence = activeMatch?.occurrence ?? 0;
  const redirectKey =
    ctx.findActive && ownerId !== null && ownerId !== rowId && activeMatch?.entryId === rowId
      ? `${navigationId}:${occurrence}:${ownerId}`
      : null;

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- redirects LegendList from a hidden handoff companion or retry row to its visible fold owner when Find targets this row offscreen
  useEffect(() => {
    if (redirectKey === null || ownerId === null) return;
    // Wait one frame so upstream's useThreadFindNavigation commits its materialize() call first
    // and any already-mounted owner row has painted before deciding whether to scroll.
    const frame = requestAnimationFrame(() => {
      const list = ctx.listRef.current;
      if (!list) return;
      const scrollNode = list.getScrollableNode?.() ?? null;
      if (scrollNode) {
        const escaped =
          typeof CSS !== "undefined" && typeof CSS.escape === "function"
            ? CSS.escape(ownerId)
            : ownerId;
        const ownerEl = scrollNode.querySelector(`[data-timeline-row-id="${escaped}"]`);
        if (ownerEl !== null) return;
      }
      const ownerIndex = findRowIndexInList(list, ownerId);
      if (ownerIndex < 0) return;
      void list.scrollToIndex({
        index: ownerIndex,
        animated: false,
        viewOffset: FIND_MATCH_VIEW_MARGIN,
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [ctx.listRef, ownerId, redirectKey]);
}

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

/** Shared gray system line with chevron and single findable fold panel (handoffs, and the slot filler's lines). */
export function HandoffFoldDivider({
  markerAttr,
  label,
  tokenLabel,
  showLabel,
  hideLabel,
  sections,
  icon = EraserIcon,
  tone = "neutral",
}: {
  readonly markerAttr: "line" | "notes" | "slot-filler";
  readonly label: string;
  readonly tokenLabel: string | null;
  readonly showLabel: string;
  readonly hideLabel: string;
  readonly sections: ReadonlyArray<HandoffFoldSection>;
  readonly icon?: LucideIcon;
  readonly tone?: "neutral" | "danger";
}) {
  const ctx = use(TimelineRowCtx);
  const [open, setOpen] = useState(false);
  const ref = useHiddenSiblingsOutOfFind();
  // Find reads the DOM, so the closed text stays mounted but hidden while find is open, and a
  // match in it opens it (`beforematch` does not bubble, so the listener sits on the panel itself),
  // as upstream's folded automation prompts do. Relocated companion sections keep their original
  // `data-timeline-row-id` so server Find selections for those messages open and highlight here.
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
      data-fork-slot-filler-line={markerAttr === "slot-filler" ? "" : undefined}
      className="[&~*]:hidden"
    >
      <TimelineSystemDivider
        label={label}
        detail={
          tokenLabel !== null ? (
            <>
              <span className="min-w-0 truncate">{tokenLabel}</span>
              {chevron}
            </>
          ) : (
            chevron
          )
        }
        icon={icon}
        tone={tone}
        actionLabel={open ? hideLabel : showLabel}
        onAction={() => setOpen((value) => !value)}
      />
      {mounted ? (
        <div
          ref={revealRef}
          hidden={!open}
          className="mx-auto max-h-96 max-w-3xl space-y-3 overflow-auto rounded-lg border border-border/70 px-3 py-2 text-xs whitespace-pre-wrap wrap-anywhere text-muted-foreground"
        >
          {sections.length === 1 ? (
            <div
              key={sections[0]!.key}
              data-timeline-row-id={sections[0]!.rowId}
              data-thread-find-text="true"
            >
              {sections[0]!.text}
            </div>
          ) : (
            sections.map((section, index) => (
              <div
                key={section.key}
                data-timeline-row-id={section.rowId}
                className={cn(index > 0 && "border-t border-border/50 pt-2")}
              >
                <div className="mb-1 text-2xs font-medium text-foreground/70">{section.title}</div>
                <div data-thread-find-text="true">{section.text}</div>
              </div>
            ))
          )}
        </div>
      ) : null}
    </div>
  );
}

/** Lazy reader for the thread's full projection, called only when `ThreadStructure` lacks message text. */
export function makeFullProjectionReader(
  threadRef: Parameters<typeof environmentThreadDetails.threadAtom>[0] | null,
): () => OrchestrationV2ThreadProjection | null {
  let cached: OrchestrationV2ThreadProjection | null | undefined;
  return () => {
    if (cached === undefined) {
      cached =
        threadRef !== null
          ? (appAtomRegistry.get(environmentThreadDetails.threadAtom(threadRef))?.projection ??
            null)
          : null;
    }
    return cached;
  };
}

/** A retried handoff repeating the first handoff's identical body: hidden so only one gray line and Find copy show. */
function HandoffDuplicateHidden({
  rowId,
  ownerId,
}: {
  readonly rowId: string;
  readonly ownerId: string;
}) {
  const ref = useHiddenSiblingsOutOfFind();
  useRedirectFindToOwner(rowId, ownerId);
  return <div ref={ref} data-fork-handoff-duplicate="" className="[&~*]:hidden" />;
}

/** The handoff's gray line, and its hidden request, notes reply, and handoff text once opened. */
function HandoffLine({
  rowId,
  handoff,
}: {
  readonly rowId: string;
  readonly handoff: {
    readonly number: number;
    readonly threadId: string;
    readonly sourceRunId: string;
    readonly messageId: string;
    readonly text: string;
  };
}) {
  const ctx = use(TimelineRowCtx);
  const find = useContext(ThreadFindTimelineContext);
  const projection = useQuietThreadProjection(ctx.threadRef)?.projection ?? null;
  const key = handoffKey(handoff.threadId, handoff.sourceRunId);
  const index = projection ? getProjectionHandoffIndex(projection) : null;
  const firstOwner = index?.firstHandoffByKey.get(key);
  if (
    firstOwner !== undefined &&
    firstOwner.messageId !== handoff.messageId &&
    firstOwner.text === handoff.text
  ) {
    return <HandoffDuplicateHidden rowId={rowId} ownerId={firstOwner.messageId} />;
  }

  const readFullProjection = makeFullProjectionReader(ctx.threadRef);
  const activeMatchId = ctx.findActive ? (find?.activeFindMatch?.entryId ?? null) : null;
  // When server Thread Find selects a collapsed identical `:retry1` row, expose its id on this
  // single fold section so highlight selection opens and highlights the exact occurrence here
  // without duplicating DOM ranges when the retry is not selected.
  const activeRetryId =
    activeMatchId !== null && index?.duplicateRetryIdsByKey.get(key)?.has(activeMatchId)
      ? activeMatchId
      : undefined;

  const companions = findHandoffCompanionItems(projection, readFullProjection, handoff);
  const sections: HandoffFoldSection[] = [
    ...(companions.request !== null
      ? [
          {
            key: "request",
            rowId: companions.request.id,
            title: "Handoff request",
            text: companions.request.text,
          },
        ]
      : []),
    ...companions.notes.map((note) => ({
      key: `notes:${note.id}`,
      rowId: note.id,
      title: "Handoff notes",
      text: note.text,
    })),
    {
      key: `handoff:${activeRetryId ?? handoff.messageId}`,
      ...(activeRetryId !== undefined ? { rowId: activeRetryId } : {}),
      title: `Handoff ${handoff.number}`,
      text: handoff.text,
    },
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
function HandoffWrite({ row }: { readonly row: MessageRow }) {
  const ctx = use(TimelineRowCtx);
  const ref = useHiddenSiblingsOutOfFind();
  const projection =
    useQuietThreadProjection(ctx.findActive ? ctx.threadRef : null)?.projection ?? null;
  const message = ctx.findActive ? userMessageFields(row) : null;
  const sourceRunId =
    message !== null ? parseHandoffWriteId(message.threadId, message.messageId) : null;
  const ownerId =
    message !== null && sourceRunId !== null
      ? findWriteOwnerRowId(
          projection,
          makeFullProjectionReader(ctx.threadRef),
          message.threadId,
          sourceRunId,
          row.id,
        )
      : null;
  useRedirectFindToOwner(row.id, ownerId);
  return <div ref={ref} data-fork-handoff-write="" className="[&~*]:hidden" />;
}

/**
 * Fork: a slot filler message as one gray line ("Slot filler starting ... on mac"), its whole text in the
 * fold for reading and thread find; a failure or a stopped marker keeps the danger tone and a warning icon.
 */
function SlotFillerFold({
  rowId,
  line,
}: {
  readonly rowId: string;
  readonly line: SlotFillerLine;
}) {
  return (
    <HandoffFoldDivider
      markerAttr="slot-filler"
      label="Slot filler"
      tokenLabel={line.summary === "" ? null : line.summary}
      showLabel="Show the slot filler's message"
      hideLabel="Hide the slot filler's message"
      sections={[{ key: `slot-filler:${rowId}`, title: "Slot filler", text: line.text }]}
      icon={line.failure ? TriangleAlertIcon : LayersIcon}
      tone={line.failure ? "danger" : "neutral"}
    />
  );
}

/** The handoff's line for its first message; nothing for the write turn's prompt; the slot filler's line; else nothing. */
export function Label({ row }: { readonly row: MessageRow }) {
  const handoff = handoffFirstMessage(row);
  if (handoff !== null) return <HandoffLine rowId={row.id} handoff={handoff} />;
  if (isHandoffWrite(row)) return <HandoffWrite row={row} />;
  const filler = slotFillerLine(row);
  if (filler !== null) return <SlotFillerFold rowId={row.id} line={filler} />;
  return null;
}
