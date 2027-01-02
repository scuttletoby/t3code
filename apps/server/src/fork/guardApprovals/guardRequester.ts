/**
 * Fork (issue 3364): whether somebody still waits for the answer to a refused command. Only a
 * proof ends a card: the thread is archived or deleted, or its task ended, it worked on after the
 * refusal, and its last message does not name the request. Anything unread or unclear waits.
 */
import { ThreadId } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import type { Waits } from "../../waits/WaitWorker.ts";
import { inactiveThread } from "../needsYou/needsYouSteps.ts";
import { helperActivity } from "../stopFinishedChildren.ts";
import type { GuardRequest } from "./guardApprovalsStore.ts";
import { REQUESTER_ITEMS, wentOnWithout } from "./wentOnWithout.ts";

/** `gone`: archived or deleted. `wentOn`: its task ended without the command. */
export type Requester = "waits" | "gone" | "wentOn";

type Threads = Pick<
  ThreadManagement.ThreadManagementService["Service"],
  "getThreadShell" | "getThreadRecords"
>;

export const requesterOf = (threads: Threads, waits: Pick<Waits["Service"], "list">) => {
  const activity = helperActivity(threads, waits);
  // A kept card is asked about again every few minutes: an unchanged thread is not read again.
  const kept = new Map<string, number>();
  return (request: Pick<GuardRequest, "id" | "createdAt" | "threadId">): Effect.Effect<Requester> =>
    Effect.gen(function* () {
      if (request.threadId === null) return "waits";
      const threadId = ThreadId.make(request.threadId);
      const shell = yield* threads.getThreadShell(threadId);
      if (shell === null) return "waits";
      if (inactiveThread(shell)) return "gone";
      const changed = DateTime.toEpochMillis(shell.updatedAt);
      if (kept.get(request.id) === changed) return "waits";
      if ((yield* activity(threadId)) !== "idle") return "waits";
      const { turnItems } = yield* threads.getThreadRecords(threadId, ["turnItems"], {
        turnItemTypes: REQUESTER_ITEMS,
      });
      if (wentOnWithout(turnItems, request)) {
        kept.delete(request.id);
        return "wentOn";
      }
      kept.set(request.id, changed);
      return "waits";
    }).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("guard approvals: whether a requester still waits cannot be read", {
          id: request.id,
          cause,
        }).pipe(Effect.as("waits" as const)),
      ),
    );
};
