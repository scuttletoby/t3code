/**
 * Fork: a slot filler start under an idle parent goes under the parent's last ended run, so it needs no
 * message to the parent and no turn of it. Only the filler's route sets FillerStart; an agent's own call
 * still needs an active run. Imports no orchestration service (no import cycle).
 */
import type { OrchestrationV2Run, ProviderInstanceId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";

/** Whether the `delegate_task` call running now is the slot filler's. */
export const FillerStart = Context.Reference<boolean>("t3/fork/fillerParentRun/FillerStart", {
  defaultValue: () => false,
});

/**
 * An ended run a child can still report to. T3 drops the result of a child under a run that was stopped
 * or whose results were disposed of, so such a run never takes a start.
 */
const takesStart = (run: OrchestrationV2Run) =>
  (run.status === "completed" || run.status === "failed") &&
  run.rootNodeId !== null &&
  (run.delegatedCompletion === undefined || run.delegatedCompletion.disposition === "open");

/** Whether this call may record its task under `run`, which is not active. */
export const startsUnder = (run: OrchestrationV2Run): Effect.Effect<boolean> =>
  Effect.map(FillerStart, (filler) => filler && takesStart(run));

/**
 * The ended run this call's task goes under: [] for any caller but the filler, or with no such run. It is
 * given as the calling instance's own, since the parent may have moved to another account after that run.
 */
export const endedRun = (
  runs: ReadonlyArray<OrchestrationV2Run>,
  providerInstanceId: ProviderInstanceId,
): Effect.Effect<ReadonlyArray<OrchestrationV2Run>> =>
  Effect.map(FillerStart, (filler) =>
    filler
      ? runs
          .filter(takesStart)
          .toSorted((left, right) => right.ordinal - left.ordinal)
          .slice(0, 1)
          .map((run) => ({ ...run, providerInstanceId }))
      : [],
  );
