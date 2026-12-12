/**
 * Fork (assistant texting look), the phone side of the web's `client.assistantChatView`: in the
 * assistant's thread its replies, `send_to_user` text and the cards it shows sit on the left beside
 * a small face; the user's messages keep upstream's bubbles. Pure rules (no React Native) here.
 */
import { feedbackRequestDisplay } from "@t3tools/client-runtime/feedback-request";
import { linkRequestDisplay } from "@t3tools/client-runtime/link-request";
import { secretRequestDisplay } from "@t3tools/client-runtime/secret-request";
import type { MessageId, ThreadId } from "@t3tools/contracts";
import type { ViewStyle } from "react-native";

import type { ThreadFeedRow } from "../../features/threads/pending-thread-feed";

/** The switch's key in the fork's own key-value store; the web's setting has the same name. */
export const ASSISTANT_CHAT_VIEW_KEY = "t3code-fork.assistant-chat-view";

/**
 * The stored switch. On by default, as on the web: only the text `false` is off, so a phone that
 * never set it, or a value that is missing, unreadable or unknown, reads as on. It changes nothing
 * until a thread holds the assistant role.
 */
export function readAssistantChatView(raw: string | null | undefined): boolean {
  return raw !== "false";
}

export function writeAssistantChatView(value: boolean): string {
  return value ? "true" : "false";
}

/**
 * A lazy require's failure. Only a module that cannot be found (vitest: Node's `require` cannot
 * load a `.ts` file) falls back quietly; any other failure (a real init error in the app) is
 * reported, then falls back too, so the feed never breaks for a style feature.
 */
export function isModuleNotFound(cause: unknown): boolean {
  return (
    typeof cause === "object" &&
    cause !== null &&
    (cause as { readonly code?: unknown }).code === "MODULE_NOT_FOUND"
  );
}

export function loadOrFallback<T>(load: () => T, fallback: T, report: (cause: unknown) => void): T {
  try {
    return load();
  } catch (cause) {
    if (!isModuleNotFound(cause)) report(cause);
    return fallback;
  }
}

/** The face (as on the web: 30 wide, 10 from the bubble) and the bubble's padding. */
export const FACE_SIZE = 30;
export const FACE_GAP = 10;
export const BUBBLE_PADDING_X = 14;
export const BUBBLE_PADDING_Y = 10;
/** The bubble's widest share of the row, as the web's `max-width: 80%` (the style's `maxWidth`). */
export const BUBBLE_MAX_SHARE = 0.8;

/** What the feed's rows read. Off: no style and no face, so every row is upstream's. */
export interface Look {
  readonly on: boolean;
  readonly bubble: ViewStyle | undefined;
}

export const OFF_LOOK: Look = Object.freeze({ on: false, bubble: undefined });

/**
 * The look while it is on: the bubble's shape on the assistant reply row's own view. Its colors
 * (bubble, primary face) come from theme classes on `Face`, which also draws the bubble's
 * backdrop, so they follow every theme.
 */
export const ON_LOOK: Look = Object.freeze({
  on: true,
  bubble: Object.freeze({
    position: "relative",
    alignSelf: "flex-start",
    maxWidth: "80%",
    marginLeft: FACE_SIZE + FACE_GAP,
    paddingHorizontal: BUBBLE_PADDING_X,
    paddingVertical: BUBBLE_PADDING_Y,
  }) satisfies ViewStyle,
});

/** The markdown width inside a bubble, so an image in a reply fits it. */
export function bubbleContentWidth(markdownContentWidth: number): number {
  const box = Math.min(
    markdownContentWidth - FACE_SIZE - FACE_GAP,
    markdownContentWidth * BUBBLE_MAX_SHARE,
  );
  return Math.max(0, Math.floor(box - BUBBLE_PADDING_X * 2));
}

/**
 * The props spread after upstream's own on each feed row. Off: only the look, so
 * `markdownContentWidth` stays upstream's. On: the markdown width narrowed to the bubble's inside
 * (read only by the two assistant markdown rows).
 */
