/**
 * Fork (assistant panel): where the assistant's face and panel go, and what the face says. Sizes are
 * CSS px at a 16 px root font; `scale` is the root font over 16, as the details card grows with it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import * as DateTime from "effect/DateTime";

import type { AssistantFaceMood } from "../assistantLook/AssistantFaceIcon";

/** What the details card and a floating preview leave free at the bottom, for the face. */
export const FACE_ROW = 95;

const EDGE = 12;
/** What the details card leaves beside itself: its own edge and the clearance from the text. */
const SIDE_COLUMN_AIR = 44;
const MAX_BESIDE_WIDTH = 440;
const MAX_OVER_WIDTH = 880;
/** Narrower than this is a phone: a strip of what lies under the panel would only take its room. */
const PHONE_WIDTH = 480;
/** What a page without a thread keeps beside the panel to stay in use; under it the panel covers it. */
const MIN_PAGE_BESIDE = 640;

/**
 * Beside the text (`side`), over the right panel's column (`code`) or over a maximised one (`max`),
 * over the text where it has no room beside it (`narrow`), over a page without a thread (`page`). `sheet`: the right panel is a sheet over
 * the window, which wins: no face.
 */
export type AssistantView = "sheet" | "side" | "code" | "max" | "narrow" | "page";

export interface AssistantPlacement {
  readonly view: AssistantView;
  /**
   * What the open panel lies over, which is dimmed and inert below the top bar: nothing (the side
   * column), the right panel's column, or everything.
   */
  readonly covers: "nothing" | "column" | "all";
  /** The open panel's width. */
  readonly width: number;
  /** Whether Bigger or Smaller means anything here. */
  readonly resizable: boolean;
}

const widthOver = (areaWidth: number, scale: number) =>
  areaWidth < PHONE_WIDTH
    ? Math.max(0, areaWidth - EDGE * 2)
    : Math.min(MAX_OVER_WIDTH * scale, areaWidth - EDGE - Math.max(40, areaWidth * 0.12));

/** On a page without a thread: beside what you read there, or over all of it. */
export function resolvePagePlacement(input: {
  readonly areaWidth: number;
  readonly big: boolean;
  readonly scale: number;
}): AssistantPlacement {
  const { areaWidth, big, scale } = input;
  const beside = MAX_BESIDE_WIDTH * scale;
  const roomy = areaWidth - beside - EDGE * 2 >= MIN_PAGE_BESIDE * scale;
  return roomy && !big
    ? { view: "page", covers: "nothing", width: beside, resizable: true }
    : { view: "page", covers: "all", width: widthOver(areaWidth, scale), resizable: roomy };
}

export function resolveAssistantPlacement(input: {
  readonly rightPanel: "closed" | "beside" | "maximized" | "sheet";
  /** The right panel's column. */
  readonly rightPanelWidth: number;
  readonly areaWidth: number;
  /** Free room right of the thread's text. */
  readonly freeRoom: number;
  /** The details card's width, which is also the narrowest side panel. */
  readonly cardWidth: number;
  readonly big: boolean;
  readonly scale: number;
}): AssistantPlacement {
  const { areaWidth, rightPanel, scale } = input;
  const overWidth = widthOver(areaWidth, scale);
  const over = (view: AssistantView, resizable: boolean): AssistantPlacement => ({
    view,
    covers: "all",
    width: overWidth,
    resizable,
  });
  if (rightPanel === "sheet") return over("sheet", false);
  if (rightPanel === "maximized") return over("max", false);
  if (rightPanel === "beside") {
    if (input.big) return over("code", true);
    return {
      view: "code",
      covers: "column",
      width: Math.max(0, Math.min(MAX_BESIDE_WIDTH * scale, input.rightPanelWidth - EDGE * 2)),
      resizable: true,
    };
  }
  const sideWidth = input.freeRoom - SIDE_COLUMN_AIR;
  if (sideWidth < input.cardWidth) return over("narrow", false);
  if (input.big) return over("side", true);
  return {
    view: "side",
    covers: "nothing",
    width: Math.min(sideWidth, Math.max(input.cardWidth, MAX_BESIDE_WIDTH * scale)),
    resizable: true,
  };
}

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
