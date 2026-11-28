/**
 * Fork: the queued runs a prompt-wake watcher reads at its start (fork/promptWakeRecord.ts), from
 * the projection itself.
 */
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as SqlClient from "effect/sql/SqlClient";

import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as PromptWakeRecord from "./promptWakeRecord.ts";

const insertRun = (
  sql: SqlClient.SqlClient,
  fields: {
    readonly id: string;
    readonly thread: string;
    readonly ordinal: number;
    readonly status: string;
    readonly userMessageId: string | null;
  },
) =>
  sql`INSERT INTO orchestration_v2_projection_runs ${sql.insert({
    run_id: fields.id,
    thread_id: fields.thread,
    ordinal: fields.ordinal,
    provider: "codex",
    provider_thread_id: null,
    status: fields.status,
    requested_at: "2026-01-01T00:00:00.000Z",
    payload_json: JSON.stringify({ id: fields.id, userMessageId: fields.userMessageId }),
  })}`;

describe("the queued wake runs read at a start", () => {
  it.effect("only queued runs whose message starts with the prefix, in every thread", () =>
    Effect.gen(function* () {
      const sql = yield* SqlClient.SqlClient;
      const prefix = "message:local-task-prompt:";
      yield* insertRun(sql, {
        id: "run-a",
        thread: "thread:p1",
        ordinal: 1,
        status: "queued",
        userMessageId: `${prefix}thread:p1:approval:r1`,
      });
      yield* insertRun(sql, {
        id: "run-b",
        thread: "thread:p2",
        ordinal: 1,
        status: "queued",
        userMessageId: `${prefix}thread:p2:secret:i1`,
      });
      // Already cancelled, started or ended: nothing left to cancel.
      yield* insertRun(sql, {
        id: "run-cancelled",
        thread: "thread:p1",
        ordinal: 2,
        status: "cancelled",
        userMessageId: `${prefix}thread:p1:approval:r2`,
      });
      yield* insertRun(sql, {
        id: "run-running",
        thread: "thread:p1",
        ordinal: 3,
        status: "running",
        userMessageId: `${prefix}thread:p1:approval:r3`,
      });
      // Someone else's queued runs, or none named.
      yield* insertRun(sql, {
        id: "run-user",
        thread: "thread:p1",
        ordinal: 4,
        status: "queued",
        userMessageId: "message:typed",
      });
      yield* insertRun(sql, {
        id: "run-remote",
        thread: "thread:p1",
        ordinal: 5,
        status: "queued",
        userMessageId: "message:remote-task-prompt:thread:p1:box:question:q1",
      });
      yield* insertRun(sql, {
        id: "run-none",
        thread: "thread:p1",
        ordinal: 6,
        status: "queued",
        userMessageId: null,
      });
      // `_` and `%` are not wildcards here.
      yield* insertRun(sql, {
        id: "run-like",
        thread: "thread:p1",
        ordinal: 7,
        status: "queued",
        userMessageId: "message_local-task-prompt:thread:p1:approval:r4",
      });
      const queued = yield* PromptWakeRecord.queuedWakeRuns(prefix);
      assert.deepStrictEqual(
        queued.map((run) => [run.threadId, run.messageId]),
        [
          ["thread:p1", `${prefix}thread:p1:approval:r1`],
          ["thread:p2", `${prefix}thread:p2:secret:i1`],
        ],
      );
    }).pipe(Effect.provide(SqlitePersistence.layerMemory)),
  );

  it.effect("empty: no runs, no wakes", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(
        yield* PromptWakeRecord.queuedWakeRuns("message:local-task-prompt:"),
        [],
      );
    }).pipe(Effect.provide(SqlitePersistence.layerMemory)),
  );
});
