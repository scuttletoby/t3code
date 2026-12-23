/**
 * Fork (assistant panel): what the stylesheet's transitions on data-open cannot do: a first closed
 * frame to start from, a width that slides without wrapping the text at each step, and no movement
 * when the window, not the person, chose another size.
 */
import {
  type RefObject,
  type TransitionEvent,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import { useOwnerWindow } from "../../../lib/ownerWindow";

interface PanelShape {
  readonly shown: boolean;
  readonly big: boolean;
  readonly place: string;
  readonly width: number;
}

export interface AssistantPanelMotion {
  /** Whether the panel's content is there; it stays from the first open on. */
  readonly mounted: boolean;
  readonly shown: boolean;
  readonly windowRef: RefObject<HTMLDivElement | null>;
  readonly onTransitionEnd: (event: TransitionEvent<HTMLElement>) => void;
}

const px = (value: number) => `${value}px`;

export function useAssistantPanelMotion(input: {
  readonly cornerRef: RefObject<HTMLElement | null>;
  readonly open: boolean;
  readonly big: boolean;
  /** What the panel lies on; another one is another place, not a movement. */
  readonly place: string;
  readonly width: number;
}): AssistantPanelMotion {
  const { big, cornerRef, open, place, width } = input;
  const ownerWindow = useOwnerWindow();
  const windowRef = useRef<HTMLDivElement | null>(null);
  // A chat view that replaces another one while the panel is open shows it open at once.
  const [ready, setReady] = useState(open);
  const mounted = open || ready;
  const shown = open && ready;
  const last = useRef<PanelShape | null>(null);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- the first open has to paint the panel closed before it can move
  useEffect(() => {
    if (!open || ready) return;
    const frame = ownerWindow.requestAnimationFrame(() => {
      windowRef.current?.getBoundingClientRect();
      setReady(true);
    });
    return () => ownerWindow.cancelAnimationFrame(frame);
  }, [open, ownerWindow, ready]);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- writes the panel's width and slide on its elements: the slide starts from where the panel is on screen
  useLayoutEffect(() => {
    if (!mounted) return;
    const corner = cornerRef.current;
    const frame = windowRef.current;
    const moving = frame?.firstElementChild;
    const content = moving?.firstElementChild;
    if (!corner || !frame || !moving || !(content instanceof HTMLElement)) return;
    const before = last.current;
    // Closed or closing it keeps its size; the next open takes the right one.
    if (before !== null && !shown) {
      last.current = { ...before, shown };
      return;
    }
    last.current = { shown, big, place, width };
    const slides =
      before !== null &&
      before.shown &&
      before.big !== big &&
      before.place === place &&
      !ownerWindow.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (slides) {
      const visible = frame.getBoundingClientRect().right - moving.getBoundingClientRect().left;
      const wide = Math.max(frame.offsetWidth, width);
      if (Math.abs(visible - width) >= 1) {
        slide(corner, frame, content, { width, wide, visible });
        return;
      }
    }
    // Still, only for a panel that is open: an opening one has just started to move.
    settle(before?.shown === true ? corner : null, frame, content, width);
  }, [big, cornerRef, mounted, ownerWindow, place, shown, width]);

  return {
    mounted,
    shown,
    windowRef,
    onTransitionEnd: (event) => {
      const corner = cornerRef.current;
      const frame = windowRef.current;
      const moving = frame?.firstElementChild;
      const content = moving?.firstElementChild;
      if (!corner || event.target !== moving || !(content instanceof HTMLElement)) return;
      if (frame?.dataset.sliding !== undefined && last.current !== null) {
        settle(corner, frame, content, last.current.width);
      }
    },
  };
}

/** The text wraps once, now; then only the left edge moves. */
function slide(
  corner: HTMLElement,
  frame: HTMLElement,
  content: HTMLElement,
  size: { readonly width: number; readonly wide: number; readonly visible: number },
) {
  corner.dataset.still = "panel";
  frame.dataset.sliding = "";
  frame.style.width = px(size.wide);
  content.style.width = px(size.width);
  frame.style.setProperty("--x", px(size.wide - size.visible));
  frame.getBoundingClientRect();
  delete corner.dataset.still;
  frame.style.setProperty("--x", px(size.wide - size.width));
}

/** Takes the size at once; `still` is the corner to hold while it does. */
function settle(
  still: HTMLElement | null,
  frame: HTMLElement,
  content: HTMLElement,
  width: number,
) {
  if (still) still.dataset.still = "all";
  delete frame.dataset.sliding;
  frame.style.width = px(width);
  content.style.width = px(width);
  frame.style.setProperty("--x", "0px");
  if (!still) return;
  frame.getBoundingClientRect();
  delete still.dataset.still;
}
