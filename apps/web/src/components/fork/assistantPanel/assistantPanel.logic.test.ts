// Fork (assistant panel): where the panel goes for each window, and what counts as new.
import * as DateTime from "effect/DateTime";
import { describe, expect, it } from "vite-plus/test";

import {
  resolveAssistantPlacement,
  resolvePagePlacement,
  unseenReplies,
} from "./assistantPanel.logic";

type Input = Parameters<typeof resolveAssistantPlacement>[0];
const place = (input: Partial<Input>) =>
  resolveAssistantPlacement({
    rightPanel: "closed",
    rightPanelWidth: 0,
    areaWidth: 1600,
    freeRoom: 324,
    cardWidth: 280,
    big: false,
    scale: 1,
    ...input,
  });

describe("resolveAssistantPlacement", () => {
  it.each<[string, Partial<Input>, ReturnType<typeof place>]>([
    [
      "beside the text, in the details card's column",
      {},
      { view: "side", covers: "nothing", width: 280, resizable: true },
    ],
    [
      "wider where the text leaves more, up to 440",
      { freeRoom: 900 },
      { view: "side", covers: "nothing", width: 440, resizable: true },
    ],
    [
      "one pixel short of the card: over the thread",
      { freeRoom: 323, areaWidth: 640 },
      { view: "narrow", covers: "all", width: 551.2, resizable: false },
    ],
    [
      "a phone: over the thread from edge to edge",
      { freeRoom: 0, areaWidth: 390 },
      { view: "narrow", covers: "all", width: 366, resizable: false },
    ],
    [
      "over the code panel's column only, inside its edges",
      { rightPanel: "beside", rightPanelWidth: 400, freeRoom: 0 },
      { view: "code", covers: "column", width: 376, resizable: true },
    ],
    [
      "a wide code panel does not make it wider than beside the text",
      { rightPanel: "beside", rightPanelWidth: 900, freeRoom: 0 },
      { view: "code", covers: "column", width: 440, resizable: true },
    ],
    [
      "big: over everything, and the way back stays",
      { rightPanel: "beside", rightPanelWidth: 540, big: true },
      { view: "code", covers: "all", width: 880, resizable: true },
    ],
    [
      "a code panel over the whole window has one size, also when big is remembered",
      { rightPanel: "maximized", big: true, areaWidth: 700 },
      { view: "max", covers: "all", width: 604, resizable: false },
    ],
    [
      "a larger interface font scales the card, the panel and its limit together",
      { freeRoom: 900, cardWidth: 350, scale: 1.25 },
      { view: "side", covers: "nothing", width: 550, resizable: true },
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

describe("unseenReplies", () => {
  const message = (id: string, runId: string | null, minute: number, role = "assistant") => ({
    id,
    runId,
    role,
    text: id,
    createdAt: DateTime.makeUnsafe(`2026-12-23T10:${String(minute).padStart(2, "0")}:00.000Z`),
  });
  const messages = [
    message("old", "run-1", 1),
    message("first", "run-2", 5),
    message("second", "run-2", 6),
    message("mine", null, 7, "user"),
    message("third", "run-3", 8),
  ];

  it("counts the turns that answered since the last visit, from the first message on", () => {
    expect(unseenReplies(messages, "2026-12-23T10:02:00.000Z")).toEqual({
      count: 2,
      firstMessageId: "first",
    });
  });

  it("has nothing new without a visit to count from, or after the last message", () => {
    expect(unseenReplies(messages, null)).toBeNull();
    expect(unseenReplies(messages, "2026-12-23T10:30:00.000Z")).toBeNull();
  });
});
