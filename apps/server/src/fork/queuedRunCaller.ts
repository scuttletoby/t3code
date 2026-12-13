/**
 * Fork: a Claude wake turn starts before its queued run, which waits for the last run's checkpoint
 * capture. A caller whose latest run is queued on its provider waits while that capture runs and a
 * moment after (no clock limit; a long wait is logged), then is loaded again and checked as before.
 */
import type { OrchestrationV2ThreadShell } from "@t3tools/contracts";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";

import { type Caller, isLiveCallerShell } from "../mcp/threadAccess.ts";

/** How often a waiting caller looks again. */
const READ_AGAIN = Duration.millis(500);
/** Reads with no capture running before a still-queued run counts as stuck, not starting. */
const READS_WITHOUT_CAPTURE = 4;
/** After this long the wait is logged as long, and again each time this much more has passed. */
const LONG_WAIT = Duration.minutes(1);

const waitsForQueuedRun = (
  { scope }: Caller,
  shell: OrchestrationV2ThreadShell | null | undefined,
): shell is OrchestrationV2ThreadShell =>
  shell != null &&
  shell.archivedAt === null &&
  shell.deletedAt === null &&
  shell.status === "queued" &&
  scope.thread !== undefined &&
  shell.providerInstanceId === scope.thread.providerInstanceId &&
  !isLiveCallerShell(shell, scope.thread.providerInstanceId);

/**
 * The caller unchanged if its run is not queued; otherwise, once the run has left the queue (or
 * the queue is stuck for another reason, such as a mode ceiling), the caller loaded again by
 * `reload`, so its run, limits and thread are all read after the wait.
 */
export const afterQueuedRun =
  <E, R>(reload: Effect.Effect<Caller, E, R>) =>
  (caller: Caller): Effect.Effect<Caller, E, R> => {
    const queued = caller.caller;
    if (!waitsForQueuedRun(caller, queued)) return Effect.succeed(caller);
    return Effect.gen(function* () {
      const everyLongWait = Duration.toMillis(LONG_WAIT) / Duration.toMillis(READ_AGAIN);
      let withoutCapture = 0;
      for (let reads = 1; ; reads += 1) {
        yield* Effect.sleep(READ_AGAIN);
        if (reads % everyLongWait === 0) {
          yield* Effect.logWarning("mcp.caller-waits-for-queued-run", {
            threadId: queued.id,
            waitedMs: reads * Duration.toMillis(READ_AGAIN),
          });
        }
        const capturing = yield* caller.threads
          .hasUnsettledCheckpointCapture(queued.id)
          .pipe(Effect.orElseSucceed(() => false));
        if (capturing) {
          withoutCapture = 0;
          continue;
        }
        withoutCapture += 1;
        const shell = yield* caller.threads
          .getThreadShell(queued.id)
          .pipe(Effect.orElseSucceed(() => null));
        // A failed read, a run that left the queue or a stuck queue: load and check as before.
        if (!waitsForQueuedRun(caller, shell) || withoutCapture >= READS_WITHOUT_CAPTURE) {
          return yield* reload;
        }
      }
    });
  };
