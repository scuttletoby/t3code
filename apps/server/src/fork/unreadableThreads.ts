/**
 * One thread whose stored data cannot be read stops only itself. Upstream's recovery reads decode
 * many threads in one go, so a single damaged row failed them for every thread: no usage-limit
 * resume, and no startup recovery.
 */
import type { ThreadId } from "@t3tools/contracts";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import type * as SqlClient from "effect/sql/SqlClient";
import * as SqlError from "effect/sql/SqlError";

import type { ProjectionStoreV2Shape } from "../orchestration-v2/ProjectionStore.ts";

/**
 * True when stored data is at fault: a value this build cannot decode, or text that is not JSON,
 * which SQLite reports by failing the whole statement. A database that fails is not that, and must
 * keep stopping whoever asked.
 */
export const isUnreadableData = (error: unknown): boolean => {
  let fromDatabase = false;
  let undecodable = false;
  for (
    let cause: unknown = error, depth = 0;
    cause !== null && typeof cause === "object" && depth < 12;
    cause = "cause" in cause ? cause.cause : undefined, depth++
  ) {
    if (SqlError.isSqlError(cause)) fromDatabase = true;
    if ("message" in cause && cause.message === "malformed JSON") return true;
    if ("_tag" in cause && cause._tag === "SchemaError") undecodable = true;
  }
  return undecodable && !fromDatabase;
};

type LimitRead = ProjectionStoreV2Shape["getLimitRecoveryCandidates"];

/** Replaces upstream's read of every limited thread: when one breaks it, each is read by itself. */
export const isolateLimitReads = (
  sql: SqlClient.SqlClient,
  read: LimitRead,
): { readonly getLimitRecoveryCandidates?: LimitRead } => {
  // Sweeps run every few seconds: a thread is named when it turns unreadable, not each time.
  const named = new Set<ThreadId>();
  const readOne = (threadId: ThreadId, options: Parameters<LimitRead>[0]) =>
    read({ ...options, threadId }).pipe(
      Effect.tap(() => Effect.sync(() => named.delete(threadId))),
      Effect.catchIf(isUnreadableData, (cause) =>
        Effect.suspend(() => {
          if (named.has(threadId)) return Effect.void;
          named.add(threadId);
          return Effect.logWarning("Left an unreadable thread out of usage-limit recovery", {
            threadId,
            cause,
          });
        }).pipe(Effect.as([])),
      ),
    );
  const getLimitRecoveryCandidates: LimitRead = (options) =>
    options.threadId !== undefined
      ? read(options)
      : read(options).pipe(
          Effect.catchIf(isUnreadableData, (whole) =>
            sql<{ readonly thread_id: ThreadId }>`
              SELECT DISTINCT thread_id FROM orchestration_v2_projection_turn_items
              WHERE type = 'error' AND status = 'failed'
                AND CASE WHEN json_valid(payload_json)
                  THEN json_extract(payload_json, '$.failure.class') = 'usage_limit'
                  ELSE 0 END
              ORDER BY thread_id
            `.pipe(
              NodeSqliteClient.readOnly,
              Effect.mapError(() => whole),
              Effect.flatMap(Effect.forEach((row) => readOne(row.thread_id, options))),
              Effect.map((found) => found.flat()),
            ),
          ),
        );
  return { getLimitRecoveryCandidates };
};

/**
 * Lets startup recovery go on past `threadId` when its data cannot be read; it stays as it was for
 * a start that can read it. `undefined` (a shutdown's group of threads, written as one) changes
 * nothing: the group fails as before and the next start takes its threads one at a time.
 */
export const skipUnreadable =
  (threadId: ThreadId | undefined) =>
  <E, R>(recover: Effect.Effect<void, E, R>): Effect.Effect<void, E, R> =>
    threadId === undefined
      ? recover
      : recover.pipe(
          Effect.catchIf(isUnreadableData, (cause) =>
            Effect.logWarning("Left an unreadable thread out of startup recovery", {
              threadId,
              cause,
            }),
          ),
        );
