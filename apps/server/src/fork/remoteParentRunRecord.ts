/**
 * Fork: the record (`delegated_task.remote.request`) of a remote task remoteParentRun.ts put under the
 * parent's settled run. The parent may start (and even finish) its next turns while the task launches
 * there; the task still goes under the run it was chosen for. Imports no orchestration service (no
 * import cycle).
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type {
  OrchestrationV2Run,
  OrchestrationV2ThreadShell,
} from "@t3tools/contracts/orchestrationV2";
import { hasPendingBackgroundSubagent } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import * as Effect from "effect/Effect";

import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ForkFillerParentRun from "./fillerParentRun.ts";

/** The reads the check needs, from the projection store or ThreadManagementService. */
interface RecordStore<E> {
  readonly getThreadShell: (
    threadId: ThreadId,
  ) => Effect.Effect<OrchestrationV2ThreadShell | null, E>;
  readonly getThreadRecords: <K extends ProjectionStore.ProjectionRecordField>(
    threadId: ThreadId,
    fields: ReadonlyArray<K>,
    filter?: ProjectionStore.ProjectionRecordFilter,
  ) => Effect.Effect<ProjectionStore.ProjectionRecords<K>, E>;
}

/**
 * Whether a remote task goes under `run`, not active: one a slot filler start may use, or one whose own background
 * subagent still runs (a subagent a newer run started does not count). A failed read fails: recordsUnderSettledRun
 * refuses on it.
 */
export const settledRunQualifies = Effect.fn("ForkRemoteParentRunRecord.settledRunQualifies")(
  function* <E>(
    store: RecordStore<E>,
    run: OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const shell = yield* store.getThreadShell(run.threadId);
    if (shell === null || shell.archivedAt !== null || shell.deletedAt !== null) return false;
    if (yield* ForkFillerParentRun.startsUnder(store, run)) return true;
    if (shell.activeRunId === null && shell.latestRunId === run.id) {
      return hasPendingBackgroundSubagent(shell.pendingBackgroundTasks, run.providerInstanceId);
    }
    if (!runs.some((candidate) => candidate.ordinal > run.ordinal)) return false;
    // The shell lists background work only between turns; the provider thread keeps its own list,
    // each task with the run it first appeared under.
    const { providerThreads } = yield* store.getThreadRecords(run.threadId, ["providerThreads"]);
    return providerThreads.some(
      (thread) =>
        thread.id === run.providerThreadId &&
        thread.providerInstanceId === run.providerInstanceId &&
        (thread.pendingBackgroundTasks ?? []).some(
          (task) => task.kind === "subagent" && task.runId === run.id,
        ),
    );
  },
);

/** settledRunQualifies for the record; a failed read refuses (false). */
export const recordsUnderSettledRun = <E>(
  store: RecordStore<E>,
  run: OrchestrationV2Run,
  runs: ReadonlyArray<OrchestrationV2Run>,
): Effect.Effect<boolean> =>
  settledRunQualifies(store, run, runs).pipe(Effect.orElseSucceed(() => false));

/**
 * The parent's runs for the record: upstream reads its active runs only, so a run settled since the
 * task was chosen is not among them. Then every run is read (a newer run decides whether its
 * subagent counts); otherwise `runs` as they are.
 */
export const withSettledRun = <E>(
  store: Pick<RecordStore<E>, "getThreadRecords">,
  command: { readonly parentThreadId: ThreadId; readonly parentRunId: string },
  runs: ReadonlyArray<OrchestrationV2Run>,
): Effect.Effect<ReadonlyArray<OrchestrationV2Run>, E> =>
  runs.some((run) => run.id === command.parentRunId)
    ? Effect.succeed(runs)
    : Effect.map(store.getThreadRecords(command.parentThreadId, ["runs"]), ({ runs }) => runs);
