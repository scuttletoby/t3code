// Fork: while the bottom inset settles, a smooth follow started before the shrink can still be
// running, and Legend queues every instant end pin behind it, so the revealed earlier row shows
// while the list slides down. Like upstream's smooth resize pin, cut it with an instant one; the
// timeline calls this on viewport resizes and item size changes (the row is measured later).
import type { LegendListRef } from "@legendapp/list/react";
import { useRef } from "react";
import { flushSync } from "react-dom";

import { useStableCallback } from "~/hooks/useStableCallback";
import { resolveTimelineIsAtEnd } from "../../chat/MessagesTimeline.logic";

export function useForkInsetSettlePin(
  listRef: React.RefObject<LegendListRef | null>,
  insetSettling: boolean,
  maintainScrollAtEnd: unknown,
): (previousHeight?: number) => void {
  const pendingRef = useRef(false);
  return useStableCallback((previousHeight?: number) => {
    if (!insetSettling || !maintainScrollAtEnd) return;
    const list = listRef.current;
    if (!list) return;
    const state = list.getState();
    if (
      !state.isFollowingEnd &&
      !resolveTimelineIsAtEnd({ ...state, scrollLength: previousHeight ?? state.scrollLength })
    ) {
      return;
    }
    if (pendingRef.current) return;
    pendingRef.current = true;
    queueMicrotask(() => {
      pendingRef.current = false;
      if (listRef.current !== list) return;
      flushSync(() => void list.scrollToEnd({ animated: false }));
    });
  });
}
