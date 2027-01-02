/**
 * Fork (issues 386, 625): the reads of the delegated result reminder that upstream's stores do not
 * offer. They read only indexed columns and the payload of the few rows they match, never a
 * parent's whole task list or history.
 */
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";

/** A delegated task as the supervisor reads it (fork issue 1627): the columns, not the payload. */
export interface SupervisedTaskRow {
  readonly id: string;
  readonly parent: string;
  readonly child: string | null;
  readonly remote?: {
    readonly environmentId: string;
    readonly threadId: string;
    readonly runId?: string;
  };
  readonly status: string;
  readonly delivery: string | null;
  readonly result: boolean;
  /** When it ended (ms); absent: not ended, or its time cannot be read. */
  readonly endedAt?: number;
  /** The prompt's start, where its role is named. */
  readonly prompt: string | null;
}

/** What a task's report is checked against (fork issue 810). */
export interface TaskReportRow {
  readonly prompt: string | null;
  /** A linked child's report: the task's stored result text. */
  readonly result: string | null;
  readonly startedAt: string | null;
  readonly completedAt: string | null;
}

export interface RemoteChildKey {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
}

export class DelegatedResultsStore extends Context.Service<
  DelegatedResultsStore,
  {
    /**
     * Parents with a `delegate_task` task that ended at or after `sinceIso` and whose result is
     * still owed or has no delivery state. Found at start, also when no wake was reserved for it.
     */
    readonly parentsWithUnreadResults: (sinceIso: string) => Effect.Effect<ReadonlyArray<ThreadId>>;
    /** The linked threads this parent's tasks follow, settled ones too; null: unreadable now. */
    readonly remoteChildrenOf: (
      parentThreadId: ThreadId,
    ) => Effect.Effect<ReadonlyArray<RemoteChildKey> | null>;
    /**
     * The ids of this thread's messages, and of its accepted command receipts, that start with
     * `prefix`: what was sent to it under ids of that kind. Null: unreadable now.
     */
    readonly sentIds: (
      threadId: ThreadId,
      prefix: string,
    ) => Effect.Effect<ReadonlyArray<string> | null>;
    /**
     * The text of each of these messages of this thread, by message id. Read from each row alone
     * (the table's search triggers keep every payload JSON), so a row whose payload has no text
     * string (an old or broken one) is left out and the others still count. Null: the table
     * cannot be read now.
     */
    readonly messageTexts: (
      threadId: ThreadId,
      messageIds: ReadonlyArray<string>,
    ) => Effect.Effect<ReadonlyMap<string, string> | null>;
    /**
     * Fork (supervisor, issue 1627): every delegated task that is open or ended at or after
     * `sinceIso`, in creation order. An older ended one is left out even if its result is still
     * owed: like the reminder, it belongs to an abandoned thread. Null: unreadable now.
     */
    readonly supervisedTasks: (
      sinceIso: string,
    ) => Effect.Effect<ReadonlyArray<SupervisedTaskRow> | null>;
    /** Fork (issue 810): one task's whole prompt, result and times; null: no row or unreadable now. */
    readonly taskReport: (taskId: string) => Effect.Effect<TaskReportRow | null>;
  }
>()("t3/fork/delegatedResults/DelegatedResultsStore") {}

