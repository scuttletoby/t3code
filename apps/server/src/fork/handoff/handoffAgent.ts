/**
 * Fork: the handoff's `agent` source (part 2). The old session gets one normal turn, the write turn,
 * with the person's `instructions`, and its reply is the handoff. The reply counts only when the
 * turn completed, no other message joined it and it starts with the marker line; it is cut at the
 * command source's cap (docs/fork/handoff.md). Pure.
 */
import type {
  OrchestrationV2Run,
  OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";

import { HANDOFF_COMMAND_MAX_BYTES, type HandoffCommandResult } from "./handoffCommand.ts";

/** The reply's first line. Anything else means the agent did not write a handoff. */
export const HANDOFF_AGENT_MARKER = "[T3 handoff notes]";

/** What T3 asks the notes to stay under. Longer ones still count, cut at the command source's cap. */
const HANDOFF_NOTES_ASKED_KB = 6;

/** Used when the setting's `instructions` is empty. */
export const HANDOFF_AGENT_INSTRUCTIONS =
  "T3 is about to move this thread to a fresh session that has none of this conversation. Write what only you know: the goal, the decisions and their reasons, the promises you made to people or agents and have not kept yet, and the next step. Facts, not a story.";

/** After either instructions: what the notes need not say, as T3 reads it itself (`stateLines`). */
const HANDOFF_T3_ADDS =
  "T3 adds these facts itself, read at the handoff: open child tasks with their thread ids, open waits, scheduled tasks, linked pull requests with their state and checks, and who has messages queued. Do not list or look up any of them; name one only where a decision, a promise or the next step needs it. The new session gets your notes without the recent conversation. Include any outstanding requests and corrections. Use no tools unless you must.";

const HANDOFF_UPDATE_NOTES =
  "This session began from the previous handoff's notes. Write the updated notes, complete by themselves: keep what still holds, change what changed, drop what is done.";

/** `updates`: the session began from a handoff, whose notes these replace. */
export function handoffWriteText(instructions: string, updates = false): string {
  return [
    instructions.trim() === "" ? HANDOFF_AGENT_INSTRUCTIONS : instructions.trim(),
    HANDOFF_T3_ADDS,
    ...(updates ? [HANDOFF_UPDATE_NOTES] : []),
    `Start your reply with this line, alone: ${HANDOFF_AGENT_MARKER}`,
    `Keep the reply under ${HANDOFF_NOTES_ASKED_KB} KB. Reply once, with the handoff only.`,
  ].join("\n\n");
}

/**
 * The reason T3 gives when it stops a write turn that did not end in time. Upstream keeps it on the
 * run's `run_interrupt_request` item, so T3's own stop is told apart from a person's, after a
 * restart too.
 */
export const HANDOFF_WRITE_STOP_REASON =
  "T3 stopped the handoff write turn: it did not end in time.";

/** What the write turn gave: a handoff, a reply that does not count, or no handoff at all. */
export type HandoffAgentResult =
  | HandoffCommandResult
  /** Stopped by a person, or joined: the old session carries on and nothing is sent. */
  | { readonly ok: false; readonly reason: string; readonly noHandoff: true };

/** A person's message (other than the write turn's own prompt) went into its run (steered in). */
export const handoffWriteJoined = (
  run: Pick<OrchestrationV2Run, "userMessageId">,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
) =>
  items.some(
    (item) =>
      item.type === "user_message" &&
      item.messageId !== run.userMessageId &&
      item.createdBy === "user" &&
      item.scheduledTaskId === undefined,
  );

/** Something other than T3's timeout stopped the turn: a person's Stop, or another agent's. */
export const handoffWriteStopped = (items: ReadonlyArray<OrchestrationV2TurnItem>) =>
  items.some(
    (item) =>
      item.type === "run_interrupt_request" &&
      item.status !== "cancelled" &&
      item.message !== HANDOFF_WRITE_STOP_REASON,
  );

/**
 * The write turn was taken back, so the old session stays and no handoff may start: someone stopped
 * it or steered a message into it. Both are stored at once, before the turn ends, and stay after a
 * restart. Asked before the handoff is queued, while it waits, and when the turn ended.
 */
export const handoffWriteTakenBack = (
  run: Pick<OrchestrationV2Run, "userMessageId">,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
) => handoffWriteJoined(run, items) || handoffWriteStopped(items);

/** T3 stopped the write turn at its timeout (not a person's Stop). */
export const handoffWriteTimedOut = (items: ReadonlyArray<OrchestrationV2TurnItem>) =>
  items.some(
    (item) => item.type === "run_interrupt_request" && item.message === HANDOFF_WRITE_STOP_REASON,
  );

/** The first line of notes over the cap. The whole reply stays in the thread. */
export const HANDOFF_NOTES_CUT = `These notes were too long and are cut at ${HANDOFF_COMMAND_MAX_BYTES / 1024} KB, the newest reply first. The rest is in the replies in this thread that start with ${HANDOFF_AGENT_MARKER}: t3_thread_read.`;

const utf8Bytes = (text: string) => new TextEncoder().encode(text).length;

/** At most `max` UTF-8 bytes of `text`, up to its last whole line where it has one. */
const cutToBytes = (text: string, max: number) => {
  // `stream` leaves out a character the cut went through.
  const cut = new TextDecoder().decode(new TextEncoder().encode(text).subarray(0, max), {
    stream: true,
  });
  const lineEnd = cut.lastIndexOf("\n");
  // One very long line: cut inside it, rather than lose all of it.
  return (lineEnd > cut.length / 2 ? cut.slice(0, lineEnd) : cut).trimEnd();
};

/**
 * The handoff in a write turn that ended. `items` are the run's turn items: its user messages, its
 * replies and its stop requests. A failed turn, or one T3 stopped at its timeout, does not count
 * (the size backstop then sends parts 1, 3 and 4); one a person stopped or steered into is no
 * handoff at all.
 */
export function handoffAgentReply(
  run: Pick<OrchestrationV2Run, "status" | "userMessageId">,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
): HandoffAgentResult {
  // A message steered into the turn was answered there: the old session keeps that exchange.
  if (handoffWriteJoined(run, items)) {
    return { ok: false, reason: "another message joined the write turn", noHandoff: true };
  }
  // Also when it still completed or failed before the stop reached it.
  if (handoffWriteStopped(items)) {
    return { ok: false, reason: "the write turn was stopped", noHandoff: true };
  }
  if (run.status === "failed") return { ok: false, reason: "the write turn failed" };
  if (run.status === "cancelled") return { ok: false, reason: "the write turn was cancelled" };
  if (run.status === "interrupted" && handoffWriteTimedOut(items)) {
    return { ok: false, reason: "the write turn did not end in time" };
  }
  if (run.status !== "completed") {
    return { ok: false, reason: `the write turn ended ${run.status}`, noHandoff: true };
  }
  const replies = items
    .filter((item) => item.type === "assistant_message")
    .toSorted((left, right) => left.ordinal - right.ordinal)
    .map((item) => item.text.trim())
    .filter((text) => text !== "");
  // The replies that start with the marker: a short "Done." after the notes does not hide them. A
  // hook can make the session reply again, with only an addition to its first notes: all count.
  const marked = replies.filter((text) => text.split("\n")[0]?.trim() === HANDOFF_AGENT_MARKER);
  if (marked.length === 0) {
    return {
      ok: false,
      reason:
        replies.length === 0
          ? "it wrote no reply"
          : "its reply does not start with the marker line",
    };
  }
  const notes = [
    ...new Set(marked.map((text) => text.split("\n").slice(1).join("\n").trim())),
  ].filter((text) => text !== "");
  if (notes.length === 0) return { ok: false, reason: "its reply has only the marker line" };
  const together = notes.join("\n\n");
  if (utf8Bytes(together) <= HANDOFF_COMMAND_MAX_BYTES) return { ok: true, text: together };
  // Too long: a cut hits the oldest reply's end, never the newest reply because it came second.
  const newestFirst = [HANDOFF_NOTES_CUT, ...notes.toReversed()].join("\n\n");
  return { ok: true, text: cutToBytes(newestFirst, HANDOFF_COMMAND_MAX_BYTES) };
}
