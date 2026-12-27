/**
 * Fork: a remote `delegate_task` with no active parent run goes under the settled latest run while a live background
 * subagent of the caller's instance runs, as a local one does, or, for a slot filler start, under the last ended run
 * (fillerParentRun.ts). Else, and for a record refused under a run that no longer qualifies, `parent_not_active`.
 */
import { type RunId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2Run } from "@t3tools/contracts/orchestrationV2";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Effect from "effect/Effect";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { isLiveCallerShell } from "../mcp/threadAccess.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ForkFillerParentRun from "./fillerParentRun.ts";
import * as ForkRemoteParentRunRecord from "./remoteParentRunRecord.ts";

/** The settled latest run a live background subagent of the caller's instance still acts under, or the ended run
 * the slot filler's start goes under: [] or [run]. */
export const settledRun = (
  threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "getThreadShell" | "getThreadRecords"
  >,
  scope: McpInvocationContext.McpThreadInvocationScope,
  runs: ReadonlyArray<OrchestrationV2Run>,
): Effect.Effect<ReadonlyArray<OrchestrationV2Run>> => {
  if (runs.some(ThreadManagement.isActiveRun)) {
    return Effect.succeed([]);
  }
  return threads.getThreadShell(scope.thread.threadId).pipe(
    Effect.flatMap((shell) => {
      if (
        shell === null ||
        shell.deletedAt !== null ||
        shell.archivedAt !== null ||
        shell.activeRunId !== null
      ) {
        return Effect.succeed([]);
      }
      const { providerInstanceId } = scope.thread;
      const latest = isLiveCallerShell(shell, providerInstanceId)
        ? runs.find((run) => run.id === shell.latestRunId)
        : undefined;
      return latest === undefined
        ? ForkFillerParentRun.endedRun(threads, runs, providerInstanceId)
        : Effect.succeed([latest]);
    }),
    Effect.orElseSucceed(() => []),
  );
};

/**
 * A record refused after the launch (the task already stopped there): `parent_not_active` when the
 * run it was chosen under is gone, or settled and no longer qualifies (settledRunQualifies, the
 * record's own check), so the caller retries once woken, as before a launch. Any other failure
 * (under an active run, or a settled run that still qualifies), or a failed read, stays as it is.
 */
export const refusedRecord =
  (
    threads: Pick<
      ThreadManagement.ThreadManagementService["Service"],
      "getThreadShell" | "getThreadRecords"
    >,
    threadId: ThreadId,
    parentRunId: RunId,
  ) =>
  (failure: OrchestratorMcpFailure): Effect.Effect<never, OrchestratorMcpFailure> =>
    threads.getThreadRecords(threadId, ["runs"]).pipe(
      Effect.flatMap(({ runs }) => {
        const chosen = runs.find((candidate) => candidate.id === parentRunId);
        if (chosen === undefined) return Effect.succeed(false);
        return ThreadManagement.isActiveRun(chosen)
          ? Effect.succeed(true)
          : ForkRemoteParentRunRecord.settledRunQualifies(threads, chosen, runs);
      }),
      Effect.map((stays) =>
        stays
          ? failure
          : new OrchestratorMcpFailure({
              code: "parent_not_active",
              message:
                "The parent's run ended while the task launched there, so it was stopped there. Retry while the parent is active.",
            }),
      ),
      Effect.orElseSucceed(() => failure),
      Effect.flatMap(Effect.fail),
    );
