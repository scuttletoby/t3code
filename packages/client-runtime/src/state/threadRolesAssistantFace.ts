/**
 * Fork (assistant): what the assistant's face says, the same on the web and the phone: its mood, its
 * name for a screen reader and the replies since the last visit. Docs: docs/fork/assistant.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import * as DateTime from "effect/DateTime";

export type AssistantFaceMood = "quiet" | "new" | "working" | "question";

/** One state at a time: a question first, then a new message, then work. */
export function assistantMood(input: {
  readonly question: boolean;
  readonly unseen: boolean;
  readonly working: boolean;
}): AssistantFaceMood {
  if (input.question) return "question";
  if (input.unseen) return "new";
  return input.working ? "working" : "quiet";
}

/** The face's name for who cannot see it. `news` is how many messages or questions wait. */
export function assistantFaceLabel(mood: AssistantFaceMood, news: number): string {
  if (mood === "working") return "Assistant, working";
  if (mood === "quiet" || news < 1) return "Assistant";
  const what = mood === "question" ? "question" : "new message";
  return `Assistant, ${news} ${what}${news === 1 ? "" : "s"}`;
}

export interface AssistantMessageFacts {
  readonly id: string;
  readonly runId: string | null;
  readonly role: string;
  readonly text: string;
  readonly createdAt: DateTime.Utc;
}

export interface UnseenReplies {
  /** How many turns answered since the last visit. */
  readonly count: number;
  /** The first message of them, above which the "New" line goes. */
  readonly firstMessageId: string;
}

/** The assistant's messages since `lastVisitedAt`, or null when there is none. */
export function unseenReplies(
  messages: ReadonlyArray<AssistantMessageFacts>,
  lastVisitedAt: string | null,
): UnseenReplies | null {
  const visitedAt = lastVisitedAt === null ? Number.NaN : Date.parse(lastVisitedAt);
  if (Number.isNaN(visitedAt)) return null;
  const unseen = messages.filter(
    (message) =>
      message.role === "assistant" &&
      message.text.trim().length > 0 &&
      DateTime.toEpochMillis(message.createdAt) > visitedAt,
  );
  const first = unseen[0];
  if (first === undefined) return null;
  return {
    count: new Set(unseen.map((message) => message.runId ?? message.id)).size,
    firstMessageId: first.id,
  };
}
