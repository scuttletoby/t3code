/**
 * Fork (assistant panel): the thread's text steps left while the panel is open beside it. The lane
 * takes its new place at once, so nothing is wrapped or measured again on the way; what is on
 * screen then travels there as a picture (assistantPanel.css holds the lane's one rule).
 */
import { type RefObject, useLayoutEffect, useRef } from "react";

import { useOwnerWindow } from "../../../lib/ownerWindow";
import type { ChatAside } from "./assistantPanel.logic";
import { CHAT } from "./useAssistantPlacement";

/** Everything that stands in the thread's lane. The strip of turns stays at the window's edge. */
const IN_LANE = [
  '.messages-timeline-scroll > :not([data-testid="timeline-minimap"])',
  ".chat-composer-lane",
  ".chat-scroll-to-bottom",
  ".chat-banner-lane",
].join(",");
const TRAVEL = "fork-assistant-chat";
/** As the panel's own (--fork-assistant-motion). */
const EASING = "cubic-bezier(0.33, 0.3, 0.3, 1)";
const OPEN_MS = 300;
const CLOSE_MS = 260;

export function useChatAside(
  rootRef: RefObject<HTMLElement | null>,
  input: {
    readonly hostKey: string;
    /** The panel's own moment: the first open draws it closed before it moves. */
    readonly shown: boolean;
    readonly big: boolean;
    /** Where the text stands without the panel. */
    readonly left: number;
    readonly aside: ChatAside | undefined;
  },
): void {
  const { big, hostKey, left, shown } = input;
  const aside = shown ? input.aside : undefined;
  const { end, html, start } = aside ?? {};
  const htmlOffset = html?.offset;
  const htmlWidth = html?.width;
  const place = aside?.left ?? left;
  const ownerWindow = useOwnerWindow();
  const last = useRef<{ hostKey: string; shown: boolean; big: boolean; place: number } | null>(
    null,
  );

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- writes the lane on the workspace box, which upstream's chat view draws, and moves what stands in it
  useLayoutEffect(() => {
    const box = rootRef.current?.parentElement;
    if (!box) return;
    const before = last.current;
    last.current = { hostKey, shown, big, place };
    const lane = {
      "--fork-assistant-lane-start": start,
      "--fork-assistant-lane-end": end,
      "--fork-assistant-html-offset": htmlOffset,
      "--fork-assistant-html-width": htmlWidth,
    };
    box.toggleAttribute("data-fork-assistant-aside", start !== undefined);
    for (const [name, value] of Object.entries(lane)) {
      if (value !== undefined) box.style.setProperty(name, `${value}px`);
    }
    // Opening, closing and Bigger are a movement: a resized window or another thread is not.
    if (
      before !== null &&
      before.hostKey === hostKey &&
      (before.shown !== shown || before.big !== big) &&
      before.place !== place &&
      !ownerWindow.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      travel(box, before.place - place, shown ? OPEN_MS : CLOSE_MS);
    }
    // An assistant that is switched off while its panel is open gives the lane back.
    return () => {
      box.removeAttribute("data-fork-assistant-aside");
      for (const name of Object.keys(lane)) box.style.removeProperty(name);
    };
  }, [big, end, hostKey, htmlOffset, htmlWidth, ownerWindow, place, rootRef, shown, start]);
}

function travel(box: HTMLElement, distance: number, duration: number) {
  for (const element of box.querySelector(CHAT)?.querySelectorAll(IN_LANE) ?? []) {
    const running = element.getAnimations().filter((animation) => animation.id === TRAVEL);
    // Turned round half-way, it goes on from where it is.
    const now = running.length ? new DOMMatrixReadOnly(getComputedStyle(element).transform).m41 : 0;
    for (const animation of running) animation.cancel();
    element.animate([{ transform: `translateX(${now + distance}px)` }, { transform: "none" }], {
      id: TRAVEL,
      duration,
      easing: EASING,
    });
  }
}
