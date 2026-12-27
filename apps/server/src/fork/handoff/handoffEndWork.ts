/**
 * Fork: ends a thread's old session with the background work it still runs, for a size handoff whose
 * wait for that work is over. The handoff's only use of the session manager: it reads a live session
 * (`get`) and releases it (`releaseUnlessBusy`), and never opens one or starts a turn.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";

const OLD_SESSION_ENDED = "Handed off to a fresh session; its wait for background work was over.";

export const makeEndBackgroundWork = Effect.gen(function* () {
  const sessions = yield* ProviderSessionManager.ProviderSessionManagerV2;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  /**
   * `kept`: a turn began on the session, or the thread moved on, checked in one step with the
   * removal (a `provider-session.detach` command would end that turn). `none`: no such work, or a
   * process shared with other threads, beside which the orchestrator refuses no fresh start.
   */
  return Effect.fn("HandoffEndWork.end")(function* (
    threadId: ThreadId,
    throughRunOrdinal: number,
    movedOn: Effect.Effect<boolean>,
  ) {
    const { thread, providerSessions, providerThreads } = yield* projections.getThreadRecords(
      threadId,
      ["providerSessions", "providerThreads"],
    );
    const active = providerThreads.find((one) => one.id === thread.activeProviderThreadId);
    const session = providerSessions.find(
      (one) =>
        one.id === active?.providerSessionId &&
        !one.capabilities.sessions.supportsMultipleProviderThreadsPerSession,
    );
    if (active === undefined || session === undefined) return "none" as const;
    const runtime = yield* sessions.get(session.id).pipe(Effect.orElseSucceed(() => Option.none()));
    const pending = Option.isSome(runtime) ? runtime.value.hasPendingBackgroundWork : undefined;
    if (pending === undefined) return "none" as const;
    // As the orchestrator's own check: a failed probe cannot confirm that the work ended.
    const works = yield* pending.pipe(Effect.catchCause(() => Effect.succeed(true)));
    if (!works) return "none" as const;
    const released = yield* sessions.releaseUnlessBusy({
      providerSessionId: session.id,
      // Busy marks up to here are dropped even if the session is kept: the run the handoff was
      // checked on, not one read now, or a turn that just began would get the idle timer.
      ownProviderThreadIds: [active.id],
      throughRunOrdinal,
      keepIf: movedOn,
      reason: "manual_shutdown",
      detail: OLD_SESSION_ENDED,
    });
    if (!released) return "kept" as const;
    yield* Effect.logInfo("handoff ended the old session with its background work", {
      threadId,
      providerSessionId: session.id,
    });
    return "ended" as const;
  });
});

export type EndBackgroundWork = Effect.Success<typeof makeEndBackgroundWork>;
