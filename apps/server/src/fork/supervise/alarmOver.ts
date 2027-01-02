/**
 * Fork (issue 3213): whether one alarm's reason is gone, read from the records as they are now. A
 * tick judges everything and takes seconds; this reads only what the alarm names, right before its
 * message goes out and again before that message starts a turn. Only a fact that ends the alarm
 * counts: what is missing or cannot be read leaves it standing.
 */
import { type OrchestrationV2Subagent, ThreadId } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import type { ProjectionStoreV2Shape } from "../../orchestration-v2/ProjectionStore.ts";
import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import type * as WaitStore from "../../waits/WaitStore.ts";
import {
  isDelegatedTask,
  isEndedTask,
  reminderKey,
  resultDelivery,
  toldReminderKeys,
} from "../delegatedResults/delegatedResults.ts";
import type { LedgerEntry } from "./ladder.ts";
import { isReadOf, runStatus, type SourceRead } from "./sources.ts";

/** The parent's newest runs looked at for a read of the result. */
const PARENT_RUNS = 5;

export const makeAlarmOver = (input: {
  readonly threads: ThreadManagement.ThreadManagementService["Service"];
  readonly projections: Pick<ProjectionStoreV2Shape, "getThreadsWithPullRequests">;
  readonly waits: Pick<WaitStore.WaitStore, "load">;
  readonly resultReads: (
    parent: string,
    runIds: ReadonlyArray<string>,
  ) => Effect.Effect<ReadonlyArray<SourceRead>>;
}) => {
  const { threads } = input;

  /** The parent's tasks whose result is still out, or that still run. */
  const openTasks = (parent: ThreadId) =>
    threads
      .getThreadRecords(parent, ["subagents"], { omitSettledSubagents: true })
      .pipe(Effect.map(({ subagents }) => subagents.filter(isDelegatedTask)));

  /** Its result was taken: delivered, acknowledged or disposed, or read by the parent since it ended. */
  const taken = Effect.fnUntraced(function* (
    parent: ThreadId,
    task: OrchestrationV2Subagent | undefined,
  ) {
    if (task === undefined || resultDelivery(task) === "settled") return true;
    if (!isEndedTask(task) || task.completedAt === null) return false;
    const ended = DateTime.toEpochMillis(task.completedAt);
    const { runs } = yield* threads.getThreadRecords(parent, ["runs"], {
      latestRunLimit: PARENT_RUNS,
    });
    const reads = yield* input.resultReads(
      parent,
      runs.map((run) => run.id),
    );
    return reads.some(
      (read) =>
        read.at >= ended &&
        isReadOf(read, {
          id: task.id,
          parent,
          child: task.childThreadId,
          ...(task.remoteChild === undefined ? {} : { remote: task.remoteChild }),
        }),
    );
  });

  const reportOver = Effect.fnUntraced(function* (entry: LedgerEntry) {
    const parent = entry.told[0];
    if (parent === undefined || entry.task === undefined) return false;
    const parentId = ThreadId.make(parent);
    const open = yield* openTasks(parentId);
    return yield* taken(
      parentId,
      open.find((task) => task.id === entry.task),
    );
  });

  /** The run it is about is not the child's working run any more. */
  const childMovedOn = Effect.fnUntraced(function* (entry: LedgerEntry) {
    const child = entry.subject.slice("thread:".length);
    const parent = entry.told[0];
    const shell = yield* threads.getThreadShell(ThreadId.make(child));
    if (shell === null) {
      // In a linked environment: its task here says when it ended.
      if (parent === undefined) return false;
      const open = yield* openTasks(ThreadId.make(parent));
      return !open.some((task) => task.remoteChild?.threadId === child && !isEndedTask(task));
    }
    const { runs } = yield* threads.getThreadRecords(ThreadId.make(child), ["runs"], {
      latestRunLimit: PARENT_RUNS,
    });
    const named = runs.find((run) => entry.key.includes(`${run.id}@`));
    return named !== undefined && runStatus(named.status) !== "running";
  });

  const waitClosed = Effect.fnUntraced(function* (entry: LedgerEntry) {
    const id = entry.subject.slice("wait:".length);
    const loaded = yield* input.waits.load({
      nowMs: DateTime.toEpochMillis(yield* DateTime.now),
      repair: false,
    });
    if (loaded._tag !== "Loaded") return false;
    return !loaded.waits.some(
      (wait) => wait.id === id && (wait.state === "waiting" || wait.state === "delivering"),
    );
  });

  const pullRequestOver = Effect.fnUntraced(function* (entry: LedgerEntry) {
    const linked = yield* input.projections.getThreadsWithPullRequests();
    const links = linked.flatMap((thread) =>
      (thread.pullRequests ?? []).map((link) => ({
        link,
        pr: `${link.repository}#${link.number}`.toLowerCase(),
        thread: thread.id,
      })),
    );
    if (entry.subject.startsWith("watch:")) {
      return !links.some(
        ({ link, pr, thread }) =>
          link.watch !== undefined && entry.subject === `watch:${thread}:${pr}`,
      );
    }
    const pr = entry.subject.slice("pr:".length);
    return links.some(
      (other) =>
        other.pr === pr && other.link.snapshot !== null && other.link.snapshot.state !== "open",
    );
  });

  const over = (entry: LedgerEntry) => {
    // The last tick read every source and no longer gave it.
    if (entry.state === "cleared" || entry.state === "done") return Effect.succeed(true);
    switch (entry.kind) {
      case "report_undelivered":
      case "ended_no_report":
        return reportOver(entry);
      case "child_dead":
      case "child_silent":
        return childMovedOn(entry);
      case "checks_cancelled":
      case "task_looping":
        return pullRequestOver(entry);
      default:
        return entry.subject.startsWith("wait:")
          ? waitClosed(entry)
          : entry.subject.startsWith("watch:")
            ? pullRequestOver(entry)
            : Effect.succeed(false);
    }
  };

  /** Every task a result reminder (fork/delegatedResults) names was taken. */
  const reminderOver = Effect.fnUntraced(function* (parent: ThreadId, messageId: string) {
    const keys = toldReminderKeys(parent, [messageId]);
    if (keys.size === 0) return false;
    for (const task of yield* openTasks(parent)) {
      if (keys.has(reminderKey(task.id)) && !(yield* taken(parent, task))) return false;
    }
    return true;
  });

  return {
    /** False when it cannot be read now. */
    over: (entry: LedgerEntry) => over(entry).pipe(Effect.orElseSucceed(() => false)),
    reminderOver: (parent: ThreadId, messageId: string) =>
      reminderOver(parent, messageId).pipe(Effect.orElseSucceed(() => false)),
  };
};
