/**
 * Fork (O10): pre-filter ended child threads for `Supervisor.awaitsBackground` using the partial
 * pending-tasks index, falling back to the canonical check whenever a row could evade the index or
 * the read itself fails. A candidate is only a reason to run `awaitsBackground`; nothing is cached
 * between ticks.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import type * as SqlClient from "effect/sql/SqlClient";
import type * as SqlError from "effect/sql/SqlError";
import type * as Statement from "effect/sql/Statement";

export type PendingBackgroundChildrenRead = (
  ids: ReadonlyArray<ThreadId>,
) => Effect.Effect<ReadonlySet<ThreadId>, SqlError.SqlError>;

export interface BackgroundReads {
  readonly pendingBackgroundChildren: PendingBackgroundChildrenRead;
}

/**
 * Single read-only snapshot returning `ids` that `Supervisor.awaitsBackground` must check:
 * direct pending tasks via `pending_tasks_idx`, missing/corrupt rows, and indirect links.
 */
export const makeBackgroundReads = (
  sql: SqlClient.SqlClient,
  providerThreadHasPendingBackgroundTasks: Statement.Fragment,
): BackgroundReads => ({
  pendingBackgroundChildren: (ids) => {
    const unique = [...new Set(ids)];
    if (unique.length === 0) return Effect.succeed(new Set<ThreadId>());
    const idsJson = JSON.stringify(unique);
    return sql<{ readonly id: ThreadId }>`
      WITH children(id) AS (SELECT value FROM json_each(${idsJson}))
      SELECT DISTINCT id FROM (
        SELECT thread_id AS id
        FROM orchestration_v2_projection_provider_threads
          INDEXED BY orchestration_v2_projection_provider_threads_pending_tasks_idx
        WHERE ${providerThreadHasPendingBackgroundTasks}
          AND thread_id IN (SELECT id FROM children)
        UNION ALL
        SELECT c.id
        FROM children c
        LEFT JOIN orchestration_v2_projection_threads t ON t.thread_id = c.id
        WHERE t.thread_id IS NULL
           OR CASE WHEN json_valid(t.payload_json)
             THEN json_type(t.payload_json, '$') IS NOT 'object'
               OR json_extract(t.payload_json, '$.id') IS NOT c.id
             ELSE 1 END
        UNION ALL
        SELECT c.id
        FROM children c
        CROSS JOIN orchestration_v2_projection_provider_threads p
          INDEXED BY orchestration_v2_projection_provider_threads_thread_idx
          ON p.thread_id = c.id
        WHERE p.owner_node_id IS NOT NULL
           OR CASE WHEN json_valid(p.payload_json)
             THEN json_type(p.payload_json, '$') IS NOT 'object'
               OR (json_type(p.payload_json, '$.pendingBackgroundTasks') IS NOT NULL
                   AND json_type(p.payload_json, '$.pendingBackgroundTasks') IS NOT 'array')
               OR json_extract(p.payload_json, '$.appThreadId') IS NOT p.thread_id
               OR json_type(p.payload_json, '$.id') IS NOT 'text'
               OR json_type(p.payload_json, '$.driver') IS NOT 'text'
               OR json_type(p.payload_json, '$.providerInstanceId') IS NOT 'text'
               OR json_type(p.payload_json, '$.status') IS NOT 'text'
               OR COALESCE(json_extract(p.payload_json, '$.status'), '') NOT IN (
                 'not_loaded', 'idle', 'active', 'archived', 'closed', 'error'
               )
               OR json_type(p.payload_json, '$.handoffIds') IS NOT 'array'
               OR json_type(p.payload_json, '$.createdAt') IS NOT 'text'
               OR json_type(p.payload_json, '$.updatedAt') IS NOT 'text'
             ELSE 1 END
        UNION ALL
        SELECT c.id
        FROM children c
        CROSS JOIN orchestration_v2_projection_subagents sub
          INDEXED BY orchestration_v2_projection_subagents_thread_idx
          ON sub.thread_id = c.id
        WHERE sub.provider_thread_id IS NOT NULL
      )
    `.pipe(
      Effect.map((rows) => new Set(rows.map((row) => row.id))),
      NodeSqliteClient.readOnly,
    );
  },
});

/**
 * Runs `awaitsBackground` only for candidate children returned by `store.pendingBackgroundChildren`,
 * falling back to checking every unique child when the candidate read fails. Preserves sorted order,
 * deduplication, bounded concurrency (4), and clean interruption (no cross-tick cache).
 */
export const readBackgroundWaits = Effect.fn("Supervisor.readBackgroundWaits")(function* (
  children: ReadonlyArray<ThreadId>,
  store: BackgroundReads,
  awaitsBackground: (id: ThreadId) => Effect.Effect<boolean>,
) {
  const unique = [...new Set(children)].toSorted();
  const waits = new Set<string>();
  if (unique.length === 0) return waits;
  const candidates = yield* store
    .pendingBackgroundChildren(unique)
    .pipe(Effect.orElseSucceed(() => undefined));
  const toCheck = candidates === undefined ? unique : unique.filter((id) => candidates.has(id));
  yield* Effect.forEach(
    toCheck,
    (id) =>
      awaitsBackground(id).pipe(
        Effect.tap((waiting) => Effect.sync(() => (waiting ? waits.add(id) : undefined))),
      ),
    { concurrency: 4, discard: true },
  );
  return waits;
});
