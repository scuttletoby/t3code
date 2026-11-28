/**
 * Fork: the record both prompt-wake watchers (fork/localTaskPromptWakes.ts,
 * fork/remoteTaskPromptWakes.ts) keep of the wakes they queued in a parent. It lives in memory, so
 * a start rebuilds it from the parents' queued runs: a prompt answered, a run interrupted or a task
 * settled while the server was down still has its stale wake cancelled. A wake stays in it until
 * its cancel went through or no queued run is left for it, so a failed cancel is tried again.
 */
import { CommandId, MessageId, ThreadId } from "@t3tools/contracts";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import type * as Option from "effect/Option";
import * as SqlClient from "effect/sql/SqlClient";

import type * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import type * as SlotGate from "../slots/SlotGate.ts";
import { leaveLine } from "./agentSlotRoutes.ts";

/** A queued run in a parent whose message is one of the watcher's wakes. */
export interface QueuedWake {
  readonly threadId: ThreadId;
  readonly messageId: string;
}

/** One wake the watcher queued (or found queued at its start), by its id part. */
export interface Wake {
  readonly parentThreadId: ThreadId;
  /** What must be known before it is cancelled: the parent, or its machine for a linked task. */
  readonly scope: string;
}

/** Ticks between two reads of the queued runs after the first; 12 ticks of 5 s is a minute. */
export const SWEEP_EVERY = 12;

/**
 * Every queued run whose message id starts with `prefix`, across all threads. Read at a start and
 * once a minute after; queued runs are few, so this reads little beyond the runs' status.
 */
export const queuedWakeRuns = Effect.fn("PromptWakeRecord.queuedWakeRuns")(function* (
  prefix: string,
) {
  const sql = yield* SqlClient.SqlClient;
  const rows = yield* sql<{ readonly thread_id: string; readonly message_id: string }>`
      SELECT thread_id, json_extract(payload_json, '$.userMessageId') AS message_id
      FROM orchestration_v2_projection_runs
      WHERE status = 'queued'
        AND json_type(payload_json, '$.userMessageId') = 'text'
        AND substr(json_extract(payload_json, '$.userMessageId'), 1, ${prefix.length}) = ${prefix}
      ORDER BY thread_id, ordinal
    `;
  return rows.map((row): QueuedWake => ({
    threadId: ThreadId.make(row.thread_id),
    messageId: row.message_id,
  }));
}, NodeSqliteClient.readOnly);

/**
 * The record's wakes nothing open asks for now (`live`) and whose scope was read this round
 * (not in `unsure`), by parent.
 */
export const staleByParent = (
  record: ReadonlyMap<string, Wake>,
  live: ReadonlySet<string>,
  unsure: ReadonlySet<string>,
): ReadonlyMap<ThreadId, ReadonlyArray<string>> => {
  const stale = new Map<ThreadId, Array<string>>();
  for (const [id, wake] of record) {
    if (live.has(id) || unsure.has(wake.parentThreadId) || unsure.has(wake.scope)) continue;
    const ids = stale.get(wake.parentThreadId) ?? [];
    ids.push(id);
    stale.set(wake.parentThreadId, ids);
  }
  return stale;
};

/**
 * Cancels each wake's run while it is still queued. Returns the ids that are done: cancelled now,
 * or no longer queued. A failed parent read or cancel leaves its ids out, to be tried next tick.
 * The cancel's command id names the run, so a second queued run of the same message (a wake sent
 * again after a rejected receipt) gets its own cancel instead of the first one's receipt.
 */
export const cancelQueued = Effect.fn("PromptWakeRecord.cancelQueued")(function* (
  threads: ThreadManagement.ThreadManagementService["Service"],
  gate: Option.Option<SlotGate.SlotGate["Service"]>,
  options: {
    readonly parentThreadId: ThreadId;
    readonly ids: ReadonlyArray<string>;
    readonly messagePrefix: string;
    readonly cancelPrefix: string;
    readonly placeOf: (id: string) => string;
  },
) {
  const { parentThreadId, ids } = options;
  if (ids.length === 0) return [] as ReadonlyArray<string>;
  // No slot is waited for once nothing is left to say.
  yield* leaveLine(gate, ids.map(options.placeOf));
  const { runs } = yield* threads.getThreadRecords(parentThreadId, ["runs"]);
  const done: Array<string> = [];
  for (const id of ids) {
    const messageId = MessageId.make(`${options.messagePrefix}${id}`);
    const queued = runs.filter((run) => run.status === "queued" && run.userMessageId === messageId);
    const cancelled = yield* Effect.forEach(queued, (run) =>
      threads
        .dispatch({
          type: "queued-run.cancel",
          commandId: CommandId.make(`${options.cancelPrefix}${id}:${run.id}`),
          threadId: parentThreadId,
          runId: run.id,
        })
        .pipe(
          Effect.as(true),
          Effect.catchCause((cause) =>
            Effect.logWarning("cancelling a task prompt's queued wake failed", {
              threadId: parentThreadId,
              runId: run.id,
              cause,
            }).pipe(Effect.as(false)),
          ),
        ),
    );
    if (cancelled.every(Boolean)) done.push(id);
  }
  return done as ReadonlyArray<string>;
});
