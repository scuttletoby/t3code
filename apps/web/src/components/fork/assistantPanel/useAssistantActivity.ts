/** Fork (assistant panel): what the assistant is doing now, from its thread as every list reads it. */
import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import { derivePendingThreadRequests } from "@t3tools/client-runtime/state/thread-requests";
import { hasUnseenCompletion } from "@t3tools/client-runtime/state/thread-status";
import type { ScopedThreadRef } from "@t3tools/contracts";

import {
  useQuietThreadProjection,
  useQuietThreadShell,
  useThreadProjection,
} from "../../../state/entities";
import { useUiStateStore } from "../../../uiStateStore";
import type { AssistantFaceMood } from "../assistantLook/AssistantFaceIcon";
import { resolveThreadLastVisitedAt } from "../../Sidebar.logic";
import { assistantMood, type UnseenReplies, unseenReplies } from "./assistantPanel.logic";

export function useAssistantActivity(threadRef: ScopedThreadRef): {
  readonly mood: AssistantFaceMood;
  readonly lastVisitedAt: string | null;
} {
  const shell = useQuietThreadShell(threadRef);
  const localVisit = useUiStateStore(
    (state) => state.threadLastVisitedAtById[scopedThreadKey(threadRef)],
  );
  if (shell === null) return { mood: "quiet", lastVisitedAt: null };
  const lastVisitedAt = resolveThreadLastVisitedAt(shell.lastVisitedAt, localVisit);
  return {
    mood: assistantMood({
      question: shell.hasPendingApprovals || shell.hasPendingUserInput,
      unseen: hasUnseenCompletion({ ...shell, lastVisitedAt }),
      working: threadRuntimeIsActive(shell.runtime),
    }),
    lastVisitedAt: lastVisitedAt ?? null,
  };
}

/** The replies since the last visit. Reads the thread's messages, so only asked for while there are some. */
export function useUnseenReplies(
  threadRef: ScopedThreadRef | null,
  lastVisitedAt: string | null,
): UnseenReplies | null {
  const projection = useThreadProjection(threadRef)?.projection;
  return projection === undefined ? null : unseenReplies(projection.messages, lastVisitedAt);
}

/** How many things the assistant waits on; one when its thread is not loaded. */
export function useQuestionCount(threadRef: ScopedThreadRef | null): number {
  const projection = useQuietThreadProjection(threadRef)?.projection;
  if (projection === undefined) return 1;
  const { approvals, userInputs } = derivePendingThreadRequests(projection);
  return Math.max(1, approvals.length + userInputs.length);
}
