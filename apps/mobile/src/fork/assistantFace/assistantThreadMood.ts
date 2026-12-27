/** Fork (assistant): the face's mood from its thread, for the face and the app icon's count alike. */
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import {
  type AssistantFaceMood,
  assistantMood,
  isWaitingOnPerson,
} from "@t3tools/client-runtime/state/thread-roles";

import { threadHasUnseenCompletion } from "@t3tools/client-runtime/state/thread-list";

/** Upstream's unread rule for `new`: a run you stopped does not count. */
export const assistantThreadMood = (thread: EnvironmentThreadShell): AssistantFaceMood =>
  assistantMood({
    question: isWaitingOnPerson(thread),
    unseen: threadHasUnseenCompletion(thread),
    working: threadRuntimeIsActive(thread.runtime),
  });
