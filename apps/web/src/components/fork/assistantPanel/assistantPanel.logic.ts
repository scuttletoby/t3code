/**
 * Fork (assistant panel): where the assistant's face and panel go. Sizes are
 * CSS px at a 16 px root font; `scale` is the root font over 16, as the details card grows with it.
 */

/** What the details card and a floating preview leave free at the bottom, for the face. */
export const FACE_ROW = 95;

const EDGE = 12;
/** What the details card keeps between itself and the text. */
const CLEARANCE = 32;
/** Beside a thread, which steps aside for it: no wider than a thread's own text. */
const MAX_SIDE_WIDTH = 720;
/** Over a right panel's column and beside a page without a thread, which stay where they are. */
const MAX_BESIDE_WIDTH = 440;
const MAX_OVER_WIDTH = 880;
/** Narrower than this is a phone: a strip of what lies under the panel would only take its room. */
const PHONE_WIDTH = 480;
/** What a page without a thread keeps beside the panel to stay in use; under it the panel covers it. */
const MIN_PAGE_BESIDE = 640;

/**
 * Beside the text (`side`), over the right panel's column (`code`) or over a maximised one (`max`),
 * over the text where the thread leaves no room (`narrow`), over a page without a thread (`page`). `sheet`: the right panel is a sheet over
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
  /** Where the thread's text goes while the panel is open; without it the text stays. */
  readonly aside?: ChatAside;
}

/** The thread's lane without the panel, as ChatCanvas lays it out. */
export interface ChatLane {
  readonly canvasWidth: number;
  /** The least the text keeps free at its left. */
  readonly padding: number;
  readonly left: number;
  readonly width: number;
  /** How wide a visual may be, in a lane of its own. */
  readonly htmlWidth: number;
}

/** The lane beside the open panel, in the terms of ChatCanvas's own variables. */
export interface ChatAside {
  readonly left: number;
  readonly start: number;
  readonly end: number;
  /** Only for visuals wider than the text. */
  readonly html: { readonly offset: number; readonly width: number } | null;
}

/** The text keeps its width and goes left as far as the panel needs; a wide visual ends beside it. */
function resolveChatAside(chat: ChatLane, panelWidth: number): ChatAside {
  const { canvasWidth, padding, width } = chat;
  const laneEnd = canvasWidth - EDGE - panelWidth - CLEARANCE;
  const left = Math.min(chat.left, laneEnd - width);
  const htmlWidth = Math.min(chat.htmlWidth, laneEnd - padding);
  const htmlLeft = Math.max(padding, Math.min(left + (width - htmlWidth) / 2, laneEnd - htmlWidth));
  return {
    left,
    start: left - padding,
    end: Math.max(0, canvasWidth - padding - left - width),
    html: htmlWidth > width ? { offset: htmlLeft - left, width: htmlWidth } : null,
  };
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
  readonly chat: ChatLane;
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
  const { chat } = input;
  // All the thread leaves free, on both sides: its text steps aside for the panel.
  const room = Math.floor(chat.canvasWidth - chat.padding - chat.width - CLEARANCE - EDGE);
  if (room < input.cardWidth) return over("narrow", false);
  const width = Math.min(room, Math.max(input.cardWidth, MAX_SIDE_WIDTH * scale));
  const beside = (panelWidth: number): AssistantPlacement => ({
    view: "side",
    covers: "nothing",
    width: panelWidth,
    resizable: true,
    aside: resolveChatAside(chat, panelWidth),
  });
  if (!input.big) return beside(width);
  // Over the text, which stays where the smaller panel has it.
  return overWidth <= room
    ? beside(overWidth)
    : { ...over("side", true), aside: resolveChatAside(chat, width) };
}
