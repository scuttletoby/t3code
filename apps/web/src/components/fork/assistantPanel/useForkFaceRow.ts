/**
 * Fork (assistant panel): keeps the face's row at the bottom of the side column free. The details
 * card ends above it, in one of its own smaller densities, and a floating preview stays above it.
 * Only what these two are told changes: the thread's own lane is laid out without it.
 */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { use } from "react";

import { useOwnerWindow } from "../../../lib/ownerWindow";
import { BackgroundThreadContext, HiddenThreadContext } from "../../chat/backgroundThread";
import type { resolveChatCanvasModel } from "../../chat/canvasStore";
import { FACE_ROW } from "./assistantPanel.logic";
import { useCornerAssistant } from "./useCornerAssistant";

type CanvasModel = Pick<
  ReturnType<typeof resolveChatCanvasModel>,
  "container" | "detailsCardPlacement" | "layout" | "preferredDetailsCard"
>;

const GAP = 12;
/** Under this an inline card has no use (threadDetailsCardLayout). */
const MIN_CARD = 160;

export function useForkFaceRow(
  canvas: CanvasModel,
  threadRef: ScopedThreadRef | null,
): Partial<Pick<CanvasModel, "detailsCardPlacement" | "layout">> {
  const sideChat = use(BackgroundThreadContext) && !use(HiddenThreadContext);
  const popout = useOwnerWindow() !== window;
  const hasFace = useCornerAssistant(threadRef) !== null && !sideChat && !popout;
  if (!hasFace) return {};
  const { container, detailsCardPlacement: card, layout } = canvas;
  // The card's width is 280 px at the normal font size, which is what the row grows with.
  const row = FACE_ROW * ((canvas.preferredDetailsCard?.width ?? 280) / 280);
  const { frame } = layout;
  const lowest = container.height - row - (frame?.height ?? 0);
  const covers =
    frame !== null && frame.x + frame.width > container.width - row && frame.y > lowest;
  const raised = frame !== null && covers ? { ...frame, y: Math.max(GAP, lowest) } : frame;
  if (card === null) return raised === frame ? {} : { layout: { ...layout, frame: raised } };
  const cardEnd = Math.min(
    container.height - row,
    raised !== null && raised.x < card.x + card.width && raised.x + raised.width > card.x
      ? raised.y - GAP
      : container.height,
  );
  return {
    layout: raised === frame ? layout : { ...layout, frame: raised },
    detailsCardPlacement: {
      ...card,
      height: Math.max(MIN_CARD, Math.min(card.height, cardEnd - card.y)),
    },
  };
}
