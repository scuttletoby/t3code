/**
 * Fork (assistant look, quick replies): a reply ending in a `replies` fence offers its lines as
 * buttons (ForkQuickReplies.tsx). A press sends into an empty composer, else adds to the draft, so a
 * draft is never thrown away. The send is the thread's own composer send, registered per thread.
 */
import { useEffect } from "react";

import type { ChatComposerHandle } from "../../chat/ChatComposer";

/** At most this many buttons; the lines after them are left out. */
export const MAX_QUICK_REPLIES = 6;
/** A longer line is not a short reply: it gets no button. */
export const MAX_QUICK_REPLY_CHARS = 120;

// The closing fence: ``` (or more) with the info string `replies`, its lines, and the same fence,
// with nothing but white space after it.
const CLOSING_REPLIES_FENCE =
  /(?:^|\n)[ \t]*(`{3,})[ \t]*replies[ \t]*\n([\s\S]*?)\n[ \t]*\1[ \t]*$/;

/**
 * The replies a message's closing `replies` fence offers, or null when it ends with none (or the
 * fence has no line short enough for a button).
 */
export function parseQuickReplies(text: string): ReadonlyArray<string> | null {
  const match = CLOSING_REPLIES_FENCE.exec(text.trimEnd());
  if (match === null) return null;
  const lines = (match[2] ?? "")
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && line.length <= MAX_QUICK_REPLY_CHARS);
  // A repeated line is offered once.
  const replies = [...new Set(lines)].slice(0, MAX_QUICK_REPLIES);
  return replies.length > 0 ? replies : null;
}

/** Each shown thread's composer send (scoped thread key), while its chat view is open. */
const sends = new Map<string, () => unknown>();

/** Makes `send` the send for `threadKey`'s presses; the returned call takes it back. */
export function registerQuickReplySend(threadKey: string, send: () => unknown): () => void {
  sends.set(threadKey, send);
  return () => {
    if (sends.get(threadKey) === send) sends.delete(threadKey);
  };
}

/**
 * Registers the send of the composer for `threadKey` while the caller is mounted. Called by
 * useForkSendWhenReady, the fork hook ChatView already hands its composer send to.
 */
export function useForkQuickReplySend(threadKey: string, send: () => unknown): void {
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- a registry entry held until unmount: the thread's composer send, for its quick-reply presses
  useEffect(() => registerQuickReplySend(threadKey, send), [threadKey, send]);
}

type QuickReplyComposer = Pick<
  ChatComposerHandle,
  "getAttachmentTargetKey" | "getSendContext" | "insertTextAtEnd"
>;

/** Nothing the composer would send with a press: no text and no attachment or context of any kind. */
function composerIsEmpty(composer: QuickReplyComposer): boolean {
  const draft = composer.getSendContext();
  return (
    draft.prompt.trim().length === 0 &&
    draft.images.length === 0 &&
    draft.files.length === 0 &&
    draft.terminalContexts.length === 0 &&
    draft.previewAnnotations.length === 0 &&
    draft.reviewComments.length === 0 &&
    draft.threadContexts.length === 0 &&
    draft.environmentContexts.length === 0
  );
}

/**
 * A press in `threadKey`'s timeline: the reply goes into that thread's composer, and is sent at once
 * only when the composer held nothing before. "refused" when no composer of that thread is on screen
 * (or it takes no text): then nothing changes.
 */
export function pressQuickReply(
  threadKey: string,
  composer: QuickReplyComposer | null | undefined,
  reply: string,
): "sent" | "added" | "refused" {
  const send = sends.get(threadKey);
  if (!composer || send === undefined || composer.getAttachmentTargetKey() !== threadKey) {
    return "refused";
  }
  const empty = composerIsEmpty(composer);
  if (!composer.insertTextAtEnd(reply, { ensureLeadingBoundary: true })) return "refused";
  if (!empty) return "added";
  void send();
  return "sent";
}
