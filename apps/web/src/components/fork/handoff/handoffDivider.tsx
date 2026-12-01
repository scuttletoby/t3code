/**
 * Fork (HO5): a handoff shows as one gray line. Rendered first in upstream's `UserMessageRow`, it
 * hides every later sibling with CSS, so no upstream line moves. Display only; any other message:
 * nothing rendered, nothing hidden.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { EraserIcon } from "lucide-react";
import { use, useLayoutEffect, useRef, useState } from "react";

import { findRevealRef } from "../../chat/markdownFindContext";
import { TimelineRowCtx, type TimelineRow } from "../../chat/timelineRowContext";
import { TimelineSystemDivider } from "../../chat/TimelineSystemDivider";

/** The server's handoff message id: `handoff:<thread>:<run>`, then optional `:loud` and `:retry1`. */
const HANDOFF_MESSAGE_PREFIX = "handoff:";
/** The handoff message's first line names its number in the thread, from 1 (server `handoffMessageText`). */
const HANDOFF_HEADER = /^\[T3 handoff ([1-9]\d{0,8})\]/;
/** The write turn's prompt id: `handoff-write:<thread>:<run>`, then optional marks (server `handoffWriteIds`). */
const HANDOFF_WRITE_PREFIX = "handoff-write:";
/** The line every write turn's prompt holds (server `handoffWriteText`). */
const HANDOFF_WRITE_LINE = "Start your reply with this line, alone: [T3 handoff notes]";

type MessageRow = Extract<TimelineRow, { kind: "message" }>;

/** The row's user message text, and its id when it is a server id of this thread under `prefix`. */
function serverMessage(
  row: MessageRow | null | undefined,
  prefix: string,
): { readonly text: string; readonly freshContext: boolean } | null {
  const item = row?.projectedItem?.item;
  if (item?.type !== "user_message") return null;
  const threadId: unknown = item.threadId;
  const messageId: unknown = item.messageId;
  if (typeof threadId !== "string" || threadId === "" || typeof messageId !== "string") return null;
  const start = `${prefix}${threadId}:`;
  if (!messageId.startsWith(start) || messageId.length === start.length) return null;
  const text: unknown = row?.message?.text ?? item.text;
  return typeof text === "string" ? { text, freshContext: item.freshContext === true } : null;
}

/**
 * This message's handoff number, or null when it is not a handoff's first message: a fresh-session
 * user message whose id is the server's handoff id for its thread and whose text starts with the
 * handoff header. Old or partial rows (no projected item, no thread id, no text) give null.
 */
export function handoffNumber(row: MessageRow | null | undefined): number | null {
  return handoffFirstMessage(row)?.number ?? null;
}

function handoffFirstMessage(row: MessageRow | null | undefined) {
  const message = serverMessage(row, HANDOFF_MESSAGE_PREFIX);
  const match = message?.freshContext ? HANDOFF_HEADER.exec(message.text) : null;
  return match && message ? { number: Number(match[1]), text: message.text } : null;
}

/** The write turn's prompt: the server's write id for this thread and the write turn's line. */
const isHandoffWrite = (row: MessageRow | null | undefined) =>
  serverMessage(row, HANDOFF_WRITE_PREFIX)?.text.includes(HANDOFF_WRITE_LINE) === true;

const FIND_TEXT = "[data-thread-find-text]";
const FIND_IGNORE = "data-thread-find-ignore";

/**
 * Keeps the text of the upstream elements this one hides with CSS out of thread find: find cannot
 * open a CSS-hidden element, so their matches would be counted and stepped to but never shown. Uses
 * upstream's own find opt-out attribute, kept on across re-renders and remounts under the row.
 */
function useHiddenSiblingsOutOfFind() {
  const ref = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- keeps upstream's hidden sibling DOM nodes marked out of find while mounted
  useLayoutEffect(() => {
    const own = ref.current;
    const row = own?.parentElement;
    if (!own || !row) return;
    const apply = () => {
      for (let next = own.nextElementSibling; next; next = next.nextElementSibling)
        for (const scope of [next, ...next.querySelectorAll(FIND_TEXT)])
          if (scope.matches(FIND_TEXT) && !scope.hasAttribute(FIND_IGNORE))
            scope.setAttribute(FIND_IGNORE, "");
    };
    apply();
    const observer = new MutationObserver(apply);
    observer.observe(row, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, []);
  return ref;
}

/** The handoff's gray line, and its full text below it once opened. */
function HandoffLine({ number, text }: { readonly number: number; readonly text: string }) {
  const ctx = use(TimelineRowCtx);
  const [open, setOpen] = useState(false);
  const ref = useHiddenSiblingsOutOfFind();
  // Find reads the DOM, so the closed text stays mounted but hidden while find is open, and a
  // match in it opens it (`beforematch` does not bubble, so the listener sits on the panel itself),
  // as upstream's folded automation prompts do. It is the row's only find copy.
  const revealRef = findRevealRef(() => setOpen(true));
  const mounted = open || ctx.findActive;
  return (
    <div ref={ref} data-fork-handoff-line="" className="[&~*]:hidden">
      <TimelineSystemDivider
        label="Context handed off to a fresh session"
        detail={`Handoff ${number}`}
        icon={EraserIcon}
        actionLabel={open ? "Hide the handoff" : "Show what was handed off"}
        onAction={() => setOpen((value) => !value)}
      />
      {mounted ? (
        <div
          ref={revealRef}
          hidden={!open}
          className="mx-auto max-h-96 max-w-3xl overflow-auto rounded-lg border border-border/70 px-3 py-2 text-xs whitespace-pre-wrap wrap-anywhere text-muted-foreground"
          data-thread-find-text="true"
        >
          {text}
        </div>
      ) : null}
    </div>
  );
}

/** The write turn's prompt: nothing seen and nothing found. */
function HandoffWrite() {
  const ref = useHiddenSiblingsOutOfFind();
  return <div ref={ref} data-fork-handoff-write="" className="[&~*]:hidden" />;
}

/** The handoff's line for its first message; nothing for the write turn's prompt; else nothing. */
export function Label({ row }: { readonly row: MessageRow }) {
  const handoff = handoffFirstMessage(row);
  if (handoff !== null) return <HandoffLine number={handoff.number} text={handoff.text} />;
  if (isHandoffWrite(row)) return <HandoffWrite />;
  return null;
}
