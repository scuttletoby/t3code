/**
 * Fork: the runs a handoff looks at. An orchestrator thread has over 10,000 runs and one handoff
 * reads them dozens of times, so each read takes the newest ones and the older ones that still
 * count: queued or active, an open child result, and earlier handoffs with their write turns.
 */
import type { RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2Run } from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";

import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import { HANDOFF_MESSAGE_PREFIX, HANDOFF_WRITE_PREFIX } from "./handoffFacts.ts";

/** Runs that hold the thread: queued or under way. */
export const HOLDING_STATUSES: ReadonlyArray<OrchestrationV2Run["status"]> = [
  "queued",
  "preparing",
  "starting",
  "running",
  "waiting",
];

/** The newest runs each read takes; a thread with fewer is read whole. */
export const HANDOFF_RECENT_RUNS = 100;

/** The ended handoff and write runs of a long thread, complete up to the run `through`. */
interface EarlierHandoffs {
  through: number;
  readonly runs: Map<RunId, OrchestrationV2Run>;
}

const earlierByStore = new WeakMap<
  ProjectionStore.ProjectionStoreV2["Service"],
  Map<ThreadId, EarlierHandoffs>
>();

const ofHandoff = (run: OrchestrationV2Run) =>
  run.userMessageId.startsWith(HANDOFF_MESSAGE_PREFIX) ||
  run.userMessageId.startsWith(HANDOFF_WRITE_PREFIX);

export const readHandoffRuns = Effect.fn("HandoffRuns.read")(function* (threadId: ThreadId) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const { runs: found } = yield* projections.getThreadRecords(threadId, ["runs"], {
    latestRunLimit: HANDOFF_RECENT_RUNS,
    runStatuses: HOLDING_STATUSES,
  });
  if (found.length < HANDOFF_RECENT_RUNS) return found;
  const oldestRecent = found.map((run) => run.ordinal).toSorted((left, right) => right - left)[
    HANDOFF_RECENT_RUNS - 1
  ]!;
  const newest = found.reduce((last, run) => Math.max(last, run.ordinal), 0);

  const byThread = earlierByStore.get(projections) ?? new Map<ThreadId, EarlierHandoffs>();
  earlierByStore.set(projections, byThread);
  let earlier = byThread.get(threadId);
  // Read whole once, and again when more runs passed since than one read takes.
  if (earlier === undefined || earlier.through < oldestRecent) {
    const { runs } = yield* projections.getThreadRecords(threadId, ["runs"], {});
    earlier = {
      through: newest,
      runs: new Map(runs.filter(ofHandoff).map((run) => [run.id, run])),
    };
    byThread.set(threadId, earlier);
  }
  for (const run of found) if (ofHandoff(run)) earlier.runs.set(run.id, run);
  earlier.through = Math.max(earlier.through, newest);

  const { runs: delivering } = yield* projections.getThreadRecords(threadId, ["runs"], {
    delegatedDeliveriesOnly: true,
  });
  const merged = new Map(earlier.runs);
  for (const run of delivering) merged.set(run.id, run);
  for (const run of found) merged.set(run.id, run);
  return [...merged.values()].toSorted((left, right) => left.ordinal - right.ordinal);
});
