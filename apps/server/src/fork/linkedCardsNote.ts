/**
 * Fork (issue 3377): the result of a task on a linked machine names the cards its thread left open
 * there (the seat is peer/RemoteDelegation.ts `complete`). A machine before this issue says nothing
 * of them. One that does not answer now is named, for its cards may still be shown.
 */
import type { NodeId, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { noted } from "./openCardsNote.ts";
import { ambientReader } from "./remoteTaskPrompts.ts";
import { CARDS_PREFIX } from "./taskCards.ts";

type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">;

export const make = Effect.fn("fork.linkedCardsNote.make")(function* (threads: Threads) {
  const read = yield* ambientReader;
  /** The result with the note. A cancelled task's cards go by themselves there. */
  return Effect.fn("fork.linkedCardsNote")(
    function* (parentThreadId: ThreadId, taskId: NodeId, status: string, result: string) {
      if (status === "cancelled" || result.includes(CARDS_PREFIX)) return result;
      const { subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
        subagentIds: [taskId],
      });
      const task = subagents.find((each) => each.id === taskId);
      const remote = task?.remoteChild;
      // A task that has its result keeps it: nothing to ask for.
      if (remote === undefined || task?.result != null) return result;
      const answer = yield* read(remote);
      if (answer.type === "known")
        return noted(result, answer.prompts.cards ?? [], { threadId: remote.threadId, remote });
      return answer.reason === "unreachable"
        ? `${result}\n\n${CARDS_PREFIX} ${remote.label} did not say whether this task left a card for the owner there. Ask it later: t3_pending_request list with environmentId ${remote.environmentId} and threadId ${remote.threadId}.`
        : result;
    },
    (effect, _parentThreadId, taskId, _status, result) =>
      effect.pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("linked-cards-note.result-as-it-was", { taskId, cause }).pipe(
            Effect.as(result),
          ),
        ),
      ),
  );
});
