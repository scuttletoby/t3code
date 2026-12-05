/**
 * Fork: the record (`delegated_task.remote.request`) of a remote task remoteParentRun.ts put under the
 * parent's settled run. The parent may start (and even finish) its next turns while the task launches
 * there; the task still goes under the run it was chosen for. Imports no orchestration service (no
 * import cycle).
 */
import type { OrchestrationV2Run } from "@t3tools/contracts";
import { hasPendingBackgroundSubagent } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import * as Effect from "effect/Effect";

import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";

/**
 * Whether a remote task goes under `run`, not active: the latest run, settled, with a pending
 * background subagent of its instance; or, once newer runs followed it (active or settled), a
 * subagent that run started still pending on its provider thread. A subagent a newer run started
 * does not count. A failed read refuses (false).
 */
export const recordsUnderSettledRun = Effect.fn("ForkRemoteParentRunRecord.recordsUnderSettledRun")(
  function* (
    store: Pick<ProjectionStore.ProjectionStoreV2Shape, "getThreadShell" | "getThreadRecords">,
    run: OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const shell = yield* store.getThreadShell(run.threadId);
    if (shell === null || shell.archivedAt !== null || shell.deletedAt !== null) return false;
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
  Effect.orElseSucceed(() => false),
);
