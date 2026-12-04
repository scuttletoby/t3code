/**
 * Fork: the parent run a remote `delegate_task` goes under when the parent has no active run: its
 * settled latest run while a live background subagent of the caller's instance runs, as a local
 * `delegate_task` does. Same checks: not archived or deleted, the caller's instance owns it; any
 * other case or a failed read gives nothing, so `parent_not_active` stands. Record: remoteParentRunRecord.ts.
 */
import type { OrchestrationV2Run } from "@t3tools/contracts";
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
