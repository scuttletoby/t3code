/**
 * Fork (assistant panel): where the corner goes on a page that shows no thread: over the page's own
 * box, which is found beside the corner and measured, since each page draws its own.
 */
import { type RefObject, useLayoutEffect, useState } from "react";

import { observeResize } from "../../../lib/observeResize";
import { type AssistantPlacement, resolvePagePlacement } from "./assistantPanel.logic";
import { useAssistantPanelStore } from "./assistantPanelStore";

export const PAGE = ':scope > [data-slot="sidebar-inset"]';

interface PageBox {
  readonly left: number;
  readonly width: number;
  readonly scale: number;
}

const same = (a: PageBox | null, b: PageBox | null) =>
  a === b || (a?.left === b?.left && a?.width === b?.width && a?.scale === b?.scale);

function measure(page: Element | null | undefined): PageBox | null {
  if (!page) return null;
  const { left, width } = page.getBoundingClientRect();
  const font = Number.parseFloat(getComputedStyle(page.ownerDocument.documentElement).fontSize);
  return { left: Math.round(left), width: Math.round(width), scale: (font || 16) / 16 };
}

/** Null while there is no page to sit on, as in the moment before a new chat opens. */
export function usePagePlacement(boxRef: RefObject<HTMLElement | null>): {
  readonly box: PageBox;
  readonly placement: AssistantPlacement;
} | null {
  const big = useAssistantPanelStore((state) => state.big);
  const [box, setBox] = useState<PageBox | null>(null);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- measures the page the router drew beside this element, with observers, as only the laid-out DOM knows it
  useLayoutEffect(() => {
    const parent = boxRef.current?.parentElement;
    if (!parent) return;
    let page: Element | null = null;
    let stop: (() => void) | undefined;
    const update = () => {
      const next = measure(page);
      setBox((current) => (same(current, next) ? current : next));
    };
    const look = () => {
      const now = parent.querySelector(PAGE);
      if (now !== page) {
        stop?.();
        page = now;
        // The parent too: the sidebar can move a page that keeps its width.
        stop = now === null ? undefined : observeResize([now, parent], update);
      }
      update();
    };
    look();
    const pages = new MutationObserver(look);
    pages.observe(parent, { childList: true });
    return () => {
      pages.disconnect();
      stop?.();
    };
  }, [boxRef]);
  if (box === null) return null;
  return { box, placement: resolvePagePlacement({ areaWidth: box.width, big, scale: box.scale }) };
}