const make = Effect.gen(function* () {
  const sql = yield* SqlClient.SqlClient;

  const parentsWithUnreadResults: DelegatedResultsStore["Service"]["parentsWithUnreadResults"] = (
    sinceIso,
  ) =>
    sql<{ readonly thread_id: string }>`
      SELECT DISTINCT thread_id FROM orchestration_v2_projection_subagents
      WHERE status IN ('completed', 'failed', 'cancelled', 'interrupted')
        AND COALESCE(completion_delivery_state, '') IN ('pending', 'claimed', '')
        AND origin = 'app_owned'
        AND COALESCE(completed_at, updated_at) >= ${sinceIso}
      ORDER BY thread_id
    `.pipe(
      Effect.map((rows) => rows.map((row) => ThreadId.make(row.thread_id))),
      Effect.catchCause((cause) =>
        Effect.logWarning("delegated result reminder: unread results cannot be read", {
          cause,
        }).pipe(Effect.as([])),
      ),
    );

  const remoteChildrenOf: DelegatedResultsStore["Service"]["remoteChildrenOf"] = (parentThreadId) =>
    sql<{ readonly environment_id: string | null; readonly remote_thread_id: string | null }>`
      SELECT
        json_extract(payload_json, '$.remoteChild.environmentId') AS environment_id,
        json_extract(payload_json, '$.remoteChild.threadId') AS remote_thread_id
      FROM orchestration_v2_projection_subagents
      WHERE thread_id = ${parentThreadId}
        AND origin = 'app_owned'
        AND child_thread_id IS NULL
    `.pipe(
      Effect.map((rows) =>
        rows.flatMap((row) =>
          row.environment_id === null || row.remote_thread_id === null
            ? []
            : [
                {
                  environmentId: EnvironmentId.make(row.environment_id),
                  threadId: ThreadId.make(row.remote_thread_id),
                },
              ],
        ),
      ),
      Effect.catchCause((cause) =>
        Effect.logWarning("delegated result reminder: a parent's linked tasks cannot be read", {
          threadId: parentThreadId,
          cause,
        }).pipe(Effect.as(null)),
      ),
    );

  const sentIds: DelegatedResultsStore["Service"]["sentIds"] = (threadId, prefix) =>
    sql<{ readonly id: string }>`
      SELECT message_id AS id FROM orchestration_v2_projection_messages
      WHERE thread_id = ${threadId} AND substr(message_id, 1, ${prefix.length}) = ${prefix}
      UNION
      SELECT command_id AS id FROM orchestration_v2_command_receipts
      WHERE thread_id = ${threadId}
        AND status = 'accepted'
        AND substr(command_id, 1, ${prefix.length}) = ${prefix}
    `.pipe(
      Effect.map((rows) => rows.map((row) => row.id)),
      Effect.catchCause((cause) =>
        Effect.logWarning(
          "delegated result reminder: a thread's earlier reminders cannot be read",
          {
            threadId,
            cause,
          },
        ).pipe(Effect.as(null)),
      ),
    );

  const messageTexts: DelegatedResultsStore["Service"]["messageTexts"] = (threadId, messageIds) =>
    messageIds.length === 0
      ? Effect.succeed(new Map())
      : sql<{ readonly id: string; readonly text: unknown }>`
          SELECT
            message_id AS id,
            json_extract(payload_json, '$.text') AS text
          FROM orchestration_v2_projection_messages
          WHERE thread_id = ${threadId}
            AND message_id IN (SELECT value FROM json_each(${JSON.stringify([...new Set(messageIds)])}))
        `.pipe(
          Effect.map(
            (rows) =>
              new Map(
                rows.flatMap((row) => (typeof row.text === "string" ? [[row.id, row.text]] : [])),
              ),
          ),
          Effect.catchCause((cause) =>
            Effect.logWarning("delegated result reminder: a thread's messages cannot be read", {
              threadId,
              cause,
            }).pipe(Effect.as(null)),
          ),
        );

  const supervisedTasks: DelegatedResultsStore["Service"]["supervisedTasks"] = (sinceIso) =>
    sql<{
      readonly id: string;
      readonly parent: string;
      readonly child: string | null;
      readonly status: string;
      readonly delivery: string | null;
      readonly environment_id: string | null;
      readonly remote_thread_id: string | null;
      readonly remote_run_id: string | null;
      readonly has_result: number;
      readonly completed_at: string | null;
      readonly prompt: string | null;
    }>`
      SELECT
        subagent_id AS id,
        thread_id AS parent,
        child_thread_id AS child,
        status,
        completion_delivery_state AS delivery,
        json_extract(payload, '$.remoteChild.environmentId') AS environment_id,
        json_extract(payload, '$.remoteChild.threadId') AS remote_thread_id,
        json_extract(payload, '$.remoteChild.runId') AS remote_run_id,
        json_type(payload, '$.result') = 'text' AS has_result,
        completed_at,
        substr(json_extract(payload, '$.prompt'), 1, 400) AS prompt
      FROM (
        -- One broken payload must not fail the whole read.
        SELECT *, CASE WHEN json_valid(payload_json) THEN payload_json END AS payload
        FROM orchestration_v2_projection_subagents
        WHERE origin = 'app_owned'
          AND (
            status NOT IN ('completed', 'failed', 'cancelled', 'interrupted')
            OR COALESCE(completed_at, updated_at) >= ${sinceIso}
          )
      )
      ORDER BY COALESCE(started_at, updated_at), subagent_id
    `.pipe(
      Effect.map((rows) =>
        rows.flatMap((row): ReadonlyArray<SupervisedTaskRow> => {
          const remote =
            row.environment_id === null || row.remote_thread_id === null
              ? undefined
              : {
                  environmentId: row.environment_id,
                  threadId: row.remote_thread_id,
                  ...(row.remote_run_id === null ? {} : { runId: row.remote_run_id }),
                };
          // isDelegatedTask: a child thread here or on a linked machine.
          if (row.child === null && remote === undefined) return [];
          const endedAt = row.completed_at === null ? Number.NaN : Date.parse(row.completed_at);
          return [
            {
              id: row.id,
              parent: row.parent,
              child: row.child,
              ...(remote === undefined ? {} : { remote }),
              status: row.status,
              delivery: row.delivery,
              result: row.has_result === 1,
              ...(Number.isNaN(endedAt) ? {} : { endedAt }),
              prompt: row.prompt,
            },
          ];
        }),
      ),
      Effect.catchCause((cause) =>
        Effect.logWarning("supervisor: delegated tasks cannot be read", { cause }).pipe(
          Effect.as(null),
        ),
      ),
    );

  const taskReport: DelegatedResultsStore["Service"]["taskReport"] = (taskId) =>
    sql<{
      readonly prompt: unknown;
      readonly result: unknown;
      readonly started_at: string | null;
      readonly completed_at: string | null;
    }>`
      SELECT
        CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.prompt') END AS prompt,
        CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.result') END AS result,
        started_at,
        completed_at
      FROM orchestration_v2_projection_subagents
      WHERE subagent_id = ${taskId}
    `.pipe(
      Effect.map(([row]) =>
        row === undefined
          ? null
          : {
              prompt: typeof row.prompt === "string" ? row.prompt : null,
              result: typeof row.result === "string" ? row.result : null,
              startedAt: row.started_at,
              completedAt: row.completed_at,
            },
      ),
      Effect.catchCause((cause) =>
        Effect.logWarning("supervisor: a delegated task's report cannot be read", {
          taskId,
          cause,
        }).pipe(Effect.as(null)),
      ),
    );

  return DelegatedResultsStore.of({
    parentsWithUnreadResults,
    remoteChildrenOf,
    sentIds,
    messageTexts,
    supervisedTasks,
    taskReport,
  });
});

export const layer = Layer.effect(DelegatedResultsStore, make);
