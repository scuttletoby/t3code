/** Fork (assistant): which assistant this phone shows, and what it is doing now. */
import { useAtomValue } from "@effect/atom-react";
import { derivePendingThreadRequests } from "@t3tools/client-runtime/state/thread-requests";
import {
  assistantFaceLabel,
  type AssistantFaceMood,
  unseenReplies,
} from "@t3tools/client-runtime/state/thread-roles";
import {
  EMPTY_ENVIRONMENT_THREAD_STATE,
  type EnvironmentThreadState,
} from "@t3tools/client-runtime/state/threads";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import * as Option from "effect/Option";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";

import { useQuietThreadShell } from "../../state/entities";
import { environmentThreads } from "../../state/threads";
import { forkShownAssistantAtom } from "../calmSidebar/threadRolesAtom";
import { assistantThreadMood } from "./assistantThreadMood";

export interface ShownAssistant {
  readonly threadRef: ScopedThreadRef;
  readonly mood: AssistantFaceMood;
  /** How many answers are new, or how many questions wait; 0: neither. */
  readonly news: number;
  readonly label: string;
}

const EMPTY_THREAD_STATE_ATOM = Atom.make(AsyncResult.success(EMPTY_ENVIRONMENT_THREAD_STATE)).pipe(
  Atom.withLabel("fork-assistant-face-thread:empty"),
);

/** One thread's loaded state while both ids are given (upstream removed its copy, unused there). */
function useEnvironmentThread(
  environmentId: EnvironmentId | null,
  threadId: ThreadId | null,
): EnvironmentThreadState {
  const result = useAtomValue(
    environmentId !== null && threadId !== null
      ? environmentThreads.stateAtom(environmentId, threadId)
      : EMPTY_THREAD_STATE_ATOM,
  );
  return AsyncResult.getOrElse(
    result,
    () => EMPTY_ENVIRONMENT_THREAD_STATE,
  ) as EnvironmentThreadState;
}

export function useAssistantFace(): ShownAssistant | null {
  const threadRef = useAtomValue(forkShownAssistantAtom);
  const shell = useQuietThreadShell(threadRef);
  const mood = shell === null ? "quiet" : assistantThreadMood(shell);
  const says = mood === "new" || mood === "question";
  // Its messages are read only while there is something to count.
  const loaded = useEnvironmentThread(
    says && threadRef !== null ? threadRef.environmentId : null,
    says && threadRef !== null ? threadRef.threadId : null,
  );
  if (threadRef === null) return null;
  const projection = Option.getOrUndefined(loaded.data);
  let news = 0;
  if (says) {
    news = 1;
    if (projection !== undefined && mood === "new") {
      news = unseenReplies(projection.messages, shell?.lastVisitedAt ?? null)?.count ?? 1;
    } else if (projection !== undefined) {
      const { approvals, userInputs } = derivePendingThreadRequests(projection);
      news = Math.max(1, approvals.length + userInputs.length);
    }
  }
  return { threadRef, mood, news, label: assistantFaceLabel(mood, news) };
}
