/**
 * Fork: whether a run's last change came from upstream's restart recovery. Its cancel of a run
 * that never started reads the same as a person's or the handoff service's cancel of a queued one
 * (`queued-run.cancel`); only the event's command id tells them apart.
 */
import type { RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";
import type * as SqlError from "effect/sql/SqlError";

/** `ProviderRuntimeRecoveryService` commits each thread's changes under such a command id. */
export const RECOVERY_COMMAND_PREFIX = "command:runtime-reconcile:";

export class RecoveryCancels extends Context.Service<
  RecoveryCancels,
  {
    /** True when recovery wrote the run's newest `run.updated` event. */
    readonly lastChangedByRecovery: (
      threadId: ThreadId,
      runId: RunId,
    ) => Effect.Effect<boolean, SqlError.SqlError>;
  }
>()("t3/fork/handoff/recoveryCancels") {}

export const layer = Layer.effect(
  RecoveryCancels,
  Effect.gen(function* () {
    const sql = yield* SqlClient.SqlClient;
    return RecoveryCancels.of({
      lastChangedByRecovery: Effect.fn("RecoveryCancels.lastChangedByRecovery")(function* (
        threadId: ThreadId,
        runId: RunId,
      ) {
        const [row] = yield* sql<{ readonly commandId: string | null }>`
            SELECT command_id AS "commandId"
            FROM orchestration_events INDEXED BY idx_orchestration_events_agent_stream_sequence
            WHERE application_event_version = 2 AND aggregate_kind = 'thread'
              AND stream_id = ${threadId} AND event_type = 'run.updated'
              AND json_extract(payload_json, '$.id') = ${runId}
            ORDER BY sequence DESC
            LIMIT 1
          `;
        return row?.commandId?.startsWith(RECOVERY_COMMAND_PREFIX) === true;
      }),
    });
  }),
);