export function rowProps(
  look: Look,
  markdownContentWidth: number,
): { readonly forkAssistantLook: Look; readonly markdownContentWidth?: number } {
  if (!look.on) return { forkAssistantLook: look };
  return {
    forkAssistantLook: look,
    markdownContentWidth: bubbleContentWidth(markdownContentWidth),
  };
}

type FeedInfo = { readonly item: ThreadFeedRow; readonly index: number };

/** The props `sentAsReply` reads and changes of `renderFeedEntry`'s. */
interface ReplyProps {
  readonly forkAssistantLook: Look;
  readonly threadId: ThreadId;
  readonly terminalAssistantMessageIds: ReadonlySet<string>;
  readonly onCiteAssistantText?: unknown;
}

const NO_TERMINAL_IDS: ReadonlySet<string> = new Set();

/**
 * While the look is on, a `send_to_user` row as an assistant reply, so it is drawn through the
 * reply row and gets the same bubble. It stays as plain as upstream's row for it: no cite action
 * (`onCiteAssistantText` left out), and no copy, share or time line (no id counts as a finished
 * reply). Off, or any other row: `undefined`, and the row is upstream's.
 */
export function sentAsReply<P extends ReplyProps>(
  info: FeedInfo,
  props: P,
): readonly [FeedInfo, P] | undefined {
  const entry = info.item;
  if (!props.forkAssistantLook.on || entry.type !== "sent-message") return undefined;
  const { onCiteAssistantText: _cite, ...rest } = props;
  const replyProps = { ...rest, terminalAssistantMessageIds: NO_TERMINAL_IDS };
  return [
    {
      index: info.index,
      item: {
        type: "message",
        id: entry.id,
        createdAt: entry.createdAt,
        message: {
          id: entry.id as MessageId,
          role: "assistant",
          text: entry.text,
          attachments: [],
          runId: entry.runId,
          streaming: false,
          visibility: "local",
          sourceThreadId: props.threadId,
          createdAt: entry.createdAt,
          updatedAt: entry.createdAt,
        },
      },
    },
    replyProps as unknown as P,
  ];
}

/** The column the cards the assistant shows sit in: right of the face and its gap. */
export const CARD_INDENT = FACE_SIZE + FACE_GAP;

export function cardColumnWidth(contentWidth: number): number {
  return Math.max(0, contentWidth - CARD_INDENT);
}

/**
 * A card the assistant shows, as on the web: an `html_render` visual, an MCP app, or an open
 * secret, link or feedback card (one that shows its form here: upstream's own `pending` display).
 * A settled card, or one waiting for an answer in another thread, is a one-line note and stays
 * upstream's.
 */
export function isCardBesideFace(row: ThreadFeedRow): boolean {
  if (row.type === "html-render" || row.type === "mcp-app") return true;
  if (row.type !== "activity-group" || row.activities.length !== 1) return false;
  const { item, visibility } = row.activities[0]!.projectedItem;
  switch (item.type) {
    case "secret_request":
      return secretRequestDisplay(item, visibility).kind === "pending";
    case "link_request":
      return linkRequestDisplay(item, visibility, String).kind === "pending";
    case "feedback_request":
      return feedbackRequestDisplay(item, visibility).kind === "pending";
    default:
      return false;
  }
}

/**
 * While the look is on, a card row's arguments again, to draw upstream's own card in the column
 * beside the face: the off look (so it is not handled twice) and the column's narrower width (read
 * by a visual's frame and an MCP app). Off, or any other row: `undefined`, and the row is
 * upstream's.
 */
export function cardBesideFace<
  P extends { readonly forkAssistantLook: Look; readonly contentWidth: number },
>(info: FeedInfo, props: P): readonly [FeedInfo, P] | undefined {
  if (!props.forkAssistantLook.on || !isCardBesideFace(info.item)) return undefined;
  return [
    info,
    { ...props, forkAssistantLook: OFF_LOOK, contentWidth: cardColumnWidth(props.contentWidth) },
  ];
}
