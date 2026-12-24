// Fork (assistant panel): where the panel goes for each window.
import { describe, expect, it } from "vite-plus/test";

import { resolveAssistantPlacement, resolvePagePlacement } from "./assistantPanel.logic";

type Input = Parameters<typeof resolveAssistantPlacement>[0];
/** The thread's lane in a window this wide, as ChatCanvas centres it. */
const lane = (canvasWidth: number, width = 768, htmlWidth = width): Input["chat"] => ({
  canvasWidth,
  padding: 48,
  left: (canvasWidth - width) / 2,
  width,
  htmlWidth,
});
const place = (input: Partial<Input>) =>
  resolveAssistantPlacement({
    rightPanel: "closed",
    rightPanelWidth: 0,
    areaWidth: 1600,
    chat: lane(1600),
    cardWidth: 280,
    big: false,
    scale: 1,
    ...input,
  });

describe("resolveAssistantPlacement", () => {
  it.each<[string, Partial<Input>, ReturnType<typeof place>]>([
    [
      "the text steps aside, no further than the panel needs",
      {},
      {
        view: "side",
        covers: "nothing",
        width: 720,
        resizable: true,
        aside: { left: 68, start: 20, end: 716, html: null },
      },
    ],
    [
      "less room: the text goes to the edge and the panel takes the rest",
      { chat: lane(1400) },
      {
        view: "side",
        covers: "nothing",
        width: 540,
        resizable: true,
        aside: { left: 48, start: 0, end: 536, html: null },
      },
    ],
    [
      "room enough already: the text stays",
      { chat: lane(2400) },
      {
        view: "side",
        covers: "nothing",
        width: 720,
        resizable: true,
        aside: { left: 816, start: 768, end: 768, html: null },
      },
    ],
    [
      "a visual wider than the text ends beside the panel",
      { chat: lane(1600, 768, 1100) },
      {
        view: "side",
        covers: "nothing",
        width: 720,
        resizable: true,
        aside: { left: 68, start: 20, end: 716, html: { offset: -20, width: 788 } },
      },
    ],
    [
      "one pixel short of the card: over the thread",
      { chat: lane(1139), areaWidth: 640 },
      { view: "narrow", covers: "all", width: 551.2, resizable: false },
    ],
    [
      "a phone: over the thread from edge to edge",
      { chat: lane(390, 366), areaWidth: 390 },
      { view: "narrow", covers: "all", width: 366, resizable: false },
    ],
    [
      "over the code panel's column only, inside its edges",
      { rightPanel: "beside", rightPanelWidth: 400 },
      { view: "code", covers: "column", width: 376, resizable: true },
    ],
    [
      "a wide code panel does not make it wider than beside the text",
      { rightPanel: "beside", rightPanelWidth: 900 },
      { view: "code", covers: "column", width: 440, resizable: true },
    ],
    [
      "big: over everything, and the way back stays",
      { rightPanel: "beside", rightPanelWidth: 540, big: true },
      { view: "code", covers: "all", width: 880, resizable: true },
    ],
    [
      "big: over the text, which stays where the smaller panel has it",
      { big: true },
      {
        view: "side",
        covers: "all",
        width: 880,
        resizable: true,
        aside: { left: 68, start: 20, end: 716, html: null },
      },
    ],
    [
      "big, where a thread leaves room for that too: beside the text",
      { big: true, areaWidth: 2000, chat: lane(2000) },
      {
        view: "side",
        covers: "nothing",
        width: 880,
        resizable: true,
        aside: { left: 308, start: 260, end: 876, html: null },
      },
    ],
    [
      "a code panel over the whole window has one size, also when big is remembered",
      { rightPanel: "maximized", big: true, areaWidth: 700 },
      { view: "max", covers: "all", width: 604, resizable: false },
    ],
    [
      "a larger interface font scales the card, the panel and its limit together",
      { chat: lane(2000, 960), cardWidth: 350, scale: 1.25 },
      {
        view: "side",
        covers: "nothing",
        width: 900,
        resizable: true,
        aside: { left: 96, start: 48, end: 896, html: null },
      },
    ],
  ])("%s", (_name, input, expected) => {
    expect(place(input)).toEqual(expected);
  });
});

describe("resolvePagePlacement", () => {
  it.each<[string, Partial<Parameters<typeof resolvePagePlacement>[0]>, object]>([
    ["beside the page while it keeps room", {}, { covers: "nothing", width: 440, resizable: true }],
    ["big: over the page", { big: true }, { covers: "all", width: 880, resizable: true }],
    [
      "one pixel short of room: over the page, with one size",
      { areaWidth: 1103 },
      { covers: "all", resizable: false },
    ],
  ])("%s", (_name, input, expected) => {
    expect(resolvePagePlacement({ areaWidth: 1104, big: false, scale: 1, ...input })).toMatchObject(
      { view: "page", ...expected },
    );
  });
});
