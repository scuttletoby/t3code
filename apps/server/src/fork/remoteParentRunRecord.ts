/**
 * Fork: the record (`delegated_task.remote.request`) of a remote task remoteParentRun.ts put under the
 * parent's settled run. The parent may start its next turn while the task launches there; the task
 * still goes under the run it was chosen for. Imports no orchestration service (no import cycle).
 */
import type { OrchestrationV2Run } from "@t3tools/contracts";
import { hasPendingBackgroundSubagent } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import * as Effect from "effect/Effect";

import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";

/**
 * Whether a remote task goes under `run`, not active: the latest run, settled, with a pending
 * background subagent of its instance; or the newest settled run whose one newer run is the active
 * one, the subagent still pending on its provider thread. A failed read refuses (false).
 */
export const recordsUnderSettledRun = Effect.fn("ForkRemoteParentRunRecord.recordsUnderSettledRun")(
  function* (
    store: Pick<ProjectionStore.ProjectionStoreV2Shape, "getThreadShell" | "getThreadRecords">,
    run: OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const shell = yield* store.getThreadShell(run.threadId);
    if (shell === null || shell.archivedAt !== null || shell.deletedAt !== null) return false;
    if (shell.activeRunId === null) {
      return (
        shell.latestRunId === run.id &&
        hasPendingBackgroundSubagent(shell.pendingBackgroundTasks, run.providerInstanceId)
      );
    }
    const newer = runs.filter((candidate) => candidate.ordinal > run.ordinal);
    if (
      shell.latestRunId !== shell.activeRunId ||
      newer.length !== 1 ||
      newer[0]?.id !== shell.activeRunId
    ) {
      return false;
    }
    // The shell lists background work only between turns; the provider thread keeps its own list.
    const { providerThreads } = yield* store.getThreadRecords(run.threadId, ["providerThreads"]);
    return providerThreads.some(
      (thread) =>
        thread.id === run.providerThreadId &&
        thread.providerInstanceId === run.providerInstanceId &&
        (thread.pendingBackgroundTasks ?? []).some((task) => task.kind === "subagent"),
    );
  },
  Effect.orElseSucceed(() => false),
);
