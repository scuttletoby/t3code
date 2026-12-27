/**
 * Fork: the prompt-wake watchers' book of wakes queued in a parent, by task, rebuilt at a start
 * from the queued runs so a prompt that ended while the server was down still has its wake
 * cancelled. A wake stays until its cancel went through.
 */
import {
  CommandId,
  MessageId,
  type NodeId,
  type RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as SqlClient from "effect/sql/SqlClient";

import type * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import type * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import type * as SlotGate from "../slots/SlotGate.ts";
import { leaveLine } from "./agentSlotRoutes.ts";

/** A queued run in a parent whose message is one of the watcher's wakes. */
export interface QueuedWake {
  readonly threadId: ThreadId;
  readonly runId: RunId;
  readonly messageId: string;
  /** The task its message names, if its message is there to say. */
  readonly taskId: string | null;
}

/** One wake the watcher queued (or found queued at its start), by its id part. */
interface Wake {
  readonly parentThreadId: ThreadId;
  /** parent:task; null for a wake found queued whose message named no task. */
  taskKey: string | null;
}

/** Ticks between two reads of the queued runs after the first; 12 ticks of 5 s is a minute. */
const SWEEP_EVERY = 12;
/** Failed cancels of one queued run before it is left alone (until the next start). */
const CANCEL_TRIES = 5;
/** Cancel ids of one run looked at for one not yet rejected; past them the run is left alone. */
const CANCEL_IDS = 50;

/** Warns once per key until that key is fine again: a read failing every tick says so once. */
const makeQuietWarnings = () => {
  const failing = new Set<string>();
  return {
    warn: (key: string, message: string, fields: Record<string, unknown>) =>
      Effect.suspend(() => {
        if (failing.has(key)) return Effect.void;
        failing.add(key);
        return Effect.logWarning(message, fields);
      }),
    fine: (key: string) =>
      Effect.sync(() => {
        failing.delete(key);
      }),
  };
};

/**
 * Every queued run whose message id starts with `prefix`, across all threads, with the task its
 * message names. By thread first: each thread's queued runs come from the (thread, status) index,
 * so the runs table is not scanned (no index starts with the status).
 */
export const queuedWakeRuns = Effect.fn("PromptWakeRecord.queuedWakeRuns")(function* (
  prefix: string,
) {
  const sql = yield* SqlClient.SqlClient;
  const rows = yield* sql<{
    readonly thread_id: string;
    readonly run_id: string;
    readonly message_id: string;
    readonly task_id: string | null;
  }>`
      SELECT run.thread_id, run.run_id,
        json_extract(run.payload_json, '$.userMessageId') AS message_id,
        json_extract(message.payload_json, '$.notification.source.taskIds[0]') AS task_id
      FROM orchestration_v2_projection_threads AS thread
      CROSS JOIN orchestration_v2_projection_runs AS run
      LEFT JOIN orchestration_v2_projection_messages AS message
        ON message.message_id = json_extract(run.payload_json, '$.userMessageId')
      WHERE run.thread_id = thread.thread_id
        AND run.status = 'queued'
        AND json_type(run.payload_json, '$.userMessageId') = 'text'
        AND substr(json_extract(run.payload_json, '$.userMessageId'), 1, ${prefix.length}) = ${prefix}
    `;
  return rows.map((row): QueuedWake => ({
    threadId: ThreadId.make(row.thread_id),
    runId: row.run_id as RunId,
    messageId: row.message_id,
    taskId: typeof row.task_id === "string" && row.task_id !== "" ? row.task_id : null,
  }));
}, NodeSqliteClient.readOnly);

/** The run belongs to the task as read, even if both finish between the two lookups. */
export const readParent = (
  threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "getThreadRecords" | "ensureLegacyTranscript"
  >,
  sql: SqlClient.SqlClient,
  parentThreadId: ThreadId,
  taskId: NodeId,
) => {
  const read = Effect.gen(function* () {
    const { thread, subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
      subagentIds: [taskId],
    });
    const task = subagents.find((row) => row.id === taskId && row.origin === "app_owned");
    const runId = task?.runId;
    const runs =
      runId == null
        ? []
        : (yield* threads.getThreadRecords(parentThreadId, ["runs"], {
            runIds: [runId],
          })).runs;
    return { thread, task, runs };
  });
  // Hydrating an old transcript can write. Do it before pinning the reader.
  return threads
    .ensureLegacyTranscript(parentThreadId)
    .pipe(Effect.andThen(sql.withTransaction(read).pipe(NodeSqliteClient.readOnly)));
};

