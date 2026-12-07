/**
 * Fork: the slot filler's messages to its parent (start wake, idle alarm, any notify) show as one gray
 * line with a fold, as a handoff does. Known by the server's message id, never by text alone: every filler
 * post goes through `fillerDelegate.ts`'s one wake, id `message:slot-filler:<thread>:<request>:<window>`.
 * Display only: the stored message and what the agent reads keep their full text.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { TimelineRow } from "../../chat/timelineRowContext";

/** The server's slot filler message id: `message:slot-filler:<thread>:<request id>:<wake window>`. */
const SLOT_FILLER_MESSAGE_PREFIX = "message:slot-filler:";
/** Every filler text starts with this tag (the filler's own and the server's default wake). */
const SLOT_FILLER_TAG = /^\[slot filler\]\s*/i;
/** A start's wake: filler `About to start "<title>" (<item>) on <machine> as your child` (stored older ones:
 * `Starting "..."`); server default without the item and machine. The title is cut at 80 and may hold quotes, so
 * the last quote before the rest closes it. */
const START = /^(?:About to start|Starting) "(.*)"(?: \([^()]*\))?(?: on (\S+))? as your child\b/;
/** The idle alarm: `slots idle: <machine> <free> free since <time>; ...`. */
const IDLE = /^slots idle: (.*)$/;
const IDLE_MACHINE = /^(\S+) (.+?) free since \S+$/;
/** Markers a person must look at, named in the idle alarm: `N stopped (a person looks)`. */
const STOPPED = /\b(\d+) stopped \(a person looks\)/;
/** A first line that says something went wrong: such a line stays marked. */
const FAILURE =
  /\b(refused|refusal|failed|fails to|failure|error|not delivered|not sent|nothing started)\b/i;

type MessageRow = Extract<TimelineRow, { kind: "message" }>;

export interface SlotFillerLine {
  readonly kind: "start" | "idle" | "other";
  /** The gray line's detail after "Slot filler", e.g. `starting "#1578 code lens" on mac`; "" for an empty text. */
  readonly summary: string;
  /** Something went wrong or waits for a person: the line is drawn in the danger tone. */
  readonly failure: boolean;
  /** The stored text, whole, for the fold (and thread find). */
  readonly text: string;
}

/** `4/4 agents (2/2 writers)` → `4/4`; `room for 3 agents (1 writers) by memory` → `room for 3`. */
function shortFree(free: string): string {
  const capped = /^(\d+\/\d+) agents\b/.exec(free);
  if (capped) return capped[1]!;
  const byMemory = /^(room for \d+) agents\b/.exec(free);
  return byMemory ? byMemory[1]! : free;
}

function idleSummary(rest: string): string {
  const machines: string[] = [];
  for (const part of rest.split("; ")) {
    const match = IDLE_MACHINE.exec(part.trim());
    if (!match) break;
    machines.push(`${match[1]} ${shortFree(match[2]!)}`);
  }
  return machines.length > 0 ? `idle: ${machines.join(", ")}` : "slots idle";
}

/** The row's user message id, thread and text, or null when it is not a projected user message. */
function fields(row: MessageRow | null | undefined) {
  const item = row?.projectedItem?.item;
  if (item?.type !== "user_message") return null;
  const threadId: unknown = item.threadId;
  const messageId: unknown = item.messageId;
  if (typeof threadId !== "string" || threadId === "" || typeof messageId !== "string") return null;
  const messageText: unknown = row?.message?.text;
  const itemText: unknown = item.text;
  const text =
    typeof messageText === "string" && messageText !== ""
      ? messageText
      : typeof itemText === "string"
        ? itemText
        : "";
  return { threadId, messageId, text };
}

/** The slot filler's line for this row, or null when the row is not a slot filler message of its thread. */
export function slotFillerLine(row: MessageRow | null | undefined): SlotFillerLine | null {
  const message = fields(row);
  if (message === null) return null;
  if (!message.messageId.startsWith(`${SLOT_FILLER_MESSAGE_PREFIX}${message.threadId}:`))
    return null;
  const text = message.text;
  const first = (text.trim().split(/\r?\n/, 1)[0] ?? "").trim().replace(SLOT_FILLER_TAG, "");
  const start = START.exec(first);
  if (start) {
    const on = start[2] !== undefined ? ` on ${start[2]}` : "";
    return { kind: "start", summary: `starting "${start[1]}"${on}`, failure: false, text };
  }
  const idle = IDLE.exec(first);
  if (idle) {
    const stopped = STOPPED.exec(text);
    const summary = idleSummary(idle[1]!) + (stopped ? ` · ${stopped[1]} stopped` : "");
    return { kind: "idle", summary, failure: stopped !== null, text };
  }
  return { kind: "other", summary: first, failure: FAILURE.test(first), text };
}

/** The whole line as one string ("Slot filler · ..."), for the timeline minimap's preview. */
export function slotFillerLineText(line: SlotFillerLine): string {
  return line.summary === "" ? "Slot filler" : `Slot filler · ${line.summary}`;
}
