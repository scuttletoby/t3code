/**
 * Fork: a Claude wake turn starts before its queued run, which waits for the last run's checkpoint
 * capture. A caller whose latest run is queued on its provider waits until the run leaves the queue
 * (no clock limit; a long wait is logged), then is loaded again and checked as before. The slot
 * filler's start is no turn of that thread: it never waits here, and wakes an idle parent itself.
 */
import type { OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as ProviderContinuationRequests from "@t3tools/provider-core/server/ProviderContinuationRequests";

import { type Caller, isLiveCallerShell } from "../mcp/threadAccess.ts";
import { endedRun, FillerStart } from "./fillerParentRun.ts";

/** How often a waiting caller looks again in its first minute, and after it. */
const READ_AGAIN = Duration.millis(500);
const READ_AGAIN_LATER = Duration.seconds(5);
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
  // A thread moving to another machine starts nothing more here.
  (shell.handoff === undefined || shell.handoff.state === "failed") &&
  scope.thread !== undefined &&
  shell.providerInstanceId === scope.thread.providerInstanceId &&
  !isLiveCallerShell(shell, scope.thread.providerInstanceId);

/**
 * The caller unchanged if its run is not queued; otherwise, once the run has left the queue
 * (started, ended or held), the caller loaded again by `reload`, so its run, limits and thread are
 * all read after the wait. While a checkpoint capture runs only that one row is read.
 */
export const afterQueuedRun =
  <E, R>(reload: Effect.Effect<Caller, E, R>) =>
  (caller: Caller): Effect.Effect<Caller, E, R> => {
    const queued = caller.caller;
    if (queued?.activeRunId !== null) return Effect.succeed(caller);
    return Effect.gen(function* () {
      // actsAsCaller checks for a run before RemoteDelegation gets to choose one. Present
      // the eligible owner only to that check. No stored shell or slot count changes, and
      // RemoteDelegation and the record both check the actual run again.
      const start = yield* FillerStart;
      if (
        start === queued.id &&
        queued.archivedAt === null &&
        (queued.handoff === undefined || queued.handoff.state === "failed") &&
        queued.providerInstanceId === caller.scope.thread?.providerInstanceId &&
        !isLiveCallerShell(queued, queued.providerInstanceId)
      ) {
        const [owner] = yield* caller.threads.getThreadRecords(queued.id, ["runs"]).pipe(
          Effect.flatMap(({ runs }) => endedRun(caller.threads, runs, queued.providerInstanceId)),
          Effect.orElseSucceed(() => []),
        );
        if (owner !== undefined) return { ...caller, caller: { ...queued, activeRunId: owner.id } };
      }
      // A queue can wait for minutes (a busy thread, a usage limit): the filler's own wake loop is bounded.
      if (start || !waitsForQueuedRun(caller, queued)) return caller;
      const longWaitMs = Duration.toMillis(LONG_WAIT);
      let waitedMs = 0;
      let loggedAtMs = 0;
      // Upstream's wake requests say when a tracked turn's run changes: look again then too.
      const wakes = yield* Effect.serviceOption(
        ProviderContinuationRequests.ProviderContinuationRequests,
      );
      while (true) {
        const pause = waitedMs < longWaitMs ? READ_AGAIN : READ_AGAIN_LATER;
        const changed = Option.getOrUndefined(wakes)?.settled?.(queued.id);
        yield* changed === undefined
          ? Effect.sleep(pause)
          : changed.pipe(Effect.timeoutOption(pause));
        waitedMs += Duration.toMillis(pause);
        if (waitedMs - loggedAtMs >= longWaitMs) {
          loggedAtMs = waitedMs;
          yield* Effect.logWarning("mcp.caller-waits-for-queued-run", {
            threadId: queued.id,
            waitedMs,
          });
        }
        const capturing = yield* caller.threads
          .hasUnsettledCheckpointCapture(queued.id)
          .pipe(Effect.orElseSucceed(() => false));
        if (capturing) continue;
        const shell = yield* caller.threads
          .getThreadShell(queued.id)
          .pipe(Effect.orElseSucceed(() => null));
        // A failed read or a run that left the queue: load and check as before.
        if (!waitsForQueuedRun(caller, shell)) return yield* reload;
      }
    });
  };