export const taskKeyOf = (parentThreadId: ThreadId, taskId: string) =>
  `${parentThreadId}:${taskId}`;

/** What one tick learned. A task is `seen` once its prompts are known, `unsure` if a read failed. */
export interface Round {
  readonly seen: Set<string>;
  readonly unsure: Set<string>;
  /** Parents with an unsure task: their wakes that name no task are kept too. */
  readonly unsureParents: Set<ThreadId>;
  /** Every wake id an open task asks for now. */
  readonly live: Set<string>;
}

export const newRound = (): Round => ({
  seen: new Set(),
  unsure: new Set(),
  unsureParents: new Set(),
  live: new Set(),
});

/**
 * The book. `sweep` adds the wakes found queued; `answered` cancels a task's wakes its prompts no
 * longer ask for (before its new sends); `finish` cancels those of tasks that ended or went away.
 */
export const makeBook = <E, R>(options: {
  readonly name: string;
  readonly threads: ThreadManagement.ThreadManagementService["Service"];
  readonly receipts: CommandReceiptStore.CommandReceiptStoreV2["Service"];
  readonly gate: Option.Option<SlotGate.SlotGate["Service"]>;
  readonly queuedWakes: Effect.Effect<ReadonlyArray<QueuedWake>, E, R>;
  readonly messagePrefix: string;
  readonly cancelPrefix: string;
  readonly placeOf: (id: string) => string;
}) => {
  const { threads, receipts, gate } = options;
  const quiet = makeQuietWarnings();
  const wakes = new Map<string, Wake>();
  /** Failed cancels by queued run; at CANCEL_TRIES the run is left alone. */
  const failures = new Map<RunId, number>();
  const leftAlone = new Set<RunId>();
  /** Ticks until the queued runs are read again; 0 reads them on this tick. */
  let sweepIn = 0;

  const sweep = Effect.gen(function* () {
    if (sweepIn > 0) {
      sweepIn -= 1;
      return;
    }
    const queued = yield* options.queuedWakes;
    for (const run of queued) {
      if (leftAlone.has(run.runId)) continue;
      const prefix = `${options.messagePrefix}${run.threadId}:`;
      if (!run.messageId.startsWith(prefix) || run.messageId.length === prefix.length) continue;
      const id = run.messageId.slice(options.messagePrefix.length);
      if (wakes.has(id)) continue;
      wakes.set(id, {
        parentThreadId: run.threadId,
        taskKey: run.taskId === null ? null : taskKeyOf(run.threadId, run.taskId),
      });
    }
    sweepIn = SWEEP_EVERY - 1;
    yield* quiet.fine("sweep");
  }).pipe(
    // Not read: the book keeps what it has, and the next tick reads again.
    Effect.catchCause((cause) =>
      quiet.warn("sweep", `${options.name}: the queued wakes could not be read`, { cause }),
    ),
  );

  /**
   * The run's first cancel id not rejected yet. A rejected id is replayed as rejected for good (also
   * after a restart), so each rejected try moves on to the next; an id a failed read left without a
   * receipt is used again.
   */
  const cancelCommand = Effect.fn("PromptWakeRecord.cancelCommand")(function* (
    id: string,
    runId: RunId,
  ) {
    for (let next = 0; next < CANCEL_IDS; next += 1) {
      const commandId = CommandId.make(`${options.cancelPrefix}${id}:${runId}:${next}`);
      const receipt = yield* receipts.getByCommandId(commandId);
      if (Option.isNone(receipt) || receipt.value.status !== "rejected") return commandId;
    }
    return undefined;
  });

  /** Cancels each wake's queued runs; a wake leaves the book once none is left queued. */
  const cancel = Effect.fn("PromptWakeRecord.cancel")(function* (
    parentThreadId: ThreadId,
    ids: ReadonlyArray<string>,
  ) {
    if (ids.length === 0) return;
    yield* leaveLine(gate, ids.map(options.placeOf));
    const { runs } = yield* threads.getThreadRecords(parentThreadId, ["runs"]);
    for (const id of ids) {
      const messageId = MessageId.make(`${options.messagePrefix}${id}`);
      const queued = runs.filter(
        (run) =>
          run.status === "queued" && run.userMessageId === messageId && !leftAlone.has(run.id),
      );
      let done = true;
      for (const run of queued) {
        // By run: a run of this message queued later is not answered by this one's receipt.
        const commandId = yield* cancelCommand(id, run.id);
        if (commandId === undefined) {
          leftAlone.add(run.id);
          yield* Effect.logWarning(
            `${options.name}: a queued wake's cancels were all rejected; left alone`,
            { threadId: parentThreadId, runId: run.id },
          );
          continue;
        }
        const ok = yield* threads
          .dispatch({
            type: "queued-run.cancel",
            commandId,
            threadId: parentThreadId,
            runId: run.id,
          })
          .pipe(
            Effect.as(true),
            Effect.catchCause((cause) => {
              const tries = (failures.get(run.id) ?? 0) + 1;
              failures.set(run.id, tries);
              if (tries < CANCEL_TRIES) return Effect.succeed(false);
              // A backstop: a run that cannot be cancelled is not tried every tick for good.
              leftAlone.add(run.id);
              failures.delete(run.id);
              return Effect.logWarning(
                `${options.name}: a queued wake could not be cancelled; left alone`,
                { threadId: parentThreadId, runId: run.id, cause },
              ).pipe(Effect.as(true));
            }),
          );
        if (ok) failures.delete(run.id);
        else done = false;
      }
      if (done) wakes.delete(id);
    }
  });

  /** A failed cancel stays in the book, tried again next tick. */
  const cancelKept = (parentThreadId: ThreadId, ids: ReadonlyArray<string>) =>
    cancel(parentThreadId, ids).pipe(
      Effect.andThen(quiet.fine(`cancel:${parentThreadId}`)),
      Effect.catchCause((cause) =>
        quiet.warn(
          `cancel:${parentThreadId}`,
          `${options.name}: cancelling a prompt's wake failed`,
          {
            threadId: parentThreadId,
            cause,
          },
        ),
      ),
    );

  /**
   * A task's prompts are known (`now`, by wake id): its wakes for other prompts are cancelled, and
   * wakes found queued that named no task but one of these prompts become its own.
   */
  const answered = (parentThreadId: ThreadId, taskKey: string, now: ReadonlySet<string>) => {
    const stale: Array<string> = [];
    for (const [id, wake] of wakes) {
      if (wake.parentThreadId !== parentThreadId) continue;
      if (wake.taskKey === null && now.has(id)) wake.taskKey = taskKey;
      if (wake.taskKey === taskKey && !now.has(id)) stale.push(id);
    }
    return cancelKept(parentThreadId, stale);
  };

  /** After every task: cancels the wakes of tasks not seen (ended, gone) and not unsure. */
  const finish = Effect.fn("PromptWakeRecord.finish")(function* (round: Round) {
    const stale = new Map<ThreadId, Array<string>>();
    for (const [id, wake] of wakes) {
      if (round.live.has(id)) continue;
      const keep =
        wake.taskKey === null
          ? round.unsureParents.has(wake.parentThreadId)
          : round.seen.has(wake.taskKey) || round.unsure.has(wake.taskKey);
      if (keep) continue;
      const ids = stale.get(wake.parentThreadId) ?? [];
      ids.push(id);
      stale.set(wake.parentThreadId, ids);
    }
    for (const [parentThreadId, ids] of stale) yield* cancelKept(parentThreadId, ids);
  });

  return {
    sweep,
    answered,
    finish,
    quiet,
    has: (id: string) => wakes.has(id),
    add: (id: string, parentThreadId: ThreadId, taskKey: string) => {
      wakes.set(id, { parentThreadId, taskKey });
    },
    wakes: () => wakes as ReadonlyMap<string, unknown>,
  };
};
