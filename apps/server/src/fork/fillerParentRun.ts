/**
 * Fork: a slot filler start under an idle parent goes under the parent's last ended run, so it needs no
 * message to the parent and no turn of it. So does the message that lets a child make-room stopped go on.
 * Only the filler's route sets FillerStart; an agent's own call still needs an active run. Imports no
 * orchestration service (no import cycle).
 */
import type {
  OrchestrationV2AppThread,
  OrchestrationV2Run,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";

/** Only the route sets this. A linked start, and a message to a child, identify the parent whose ended run may own this call. */
export const FillerStart = Context.Reference<boolean | ThreadId>(
  "t3/fork/fillerParentRun/FillerStart",
  {
    defaultValue: () => false,
  },
);

/** The read of a run's stop request, from the projection store or ThreadManagementService. */
export interface StopReads<E> {
  readonly getThreadRecords: (
    threadId: ThreadId,
    fields: ReadonlyArray<"turnItems">,
    filter: ProjectionStore.ProjectionRecordFilter,
  ) => Effect.Effect<ProjectionStore.ProjectionRecords<"turnItems">, E>;
}

/**
 * An ended run a child can still report to. T3 drops the result of a child under a run that was stopped
 * or whose results were disposed of, so such a run never takes a start. Stopping an idle thread leaves its
 * last run `completed` and only adds a stop request, which the record refuses too (hasRunInterruptRequest).
 */
export const takesStart = <E>(
  store: StopReads<E>,
  run: OrchestrationV2Run,
): Effect.Effect<boolean, E> =>
  (run.status === "completed" || run.status === "failed") &&
  run.rootNodeId !== null &&
  (run.delegatedCompletion === undefined || run.delegatedCompletion.disposition === "open")
    ? store
        .getThreadRecords(run.threadId, ["turnItems"], {
          turnItemTypes: ["run_interrupt_request"],
          turnItemRunIds: [run.id],
        })
        .pipe(Effect.map(({ turnItems }) => turnItems.every((item) => item.status === "cancelled")))
    : Effect.succeed(false);

/** Whether this call may record its task under `run`, which is not active. */
export const startsUnder = <E>(
  store: StopReads<E>,
  run: OrchestrationV2Run,
): Effect.Effect<boolean, E> =>
  Effect.flatMap(FillerStart, (filler) =>
    filler ? takesStart(store, run) : Effect.succeed(false),
  );

/**
 * The ended run this call's task goes under: [] for any caller but the filler, or with no such run. It is
 * given as the calling instance's own, since the parent may have moved to another account after that run.
 */
export const endedRun = <E>(
  store: StopReads<E>,
  runs: ReadonlyArray<OrchestrationV2Run>,
  providerInstanceId: ProviderInstanceId,
): Effect.Effect<ReadonlyArray<OrchestrationV2Run>, E> =>
  Effect.flatMap(FillerStart, (filler) =>
    filler
      ? Effect.findFirst(
          runs.toSorted((left, right) => right.ordinal - left.ordinal),
          (run) => takesStart(store, run),
        ).pipe(
          Effect.map((found) =>
            Option.toArray(found).map((run) => ({ ...run, providerInstanceId })),
          ),
        )
      : Effect.succeed([]),
  );

type RunReads<E> = StopReads<E> & {
  readonly getThreadRecords: (
    threadId: ThreadId,
    fields: ReadonlyArray<"runs">,
  ) => Effect.Effect<ProjectionStore.ProjectionRecords<"runs">, E>;
};

/**
 * Where a check wants the sender's active run: the message of the filler's route to that parent's own child also goes
 * with an ended run the child can report to. Any other sender gets the check's answer.
 */
export const orEndedRun =
  <EStore>(
    store: RunReads<EStore>,
    sender: { readonly thread: OrchestrationV2AppThread } | undefined,
  ) =>
  <E>(check: Effect.Effect<void, E>): Effect.Effect<void, E> =>
    Effect.catch(check, (failure) =>
      Effect.gen(function* () {
        const thread = sender?.thread;
        const start = yield* FillerStart;
        if (
          thread === undefined ||
          start !== thread.id ||
          thread.archivedAt !== null ||
          thread.deletedAt !== null
        ) {
          return yield* Effect.fail(failure);
        }
        const found = yield* store.getThreadRecords(thread.id, ["runs"]).pipe(
          Effect.flatMap(({ runs }) => endedRun(store, runs, thread.providerInstanceId)),
          Effect.orElseSucceed(() => []),
        );
        if (found.length === 0) return yield* Effect.fail(failure);
      }),
    );
