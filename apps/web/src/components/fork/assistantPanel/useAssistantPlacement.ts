/**
 * Fork (assistant panel): measures the workspace the corner sits in: how wide the thread and its
 * right panel are, and which lane the thread's text has in it.
 */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { type RefObject, useLayoutEffect, useState } from "react";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { observeResize } from "../../../lib/observeResize";
import { selectThreadPanelOpen, useRightPanelStore } from "../../../rightPanelStore";
import {
  type ChatCanvasStore,
  resolveChatCanvasModel,
  selectCanvasMeasurements,
} from "../../chat/canvasStore";
import type { ChatCanvasPreview } from "../../chat/chatCanvasLayout";
import {
  type AssistantPlacement,
  type ChatLane,
  resolveAssistantPlacement,
} from "./assistantPanel.logic";
import { useAssistantPanelStore } from "./assistantPanelStore";

export interface AssistantHostLayout {
  readonly hostRef: ScopedThreadRef;
  readonly canvasStore: ChatCanvasStore;
  readonly preview: ChatCanvasPreview | null;
  readonly rightPanelOpen: boolean;
  readonly rightPanelMaximized: boolean;
  readonly rightPanelSheet: boolean;
}

export const CHAT_COLUMN = ":scope > [data-chat-column]";
export const RIGHT_PANEL = ':scope > [data-preview-panel-mode="inline"]';
/** The thread and its message box; a terminal drawer opening under it makes it shorter. */
export const CHAT = `${CHAT_COLUMN} [data-chat-canvas]`;

const EMPTY = {
  width: 0,
  panelWidth: 0,
  drawerHeight: 0,
  scale: 1,
};
type Measured = typeof EMPTY;

const same = (a: Measured, b: Measured) =>
  (Object.keys(EMPTY) as Array<keyof Measured>).every((key) => a[key] === b[key]);

function below(box: HTMLElement): number {
  const column = box.querySelector(CHAT_COLUMN)?.getBoundingClientRect();
  const chat = box.querySelector(CHAT)?.getBoundingClientRect();
  return column && chat ? Math.max(0, column.bottom - chat.bottom) : 0;
}

function measure(box: HTMLElement): Measured {
  const root = box.ownerDocument.documentElement;
  return {
    width: Math.round(box.getBoundingClientRect().width),
    panelWidth: Math.round(box.querySelector(RIGHT_PANEL)?.getBoundingClientRect().width ?? 0),
    // What sits under the chat in its column: an open terminal drawer.
    drawerHeight: Math.round(below(box)),
    scale: (Number.parseFloat(getComputedStyle(root).fontSize) || 16) / 16,
  };
}

export function useAssistantPlacement(
  rootRef: RefObject<HTMLElement | null>,
  host: AssistantHostLayout,
): AssistantPlacement & { readonly measured: Measured; readonly chat: ChatLane } {
  const { hostRef, preview, rightPanelMaximized, rightPanelOpen, rightPanelSheet } = host;
  const big = useAssistantPanelStore((state) => state.big);
  const cardOpen = useRightPanelStore((state) =>
    selectThreadPanelOpen(state.threadPanelVisibilityByThreadKey, hostRef, "inline"),
  );
  // The lane upstream gives the text: useChatAside moves it without changing what this reads.
  const chat = useStore(
    host.canvasStore,
    useShallow((state): ChatLane => {
      const { container, lane, layout } = resolveChatCanvasModel({
        measurements: selectCanvasMeasurements(state, rightPanelOpen),
        detailsCardMeasurement: state.detailsCardMeasurement,
        threadRef: hostRef,
        preview,
        detailsCardInlineOpen: cardOpen,
      });
      return {
        canvasWidth: container.width,
        padding: lane.padding,
        left: layout.chat.left,
        width: layout.chat.width,
        htmlWidth: layout.htmlPreview.width,
      };
    }),
  );
  const cardWidth = useStore(
    host.canvasStore,
    (state) => selectCanvasMeasurements(state, rightPanelOpen).detailsCardWidth,
  );
  const [measured, setMeasured] = useState(EMPTY);
  // The right panel comes and goes as the thread changes, so what is
  // watched is looked up again after each render.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- measures the workspace box and its columns with a ResizeObserver, which only the laid-out DOM knows
  useLayoutEffect(() => {
    const box = rootRef.current?.parentElement;
    if (!box) return;
    const update = () => {
      const next = measure(box);
      setMeasured((current) => (same(current, next) ? current : next));
    };
    update();
    const watched = [
      box,
      box.querySelector(CHAT_COLUMN),
      box.querySelector(RIGHT_PANEL),
      box.querySelector(CHAT),
    ].filter((element) => element !== null);
    return observeResize(watched, update);
  });
  const rightPanel = !rightPanelOpen
    ? "closed"
    : rightPanelSheet
      ? "sheet"
      : rightPanelMaximized
        ? "maximized"
        : "beside";
  return {
    ...resolveAssistantPlacement({
      rightPanel,
      rightPanelWidth: measured.panelWidth,
      areaWidth: measured.width,
      chat,
      cardWidth,
      big,
      scale: measured.scale,
    }),
    measured,
    chat,
  };
}
