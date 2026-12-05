/**
 * Fork: a remote `delegate_task` with no active parent run goes under the settled latest run while a
 * live background subagent of the caller's instance runs, as a local one does (not archived or
 * deleted, the caller's instance owns it); else `parent_not_active`, also for a record refused after
 * the launch (refusedRecord). Record check: remoteParentRunRecord.ts.
 */
import {
  OrchestratorMcpFailure,
  type OrchestrationV2Run,
  type RunId,
  type ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { isLiveCallerShell } from "../mcp/threadAccess.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";

/** The settled latest run a live background subagent of the caller's instance still acts under: [] or [run]. */
export const settledRun = (
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadShell">,
  scope: McpInvocationContext.McpThreadInvocationScope,
  runs: ReadonlyArray<OrchestrationV2Run>,
): Effect.Effect<ReadonlyArray<OrchestrationV2Run>> => {
  if (runs.some(ThreadManagement.isActiveRun)) {
    return Effect.succeed([]);
  }
  return threads.getThreadShell(scope.thread.threadId).pipe(
    Effect.map((shell) => {
      if (
        shell === null ||
        shell.deletedAt !== null ||
        shell.activeRunId !== null ||
        shell.latestRunId === null ||
        !isLiveCallerShell(shell, scope.thread.providerInstanceId)
      ) {
        return [];
      }
      const latest = runs.find((run) => run.id === shell.latestRunId);
      return latest === undefined ? [] : [latest];
    }),
    Effect.orElseSucceed(() => []),
  );
};

/**
 * A record refused after the launch (the task already stopped there): `parent_not_active` when the
 * run it was chosen under is no longer active, so the caller retries once woken, as before a
 * launch. Any other failure, or a failed read, stays as it is.
 */
export const refusedRecord =
  (
    threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
    threadId: ThreadId,
    parentRunId: RunId,
  ) =>
  (failure: OrchestratorMcpFailure): Effect.Effect<never, OrchestratorMcpFailure> =>
    threads.getThreadRecords(threadId, ["runs"]).pipe(
      Effect.map(({ runs }) => {
        const chosen = runs.find((candidate) => candidate.id === parentRunId);
        return chosen !== undefined && ThreadManagement.isActiveRun(chosen)
          ? failure
          : new OrchestratorMcpFailure({
              code: "parent_not_active",
              message:
                "The parent's run ended while the task launched there, so it was stopped there. Retry while the parent is active.",
            });
      }),
      Effect.orElseSucceed(() => failure),
      Effect.flatMap(Effect.fail),
    );
