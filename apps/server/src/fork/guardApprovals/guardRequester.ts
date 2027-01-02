/**
 * Fork (issues 3364, 3377): whether somebody still waits for what a thread asked the owner for (a
 * refused command, a step). Only a proof ends a card: the thread is archived or deleted; its task was
 * cancelled; or its task ended, it worked on after it asked, and its last message does not name the
 * request. Anything unread or unclear waits.
 */
import { type OrchestrationV2ThreadShell, ThreadId } from "@t3tools/contracts";
import { latestExecutedRun } from "@t3tools/shared/orchestrationV2ThreadError";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import type { Waits } from "../../waits/WaitWorker.ts";
import { inactiveThread } from "../needsYou/needsYouSteps.ts";
import { helperActivity } from "../stopFinishedChildren.ts";
import { type Asked, REQUESTER_ITEMS, stoppedFor, wentOnWithout } from "./wentOnWithout.ts";

/** `gone`: archived or deleted. `cancelled`: its task was stopped. `wentOn`: it ended without it. */
export type Requester = "waits" | "gone" | "cancelled" | "wentOn";

type Threads = Pick<
  ThreadManagement.ThreadManagementService["Service"],
  "getThreadShell" | "getThreadRecords"
>;

/** The thread's runs and the items the proof reads. */
const readWork = (threads: Threads, threadId: ThreadId) =>
  threads.getThreadRecords(threadId, ["runs", "turnItems"], { turnItemTypes: REQUESTER_ITEMS });

/** A run someone stopped: a restart of the server also interrupts one, but goes on with it. */
const stopped = Effect.fn("fork.guardRequester.stopped")(function* (
  threads: Threads,
  shell: OrchestrationV2ThreadShell,
) {
  const parentId = shell.lineage.parentThreadId;
  if (shell.lineage.relationshipToParent === "subagent" && parentId !== null) {
    const { subagents } = yield* threads.getThreadRecords(parentId, ["subagents"], {
      subagentChildThreadIds: [shell.id],
    });
    const tasks = subagents.filter(
      (task) => task.childThreadId === shell.id && task.origin === "app_owned",
    );
    return tasks.length > 0 && tasks.every((task) => task.status === "cancelled");
  }
  // A linked machine's helper: its task is there, but a cancel of it stops the run here.
  const { runs } = yield* threads.getThreadRecords(shell.id, ["runs"]);
  const last = latestExecutedRun(runs);
  if (last === null || (last.status !== "interrupted" && last.status !== "cancelled")) return false;
  const { turnItems } = yield* threads.getThreadRecords(shell.id, ["turnItems"], {
    turnItemTypes: ["run_interrupt_request"],
    turnItemRunIds: [last.id],
  });
  return turnItems.some(
    (item) =>
      item.type === "run_interrupt_request" &&
      item.runId === last.id &&
      item.status !== "cancelled",
  );
});

export const requesterOf = (threads: Threads, waits: Pick<Waits["Service"], "list">) => {
  const activity = helperActivity(threads, waits);
  // A kept card is asked about again every few minutes: an unchanged thread is not read again.
  const kept = new Map<string, number>();
  return (request: Asked & { readonly threadId: string | null }): Effect.Effect<Requester> =>
    Effect.gen(function* () {
      if (request.threadId === null) return "waits";
      const threadId = ThreadId.make(request.threadId);
      const shell = yield* threads.getThreadShell(threadId);
      if (shell === null) return "waits";
      if (inactiveThread(shell)) return "gone";
      const changed = DateTime.toEpochMillis(shell.updatedAt);
      if (kept.get(request.id) === changed) return "waits";
      if ((yield* activity(threadId)) !== "idle") return "waits";
      if (yield* stopped(threads, shell)) {
        kept.delete(request.id);
        return "cancelled";
      }
      const { turnItems, runs } = yield* readWork(threads, threadId);
      // A run that failed or was cut off delivered nothing: whether its work is over is not known.
      const delivered = latestExecutedRun(runs)?.status === "completed";
      if (delivered && wentOnWithout(turnItems, request, runs)) {
        kept.delete(request.id);
        return "wentOn";
      }
      kept.set(request.id, changed);
      return "waits";
    }).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("owner cards: whether a requester still waits cannot be read", {
          id: request.id,
          cause,
        }).pipe(Effect.as("waits" as const)),
      ),
    );
};

/**
 * Whether the thread stopped and waits for a request an older guard kit filed by itself (issue 3377):
 * no run is active and nothing proves it went on. Until then that request is no card. A thread that
 * cannot be read counts as waiting, so a real request is never lost.
 */
export const stoppedToWait = (threads: Threads) => (request: Asked & { threadId: string | null }) =>
  Effect.gen(function* () {
    if (request.threadId === null) return true;
    const threadId = ThreadId.make(request.threadId);
    const { runs, turnItems } = yield* readWork(threads, threadId);
    return stoppedFor(turnItems, request, runs);
  }).pipe(
    Effect.catchCause((cause) =>
      Effect.logWarning("guard approvals: whether a thread waits cannot be read", {
        id: request.id,
        cause,
      }).pipe(Effect.as(true)),
    ),
  );
